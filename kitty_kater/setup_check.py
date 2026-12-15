"""Print what is left to set up: kitty.conf lines, the model key, and how to start.

The installer runs this after every install or upgrade, and `kitty-kater --setup` runs it on
demand. It only reads files and prints; it never edits kitty.conf or .env.
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .config import _parse_dotenv

ROOT = Path(__file__).resolve().parent.parent
BEGIN, END = "# BEGIN kitty-kater", "# END kitty-kater"
SESSION = "~/.config/kitty/sessions/kitty-kater.kitty-session"
KITTENS = ("copy_clipboard_to_agent.py", "explain_shell_command.py", "toggle_tab_bar.py")
WRAPPER_MARKER = "# Written by the kitty-kater installer."
_REMOTE_CONTROL_ON = ("yes", "socket-only", "socket", "password")
_MONITOR = re.compile(r"-m kitty_(kater|tab_monitor)(\s|$)")


def shown(path) -> str:
    """A path as the user reads it, with ~ for the home folder."""
    text = str(path)
    for home in {str(Path.home()), str(Path.home().resolve())}:
        if text == home or text.startswith(home + os.sep):
            return "~" + text[len(home):]
    return text


def config_lines(path: Path, seen=None) -> list:
    """(file, line number, text) for kitty.conf and the files it includes."""
    seen = seen if seen is not None else set()
    path = path.expanduser()
    if path in seen or not path.is_file():
        return []
    seen.add(path)
    lines = []
    for number, text in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        lines.append((path, number, text))
        words = text.split(None, 1)
        if len(words) == 2 and words[0] == "include":
            included = Path(os.path.expanduser(words[1].strip()))
            lines += config_lines(included if included.is_absolute() else path.parent / included, seen)
    return lines


def setting(lines: list, name: str) -> str | None:
    """The value kitty uses: the last uncommented occurrence wins."""
    value = None
    for _path, _number, text in lines:
        words = text.split(None, 1)
        if words and words[0] == name:
            value = words[1].strip() if len(words) == 2 else ""
    return value


def shortcut_block(root: Path, python: str, kitty: str, clip2png: str, mac: bool) -> list:
    keys = "ctrl+alt+cmd" if mac else "ctrl+alt+super"

    def kitten(key, name, *arguments):
        # Kitty passes these through shell-style quoting; the kitten needs its absolute path.
        words = [str(root / "kittens" / name), *arguments]
        return f"map {keys}+{key} kitten " + " ".join(shlex.quote(word) for word in words)

    block = [BEGIN]
    if mac and clip2png:
        block.append(kitten("v", KITTENS[0], python, "--kitty-bin", kitty, "--clip2png", clip2png))
    block += [kitten("e", KITTENS[1], python), kitten("b", KITTENS[2]),
              f"map {keys}+s save_as_session --save-only --use-foreground-process {SESSION}",
              f"map {keys}+l goto_session {SESSION}", END]
    return block


def shortcuts_present(lines: list, root: Path, needs_clipboard: bool) -> bool:
    """Each kitten bound from this install, with any keys or Python, and the session shortcuts."""
    maps = [text for _path, _number, text in lines if text.split()[:1] == ["map"]]
    kittens = KITTENS if needs_clipboard else KITTENS[1:]
    return (all(any(str(root / "kittens" / name) in text for text in maps) for name in kittens)
            and any("save_as_session" in text for text in maps)
            and any("goto_session" in text for text in maps))


def stale_lines(lines: list, root: Path) -> list:
    """Shortcuts left by an older install or a moved checkout, which point elsewhere."""
    stale, inside_old_block = [], False
    for path, number, text in lines:
        stripped = text.strip()
        if stripped.startswith("# BEGIN kitty-tab-monitor"):
            inside_old_block = True
        if inside_old_block or (not stripped.startswith("#") and any(
                f"/kittens/{name}" in stripped and str(root / "kittens" / name) not in stripped
                for name in KITTENS)):
            stale.append((path, number, text))
        if stripped.startswith("# END kitty-tab-monitor"):
            inside_old_block = False
    return stale


def process_folder(pid: int) -> str:
    """A process's working folder; run.sh starts the monitor in its install folder."""
    if os.path.isdir("/proc/self"):
        try:
            return os.path.realpath(f"/proc/{pid}/cwd")
        except OSError:
            return ""
    try:
        listing = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                                 capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return next((line[1:] for line in listing.splitlines() if line.startswith("n")), "")


