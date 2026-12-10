"""JaCoCo XML Report Parser (``jacoco``, ``jacoco:report`` / ``jacocoTestReport`` XML, DTD 1.1): line and branch
coverage recomputed from every ``<line nr mi ci mb cb>`` of each ``<package name>`` / ``<sourcefile name>`` at any
``<group>`` depth (the report's ``<counter>`` totals are ignored). A line is executable when ``mi + ci > 0`` and
covered when ``ci > 0``; a line repeated across merged groups counts once (covered and executable when any record is,
with its largest branch counts). JaCoCo names files relative to their package, not the Repository, so the summary
carries no per-file line data and ``jacoco`` publishes no ``min_changed_line_coverage``."""

from __future__ import annotations

import re
from typing import Optional

from ...foundation.ports import ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, parse_xml_strict, source_path

# shortcut: counts and line numbers above 18 digits fail closed (far past any real report); widen if a tool emits them.
_COUNT = re.compile(r"[0-9]{1,18}")
_COUNTS: tuple[str, ...] = ("mi", "ci", "mb", "cb")


def _count(attrs: dict[str, str], key: str) -> int:
    value = attrs.get(key, "0")
    if not _COUNT.fullmatch(value):
        raise ReportParseError(f"jacoco line {key} must be a non-negative integer")
    return int(value)


def _percent(covered: int, total: int) -> Optional[float]:
    return None if total == 0 else 100.0 * covered / total


class _Collector:
    """expat handlers: the open ``<package>`` / ``<sourcefile>`` and ``{(package, file, nr): (executable, covered,
    branches, covered branches)}``."""

    def __init__(self) -> None:
        self.package: Optional[str] = None
        self.sourcefile: Optional[str] = None
        self.files: set[tuple[str, str]] = set()
        self.lines: dict[tuple[str, str, int], tuple[bool, bool, int, int]] = {}

    def start(self, name: str, attrs: dict[str, str]) -> None:
        if name == "package":
            if self.package is not None:
                raise ReportParseError("jacoco package must not nest in another package")
            self.package = attrs.get("name")
            if self.package is None:
                raise ReportParseError("jacoco package needs a name")
        elif name == "sourcefile":
            if self.package is None or self.sourcefile is not None:
                raise ReportParseError("jacoco sourcefile must sit directly in a package")
            self.sourcefile = source_path(attrs.get("name"), "jacoco sourcefile name")
            self.files.add((self.package, self.sourcefile))
        elif name == "line":
            self._line(attrs)

    def _line(self, attrs: dict[str, str]) -> None:
        if self.package is None or self.sourcefile is None:
            raise ReportParseError("jacoco line outside a sourcefile")
        nr = attrs.get("nr", "")
        if not _COUNT.fullmatch(nr) or int(nr) < 1:
            raise ReportParseError("jacoco line nr must be a positive integer")
        mi, ci, mb, cb = (_count(attrs, key) for key in _COUNTS)
        key = (self.package, self.sourcefile, int(nr))
        executable, covered, branches, covered_branches = self.lines.get(key, (False, False, 0, 0))
        self.lines[key] = (executable or mi + ci > 0, covered or ci > 0, max(branches, mb + cb),
                           max(covered_branches, cb))

    def end(self, name: str) -> None:
        if name == "package":
            self.package = None
        elif name == "sourcefile":
            self.sourcefile = None


class JacocoReportParser:
    """`ports.ReportParser` for JaCoCo XML coverage reports."""

    id = "jacoco"
    suffixes: tuple[str, ...] = (".xml",)
    hook_kinds: tuple[str, ...] = ("code_health", "property_test", "custom")
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("min_line_coverage", "line_coverage", "min"),
        ReportThreshold("min_branch_coverage", "branch_coverage", "min"))

    def parse(self, data: bytes) -> ReportSummary:
        collector = _Collector()
        parse_xml_strict(data, self.max_bytes, "jacoco", root="report", start=collector.start, end=collector.end,
                         allowed_doctype_root="report")
        if not collector.files:
            raise ReportParseError("jacoco report has no sourcefile")
        lines = collector.lines.values()
        line_count = sum(1 for executable, *_ in lines if executable)
        covered = sum(1 for _, hit, *_ in lines if hit)
        branches = sum(line[2] for line in lines)
        covered_branches = sum(line[3] for line in lines)
        metrics: dict[str, Optional[float]] = {
            "file_count": len(collector.files), "line_count": line_count, "covered_line_count": covered,
            "line_coverage": _percent(covered, line_count), "branch_count": branches,
            "covered_branch_count": covered_branches, "branch_coverage": _percent(covered_branches, branches),
        }
        return ReportSummary(self.id, metrics, (), 0)
