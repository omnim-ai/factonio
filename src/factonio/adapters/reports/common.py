"""Shared zero-I/O helpers of the built-in Report Parsers: capped strict JSON / UTF-8 decoding, fail-closed field access,
barrier-scrubbed, single-line, length-capped findings and recomputed line-coverage summaries."""

from __future__ import annotations

import json
from typing import Any, Optional

from ...foundation.ports import (
    MAX_REPORT_FINDINGS, EventPresence, FileLineCoverage, ReportFinding, ReportParseError, ReportSummary, is_finite_number,
)
from ...foundation.validators import single_line
from ...foundation.vocabulary import scrub_public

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


def strict_json(text: str) -> Any:
    """``json.loads`` of ``text`` that raises `ReportParseError` on ``NaN``, ``Infinity`` or an overflowing float
    (any other decoding error propagates unchanged)."""
    return json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float)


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


def decode_text(data: Any, max_bytes: int, what: str) -> str:
    """``data`` (bytes, at most ``max_bytes``) strictly decoded as NUL-free UTF-8, else `ReportParseError`."""
    if not isinstance(data, bytes):
        raise ReportParseError(f"{what} report must be bytes")
    if len(data) > max_bytes:
        raise ReportParseError(f"{what} report exceeds {max_bytes} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ReportParseError(f"{what} report is not valid UTF-8") from None
    if "\0" in text:
        raise ReportParseError(f"{what} report must not contain NUL")
    return text


def source_path(value: Any, what: str) -> str:
    """A coverage record's source file path: a non-blank, NUL-free string, else `ReportParseError`."""
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ReportParseError(f"{what} must be a non-empty path without NUL")
    return value


def line_coverage_summary(parser: str, files: dict[str, FileLineCoverage]) -> ReportSummary:
    """A coverage `ReportSummary` with ``files`` as its ``line_coverage`` and the metrics recomputed from it:
    ``line_coverage`` is ``100 * covered / instrumented`` lines, ``None`` when no line is instrumented. The
    ``changed_*`` metrics stay ``None``: only the host gate (`harness.reports.apply_changed_line_coverage`) knows
    the diff."""
    covered = sum(len(lines.covered) for lines in files.values())
    instrumented = covered + sum(len(lines.missed) for lines in files.values())
    metrics: dict[str, Optional[float]] = {
        "file_count": len(files), "line_count": instrumented, "covered_line_count": covered,
        "line_coverage": None if instrumented == 0 else 100.0 * covered / instrumented,
        "changed_line_coverage": None, "changed_coverable_line_count": None, "changed_covered_line_count": None,
    }
    return ReportSummary(parser, metrics, (), 0, files)


def require(value: Any, kind: type, what: str) -> Any:
    """``value`` when it is a ``kind`` (never a ``bool`` for ``int``), else `ReportParseError`."""
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ReportParseError(f"{what} must be a JSON {kind.__name__}")
    return value


def optional(mapping: dict[str, Any], key: str, kind: type, what: str) -> Any:
    """``mapping[key]`` checked as a ``kind``, or ``None`` when the key is absent; an explicit JSON ``null`` is no
    ``kind`` and fails closed."""
    return require(mapping[key], kind, f"{what}.{key}") if key in mapping else None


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

    def summary(self, parser: str, metrics: dict[str, Optional[float]],
                attribute_presence: Optional[dict[str, int]] = None,
                event_presence: Optional[dict[str, EventPresence]] = None) -> ReportSummary:
        return ReportSummary(parser, metrics, tuple(self._kept), self.count, attribute_presence=attribute_presence,
                             event_presence=event_presence)
