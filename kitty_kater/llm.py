"""LLM decision via an OpenAI-compatible chat endpoint (stdlib urllib, no deps).

Streams the response (some gateways, e.g. Codex proxies, require stream=true) and
reassembles it. Returns a decision dict:
  {is_waiting: bool, action: "type"|"none", text_to_send: str,
   press_enter: bool, confidence: float, reason: str}
"""
from __future__ import annotations

import codecs
import json
import re
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path

_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
_AUTO_MODE_POLICY_TOKEN = "{auto_mode_policy}"
_APPROVAL_RULES_TOKEN = "{approval_rules}"
_LOCAL_APPROVAL_RULE = re.compile(r"^(approval\.[\w.]+)[ \t]*:[ \t]*(.*)$")
_APPROVAL_PREFERENCE = "approval.preference"
_REQUEST_TIMEOUT_SECONDS = 60.0

DEFAULT_USER_TEMPLATE = (
    "Tab title: {tab_title}\n\n"
    "Session: {session_type}\n\n"
    "Workspace: {workspace}\n\n"
    "Current directory: {cwd}\n\n"
    "Current interactive surface of this paused tab:\n---\n{screen_text}\n---\n"
    "Return the JSON decision."
)

_TEMPLATE_TOKEN = re.compile(r"\{(tab_title|session_type|workspace|cwd|screen_text)\}")


@lru_cache(maxsize=1)
def _approval_rules() -> tuple[str, dict[str, str]]:
    text = Path(__file__).with_name("approval-rules.md").read_text(encoding="utf-8")
    default, *blocks = text.split("\n## ")
    sections = {name: body.strip() for name, body in (block.split("\n", 1) for block in blocks)}
    required = ("Auto mode enabled", "Auto mode disabled", "External prerequisites", _APPROVAL_PREFERENCE)
    if (_APPROVAL_RULES_TOKEN not in default or not all(sections.values())
            or any(name not in sections for name in required)):
        raise ValueError("incomplete approval policy")
    return default.strip(), sections


def _merge_approval_rules(sections: dict[str, str], local: str) -> tuple[str, str, bool]:
    rules = {name: body for name, body in sections.items() if name.startswith("approval.")}
    notes = []
    overrides = set()
    for line in local.splitlines():
        match = _LOCAL_APPROVAL_RULE.fullmatch(line.strip())
        if match is None:
            notes.append(line)
            continue
        name, mode = match.groups()
        if name not in rules:
            raise ValueError(f"unknown local approval rule {name!r}")
        if name in overrides:
            raise ValueError(f"duplicate local approval rule {name!r}")
        overrides.add(name)
        if name == _APPROVAL_PREFERENCE:
            if mode == "one_time":
                rules[name] = (
                    "- Choose a safe one-time approval when it is available. "
                    "Persistent permissions and choices that switch to auto mode are ineligible. "
                    "Require human review when no safe one-time choice is available."
                )
            elif mode == "manual_review":
                rules[name] = "- Hold every approval or continuation for human review."
            else:
                raise ValueError(f"{name} requires one_time or manual_review")
        elif mode == "manual_review":
            scope = rules[name].splitlines()[0]
            rules[name] = f"- Require manual review for this category: {scope}."
        else:
            raise ValueError(f"{name} requires manual_review")
    return "\n\n".join(rules.values()), "\n".join(notes).strip(), bool(overrides)


def _headers(cfg) -> dict:
    return {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
        # Gateways behind Cloudflare block the default urllib UA (403 error 1010).
        "User-Agent": _UA,
        "Accept": "text/event-stream",
    }


def _raw_bytes(text: str) -> bytes:
    """Bytes of text decoded with surrogateescape, so a split character's halves can rejoin."""
    try:
        return text.encode("utf-8", "surrogateescape")
    except UnicodeEncodeError:              # a lone surrogate from a JSON escape
        out = bytearray()
        for char in text:
            try:
                out += char.encode("utf-8", "surrogateescape")
            except UnicodeEncodeError:
                out += "\ufffd".encode("utf-8")
        return bytes(out)


def _whole(text):
    return _raw_bytes(text).decode("utf-8", "replace") if isinstance(text, str) else text


def _merge_tool_calls(calls: dict, pieces) -> None:
    """Merge streamed tool-call deltas (or whole calls) into {index: {id, name, arguments}}."""
    for position, piece in enumerate(pieces or []):
        if not isinstance(piece, dict):
            continue
        call = calls.setdefault(piece.get("index", position), {"id": "", "name": "", "arguments": ""})
        function = piece.get("function") or {}
        call["id"] = call["id"] or piece.get("id") or ""
        call["name"] = call["name"] or function.get("name") or ""
        call["arguments"] += function.get("arguments") or ""


