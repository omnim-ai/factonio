"""Mutation-hardening tests for the pure Report Parsers under `adapters/reports/` (`junit`, `lcov`, `coverage_py`)
and the line-coverage port seam they share (`ports.FileLineCoverage`, `ReportSummary.line_coverage`,
`registries._PERCENT_METRIC_RE`).

Kept pure and fast: `tools/mutation_check.py` reruns this module once per mutant. Each case pins one boundary or
operator a mutant would flip; behavior-level coverage lives in `test_report_parser_contracts.py`.
"""

from __future__ import annotations

import json
import sys
import unittest
from types import MappingProxyType
from typing import Any

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.adapters.reports.coverage_py import CoveragePyReportParser
from factonio.adapters.reports.junit import JunitReportParser
from factonio.adapters.reports.lcov import LcovReportParser
from factonio.foundation.ports import FileLineCoverage, ReportFinding, ReportParseError, ReportSummary
from factonio.foundation.registries import _PERCENT_METRIC_RE

PARSER = JunitReportParser()
LCOV, COVERAGE_PY = LcovReportParser(), CoveragePyReportParser()


def parse(xml: str) -> tuple[dict[str, float | None], tuple[ReportFinding, ...], int]:
    summary = PARSER.parse(xml.encode())
    return dict(summary.metrics), summary.findings, summary.finding_count


def counts(xml: str) -> tuple[float | None, ...]:
    m = parse(xml)[0]
    return m["tests"], m["passed"], m["failures"], m["errors"], m["skipped"]


class TestJunitMutationHardening(unittest.TestCase):
    def test_line_boundaries(self) -> None:
        for raw, line in (("1", 1), ("2", 2), ("10", 10)):
            with self.subTest(raw=raw):
                xml = f"<testsuite><testcase name='t' line='{raw}'><failure/></testcase></testsuite>"
                self.assertEqual(parse(xml)[1][0].line, line)
        self.assertIsNone(parse("<testsuite><testcase name='t'><failure/></testcase></testsuite>")[1][0].line)
        for raw in ("0", "00", "-1", "a", "1a", ""):
            with self.subTest(raw=raw), self.assertRaisesRegex(ReportParseError, "line"):
                parse(f"<testsuite><testcase name='t' line='{raw}'/></testsuite>")

    def test_root_must_be_a_suite_but_nested_elements_are_free(self) -> None:
        self.assertEqual(counts("<testsuites><testcase/></testsuites>"), (1, 1, 0, 0, 0))
        self.assertEqual(counts("<testsuite><x><testcase/></x></testsuite>"), (1, 1, 0, 0, 0))
        for xml in ("<testcase/>", "<x><testsuite/></x>"):
            with self.subTest(xml=xml), self.assertRaisesRegex(ReportParseError, "root"):
                parse(xml)

    def test_outcome_precedence_and_direct_children_only(self) -> None:
        self.assertEqual(counts("<testsuite><testcase><skipped/><failure/><error/></testcase></testsuite>"),
                         (1, 0, 0, 1, 0))
        self.assertEqual(counts("<testsuite><testcase><skipped/><failure/></testcase></testsuite>"), (1, 0, 1, 0, 0))
        self.assertEqual(counts("<testsuite><testcase><skipped/></testcase></testsuite>"), (1, 0, 0, 0, 1))
        self.assertEqual(counts("<testsuite><testcase><x><error/></x></testcase></testsuite>"), (1, 1, 0, 0, 0))
        self.assertEqual(counts("<testsuite><error/><failure/><skipped/></testsuite>"), (0, 0, 0, 0, 0))
        self.assertEqual(counts("<testsuite><testcase/><testcase><error/></testcase></testsuite>"), (2, 1, 0, 1, 0))

    def test_findings_rule_message_path_and_skipped_cases_are_not_findings(self) -> None:
        xml = ("<testsuite><testcase classname='C' name='a' file='f.py'><failure message='m1'/>"
               "<failure message='m2'/></testcase><testcase name='b'><skipped message='s'/></testcase>"
               "<testcase name='c'/><testcase classname='D' name='d'><error/></testcase></testsuite>")
        _, findings, count = parse(xml)
        self.assertEqual(findings, (ReportFinding("failure", "error", "C.a: m1", "f.py"),
                                    ReportFinding("error", "error", "D.d")))
        self.assertEqual(count, 2)

    def test_finding_cap_keeps_the_earliest_start_tags(self) -> None:
        self.assertEqual([f.message for f in parse(
            "<testsuite><testcase name='o'><failure/><testcase name='i'><error/></testcase></testcase></testsuite>")[1]],
            ["o", "i"])
        for extra in (19, 20, 21):
            with self.subTest(extra=extra):
                inner = "".join(f"<testcase name='i{i}'><error/></testcase>" for i in range(extra))
                _, findings, count = parse(f"<testsuite><testcase name='o'><failure/>{inner}</testcase></testsuite>")
                self.assertEqual([f.message for f in findings], ["o", *(f"i{i}" for i in range(min(extra, 19)))])
                self.assertEqual(count, extra + 1)
        flat = "".join(f"<testcase name='f{i}'><failure/></testcase>" for i in range(21))
        self.assertEqual([f.message for f in parse(f"<testsuite>{flat}</testsuite>")[1]], [f"f{i}" for i in range(20)])

    def test_byte_cap_and_type(self) -> None:
        body = b"<testsuite/>"
        self.assertEqual(PARSER.parse(body + b" " * (PARSER.max_bytes - len(body))).metrics["tests"], 0)
        with self.assertRaisesRegex(ReportParseError, "exceeds"):
            PARSER.parse(body + b" " * (PARSER.max_bytes + 1 - len(body)))
        not_bytes: tuple[Any, ...] = (body.decode(), bytearray(body), None)
        for data in not_bytes:
            with self.subTest(data=type(data)), self.assertRaisesRegex(ReportParseError, "bytes"):
                PARSER.parse(data)

    def test_dtd_and_decoder_errors_map_to_report_parse_error(self) -> None:
        with self.assertRaisesRegex(ReportParseError, "DOCTYPE"):
            parse("<!DOCTYPE testsuite><testsuite/>")
        for xml, kind in (("<testsuite>", "ExpatError"), ('<?xml version="1.0" encoding="nope"?><testsuite/>',
                                                          "LookupError")):
            with self.subTest(kind=kind), self.assertRaisesRegex(ReportParseError, kind):
                parse(xml)


