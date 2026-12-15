"""Keyboard decoding, the input line, and wrapped output for the assistant pane."""
from __future__ import annotations

import codecs
import re
import unicodedata

# Kitty's keyboard protocol (flag 1) reports Esc as CSI 27 u, so a lone Esc is never
# confused with the start of an arrow key. Bracketed paste keeps pasted newlines literal.
ENTER_MODES = "\x1b[>1u\x1b[?2004h"
LEAVE_MODES = "\x1b[<u\x1b[?2004l"
DIM, BOLD, NORMAL = "\x1b[2m", "\x1b[1m", "\x1b[22m"

_PASTE_START, _PASTE_END = "\x1b[200~", "\x1b[201~"
_CSI = re.compile(r"\x1b\[([0-?]*)([ -/]*)([@-~])")
_CONTROL_KEYS = {
    "\r": "enter", "\n": "shift+enter", "\t": "tab", "\x7f": "backspace", "\x08": "backspace",
    "\x01": "ctrl+a", "\x03": "ctrl+c", "\x04": "ctrl+d", "\x05": "ctrl+e", "\x0b": "ctrl+k",
    "\x0c": "ctrl+l", "\x15": "ctrl+u", "\x17": "ctrl+w",
}
_FUNCTIONAL = {27: "escape", 13: "enter", 9: "tab", 127: "backspace"}
_TILDE = {"1": "home", "7": "home", "4": "end", "8": "end", "3": "delete",
          "5": "page_up", "6": "page_down"}
_LETTER = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}


# Widths follow kitty's, so the pane's rows fill but never overflow kitty's cells.
# Kitty's Unicode data is newer than Python 3.8-3.12's, which still calls these narrow.
_NEWLY_WIDE = ((0x261D, 0x261D), (0x2630, 0x2637), (0x268A, 0x268F), (0x26F9, 0x26F9),
               (0x270C, 0x270D), (0x4DC0, 0x4DFF), (0x1D300, 0x1D376), (0x1F1E6, 0x1F1FF),
               (0x1F3CB, 0x1F3CC), (0x1F574, 0x1F575), (0x1F590, 0x1F590))
_ZWJ, _JOINERS, _VS16 = "\u200d", "\u200c\u200d", "\ufe0f"
_VIRAMAS = "\u094d\u09cd\u0acd\u0b4d\u0c4d\u0d4d"  # join the next consonant into one cell


def _newer_than_python(char: str) -> bool:
    """An emoji or ideograph that Python's Unicode data does not know yet."""
    code = ord(char)
    return (0x1F000 <= code <= 0x1FAFF or 0x20000 <= code <= 0x3FFFD) and unicodedata.category(char) == "Cn"


def cell_width(char: str) -> int:
    """Cells kitty gives a character that starts a cluster."""
    code = ord(char)
    if any(low <= code <= high for low, high in _NEWLY_WIDE) or _newer_than_python(char):
        return 2
    category = unicodedata.category(char)
    wide = unicodedata.east_asian_width(char) in ("W", "F")
    if category in ("Mn", "Me", "Mc", "Cf"):
        return 2 if wide else 0
    return 2 if wide else 1


def _pictographic(char: str) -> bool:
    code = ord(char)
    return 0x1F000 <= code <= 0x1FAFF or (0x2100 <= code <= 0x2BFF and unicodedata.category(char) == "So")


def _regional(char: str) -> bool:
    return 0x1F1E6 <= ord(char) <= 0x1F1FF


def _extends(cluster: str, char: str) -> bool:
    """Whether kitty draws `char` in the cells of the cluster before it."""
    last, code = cluster[-1], ord(char)
    if last == "\n":
        return False
    if (unicodedata.category(char) in ("Mn", "Me", "Mc") or char in _JOINERS
            or char in "\u0e33\u0eb3" or 0x1F3FB <= code <= 0x1F3FF):  # Thai/Lao am, skin tones
        return True
    if last == _ZWJ and _pictographic(cluster[0]) and _pictographic(char):
        return True
    linker = cluster.rstrip(_ZWJ)[-1:]
    if linker and linker in _VIRAMAS and ord(linker) >> 7 == code >> 7:
        return unicodedata.category(char) == "Lo"
    return _regional(char) and len(cluster) == 1 and _regional(last)  # a flag is a pair


def clusters(text: str) -> list:
    """Split text into the clusters kitty draws as one, each with its width in cells."""
    parts = []
    for char in text:
        if parts and _extends(parts[-1], char):
            parts[-1] += char
        else:
            parts.append(char)
    return [(part, 2 if _VS16 in part[1:] else cell_width(part[0])) for part in parts]


