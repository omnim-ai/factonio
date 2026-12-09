"""LCOV tracefile Report Parser (``lcov``): per-file covered / missed line sets and line-coverage metrics recomputed
from the ``DA`` records of every ``SF`` ... ``end_of_record`` block (a report's own ``LF`` / ``LH`` are ignored);
duplicate blocks of one file merge, a line being covered when any record hits it."""

from __future__ import annotations

import re
from typing import Optional

from ...foundation.ports import FileLineCoverage, ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, decode_text, line_coverage_summary, source_path

END_OF_RECORD = "end_of_record"
_TAG = re.compile(r"[A-Z]+")
# shortcut: line numbers above 18 digits fail closed (far past any source file); widen only if a tool emits them.
_LINE = re.compile(r"[0-9]{1,18}")
_HITS = re.compile(r"[0-9]+")


def _da(value: str) -> tuple[int, bool]:
    """A ``DA:<line>,<hits>[,<checksum>]`` value as ``(line, hit)``; hits of any length are never ``int()``-parsed."""
    parts = value.split(",")
    if (len(parts) not in (2, 3) or not _LINE.fullmatch(parts[0]) or not _HITS.fullmatch(parts[1])
            or int(parts[0]) < 1):
        raise ReportParseError("lcov DA must be <positive line>,<non-negative integer hits>[,<checksum>]")
    return int(parts[0]), parts[1].strip("0") != ""


class _Reader:
    """The record state machine: ``files`` maps each ``SF`` path to ``{line: hit}``; ``current`` is the open block."""

    def __init__(self) -> None:
        self.files: dict[str, dict[int, bool]] = {}
        self.current: Optional[dict[int, bool]] = None

    def feed(self, line: str) -> None:
        if not line.strip():
            return
        if line == END_OF_RECORD:
            if self.current is None:
                raise ReportParseError(f"lcov {END_OF_RECORD} outside an SF block")
            self.current = None
            return
        tag, sep, value = line.partition(":")
        if not sep or not _TAG.fullmatch(tag):
            raise ReportParseError(f"lcov line must be blank, TAG:value or {END_OF_RECORD}")
        if tag != "TN":
            self._record(tag, value)

    def _record(self, tag: str, value: str) -> None:
        if self.current is None:
            if tag != "SF":
                raise ReportParseError(f"lcov {tag} record outside an SF block")
            self.current = self.files.setdefault(source_path(value, "lcov SF"), {})
        elif tag == "SF":
            raise ReportParseError(f"lcov SF block nested in another (missing {END_OF_RECORD})")
        elif tag == "DA":
            line, hit = _da(value)
            self.current[line] = self.current.get(line, False) or hit

    def coverage(self) -> dict[str, FileLineCoverage]:
        if self.current is not None:
            raise ReportParseError(f"lcov report is truncated: the last SF block has no {END_OF_RECORD}")
        if not self.files:
            raise ReportParseError("lcov report has no SF record")
        return {path: FileLineCoverage(frozenset(n for n, hit in lines.items() if hit),
                                       frozenset(n for n, hit in lines.items() if not hit))
                for path, lines in self.files.items()}


class LcovReportParser:
    """`ports.ReportParser` for LCOV tracefiles (``geninfo`` / ``lcov`` / ``c8`` / ``llvm-cov export -format=lcov``)."""

    id = "lcov"
    suffixes: tuple[str, ...] = (".info", ".lcov")
    hook_kinds: tuple[str, ...] = ("code_health", "property_test", "custom")
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("min_line_coverage", "line_coverage", "min"),
        ReportThreshold("min_changed_line_coverage", "changed_line_coverage", "min"))

    def parse(self, data: bytes) -> ReportSummary:
        reader = _Reader()
        for line in decode_text(data, self.max_bytes, "lcov").split("\n"):
            reader.feed(line.removesuffix("\r"))
        return line_coverage_summary(self.id, reader.coverage())
