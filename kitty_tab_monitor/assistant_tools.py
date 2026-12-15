"""Tools the assistant's model may call: web search through a private SearXNG instance,
reading public pages, and pages served to the browser by `atem serv files`."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from html.parser import HTMLParser
from pathlib import Path

from .llm import _UA

_TIMEOUT = 15.0
_MAX_RESULTS = 8
_MAX_SNIPPET = 300
_MAX_BYTES = 2_000_000
_MAX_PAGE_CHARS = 12_000
_PAGE_SUFFIXES = (".md", ".html", ".txt")
# fnm's default alias keeps a stable path; its per-shell PATH entries vanish with the shell.
_ATEM_DIRS = ("~/.local/share/fnm/aliases/default/bin", "~/.local/bin", "/opt/homebrew/bin",
              "/usr/local/bin")

_DEFINITIONS = {
    "web_search": {
        "description": "Search the web. Returns titles, URLs, and snippets of the top results.",
        "parameters": {"type": "object", "properties": {"query": {
            "type": "string",
            "description": "Generic search terms such as error text, tool names, and versions. "
                           "Never secrets, private host or project names, internal paths, or "
                           "personal data.",
        }}, "required": ["query"]},
    },
    "read_page": {
        "description": "Read a public web page as plain text, such as documentation or an issue "
                       "found by web_search. Long pages are cut off.",
        "parameters": {"type": "object", "properties": {"url": {"type": "string"}},
                       "required": ["url"]},
    },
    "show_page": {
        "description": "Save a Markdown or HTML page for the user, opened in their browser when "
                       "possible. Writing the same name again replaces that page.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "Short file name ending in .md or .html"},
            "content": {"type": "string"},
        }, "required": ["name", "content"]},
    },
}


def definitions(names) -> list:
    return [{"type": "function", "function": {"name": name, **_DEFINITIONS[name]}} for name in names]


def failure(error: BaseException) -> str:
    """A short reason for a failed tool."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, urllib.error.URLError):
        return str(error.reason)
    if isinstance(error, json.JSONDecodeError):
        return "the reply was not JSON"
    if isinstance(error, subprocess.TimeoutExpired):
        return "timed out"
    return str(error) or type(error).__name__


# --- web search ----------------------------------------------------------------
def _clean(text) -> str:
    return " ".join(str(text or "").split())


def search(base_url: str, query: str) -> str:
    """Top results from SearXNG's JSON API, as compact text for the model."""
    url = base_url.rstrip("/") + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
    request = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
        data = json.loads(response.read(_MAX_BYTES).decode("utf-8", "replace"))
    lines = []
    # Wikipedia and Wikidata arrive as infoboxes, not results.
    boxes = [box for box in (data.get("infoboxes") or [])[:2] if _clean(box.get("content"))]
    sources = {box.get("id") or box.get("url") for box in boxes} - {None, ""}
    for answer in data.get("answers") or []:
        if isinstance(answer, dict) and answer.get("url") in sources:
            continue  # an instant answer quoting the same article as a summary
        text = _clean(answer.get("answer") if isinstance(answer, dict) else answer)
        if text:
            lines.append("Answer: " + text[:_MAX_SNIPPET])
    for box in boxes:
        parts = ("Summary: " + _clean(box.get("infobox") or box.get("title")),
                 box.get("id") or box.get("url"), _clean(box.get("content"))[:_MAX_SNIPPET])
        lines.append("\n   ".join(part for part in parts if part))
    for number, result in enumerate((data.get("results") or [])[:_MAX_RESULTS], 1):
        lines.append(f"{number}. {_clean(result.get('title'))}\n   {result.get('url', '')}\n"
                     f"   {_clean(result.get('content'))[:_MAX_SNIPPET]}")
    if lines:
        return "\n".join(lines)
    failed = ", ".join(f"{pair[0]} ({pair[1]})" for pair in data.get("unresponsive_engines") or []
                       if isinstance(pair, (list, tuple)) and len(pair) == 2)
    return "No results." + (f" Engines that failed: {failed}." if failed else "")


