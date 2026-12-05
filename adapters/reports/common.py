"""Shared zero-I/O helpers of the built-in Report Parsers: capped strict JSON decoding, fail-closed field access and
barrier-scrubbed, single-line, length-capped findings."""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from ...ports import MAX_REPORT_FINDINGS, ReportFinding, ReportParseError, ReportSummary, is_finite_number
from ...validators import single_line
from ...vocabulary import scrub_public

MAX_REPORT_BYTES = 16 * 1024 * 1024
MAX_FINDING_TEXT = 240
ELLIPSIS = "\u2026"


def _reject_constant(name: str) -> Any:
    raise ReportParseError(f"report holds a non-finite number {name}")


def _finite_float(text: str) -> float:
    value = float(text)
    if not is_finite_number(value):
        raise ReportParseError("report holds a non-finite number")
    return value


def decode_report(data: Any, max_bytes: int, what: str) -> dict[str, Any]:
    """The JSON object of ``data`` (bytes, at most ``max_bytes``), else `ReportParseError`; ``NaN``, ``Infinity``
    and overflowing floats are rejected while decoding."""
    if not isinstance(data, bytes):
        raise ReportParseError(f"{what} report must be bytes")
    if len(data) > max_bytes:
        raise ReportParseError(f"{what} report exceeds {max_bytes} bytes")
    try:
        doc = json.loads(data, parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError) as exc:  # JSONDecodeError, UnicodeDecodeError, int digit limit, nesting
        raise ReportParseError(f"{what} report is not valid JSON: {type(exc).__name__}") from None
    return require(doc, dict, f"{what} report")


def require(value: Any, kind: type, what: str) -> Any:
    """``value`` when it is a ``kind`` (never a ``bool`` for ``int``), else `ReportParseError`."""
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ReportParseError(f"{what} must be a JSON {kind.__name__}")
    return value


def optional(mapping: dict[str, Any], key: str, kind: type, what: str) -> Any:
    """``mapping[key]`` checked as a ``kind``, or ``None`` when the key is absent."""
    value = mapping.get(key)
    return None if value is None else require(value, kind, f"{what}.{key}")


def nested(mapping: dict[str, Any], keys: tuple[str, ...], kind: type, what: str) -> Any:
    """The optional value at the object path ``keys`` checked as a ``kind``; ``None`` when any key is absent."""
    for key in keys[:-1]:
        mapping = optional(mapping, key, dict, what)
        if mapping is None:
            return None
        what = f"{what}.{key}"
    return optional(mapping, keys[-1], kind, what)


def line_number(value: Any, what: str) -> Optional[int]:
    """A positive line number, ``None`` when absent."""
    if value is not None and (require(value, int, what) < 1):
        raise ReportParseError(f"{what} must be a positive integer")
    return value


def non_negative(value: Any, what: str) -> float:
    """A finite non-negative JSON number as a ``float``."""
    if not is_finite_number(value) or value < 0:
        raise ReportParseError(f"{what} must be a finite non-negative number")
    return float(value)


def clean_text(value: Any) -> str:
    """Single-lined, Information-Barrier scrubbed text capped at `MAX_FINDING_TEXT` characters."""
    text = scrub_public(single_line(value))
    return text if len(text) <= MAX_FINDING_TEXT else text[:MAX_FINDING_TEXT - 1].rstrip() + ELLIPSIS


class Findings:
    """Counts every actionable item and keeps the first `MAX_REPORT_FINDINGS` as scrubbed findings."""

    def __init__(self) -> None:
        self.count = 0
        self._kept: list[ReportFinding] = []

    def add(self, rule: Any, level: str, message: Any, path: Any = None, line: Optional[int] = None) -> None:
        self.count += 1
        if len(self._kept) < MAX_REPORT_FINDINGS:
            self._kept.append(ReportFinding(clean_text(rule), level, clean_text(message),
                                            None if path is None else clean_text(path), line))

    def summary(self, parser: str, metrics: dict[str, Optional[float]]) -> ReportSummary:
        return ReportSummary(parser, metrics, tuple(self._kept), self.count)


def parse_with(build: Callable[[dict[str, Any]], ReportSummary], data: Any, max_bytes: int,
               what: str) -> ReportSummary:
    """Decode ``data`` and ``build`` its summary; any other ``ValueError`` surfaces as `ReportParseError`."""
    doc = decode_report(data, max_bytes, what)
    try:
        return build(doc)
    except ReportParseError:
        raise
    except ValueError as exc:  # a summary/finding DTO refused a value: still a malformed report
        raise ReportParseError(f"invalid {what} report: {exc}") from None
