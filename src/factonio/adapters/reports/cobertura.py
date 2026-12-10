"""Cobertura XML Report Parser (``cobertura``, e.g. ``gcovr --cobertura``, ``coverage xml``): per-file covered / missed
line sets and line-coverage metrics recomputed from every ``<line number hits>`` of each ``<class filename>`` (the
report's own ``line-rate`` / ``lines-covered`` are ignored). Lines repeated under ``<methods>`` and ``<lines>`` or
across classes of one file merge, a line being covered when any record hits it. A relative ``filename`` is keyed
below the single ``<sources><source>`` root; with two or more roots it is ambiguous, so the summary keeps its
aggregate metrics but no per-file line data (a ``min_changed_line_coverage`` bound then fails closed), and a relative
``filename`` repeated across classes fails closed (its records may belong to different roots). Expanded keys share
one ``MAX_EXPANDED_PATH_CHARS`` budget, checked before each key is built."""

from __future__ import annotations

import re
from typing import Optional

from ...foundation.ports import ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, hit_lines_summary, parse_xml_strict, source_path

# shortcut: line numbers above 18 digits fail closed (far past any source file); widen only if a tool emits them.
_NUMBER = re.compile(r"[0-9]{1,18}")
_HITS = re.compile(r"[0-9]+")
_ABSOLUTE = re.compile(r"[/\\]|[A-Za-z]:")
MAX_EXPANDED_PATH_CHARS = MAX_REPORT_BYTES


def _line(attrs: dict[str, str]) -> tuple[int, bool]:
    """A ``<line>``'s ``(number, hit)``; hits of any length are never ``int()``-parsed."""
    number, hits = attrs.get("number", ""), attrs.get("hits", "")
    if not _NUMBER.fullmatch(number) or not _HITS.fullmatch(hits) or int(number) < 1:
        raise ReportParseError("cobertura line needs a positive number and non-negative integer hits")
    return int(number), hits.strip("0") != ""


def _merge(target: dict[int, bool], lines: dict[int, bool]) -> None:
    for number, hit in lines.items():
        target[number] = target.get(number, False) or hit


class _Collector:
    """expat handlers: the open element stack, the ``<source>`` roots and ``{filename: {line: hit}}``."""

    def __init__(self) -> None:
        self.stack: list[str] = []
        self.sources: list[str] = []
        self.text: list[str] = []
        self.files: dict[str, dict[int, bool]] = {}
        self.current: Optional[dict[int, bool]] = None
        self.duplicate_relative = False

    def start(self, name: str, attrs: dict[str, str]) -> None:
        if name == "class":
            if self.current is not None:
                raise ReportParseError("cobertura class must not nest in another class")
            filename = source_path(attrs.get("filename"), "cobertura class filename")
            self.duplicate_relative |= filename in self.files and not _ABSOLUTE.match(filename)
            self.current = self.files.setdefault(filename, {})
        elif name == "line":
            if self.current is None:
                raise ReportParseError("cobertura line outside a class")
            number, hit = _line(attrs)
            self.current[number] = self.current.get(number, False) or hit
        self.stack.append(name)
        self.text = []

    def chars(self, data: str) -> None:
        if self.stack[-1] == "source":
            self.text.append(data)

    def end(self, name: str) -> None:
        self.stack.pop()
        if name == "class":
            self.current = None
        elif name == "source" and self.stack[-1] == "sources" and "".join(self.text).strip():
            self.sources.append("".join(self.text).strip())

    def key_length(self, filename: str) -> int:
        """``len(self.key(filename))`` without building the key."""
        if len(self.sources) != 1 or _ABSOLUTE.match(filename):
            return len(filename)
        return len(self.sources[0].rstrip("/")) + 1 + len(filename)

    def key(self, filename: str) -> str:
        if len(self.sources) != 1 or _ABSOLUTE.match(filename):
            return filename
        return f"{self.sources[0].rstrip('/')}/{filename.lstrip('/')}"


class CoberturaReportParser:
    """`ports.ReportParser` for Cobertura XML coverage reports."""

    id = "cobertura"
    suffixes: tuple[str, ...] = (".xml",)
    hook_kinds: tuple[str, ...] = ("code_health", "property_test", "custom")
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("min_line_coverage", "line_coverage", "min"),
        ReportThreshold("min_changed_line_coverage", "changed_line_coverage", "min"))

    def parse(self, data: bytes) -> ReportSummary:
        collector = _Collector()
        parse_xml_strict(data, self.max_bytes, "cobertura", root="coverage", start=collector.start,
                         end=collector.end, text=collector.chars, allowed_doctype_root="coverage")
        if not collector.files:
            raise ReportParseError("cobertura report has no class")
        if len(collector.sources) > 1 and collector.duplicate_relative:
            raise ReportParseError("cobertura report has duplicate relative filenames across multiple source roots")
        if len(collector.sources) > 1 and not all(_ABSOLUTE.match(name) for name in collector.files):
            return ReportSummary(self.id, hit_lines_summary(self.id, collector.files).metrics, (), 0)
        merged: dict[str, dict[int, bool]] = {}
        budget = MAX_EXPANDED_PATH_CHARS
        for filename, lines in collector.files.items():
            budget -= collector.key_length(filename)
            if budget < 0:
                raise ReportParseError(f"cobertura report expands source paths past {MAX_EXPANDED_PATH_CHARS} chars")
            _merge(merged.setdefault(collector.key(filename), {}), lines)
        return hit_lines_summary(self.id, merged)