# --- reading public pages ------------------------------------------------------
def check_public(url: str) -> None:
    """Refuse anything but http(s) on public addresses, so a page cannot reach this network."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("only http and https pages can be read")
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        addresses = socket.getaddrinfo(parts.hostname, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, ValueError):
        raise ValueError(f"cannot resolve {parts.hostname}") from None
    for address in addresses:
        if not ipaddress.ip_address(address[4][0].split("%")[0]).is_global:
            raise ValueError("only public pages can be read, not local or private addresses")


class _PublicRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _PageText(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "template", "head", "nav", "footer", "form"}
    _BLOCK = {"p", "div", "br", "li", "tr", "pre", "section", "article", "header", "main",
              "blockquote", "dt", "dd", "table", "ul", "ol", "hr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self.skipping += 1
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data)


def html_text(html: str) -> str:
    parser = _PageText()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


def read_page(url: str) -> str:
    check_public(url)
    opener = urllib.request.build_opener(_PublicRedirects)
    request = urllib.request.Request(url, headers={
        "User-Agent": _UA, "Accept": "text/html,text/plain;q=0.9,*/*;q=0.5"})
    with opener.open(request, timeout=_TIMEOUT) as response:
        kind = response.headers.get_content_type()
        raw = response.read(_MAX_BYTES)
        charset = response.headers.get_content_charset() or "utf-8"
        final = response.geturl()
    try:
        body = raw.decode(charset, "replace")
    except LookupError:
        body = raw.decode("utf-8", "replace")
    if kind in ("text/html", "application/xhtml+xml"):
        text = html_text(body)
    elif kind.startswith("text/") or kind in ("application/json", "application/xml"):
        text = body.strip()
    else:
        return f"Cannot read {kind} content."
    if not text:
        return "The page has no readable text."
    if len(text) > _MAX_PAGE_CHARS:
        text = text[:_MAX_PAGE_CHARS] + "\n[the rest of the page is cut off]"
    return f"Page: {final}\n\n{text}"


# --- pages in the browser through atem -----------------------------------------
def find_atem(configured: str = "") -> str:
    if configured:
        path = os.path.expanduser(configured)
        return path if os.access(path, os.X_OK) else ""
    candidates = [shutil.which("atem") or ""]
    candidates += [os.path.join(os.path.expanduser(d), "atem") for d in _ATEM_DIRS]
    return next((path for path in candidates if path and os.access(path, os.X_OK)), "")


def page_name(name: str) -> str:
    stem, suffix = os.path.splitext(os.path.basename(str(name or "")).strip())
    stem = re.sub(r"[^\w.-]+", "-", stem).strip(".-")[:60] or "page"
    return stem + (suffix.lower() if suffix.lower() in _PAGE_SUFFIXES else ".md")


ATEM_INSTALL = "npm install -g @agora-build/atem"


def home_relative(path: Path) -> str:
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


class PageServer:
    """Saves the pages the model writes; with atem, serves them to the browser.

    One `atem serv files` server per pane. atem may also publish the folder on the LAN and
    through ngrok, guarded by the URL's access token, so the pane stops the server when it closes.
    """

    def __init__(self, atem: str, directory: Path, open_url=webbrowser.open):
        self.atem = atem       # empty when atem is not installed: pages are saved, not opened
        self.directory = directory
        self.open_url = open_url
        self.server_id = ""
        self.local = ""        # the Local URL atem printed, with its access token
        self.install_hint_shown = False

    def save(self, name: str, content: str) -> Path:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.directory / page_name(name)
        path.write_text(content, encoding="utf-8")
        os.chmod(path, 0o600)
        return path

    def open(self, path: Path) -> None:
        if not self._running():
            self._start()
        parts = urllib.parse.urlsplit(self.local)
        self.open_url(urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, "/" + urllib.parse.quote(path.name), parts.query, "")))

    def stop(self) -> None:
        if self.server_id:
            try:
                self._atem("serv", "kill", self.server_id)
            except (OSError, subprocess.SubprocessError):
                pass
            self.server_id = ""

    def _atem(self, *arguments) -> str:
        result = subprocess.run([self.atem, *arguments], capture_output=True, text=True, timeout=30)
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout).strip()[:200] or "atem failed")
        return result.stdout

    def _running(self) -> bool:
        if not self.server_id:
            return False
        return any(line.split()[1:2] == [self.server_id] and "running" in line.split()
                   for line in self._atem("serv", "list").splitlines())

    def _start(self) -> None:
        printed = self._atem("serv", "files", str(self.directory), "--background", "--no-browser")
        fields = dict(line.strip().split(None, 1) for line in printed.splitlines()
                      if line.strip().startswith(("ID:", "Local:")))
        self.server_id, self.local = fields.get("ID:", ""), fields.get("Local:", "")
        if not self.server_id or not self.local.startswith("https://localhost:"):
            raise RuntimeError("atem did not report the server's local address")
