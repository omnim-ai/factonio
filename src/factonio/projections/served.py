"""Length, control-character and file-name handling for local read models."""

from __future__ import annotations

import codecs
import re
import unicodedata
from typing import Any, NamedTuple, Optional, Sequence

from ..foundation.private_text import HIDDEN, for_reader
from ..foundation.vocabulary import HOLDOUT_REDACTED, WITHHELD_BARRIER, WITHHELD_SENSITIVE
from ..trail.reader_text import clip

TITLE_MAX_CHARS = 200
TEXT_MAX_CHARS = 200
PATH_MAX_CHARS = 4096
_CONTROL_RE = re.compile("[\x00-\x1f\x7f-\x9f]")
_PATH_ESCAPE_RE = re.compile(r"(\\\\|\\x[0-9a-f]{2})")


def _terminal(line: str) -> bool:
    """A control character that is not a tab or a carriage return."""
    return any(ch not in "\t\r" for ch in _CONTROL_RE.findall(line))


def preview(text: str, limit: int) -> Optional[str]:
    """One already projected line, controls and whitespace collapsed."""
    if text == WITHHELD_BARRIER or HOLDOUT_REDACTED in text:
        return None
    line = " ".join("".join(" " if unicodedata.category(c).startswith("C") else c for c in text).split())
    return clip(line, limit - 1).rstrip() + "…" if len(line) > limit else line or None


def served_text(value: Any, limit: int = TEXT_MAX_CHARS, roots: Sequence[str] = ()) -> Optional[str]:
    if not isinstance(value, str) or any(_terminal(line) for line in value.split("\n")):
        return None
    return preview(for_reader(value, names=()), limit)


def served_reason(value: Any, limit: int, roots: Sequence[str] = ()) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return None
    return clip(served_lines(value, (), max_bytes=4 * limit).text, limit)


class ServedLines(NamedTuple):
    text: str
    truncated: bool
    withheld_lines: int


def trim_utf8(value: str | bytes, max_bytes: int) -> tuple[str, bool]:
    """Cut to at most ``max_bytes`` of UTF-8 on a character boundary."""
    raw = value.encode("utf-8") if isinstance(value, str) else value
    trimmed = len(raw) > max_bytes
    text = codecs.getincrementaldecoder("utf-8")("replace").decode(raw[:max_bytes], final=not trimmed)
    return text, trimmed


def served_lines(value: str | bytes, names: Optional[Sequence[str]], *, max_bytes: int,
                 complete: bool = True) -> ServedLines:
    """Inspect the whole input, including a possible multiline key, before cutting the display.
    An incomplete final line or one containing terminal controls is never served."""
    text = value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    projected: str = for_reader(text, names)
    lines = projected.split("\n")
    for i, line in enumerate(lines):
        if _terminal(line) or (not complete and i == len(lines) - 1):
            lines[i] = HOLDOUT_REDACTED
    out = "\n".join(lines)
    served, trimmed = trim_utf8(out, max_bytes)
    if trimmed:
        served = clip(out, len(served))
    # Multiline secrets collapse to one marker. Count only lines with a visible replacement, once each.
    withheld = _count_changes(text.split("\n"), lines, served.split("\n"))
    return ServedLines(served, trimmed or not complete, withheld)


def _count_changes(original: list[str], lines: list[str], visible: list[str]) -> int:
    # After a multiline replacement align the next intact line, not its old line number.
    at = count = 0
    for i, line in enumerate(visible):
        while len(original) - at > len(lines) - i and original[at] != lines[i]:
            at += 1
        if (line in (HOLDOUT_REDACTED, WITHHELD_BARRIER) or WITHHELD_SENSITIVE in line or HIDDEN in line
                or at >= len(original) or not original[at].startswith(line) or line == lines[i] and line != original[at]):
            count += 1
        at += 1
    return count


def safe_lines(served: ServedLines) -> str:
    return "\n".join(line for line in served.text.split("\n") if line not in (HOLDOUT_REDACTED, WITHHELD_BARRIER))


def encode_path(raw: bytes) -> str:
    """Double backslashes and escape each control or non-UTF-8 byte; path_bytes inverts it."""
    out = []
    for ch in raw.decode("utf-8", "surrogateescape"):
        if ch == "\\":
            out.append("\\\\")
        elif _CONTROL_RE.match(ch) or "\udc80" <= ch <= "\udcff":
            out.append("".join(f"\\x{b:02x}" for b in ch.encode("utf-8", "surrogateescape")))
        else:
            out.append(ch)
    return "".join(out)


def path_bytes(served: Any) -> Optional[bytes]:
    """The raw file name for an exact, canonical display spelling."""
    if not isinstance(served, str):
        return None
    try:
        raw = b"".join((b"\\" if p == "\\\\" else bytes.fromhex(p[2:])) if n % 2 else p.encode("utf-8")
                       for n, p in enumerate(_PATH_ESCAPE_RE.split(served)))
    except UnicodeEncodeError:
        return None
    return raw if encode_path(raw) == served else None


def serve_path(raw: Any, roots: Sequence[str] = ()) -> Optional[str]:
    """A filename must round-trip exactly. Never offer a marker as an operand."""
    if not isinstance(raw, bytes) or not raw:
        return None
    text = raw.decode("utf-8", "surrogateescape")
    from ..foundation.vocabulary import REDACTED_PATH
    if any(mark in text for mark in (REDACTED_PATH, HOLDOUT_REDACTED, WITHHELD_BARRIER, WITHHELD_SENSITIVE, HIDDEN)):
        return None
    if for_reader(text, names=()) != text:
        return None
    served = encode_path(raw)
    return served if len(served) <= PATH_MAX_CHARS else None
