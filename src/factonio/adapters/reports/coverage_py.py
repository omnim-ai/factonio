"""coverage.py JSON Report Parser (``coverage_py``, ``coverage json`` ``meta.format`` 2 or 3): per-file covered /
missed line sets from ``executed_lines`` / ``missing_lines`` and line-coverage metrics recomputed from them (the
report's own ``summary`` / ``totals`` and its ``excluded_lines``, ``functions`` and ``classes`` are ignored)."""

from __future__ import annotations

from typing import Any

from ...foundation.ports import FileLineCoverage, ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, decode_report, line_coverage_summary, require, source_path

FORMATS: tuple[int, ...] = (2, 3)


def _lines(entry: dict[str, Any], key: str) -> frozenset[int]:
    lines = require(entry.get(key), list, f"coverage_py file {key}")
    for line in lines:
        if require(line, int, f"coverage_py file {key} entry") < 1:
            raise ReportParseError(f"coverage_py file {key} entries must be positive integers")
    return frozenset(lines)


def _file(entry: Any) -> FileLineCoverage:
    entry = require(entry, dict, "coverage_py file")
    executed, missing = _lines(entry, "executed_lines"), _lines(entry, "missing_lines")
    if executed & missing:
        raise ReportParseError("coverage_py file lists a line as both executed and missing")
    return FileLineCoverage(executed, missing)


class CoveragePyReportParser:
    """`ports.ReportParser` for coverage.py ``coverage json`` reports."""

    id = "coverage_py"
    suffixes: tuple[str, ...] = (".json",)
    hook_kinds: tuple[str, ...] = ("code_health", "property_test", "custom")
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("min_line_coverage", "line_coverage", "min"),
        ReportThreshold("min_changed_line_coverage", "changed_line_coverage", "min"))

    def parse(self, data: bytes) -> ReportSummary:
        doc = decode_report(data, self.max_bytes, "coverage_py")
        meta = require(doc.get("meta"), dict, "coverage_py meta")
        if require(meta.get("format"), int, "coverage_py meta.format") not in FORMATS:
            raise ReportParseError("coverage_py meta.format must be 2 or 3")
        files = require(doc.get("files"), dict, "coverage_py files")
        if not files:
            raise ReportParseError("coverage_py files must not be empty")
        return line_coverage_summary(self.id, {source_path(path, "coverage_py file path"): _file(entry)
                                               for path, entry in files.items()})