def lcov(text: str) -> ReportSummary:
    return LCOV.parse(text.encode())


def cov_py(files: Any, fmt: Any = 3) -> ReportSummary:
    return COVERAGE_PY.parse(json.dumps({"meta": {"format": fmt}, "files": files}).encode())


def lines(summary: ReportSummary) -> dict[str, tuple[set[int], set[int]]]:
    assert summary.line_coverage is not None
    return {path: (set(f.covered), set(f.missed)) for path, f in summary.line_coverage.items()}


class TestLineCoveragePortHardening(unittest.TestCase):
    def test_file_line_coverage_needs_disjoint_frozensets_of_positive_ints(self) -> None:
        self.assertEqual(FileLineCoverage(frozenset({1}), frozenset({2})).missed, frozenset({2}))
        self.assertEqual(FileLineCoverage(frozenset(), frozenset()).covered, frozenset())
        bad: tuple[tuple[Any, Any], ...] = (
            ({1}, frozenset()), (frozenset(), [2]), (frozenset({0}), frozenset()), (frozenset(), frozenset({-1})),
            (frozenset({True}), frozenset()), (frozenset({1.0}), frozenset()), (frozenset({1}), frozenset({1, 2})))
        for covered, missed in bad:
            with self.subTest(covered=covered, missed=missed), self.assertRaises(ValueError):
                FileLineCoverage(covered, missed)

    def test_summary_line_coverage_is_none_or_a_read_only_path_mapping(self) -> None:
        cov = FileLineCoverage(frozenset({1}), frozenset())
        self.assertIsNone(ReportSummary("p", {}, (), 0).line_coverage)
        source = {"a.py": cov}
        summary = ReportSummary("p", {}, (), 0, source)
        source["b.py"] = cov
        self.assertEqual(dict(summary.line_coverage or {}), {"a.py": cov})
        self.assertIsInstance(summary.line_coverage, MappingProxyType)
        self.assertNotEqual(summary, ReportSummary("p", {}, (), 0))
        self.assertEqual(hash(summary), hash(ReportSummary("p", {}, (), 0)))
        for bad in ([], {"": cov}, {"a\0b": cov}, {1: cov}, {"a.py": None}, {"a.py": cov, "b": (1,)}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "line_coverage"):
                ReportSummary("p", {}, (), 0, bad)

    def test_only_line_coverage_and_percentage_metrics_cap_at_100(self) -> None:
        for metric, capped in (("line_coverage", True), ("changed_line_coverage", True), ("mutation_score", True),
                               ("x_percent", True), ("no_coverage_count", False), ("line_coverage_count", False),
                               ("baseline_coverage", False), ("outline_coverage", False)):
            with self.subTest(metric=metric):
                self.assertEqual(_PERCENT_METRIC_RE.search(metric) is not None, capped)


