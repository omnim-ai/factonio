"""Served free text of the `/v2` read models (pure, zero I/O): one clipped, host-path / barrier-checked line
(`served_text`) or a multi-line text withheld line by line (`served_lines`, shared with the report viewer)."""

from __future__ import annotations

import codecs
from typing import Any, Iterable, NamedTuple, Optional, Sequence

from ..foundation.vocabulary import HOLDOUT_REDACTED, contains_holdout_reference, is_host_path_value
from ..metrics.workstream_summary.core import clip_line

TITLE_MAX_CHARS = 200
TEXT_MAX_CHARS = 200
RUNS_MARKER = "plugin-data/factonio/runs"


def served_text(value: Any, limit: int = TEXT_MAX_CHARS, roots: Sequence[str] = ()) -> Optional[str]:
    """One served line of free text (whitespace / controls folded, ellipsized above ``limit``), or ``None`` when it
    is not a string, blank, barrier-tainted (or already redacted), names a host path or contains one of the host
    ``roots`` (the active `HERMES_HOME`, registered checkout paths: `workstreams.host_roots`)."""
    if not isinstance(value, str) or is_host_path_value(value) or HOLDOUT_REDACTED in value \
            or any(root in value for root in roots):
        return None
    return clip_line(value, limit)


class ServedLines(NamedTuple):
    text: str
    truncated: bool  # the input was longer than ``max_bytes`` of UTF-8
    withheld_lines: int  # lines replaced by `HOLDOUT_REDACTED` (every line when a reference spans lines)


def trim_utf8(value: str | bytes, max_bytes: int) -> tuple[str, bool]:
    """Cut to at most ``max_bytes`` of UTF-8 on a character boundary; returns ``(text, trimmed)``. A multi-byte
    sequence split by the cut is dropped, never turned into U+FFFD."""
    raw = value.encode("utf-8") if isinstance(value, str) else value
    trimmed = len(raw) > max_bytes
    text = codecs.getincrementaldecoder("utf-8")("replace").decode(raw[:max_bytes], final=not trimmed)
    return text, trimmed


def path_markers(paths: Iterable[Any]) -> tuple[str, ...]:
    """``paths`` folded for `withholds_line` (``/`` separators, casefolded); blank or root-only ones dropped."""
    return tuple(sorted({p.replace("\\", "/").casefold() for p in paths if isinstance(p, str) and p.strip(" /\\.")}))


def _has_terminal_control(line: str) -> bool:
    return any((ord(c) < 0x20 and c not in ("\t", "\r")) or 0x7F <= ord(c) <= 0x9F for c in line)


def withholds_line(line: str, markers: Sequence[str], host_paths: bool = False) -> bool:
    """Fail-closed line policy (prose is never parsed for paths): a line naming holdout, carrying a raw terminal
    control character (which could disguise anything) or containing a `path_markers` entry; with ``host_paths``
    also a line that names any host path (`is_host_path_value`)."""
    folded = line.replace("\\", "/").casefold()
    return contains_holdout_reference(line) or _has_terminal_control(line) or any(m in folded for m in markers) \
        or (host_paths and is_host_path_value(line))


def served_lines(value: str | bytes, markers: Sequence[str], *, max_bytes: int, host_paths: bool = False
                 ) -> ServedLines:
    """Multi-line text cut to ``max_bytes`` of UTF-8, every `withholds_line` line replaced by `HOLDOUT_REDACTED`;
    the whole text is withheld when a holdout reference survives across the line joins."""
    text, truncated = trim_utf8(value, max_bytes)
    lines = text.split("\n")
    withheld = [withholds_line(line, markers, host_paths) for line in lines]
    out = "\n".join(HOLDOUT_REDACTED if w else line for w, line in zip(withheld, lines, strict=True))
    if contains_holdout_reference(out):
        return ServedLines(HOLDOUT_REDACTED, truncated, len(lines))
    out, trimmed = trim_utf8(out, max_bytes)
    if trimmed and contains_holdout_reference(out):
        out = HOLDOUT_REDACTED
    return ServedLines(out, truncated or trimmed, sum(withheld))