def _post_stream(cfg, body: dict, on_text=None, timeout: float = _REQUEST_TIMEOUT_SECONDS,
                 tool_calls: list | None = None):
    """POST a chat request; accept SSE and ordinary JSON gateway responses.

    `on_text` receives each streamed piece as it arrives. Non-SSE responses are
    returned whole and never passed to it. A `tool_calls` list receives the calls
    the model asked for, each as {id, name, arguments}.
    """
    calls: dict = {}

    def finish_calls():
        if tool_calls is not None:
            tool_calls.extend({key: _whole(value) for key, value in calls[index].items()}
                              for index in sorted(calls))

    deadline = time.monotonic() + timeout
    req = urllib.request.Request(
        cfg.base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers=_headers(cfg),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            parts: list[str] = []
            raw_lines: list[str] = []
            # Gateways can split one character's UTF-8 bytes across two events. Lines are read with
            # surrogateescape and text goes through one decoder, so the halves rejoin instead of
            # each becoming U+FFFD.
            utf8 = codecs.getincrementaldecoder("utf-8")("replace")

            def emit(piece):
                if piece:
                    parts.append(piece)
                    if on_text is not None:
                        on_text(piece)

            for raw in resp:                       # iterate SSE lines as they arrive
                if time.monotonic() >= deadline:
                    return None, f"request timed out after {timeout:g}s"
                line = raw.decode("utf-8", "surrogateescape").strip()
                if not line or not line.startswith("data:"):
                    if line:
                        raw_lines.append(_whole(line))
                    continue
                payload = line[len("data:"):].strip()
                if payload == "[DONE]":
                    break
                try:
                    obj = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("error") and not obj.get("choices"):
                    # A gateway can report a failure inside an HTTP 200 stream.
                    detail = obj["error"]
                    if isinstance(detail, dict):
                        detail = detail.get("message") or detail.get("type") or "error"
                    return None, f"stream error: {_whole(str(detail))[:200]}"
                choice = (obj.get("choices") or [{}])[0]
                _merge_tool_calls(calls, (choice.get("delta") or choice.get("message") or {}).get("tool_calls"))
                piece = (choice.get("delta") or {}).get("content")
                if piece is None:                  # non-streaming-shaped chunk
                    piece = (choice.get("message") or {}).get("content")
                if isinstance(piece, str):
                    emit(utf8.decode(_raw_bytes(piece)))
            emit(utf8.decode(b"", final=True))
            text = "".join(parts)
            if text or calls:
                finish_calls()
                return text, None

            # Some OpenAI-compatible gateways ignore stream=true and return one
            # ordinary JSON completion instead of SSE data lines.
            raw_body = "\n".join(raw_lines).strip()
            if raw_body:
                try:
                    obj = json.loads(raw_body)
                except json.JSONDecodeError:
                    return raw_body, None
                choices = obj.get("choices") if isinstance(obj, dict) else None
                if choices:
                    choice = choices[0] or {}
                    _merge_tool_calls(calls, (choice.get("message") or {}).get("tool_calls"))
                    finish_calls()
                    content = (choice.get("message") or {}).get("content")
                    if content is None:
                        content = (choice.get("delta") or {}).get("content")
                    if isinstance(content, str) or calls:
                        return content or "", None
                # A few local gateways return the decision object directly.
                if isinstance(obj, dict) and "action" in obj:
                    return json.dumps(obj), None
                return raw_body, None
            return "", None
    except urllib.error.HTTPError as e:
        return None, f"HTTP {e.code}: {e.read().decode(errors='replace')[:200]}"
    except Exception as e:  # noqa: BLE001
        return None, f"request failed: {e}"


def _extract_json(text: str):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").lstrip()
        if text[:4].lower() == "json":
            text = text[4:]
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        pass
    i, j = text.find("{"), text.rfind("}")
    if i != -1 and j > i:
        try:
            return json.loads(text[i:j + 1])
        except Exception:  # noqa: BLE001
            return None
    return None


def _normalize_decision(value):
    """Validate the model response before it can reach kitty's input stream."""
    if not isinstance(value, dict):
        return None, "response JSON is not an object"

    action = value.get("action")
    if action not in ("type", "none"):
        return None, "response has invalid action"

    is_waiting = value.get("is_waiting")
    if not isinstance(is_waiting, bool):
        return None, "response has invalid is_waiting"

    text_to_send = value.get("text_to_send", "")
    if not isinstance(text_to_send, str):
        return None, "response has invalid text_to_send"

    press_enter = value.get("press_enter", True)
    if not isinstance(press_enter, bool):
        return None, "response has invalid press_enter"

    confidence = value.get("confidence")
    if isinstance(confidence, bool):
        return None, "response has invalid confidence"
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        return None, "response has invalid confidence"
    if not 0 <= confidence <= 1:
        return None, "response confidence is outside 0..1"

    reason = value.get("reason", "")
    if not isinstance(reason, str):
        return None, "response has invalid reason"
    reason = " ".join(reason.split())

    if action == "type":
        if not is_waiting:
            return None, "response tries to type without a waiting prompt"
        if not text_to_send and not press_enter:
            return None, "response type action has an empty payload"
    else:
        text_to_send = ""
        press_enter = False

    return {
        "is_waiting": is_waiting,
        "action": action,
        "text_to_send": text_to_send,
        "press_enter": press_enter,
        "confidence": confidence,
        "reason": reason,
    }, None


def decide(
    cfg,
    tab_title: str,
    screen_text: str,
    workspace: str = "",
    cwd: str = "",
    session_type: str = "local",
):
    if not cfg.api_key:
        return None, "no KTM_API_KEY set"

    try:
        default, sections = _approval_rules()
    except (OSError, ValueError, KeyError):
        return None, "could not load bundled approval-rules.md"
    local = getattr(cfg, "local_approval_rules", "")
    custom = (cfg.system_prompt or "").strip()
    try:
        rules, notes, overridden = _merge_approval_rules(sections, local)
    except ValueError as error:
        return None, f"approval-rules.local.md: {error}"
    if overridden and custom and _APPROVAL_RULES_TOKEN not in custom:
        return None, "structured approval overrides need {approval_rules} in the custom system_prompt"
    system = (custom or default).replace(_APPROVAL_RULES_TOKEN, rules)
    auto_mode_policy = sections["Auto mode enabled" if getattr(cfg, "auto_mode", False) else "Auto mode disabled"]
    if _AUTO_MODE_POLICY_TOKEN in system:
        system = system.replace(_AUTO_MODE_POLICY_TOKEN, auto_mode_policy)
    elif custom and not overridden:
        system += "\n- Controller auto-mode preference: " + auto_mode_policy
    if local:
        system += (
            "\n\nA manual review requirement applies to its entire category. For human review, "
            "set is_waiting=true, action=\"none\", text_to_send=\"\", and press_enter=false."
        )
    if notes:
        system += (
            "\n\n## Personal approval rules\n\n"
            "Apply these additional restrictions before choosing an approval. "
            "Every approval must satisfy the bundled safety rules and external prerequisites.\n\n" + notes
        )
    prerequisites = sections["External prerequisites"]
    if prerequisites not in system:
        system += "\n\n## External prerequisites\n\n" + prerequisites
    template = (cfg.user_prompt_template or "").strip() or DEFAULT_USER_TEMPLATE
    values = {
        "tab_title": tab_title,
        "session_type": session_type,
        "workspace": workspace or "unknown",
        "cwd": cwd or "unknown",
        "screen_text": screen_text,
    }
    # Substitute the template in one pass so placeholder-like screen text stays literal.
    user = _TEMPLATE_TOKEN.sub(lambda match: values[match.group(1)], template)
    body = {
        "model": cfg.model,
        "stream": True,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }

    # Prefer strict JSON mode; if the gateway rejects response_format, retry without it.
    strict_body = {**body, "response_format": {"type": "json_object"}}
    text, err = _post_stream(cfg, strict_body)
    if err and ("response_format" in err or "json" in err.lower()):
        text, err = _post_stream(cfg, body)
    if err and err.startswith("stream error:"):
        # An overloaded gateway can fail inside a 200 stream; retry once, as for a blank reply.
        text, err = _post_stream(cfg, body)
    if err:
        return None, err

    # A successful HTTP response with no model content is usually a gateway
    # hiccup. Retry once with the same streaming contract before surfacing an
    # error; some providers reject stream=false outright.
    if not (text or "").strip():
        retry_text, retry_err = _post_stream(cfg, body)
        if retry_err:
            return None, retry_err
        text = retry_text
        if not (text or "").strip():
            return None, "empty model response after retry"

    decision = _extract_json(text or "")
    if decision is None:
        return None, f"could not parse JSON from response: {text[:200]!r}"
    return _normalize_decision(decision)