class TestLcovMutationHardening(unittest.TestCase):
    def test_merged_records_recompute_metrics(self) -> None:
        summary = lcov("TN:t\nSF:a.py\nDA:1,1\nDA:2,0\nDA:3,0\nLF:99\nLH:99\nend_of_record\n"
                       "SF:a.py\nTN:\nDA:2,4,ck\nDA:3,0\nDA:1,0\nend_of_record\r\nSF:b.py\nend_of_record")
        self.assertEqual(lines(summary), {"a.py": ({1, 2}, {3}), "b.py": (set(), set())})
        self.assertEqual(dict(summary.metrics), {"file_count": 2, "line_count": 3, "covered_line_count": 2,
                                                 "line_coverage": 100.0 * 2 / 3})
        self.assertEqual((summary.findings, summary.finding_count), ((), 0))
        self.assertIsNone(lcov("SF:a\nend_of_record\n").metrics["line_coverage"])
        self.assertEqual(lcov("SF:a\nDA:1,0\nend_of_record\n").metrics["line_coverage"], 0.0)

    def test_da_boundaries(self) -> None:
        for value, want in (("1,0", (set(), {1})), ("1,1", ({1}, set())), ("2,0,x", (set(), {2})),
                            ("10,2", ({10}, set())), ("3,10", ({3}, set())), ("1,1000000000000000000", ({1}, set())),
                            ("1,18446744073709551615", ({1}, set())), ("1,0000000000000000001", ({1}, set())),
                            ("1,0000000000000000000", (set(), {1})), ("1," + "9" * 5000, ({1}, set()))):
            with self.subTest(value=value):
                self.assertEqual(lines(lcov(f"SF:a\nDA:{value}\nend_of_record\n"))["a"], want)
        for value in ("0,1", "-1,1", "1,-1", "1", "1,2,3,4", "1,x", "a,1", "1.5,1", "1,1.0", "+1,1", "1, 1", ",1",
                      "1,", "1,1 ", "1,\u0661", "1" * 19 + ",1"):
            with self.subTest(value=value), self.assertRaisesRegex(ReportParseError, "DA"):
                lcov(f"SF:a\nDA:{value}\nend_of_record\n")

    def test_state_machine_fails_closed(self) -> None:
        bad = {"outside an SF": ("DA:1,1\n", "end_of_record\n", "LF:1\nSF:a\nend_of_record\n",
                                 "SF:a\nend_of_record\nend_of_record\n"),
               "nested": ("SF:a\nSF:b\nend_of_record\n",),
               "truncated": ("SF:a\nDA:1,1\n", "SF:a\nend_of_record\nSF:b\n"),
               "no SF": ("", "TN:x\n\n  \n"),
               "TAG:value": ("SF:a\nDA 1,1\nend_of_record\n", "SF:a\nda:1,1\nend_of_record\n",
                             "SF:a\n:x\nend_of_record\n", "SF:a\nend_of_record \n"),
               "non-empty path": ("SF:\nend_of_record\n", "SF: \nend_of_record\n")}
        for message, texts in bad.items():
            for text in texts:
                with self.subTest(text=text), self.assertRaisesRegex(ReportParseError, message):
                    lcov(text)

    def test_decoding_cap_and_type(self) -> None:
        body = b"SF:a\nend_of_record\n"
        self.assertEqual(LCOV.parse(body + b" " * (LCOV.max_bytes - len(body))).metrics["file_count"], 1)
        cases: tuple[tuple[Any, str], ...] = (
            (body + b" " * (LCOV.max_bytes + 1 - len(body)), "exceeds"), (body.decode(), "bytes"),
            (bytearray(body), "bytes"), (b"SF:\xff\nend_of_record\n", "UTF-8"), (b"SF:a\0\nend_of_record\n", "NUL"))
        for data, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ReportParseError, message):
                LCOV.parse(data)


class TestCoveragePyMutationHardening(unittest.TestCase):
    def test_lines_and_metrics_are_recomputed(self) -> None:
        summary = cov_py({"m.py": {"executed_lines": [1, 2, 2, 5], "missing_lines": [4], "excluded_lines": [0],
                                   "summary": {"percent_covered": 1}}, "n.py": {"executed_lines": [],
                                                                                "missing_lines": []}}, fmt=2)
        self.assertEqual(lines(summary), {"m.py": ({1, 2, 5}, {4}), "n.py": (set(), set())})
        self.assertEqual(dict(summary.metrics), {"file_count": 2, "line_count": 4, "covered_line_count": 3,
                                                 "line_coverage": 75.0})

    def test_fails_closed(self) -> None:
        ok = {"executed_lines": [1], "missing_lines": [2]}
        bad: tuple[tuple[Any, Any, str], ...] = (
            ({"a": ok}, 1, "format"), ({"a": ok}, 4, "format"), ({"a": ok}, True, "format"),
            ({"a": ok}, "3", "format"), ({}, 3, "empty"), ([], 3, "files"),
            ({"a": {**ok, "missing_lines": [1]}}, 3, "both"), ({"a": {**ok, "executed_lines": [0]}}, 3, "positive"),
            ({"a": {**ok, "missing_lines": [-1]}}, 3, "positive"), ({"a": {**ok, "executed_lines": [True]}}, 3, "int"),
            ({"a": {**ok, "executed_lines": None}}, 3, "list"), ({"a": {"missing_lines": []}}, 3, "list"),
            ({"a": []}, 3, "dict"), ({"": ok}, 3, "path"), ({" ": ok}, 3, "path"), ({"a\0": ok}, 3, "path"))
        for files, fmt, message in bad:
            with self.subTest(files=files, fmt=fmt), self.assertRaisesRegex(ReportParseError, message):
                cov_py(files, fmt)
        for doc in (b'{"files": {"a": {"executed_lines": [], "missing_lines": []}}}', b'{"meta": [], "files": {}}'):
            with self.subTest(doc=doc), self.assertRaisesRegex(ReportParseError, "meta"):
                COVERAGE_PY.parse(doc)


if __name__ == "__main__":
    unittest.main()