def running_monitors(own_pid: int, root: Path = ROOT) -> list:
    """Monitors running from this install folder, which keep the old code until restarted."""
    try:
        listing = subprocess.run(["ps", "-A", "-o", "pid=,command="], capture_output=True,
                                 text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    pids = []
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(" ")
        if (pid.isdigit() and int(pid) != own_pid and _MONITOR.search(command)
                and os.path.realpath(process_folder(int(pid)) or "/nonexistent") == os.path.realpath(root)):
            pids.append(int(pid))
    return pids


def _kitty() -> str:
    found = shutil.which("kitty")
    app = "/Applications/kitty.app/Contents/MacOS/kitty"
    return found or (app if os.path.exists(app) else "")


def _clip2png() -> str:
    found = os.environ.get("KTM_CLIP2PNG") or shutil.which("clip2png") or ""
    return found if found and os.access(found, os.X_OK) else ""


def own_command(root: Path, env: dict) -> str:
    """The installer's kitty-kater command for this folder, else its run.sh."""
    run = root / "run.sh"
    bin_folder = env.get("KTM_INSTALL_BIN") or str(Path(env.get("HOME") or Path.home()) / ".local/bin")
    for candidate in (shutil.which("kitty-kater", path=env.get("PATH")), str(Path(bin_folder) / "kitty-kater")):
        try:
            text = Path(candidate).read_text() if candidate else ""
        except (OSError, UnicodeDecodeError):
            continue
        for line in text.splitlines() if WRAPPER_MARKER in text else ():
            # The installer writes: exec '<folder>/run.sh' "$@"
            if line.startswith("exec '") and line.endswith("' \"$@\""):
                if Path(line[6:-6].replace("'\\''", "'")).resolve() == run.resolve():
                    return candidate
    return str(run)


def report(*, root: Path = ROOT, config_dir: Path, env: dict, mac: bool, python: str, kitty: str,
           clip2png: str, command: str, on_path: bool, source: str = "", monitors=()) -> str:
    out = [f"kitty-kater {source or __version__} is installed in {shown(root)}.", ""]
    steps = []
    conf = config_dir / "kitty.conf"
    lines = config_lines(conf)

    if not kitty:
        steps.append(["Install kitty: https://sw.kovidgoyal.net/kitty/binary/"])

    add, restart = [], False
    if (setting(lines, "allow_remote_control") or "no") not in _REMOTE_CONTROL_ON:
        add.append("allow_remote_control socket-only")
        restart = True
    if setting(lines, "listen_on") is None:
        add.append("listen_on unix:/tmp/kitty-{kitty_pid}")
        restart = True
    block = shortcut_block(root, python, kitty or "kitty", clip2png, mac)
    if not shortcuts_present(lines, root, needs_clipboard=mac and bool(clip2png)):
        add += ([""] if add else []) + block
    stale = stale_lines(lines, root)
    if add or stale:
        step = []
        if add:
            step += [f"Add these lines to {shown(conf)}:", ""] + [("    " + line).rstrip() for line in add] + [""]
        if stale:
            step.append("Remove these older lines:")
            step += [f"    {shown(path)}:{number}  {text.strip()}" for path, number, text in stale]
            step.append("")
        step.append("Then quit and reopen kitty, since remote control needs a restart." if restart
                    else "Then reload the configuration: Ctrl+Cmd+, on macOS, Ctrl+Shift+F5 on Linux.")
        if mac and not clip2png:
            step.append("The clipboard upload shortcut needs clip2png on PATH or KTM_CLIP2PNG.")
        steps.append(step)

    dotenv = _parse_dotenv(root / ".env")
    settings = {**dotenv, **env}
    if not settings.get("KTM_API_KEY", "").strip():
        steps.append([f"Set your model key in {shown(root / '.env')}:", "",
                      f"    cp {shown(root / '.env.example')} {shown(root / '.env')}",
                      f"    chmod 600 {shown(root / '.env')}", "",
                      "Then set KTM_API_KEY, KTM_BASE_URL, and KTM_MODEL in it."])
    if setting(lines, "allow_remote_control") == "password" and not settings.get("KITTY_RC_PASSWORD"):
        steps.append([f"Set KITTY_RC_PASSWORD in {shown(root / '.env')} to kitty's remote control password."])

    wrapper = Path(command).name == "kitty-kater"
    if wrapper and not on_path:
        profile = "~/.zshrc" if env.get("SHELL", "").endswith("zsh") else "~/.bashrc"
        folder = shown(Path(command).parent)
        # A ~ inside double quotes is not expanded, so the line spells out $HOME.
        spelled = "$HOME" + folder[1:] if folder.startswith("~") else folder
        steps.append([f"Add {folder} to PATH, for example in {profile}:", "",
                      f'    export PATH="{spelled}:$PATH"'])

    if monitors:
        steps.append([f"A monitor from before this upgrade is still running (pid {', '.join(map(str, monitors))}).",
                      "Stop it with Ctrl+C in its tab, then start it again as below."])

    name = "kitty-kater" if on_path else shown(command)
    steps.append(["Start it in a kitty tab. First watch what it would do, without typing anything:", "",
                  f"    {name} --dry-run", "", "Then run it for real:", "",
                  f"    {name} --keep-awake --shell-failure-help"])

    if len(steps) == 1:
        out += ["Everything is set up.", ""]
    else:
        out += ["To finish setting up:", ""]
    for number, step in enumerate(steps, 1):
        out.append(f"{number}. {step[0]}")
        out += ["   " + line if line else "" for line in step[1:]]
        out.append("")
    out.append(f"Run `{'kitty-kater' if wrapper else shown(command)} --setup` any time to see this again.")
    return "\n".join(out).rstrip() + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="kitty-kater --setup", description=__doc__)
    parser.add_argument("--source", default="", help="the version or branch the installer checked out")
    parser.add_argument("--command", default="", help="the kitty-kater command the installer wrote")
    parser.add_argument("--upgraded", action="store_true", help="look for a monitor started before the upgrade")
    args = parser.parse_args(argv)
    found = shutil.which("kitty-kater")
    command = args.command or own_command(ROOT, dict(os.environ))
    on_path = bool(found) and Path(found).resolve() == Path(command).resolve()
    config_dir = Path(os.environ.get("KITTY_CONFIG_DIRECTORY") or Path.home() / ".config/kitty")
    print(report(config_dir=config_dir, env=dict(os.environ), mac=sys.platform == "darwin",
                 python=shutil.which("python3") or sys.executable, kitty=_kitty(), clip2png=_clip2png(),
                 command=command, on_path=on_path, source=args.source,
                 monitors=running_monitors(os.getpid()) if args.upgraded else ()), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