def text_width(text: str) -> int:
    return sum(cells for _, cells in clusters(text))


def _boundaries(text: str) -> list:
    """Offsets where clusters start, plus the end of the text."""
    offsets = [0]
    for part, _ in clusters(text):
        offsets.append(offsets[-1] + len(part))
    return offsets


def printable(text: str) -> str:
    """Drop terminal control characters so model or screen text cannot drive the pane.

    Zero-width joiners stay, as they build emoji and Indic clusters, and so do emoji newer
    than Python's Unicode data. NFC composes decomposed letters (macOS file names) into the
    cells kitty draws them in.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    return unicodedata.normalize("NFC", "".join(
        c for c in text if c == "\n" or c in _JOINERS or unicodedata.category(c)[0] != "C"
        or _newer_than_python(c)))


def _modifiers(field: str) -> str:
    try:
        bits = int(field.split(":")[0] or 1) - 1
    except ValueError:
        return ""
    return "".join(name for bit, name in ((4, "ctrl+"), (2, "alt+"), (1, "shift+")) if bits & bit)


class KeyDecoder:
    """Turn raw terminal bytes into ("text" | "paste" | "key", value) events."""

    def __init__(self):
        self._utf8 = codecs.getincrementaldecoder("utf-8")("replace")
        self._buffer = ""
        self._paste = None

    def feed(self, data: bytes) -> list:
        self._buffer += self._utf8.decode(data)
        return self._drain()

    def flush(self) -> list:
        """A lone Esc that no sequence followed is the Esc key (terminals without kitty's protocol)."""
        if self._buffer == "\x1b" and self._paste is None:
            self._buffer = ""
            return [("key", "escape")]
        return []

    def _drain(self) -> list:
        events = []
        text = []

        def flush_text():
            if text:
                events.append(("text", "".join(text)))
                text.clear()

        while self._buffer:
            if self._paste is not None:
                end = self._buffer.find(_PASTE_END)
                if end < 0:
                    self._paste += self._buffer
                    self._buffer = ""
                    break
                events.append(("paste", self._paste + self._buffer[:end]))
                self._paste = None
                self._buffer = self._buffer[end + len(_PASTE_END):]
                continue
            char = self._buffer[0]
            if char != "\x1b":
                self._buffer = self._buffer[1:]
                if char in _CONTROL_KEYS:
                    flush_text()
                    events.append(("key", _CONTROL_KEYS[char]))
                elif unicodedata.category(char)[0] != "C":
                    text.append(char)
                continue
            flush_text()
            if self._buffer.startswith(_PASTE_START):
                self._buffer = self._buffer[len(_PASTE_START):]
                self._paste = ""
                continue
            if len(self._buffer) == 1:
                break  # wait for the rest of the sequence, or flush() decides it is Esc
            if self._buffer[1] == "[":
                match = _CSI.match(self._buffer)
                if match is None:
                    if len(self._buffer) > 32:  # garbage, not a sequence still arriving
                        self._buffer = self._buffer[2:]
                        continue
                    break
                self._buffer = self._buffer[match.end():]
                key = self._csi_key(*match.groups())
                if key:
                    events.append(key)
                continue
            if self._buffer[1] == "O" and len(self._buffer) >= 3:
                name = _LETTER.get(self._buffer[2])
                self._buffer = self._buffer[3:]
                if name:
                    events.append(("key", name))
                continue
            if self._buffer[1] == "O":
                break
            # Legacy Alt+key arrives as Esc followed by the key.
            alt = self._buffer[1]
            self._buffer = self._buffer[2:]
            events.append(("key", "alt+" + ({"\x7f": "backspace"}.get(alt, alt))))
        flush_text()
        return events

    @staticmethod
    def _csi_key(params: str, _intermediate: str, final: str):
        fields = params.split(";")
        if final == "u":
            try:
                code = int(fields[0].split(":")[0])
            except ValueError:
                return None
            mods = _modifiers(fields[1]) if len(fields) > 1 else ""
            if code in _FUNCTIONAL:
                return ("key", mods + _FUNCTIONAL[code])
            if mods in ("", "shift+") and code >= 32:
                return ("text", chr(code))
            return ("key", mods + chr(code).lower())
        if final == "~":
            name = _TILDE.get(fields[0])
            mods = _modifiers(fields[1]) if len(fields) > 1 else ""
            if fields[0] == "13":  # some terminals encode Shift+Enter as CSI 13;2~
                return ("key", mods + "enter")
            return ("key", mods + name) if name else None
        if final in _LETTER:
            mods = _modifiers(fields[1]) if len(fields) > 1 else ""
            return ("key", mods + _LETTER[final])
        return None  # focus reports and anything else the pane does not use


class LineEditor:
    """A small multi-line input: Enter submits, Shift+Enter or Ctrl+J adds a line, Esc closes."""

    def __init__(self, history: list | None = None):
        self.text = ""
        self.cursor = 0
        self.history = list(history or [])
        self._recall = None
        self._draft = ""

    def handle(self, event) -> str | None:
        kind, value = event
        if kind == "text":
            self._insert(value)
        elif kind == "paste":
            self._insert(printable(value))
        elif value == "escape":
            return "close"
        elif value == "enter":
            return "submit" if self.text.strip() else None
        elif value in ("shift+enter", "alt+enter", "ctrl+enter", "ctrl+j"):
            self._insert("\n")
        elif value == "ctrl+c":
            if not self.text:
                return "interrupt"
            self.clear()
        elif value == "ctrl+d" and not self.text:
            return "close"
        elif value == "backspace" and self.cursor:
            start = self._step(-1)
            self.text = self.text[:start] + self.text[self.cursor:]
            self.cursor = start
        elif value in ("delete", "ctrl+d") and self.cursor < len(self.text):
            self.text = self.text[:self.cursor] + self.text[self._step(1):]
        elif value == "left":
            self.cursor = self._step(-1)
        elif value == "right":
            self.cursor = self._step(1)
        elif value in ("home", "ctrl+a"):
            self.cursor = self.text.rfind("\n", 0, self.cursor) + 1
        elif value in ("end", "ctrl+e"):
            end = self.text.find("\n", self.cursor)
            self.cursor = len(self.text) if end < 0 else end
        elif value == "ctrl+u":
            start = self.text.rfind("\n", 0, self.cursor) + 1
            self.text = self.text[:start] + self.text[self.cursor:]
            self.cursor = start
        elif value == "ctrl+k":
            end = self.text.find("\n", self.cursor)
            end = len(self.text) if end < 0 else end
            self.text = self.text[:self.cursor] + self.text[end:]
        elif value in ("ctrl+w", "alt+backspace"):
            start = self.cursor
            while start and self.text[start - 1] == " ":
                start -= 1
            while start and self.text[start - 1] not in " \n":
                start -= 1
            self.text = self.text[:start] + self.text[self.cursor:]
            self.cursor = start
        elif value in ("ctrl+left", "alt+left", "alt+b"):
            while self.cursor and self.text[self.cursor - 1] == " ":
                self.cursor -= 1
            while self.cursor and self.text[self.cursor - 1] not in " \n":
                self.cursor -= 1
        elif value in ("ctrl+right", "alt+right", "alt+f"):
            while self.cursor < len(self.text) and self.text[self.cursor] == " ":
                self.cursor += 1
            while self.cursor < len(self.text) and self.text[self.cursor] not in " \n":
                self.cursor += 1
        elif value == "up":
            self._vertical(-1)
        elif value == "down":
            self._vertical(1)
        return None

    def clear(self) -> None:
        self.text = ""
        self.cursor = 0
        self._recall = None

    def submit(self) -> str:
        value = self.text
        if value.strip() and (not self.history or self.history[-1] != value):
            self.history.append(value)
        self.clear()
        return value

    def _insert(self, value: str) -> None:
        self.text = self.text[:self.cursor] + value + self.text[self.cursor:]
        self.cursor += len(value)

    def _step(self, direction: int) -> int:
        """The cluster boundary before (-1) or after (1) the cursor: an emoji moves as one."""
        bounds = _boundaries(self.text)
        if direction < 0:
            return max((bound for bound in bounds if bound < self.cursor), default=0)
        return min((bound for bound in bounds if bound > self.cursor), default=len(self.text))

    def _vertical(self, step: int) -> None:
        start = self.text.rfind("\n", 0, self.cursor) + 1
        column = self.cursor - start
        if step < 0 and start:
            previous = self.text.rfind("\n", 0, start - 1) + 1
            self.cursor = min(previous + column, start - 1)
        elif step > 0 and "\n" in self.text[self.cursor:]:
            following = self.text.find("\n", self.cursor) + 1
            end = self.text.find("\n", following)
            self.cursor = min(following + column, len(self.text) if end < 0 else end)
        else:
            self._recall_history(step)
        self.cursor = max(bound for bound in _boundaries(self.text) if bound <= self.cursor)

    def _recall_history(self, step: int) -> None:
        if not self.history:
            return
        if self._recall is None:
            if step > 0:
                return
            self._draft = self.text
            self._recall = len(self.history)
        self._recall = max(0, self._recall + step)
        if self._recall >= len(self.history):
            self._recall = None
            self.text = self._draft
        else:
            self.text = self.history[self._recall]
        self.cursor = len(self.text)


def layout_input(prefix: str, text: str, cursor: int, width: int) -> tuple:
    """Wrap the input for display; return (rows, cursor_row, cursor_column)."""
    width = max(width, text_width(prefix) + 2)
    indent = " " * text_width(prefix)
    rows = [prefix]
    column = text_width(prefix)
    position = (0, column)
    index = 0
    for part, size in clusters(text):
        at_cursor = index <= cursor < index + len(part)
        index += len(part)
        if at_cursor:
            position = (len(rows) - 1, column)
        if part == "\n":
            rows.append(indent)
            column = len(indent)
            continue
        if column + size > width:
            rows.append(indent)
            column = len(indent)
            if at_cursor:
                position = (len(rows) - 1, column)
        rows[-1] += part
        column += size
    if cursor >= len(text):
        position = (len(rows) - 1, column)
    if position[1] >= width:
        rows.append(indent)
        position = (len(rows) - 1, len(indent))
    return rows, position[0], position[1]


# Rows never start with closing punctuation, Japanese small kana, or the long-vowel mark,
# and never end with opening punctuation.
_CLOSING = set("，。、；：！？）》」』】〕〉〙〗〟］｝｠％～〜ー・々〻ゝゞヽヾ゠"
               "ぁぃぅぇぉっゃゅょゎゕゖァィゥェォッャュョヮヵヶㇰㇱㇲㇳㇴㇵㇶㇷㇸㇹㇺㇻㇼㇽㇾㇿ")
_OPENING = set("（《「『【〔〈〘〖〝［｛｟‘“([{«‹")
# French sets these off with a space, which must not become a row break.
_NO_BREAK_BEFORE = set("!?:;»›%")


def _korean(char: str) -> bool:
    code = ord(char)
    return 0xAC00 <= code <= 0xD7A3 or 0x3130 <= code <= 0x318F or 0x1100 <= code <= 0x11FF


class WrappedWriter:
    """Word-wrap streamed text at the pane width.

    Rows break at spaces and between wide (CJK) characters, never inside a cluster kitty
    draws as one (an emoji sequence, a letter with its marks) or inside a Korean word.
    Continuation rows start with `indent` spaces; the caller writes the first row's prefix.
    """

    def __init__(self, write, width, indent: int = 0):
        self._write = write
        self._width = width
        self._indent = indent
        self.column = indent
        self._word = ""      # text that must stay on one row
        self._cluster = ""   # the word's last cluster, which later marks may still extend
        self._spaces = 0     # spaces before the word
        self._gap = 0        # spaces after it, held until the next character shows if they break

    def write(self, text: str) -> None:
        for char in printable(text):
            if char == "\n":
                self._flush_word()
                self._newline()
            elif char == " ":
                if self._word:
                    self._gap += 1
                else:
                    self._spaces += 1
            elif self._gap:
                gap, self._gap = self._gap, 0
                if char in _NO_BREAK_BEFORE or set(self._word) <= _OPENING:
                    self._word += " " * gap + char
                    self._cluster = char
                else:
                    self._flush_word()
                    self._spaces = gap
                    self._word = self._cluster = char
            elif self._word and _extends(self._cluster, char):
                self._word += char
                self._cluster += char
            elif self._word and not self._may_break(char):
                self._word += char
                self._cluster = char
            else:
                self._flush_word()
                self._word = self._cluster = char

    def finish(self) -> None:
        self._flush_word()
        if self.column > self._indent:
            self._write("\n")
        self.column = self._indent
        self._spaces = self._gap = 0

    def _may_break(self, char: str) -> bool:
        """Whether a row may end between the pending word and `char`."""
        if cell_width(char) < 2 or char in _CLOSING or _korean(char):
            return False
        return not set(self._word) <= _OPENING

    def _newline(self) -> None:
        self._write("\n" + " " * self._indent)
        self.column = self._indent
        self._spaces = self._gap = 0

    def _flush_word(self) -> None:
        if not self._word:
            return
        width = max(self._width(), self._indent + 8)
        parts = clusters(self._word)
        size = sum(cells for _, cells in parts)
        if self.column > self._indent and self.column + self._spaces + size > width:
            self._newline()
        elif self._spaces:
            self._write(" " * self._spaces)
            self.column += self._spaces
        self._spaces = 0
        for part, cells in parts:
            if self.column + cells > width:
                self._newline()
            self._write(part)
            self.column += cells
        self._word = ""
