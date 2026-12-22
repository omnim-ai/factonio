"""Mutation-hardening tests for the pure Report Parsers under `adapters/reports/` (`junit`, `lcov`, `coverage_py`,
`flag_audit`, `otel_traces`, `cobertura`, `jacoco`), the line-coverage and attribute-presence port seams they share (`ports.FileLineCoverage`,
`ReportSummary.line_coverage` / ``attribute_presence`` / ``event_presence``, `ReportConfig.required_attributes` /
``required_events``, `registries._PERCENT_METRIC_RE`) and the report gate's changed-line coverage, required attributes
and required span events (`harness/reports.py`).

Kept fast: `tools/mutation_check.py` reruns this module once per mutant (the gate cases share one temp git repo). Each case pins one boundary or
operator a mutant would flip; behavior-level coverage lives in `test_report_parser_contracts.py`.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.adapters.reports.cobertura import CoberturaReportParser
from factonio.adapters.reports.common import Findings
from factonio.adapters.reports.coverage_py import CoveragePyReportParser
from factonio.adapters.reports.flag_audit import FlagAuditReportParser
from factonio.adapters.reports.jacoco import JacocoReportParser
from factonio.adapters.reports.junit import JunitReportParser
from factonio.adapters.reports.lcov import LcovReportParser
from factonio.adapters.reports.otel_traces import OtelTracesReportParser
from factonio.foundation.git_cli import use_runner
from factonio.foundation.ports import (
    EventPresence, FileLineCoverage, QuarantinedTest, ReportConfig, ReportFinding, ReportParseError, ReportSummary,
    RequiredEvent, parse_iso_date,
)
from factonio.foundation.registries import _PERCENT_METRIC_RE, validate_report_config, validate_report_parser
from factonio.harness import reports as hr

PARSER = JunitReportParser()
LCOV, COVERAGE_PY, FLAG_AUDIT = LcovReportParser(), CoveragePyReportParser(), FlagAuditReportParser()
OTEL = OtelTracesReportParser()
TRACE, SPAN, SPAN2 = "0" * 31 + "1", "0" * 15 + "1", "0" * 15 + "2"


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

    def test_findings_digest_hashes_every_failing_case_identity_in_any_order(self) -> None:
        def digest(*cases: str) -> Optional[str]:
            return PARSER.parse(f"<testsuite>{''.join(cases)}</testsuite>".encode()).findings_digest

        head = [f"<testcase name='t{i}'><failure/></testcase>" for i in range(20)]
        base = "<testcase classname='C' name='n' file='f.py' line='3'><failure message='m'/></testcase>"
        variants = (base.replace("'C'", "'D'"), base.replace("'n'", "'o'"), base.replace("'m'", "'x'"),
                    base.replace("'f.py'", "'g.py'"), base.replace("'3'", "'4'"), base.replace("failure", "error"),
                    "<testcase classname='C.n' file='f.py' line='3'><failure message='m'/></testcase>")
        want = digest(*head, base)
        self.assertRegex(want or "", "^[0-9a-f]{64}$")
        self.assertEqual(digest(base, *reversed(head)), want)
        for other in variants:
            with self.subTest(other=other):
                self.assertNotEqual(digest(*head, other), want)
        self.assertNotEqual(digest(*head, base, base), want)
        self.assertNotEqual(digest(*head), want)
        self.assertIsNone(digest("<testcase name='ok'/>", "<testcase name='s'><skipped/></testcase>"))
        self.assertEqual(digest(base, "<testcase name='ok'/>", "<testcase name='s'><skipped/></testcase>"), digest(base))

    def test_findings_helper_digests_raw_items_past_the_cap(self) -> None:
        def summary(*items: tuple[Any, ...]) -> ReportSummary:
            findings = Findings()
            for item in items:
                findings.add(*item)
            return findings.summary("p", {})

        items = [("r", "error", f"m{i}", "f", i + 1) for i in range(21)]
        want = summary(*items)
        self.assertEqual((want.finding_count, len(want.findings)), (21, 20))
        self.assertEqual(summary(*reversed(items)).findings_digest, want.findings_digest)
        self.assertNotEqual(summary(*items[:20], ("r", "error", "other", "f", 21)).findings_digest, want.findings_digest)
        raw, scrubbed = summary(("r", "error", "a\nb")), summary(("r", "error", "a b"))
        self.assertEqual(raw.findings, scrubbed.findings)
        self.assertNotEqual(raw.findings_digest, scrubbed.findings_digest)
        self.assertIsNone(summary().findings_digest)
        self.assertNotEqual(summary(("r", "error", {1}),).findings_digest, summary(("r", "error", {2}),).findings_digest)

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


class TestJunitStatedOutcomeHardening(unittest.TestCase):
    def test_an_attribute_can_only_worsen_a_case_and_never_changes_the_summary(self):
        parser = JunitReportParser()
        for attrs, child, outcome in (
            ("", "", "passed"), ('status="run" result="completed"', "", "passed"), ('status=" OK "', "", "passed"),
            ('status="run" result="suppressed"', "", "not_run"), ('status="notrun"', "", "not_run"),
            ('status="disabled"', "", "skipped"), ('status="notrun" result="skipped"', "", "skipped"),
            ('status="failed" result="skipped"', "", "failure"), ('result="error" status="failed"', "", "error"),
            ('status="passed"', "<failure/>", "failure"), ('status="odd"', "<skipped/>", "skipped"),
            ('status="failed"', "<skipped/>", "failure"), ('status="odd"', "", "unknown"), ('result="7"', "", "unknown"),
        ):
            data = f'<testsuite><testcase classname="C" name="n" {attrs}>{child}</testcase></testsuite>'.encode()
            self.assertEqual(parser.cases(data), (("C", "n", outcome),), attrs)
            plain = data.replace(attrs.encode(), b"") if attrs else data
            self.assertEqual(parser.parse(data), parser.parse(plain))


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

    def test_summary_findings_digest_is_none_or_lowercase_sha256_hex(self) -> None:
        for good in (None, "0" * 64, "0123456789abcdef" * 4):
            with self.subTest(good=good):
                self.assertEqual(ReportSummary("p", {}, (), 0, findings_digest=good).findings_digest, good)
        self.assertIsNone(ReportSummary("p", {}, (), 0).findings_digest)
        bads: tuple[Any, ...] = ("A" * 64, "a" * 63, "a" * 65, "g" * 64, "", " " + "a" * 63, "a" * 64 + "\n",
                                 b"a" * 64, 0)
        for bad in bads:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "findings_digest"):
                ReportSummary("p", {}, (), 0, findings_digest=bad)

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
                                                 "line_coverage": 100.0 * 2 / 3, "changed_line_coverage": None,
                                                 "changed_coverable_line_count": None, "changed_covered_line_count": None})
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
                                                 "line_coverage": 75.0, "changed_line_coverage": None,
                                                 "changed_coverable_line_count": None, "changed_covered_line_count": None})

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


COBERTURA, JACOCO = CoberturaReportParser(), JacocoReportParser()


def cobertura(body: str, sources: str = "") -> ReportSummary:
    return COBERTURA.parse(f"<coverage><sources>{sources}</sources><packages>{body}</packages></coverage>".encode())


def cls(filename: str, *lines: str) -> str:
    """A Cobertura ``<class>`` of ``"<number>:<hits>"`` lines."""
    body = "".join(f"<line number='{n}' hits='{h}'/>" for n, h in (line.split(":") for line in lines))
    return f"<class filename='{filename}'><lines>{body}</lines></class>"


def jacoco(*packages: str) -> dict[str, Optional[float]]:
    summary = JACOCO.parse(f"<report name='r'>{''.join(packages)}</report>".encode())
    assert summary.line_coverage is None
    return dict(summary.metrics)


def jfile(name: str, *lines: str) -> str:
    """A JaCoCo ``<sourcefile>`` of ``"<nr>:<mi>:<ci>:<mb>:<cb>"`` lines."""
    body = "".join("<line nr='{}' mi='{}' ci='{}' mb='{}' cb='{}'/>".format(*line.split(":")) for line in lines)
    return f"<sourcefile name='{name}'>{body}</sourcefile>"


def jpkg(name: str, *files: str) -> str:
    return f"<package name='{name}'>{''.join(files)}</package>"


class TestCoberturaMutationHardening(unittest.TestCase):
    def test_line_boundaries_and_hits(self) -> None:
        summary = cobertura(cls("a", "1:1", "2:0", "3:00", "4:010", "5:" + "0" * 30))
        self.assertEqual(lines(summary), {"a": ({1, 4}, {2, 3, 5})})
        self.assertEqual(dict(summary.metrics), {"file_count": 1, "line_count": 5, "covered_line_count": 2,
                                                 "line_coverage": 40.0, "changed_line_coverage": None,
                                                 "changed_coverable_line_count": None,
                                                 "changed_covered_line_count": None})
        for bad in ("0:1", "1:x", "x:1", "1:-1"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ReportParseError, "positive number"):
                cobertura(cls("a", bad))
        for attrs in ("number='1'", "hits='1'"):
            with self.subTest(attrs=attrs), self.assertRaisesRegex(ReportParseError, "positive number"):
                cobertura(f"<class filename='a'><line {attrs}/></class>")

    def test_any_hit_covers_a_line_in_either_order(self) -> None:
        summary = cobertura(cls("a", "1:1", "1:0", "2:0", "2:3", "3:0", "3:0") + cls("a", "4:2") + cls("a", "4:0"))
        self.assertEqual(lines(summary), {"a": ({1, 2, 4}, {3})})
        one_root = cobertura(cls("a", "1:0") + cls("/r/a", "1:4") + cls("/r/a", "2:0") + cls("a", "2:1"),
                             "<source>/r</source>")
        self.assertEqual(lines(one_root), {"/r/a": ({1, 2}, set())})

    def test_nesting_and_placement_fail_closed(self) -> None:
        cases = {"must not nest": cls("a").replace("</class>", cls("b") + "</class>"),
                 "line outside a class": "<lines><line number='1' hits='1'/></lines>",
                 "line outside a class ": cls("a") + "<line number='1' hits='1'/>", "has no class": "<package/>"}
        for message, body in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(ReportParseError, message.strip()):
                cobertura(body)
        self.assertEqual(lines(cobertura(cls("a", "1:1") + cls("b", "1:0"))), {"a": ({1}, set()), "b": (set(), {1})})

    def test_source_roots_key_relative_filenames(self) -> None:
        def keys(sources: str, *filenames: str) -> set[str]:
            return set(lines(cobertura("".join(cls(f, "1:1") for f in filenames), sources)))

        self.assertEqual(keys("", "a", "/b"), {"a", "/b"})
        self.assertEqual(keys("<source>/r/</source>", "a", "/b", "c:/d", "\\e"), {"/r/a", "/b", "c:/d", "\\e"})
        self.assertEqual(keys("<source> </source><source>\n/r\n</source>", "/a", "b"), {"/a", "/r/b"})
        self.assertEqual(keys("<source>/r</source><source>/s</source>", "/r/a", "Z:\\s\\b"), {"/r/a", "Z:\\s\\b"})
        outside = cobertura(cls("a", "1:1") + "<source>/x</source>" + "<source>/y</source>", "<source>/r</source>")
        self.assertEqual(set(lines(outside)), {"/r/a"})

    def test_several_roots_drop_line_data_only_for_a_relative_filename(self) -> None:
        roots = "<source>/r</source><source>/s</source>"
        ambiguous = cobertura(cls("/r/a", "1:1") + cls("b", "1:0", "2:0"), roots)
        self.assertIsNone(ambiguous.line_coverage)
        self.assertEqual((ambiguous.parser, ambiguous.findings, ambiguous.finding_count), ("cobertura", (), 0))
        self.assertEqual({k: ambiguous.metrics[k] for k in ("file_count", "line_count", "covered_line_count")},
                         {"file_count": 2, "line_count": 3, "covered_line_count": 1})
        self.assertIsNotNone(cobertura(cls("/r/a", "1:1") + cls("/s/b", "1:1"), roots).line_coverage)

    def test_repeated_relative_filename_fails_closed_only_under_several_roots(self) -> None:
        roots = "<source>/r</source><source>/s</source>"
        for body in (cls("a", "1:1") + cls("a", "2:0"), cls("/r/b", "1:1") + cls("a", "1:0") + cls("a", "1:1")):
            with self.subTest(body=body), self.assertRaisesRegex(ReportParseError, "duplicate relative filenames"):
                cobertura(body, roots)
        self.assertIsNone(cobertura(cls("/r/a", "1:1") + cls("/r/a", "2:0") + cls("b", "1:1"), roots).line_coverage)
        self.assertEqual(lines(cobertura(cls("a", "1:1") + cls("a", "2:0"), "<source>/r</source>")),
                         {"/r/a": ({1}, {2})})
        self.assertEqual(lines(cobertura(cls("a", "1:1") + cls("a", "2:0"))), {"a": ({1}, {2})})

    def test_expanded_key_budget_counts_each_key_exactly(self) -> None:
        from factonio.adapters.reports import cobertura as module

        def parse(sources: str, *filenames: str) -> set[str]:
            return set(lines(cobertura("".join(cls(f, "1:1") for f in filenames), sources)))

        original = module.MAX_EXPANDED_PATH_CHARS
        try:
            module.MAX_EXPANDED_PATH_CHARS = 11  # both accepted reports expand to exactly 11 chars
            self.assertEqual(parse("<source>/r/</source>", "abcd", "/abs"), {"/r/abcd", "/abs"})
            self.assertEqual(parse("", "ab", "/abs", "abcde"), {"ab", "/abs", "abcde"})
            for sources, filenames in (("<source>/r/</source>", ("abcde", "/abs")), ("", ("ab", "/abs", "abcdef")),
                                       ("<source>/rr</source>", ("abcd", "/abs"))):
                with self.subTest(filenames=filenames), self.assertRaisesRegex(ReportParseError, "past 11 chars"):
                    parse(sources, *filenames)
        finally:
            module.MAX_EXPANDED_PATH_CHARS = original

    def test_strict_xml_helper_rejects_entities_and_foreign_roots(self) -> None:
        dtd = '<!DOCTYPE coverage SYSTEM "x">'
        for data, message in ((f"{dtd}<coverage>{cls('a&e;')}</coverage>", "entity"),
                              (f"{dtd}<coverage>{cls('a')}&e;</coverage>", "entity"),
                              ("<!DOCTYPE coverage [<!ELEMENT coverage ANY>]><coverage/>", "DOCTYPE"),
                              ("<!DOCTYPE report><coverage/>", "DOCTYPE"), ("<report/>", "root must be coverage"),
                              ("<coverage><x a='&e;'/></coverage>", "not valid XML")):
            with self.subTest(data=data), self.assertRaisesRegex(ReportParseError, message):
                COBERTURA.parse(data.encode())
        ok = f"<?xml version='1.0'?>{dtd}<?pi x?><!-- &c; --><coverage><x a='&amp;&#38;'/><![CDATA[&d;]]>{cls('a')}"
        self.assertEqual(set(lines(COBERTURA.parse(f"{ok}</coverage>".encode()))), {"a"})


class TestJacocoMutationHardening(unittest.TestCase):
    def test_executable_covered_and_branch_counts(self) -> None:
        metrics = jacoco(jpkg("p", jfile("A", "1:1:1:1:2", "2:0:0:0:0", "3:1:0:0:0", "4:0:1:3:0")))
        self.assertEqual(metrics, {"file_count": 1, "line_count": 3, "covered_line_count": 2,
                                   "line_coverage": 200.0 / 3, "branch_count": 6, "covered_branch_count": 2,
                                   "branch_coverage": 100.0 / 3})
        bare = jacoco(jpkg("p", "<sourcefile name='A'><line nr='1' ci='2'/><line nr='2' mi='1'/></sourcefile>"))
        self.assertEqual((bare["line_count"], bare["covered_line_count"], bare["branch_count"],
                          bare["branch_coverage"]), (2, 1, 0, None))
        self.assertIsNone(jacoco(jpkg("p", jfile("A")))["line_coverage"])

    def test_repeated_lines_merge_in_either_order(self) -> None:
        a = jpkg("p", jfile("A", "1:1:1:2:1", "2:0:0:0:0", "3:1:0:0:0"))
        b = jpkg("p", jfile("A", "1:0:0:0:0", "2:1:0:1:1", "3:0:2:4:0"))
        for packages in ((a, b), (b, a)):
            with self.subTest(first=packages[0][:40]):
                self.assertEqual(jacoco(f"<group name='g'>{packages[0]}</group>", packages[1]), {
                    "file_count": 1, "line_count": 3, "covered_line_count": 2, "line_coverage": 200.0 / 3,
                    "branch_count": 9, "covered_branch_count": 2, "branch_coverage": 200.0 / 9})
        split = jacoco(jpkg("p", jfile("A", "1:0:1:0:0"), jfile("B", "1:1:0:0:0")), jpkg("q", jfile("A", "1:1:0:0:0")))
        self.assertEqual((split["file_count"], split["line_count"], split["covered_line_count"]), (3, 3, 1))

    def test_counts_and_line_numbers_are_strict(self) -> None:
        self.assertEqual(jacoco(jpkg("p", jfile("A", "1:0:1:0:0")))["covered_line_count"], 1)
        for line, message in (("0:1:0:0:0", "nr must be"), ("x:1:0:0:0", "nr must be"), ("1:a:0:0:0", "line mi"),
                              ("1:0:-1:0:0", "line ci"), ("1:0:0:+1:0", "line mb"), ("1:0:0:0: 1", "line cb")):
            with self.subTest(line=line), self.assertRaisesRegex(ReportParseError, message):
                jacoco(jpkg("p", jfile("A", line)))
        with self.assertRaisesRegex(ReportParseError, "nr must be"):
            jacoco(jpkg("p", "<sourcefile name='A'><line ci='1'/></sourcefile>"))

    def test_placement_fails_closed(self) -> None:
        cases = {"has no sourcefile": jpkg("p"), "package needs a name": "<package/>",
                 "must not nest": jpkg("p", jpkg("q")), "directly in a package": jfile("A"),
                 "directly in a package ": jpkg("p", jfile("A").replace("</sourcefile>", jfile("B") + "</sourcefile>")),
                 "directly in a package  ": jpkg("p") + jfile("A"),
                 "outside a sourcefile": jpkg("p", "<line nr='1' ci='1'/>"),
                 "outside a sourcefile ": jpkg("p", jfile("A"), "<line nr='1' ci='1'/>"),
                 "outside a sourcefile  ": jpkg("p", jfile("A")) + "<line nr='1' ci='1'/>",
                 "root must be report": "<x/>"}
        for message, body in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(ReportParseError, message.strip()):
                jacoco(body) if body != "<x/>" else JACOCO.parse(b"<x/>")
        self.assertEqual(jacoco(jpkg("", jfile("A", "1:0:1:0:0")), jpkg("p", jfile("A")))["file_count"], 2)
        dtd = b'<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">'
        self.assertEqual(JACOCO.parse(dtd + b"<report><package name='p'><sourcefile name='A'/></package></report>")
                         .metrics["file_count"], 1)
        for bad in (b'<!DOCTYPE coverage SYSTEM "x"><report/>', b"<!DOCTYPE report [<!ENTITY e 'x'>]><report/>",
                    dtd + b"<report><package name='&e;'/></report>"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ReportParseError, "DOCTYPE|entity"):
                JACOCO.parse(bad)



def cov(covered: set[int], missed: set[int]) -> FileLineCoverage:
    return FileLineCoverage(frozenset(covered), frozenset(missed))


def _flag(key: str = "f", status: str = "active", **fields: Any) -> dict[str, Any]:
    return {"key": key, "status": status, "owner": "o", "has_default": True, "tested_on": True, "tested_off": True,
            **fields}


def _audit(*flags: dict[str, Any], undeclared: Any = (), **extra: Any) -> ReportSummary:
    doc = {"schema_version": 1, "flags": list(flags), "undeclared_references": list(undeclared), **extra}
    return FLAG_AUDIT.parse(json.dumps(doc).encode())


def _flag_metrics(*flags: dict[str, Any], **extra: Any) -> dict[str, Optional[float]]:
    return dict(_audit(*flags, **extra).metrics)


class TestFlagAuditMutationHardening(unittest.TestCase):
    def assert_rejects(self, pattern: str, *flags: dict[str, Any], **extra: Any) -> None:
        with self.assertRaisesRegex(ReportParseError, pattern):
            _audit(*flags, **extra)

    def test_schema_version_and_required_lists(self) -> None:
        self.assertEqual(_flag_metrics()["flag_count"], 0)
        for version in (0, 2, True):
            with self.subTest(version=version):
                self.assert_rejects("schema_version", schema_version=version)
        self.assert_rejects("flags must be", flags=None)
        self.assert_rejects("undeclared_references must be", undeclared_references={})

    def test_report_must_be_strict_utf8(self) -> None:
        clean = json.dumps({"schema_version": 1, "flags": [], "undeclared_references": []})
        self.assertEqual(FLAG_AUDIT.parse(clean.encode("utf-8")).metrics["flag_count"], 0)
        for encoding in ("utf-16", "utf-32"):
            with self.subTest(encoding=encoding), self.assertRaisesRegex(ReportParseError,
                                                                         "^flag_audit report is not valid UTF-8$"):
                FLAG_AUDIT.parse(clean.encode(encoding))
        with self.assertRaisesRegex(ReportParseError, "^flag_audit report is not valid UTF-8$"):
            FLAG_AUDIT.parse(clean.replace("[]}", '[{"key": "\xe9", "file": "a.py"}]}').encode("latin-1"))

    def test_text_fields_reject_blank_nul_and_non_strings_but_owner_may_be_blank(self) -> None:
        for key in ("", "  ", "a\0", 7):
            with self.subTest(key=key):
                self.assert_rejects("flag.key must be a non-blank string without NUL", _flag(key))
                self.assert_rejects("undeclared reference key must be a non-blank", undeclared=[
                    {"key": key, "file": "a.py"}])
        self.assertEqual(_flag_metrics(_flag(" k "))["flag_count"], 1)
        self.assert_rejects("flag.owner must not contain NUL", _flag(owner="a\0b"))
        for owner, missing in (("", 1), ("\t", 1), ("x", 0), (" x ", 0)):
            with self.subTest(owner=owner):
                self.assertEqual(_flag_metrics(_flag(owner=owner))["missing_owner"], missing)
        self.assertEqual(_flag_metrics({k: v for k, v in _flag().items() if k != "owner"})["missing_owner"], 1)

    def test_status_and_duplicate_keys(self) -> None:
        for status in ("active", "permanent", "stale", "expired"):
            self.assertEqual(_flag_metrics(_flag(status=status))["flag_count"], 1)
        self.assert_rejects("status must be one of active, permanent, stale, expired", _flag(status="Active"))
        self.assert_rejects("must not repeat a key", _flag("a"), _flag("b"), _flag("a"))
        self.assertEqual(_flag_metrics(_flag("a"), _flag("A"))["flag_count"], 2)

    def test_references_count_boundary(self) -> None:
        self.assertEqual(_flag_metrics(_flag(status="stale", references_count=0))["stale"], 0)
        self.assertEqual(_flag_metrics(_flag(status="stale", references_count=1))["stale"], 1)
        self.assert_rejects("references_count must be a non-negative integer", _flag(references_count=-1))

    def test_dates_are_strict_calendar_dates(self) -> None:
        for good in ("2026-12-10", "2024-02-29", "0001-01-01"):
            with self.subTest(good=good):
                self.assertEqual(_flag_metrics(_flag(expires_at=good), as_of="2026-12-10")["flag_count"], 1)
        for bad in ("2026-12-1", "2026-12-100", "x2026-12-10", "2026-12-10x", "2026/12/10", "20261210"):
            with self.subTest(bad=bad):
                self.assert_rejects("must be a YYYY-MM-DD date", _flag(expires_at=bad), as_of="2026-12-10")
                self.assert_rejects("as_of must be a YYYY-MM-DD date", as_of=bad)
        for bad in ("2025-02-29", "2026-00-10", "2026-12-32"):
            with self.subTest(bad=bad):
                self.assert_rejects("must be a valid calendar date", _flag(expires_at=bad), as_of="2026-12-10")

    def test_as_of_is_required_only_with_an_expiry(self) -> None:
        self.assert_rejects("as_of is required when a flag declares expires_at", _flag("a"),
                            _flag("b", expires_at="2026-01-01"))
        self.assertEqual(_flag_metrics(_flag(), as_of="2026-12-10")["stale"], 0)
        self.assertEqual(_flag_metrics(_flag())["stale"], 0)

    def test_stale_boundaries(self) -> None:
        cases = ((_flag(expires_at="2026-12-09"), 1), (_flag(expires_at="2026-12-10"), 0),
                 (_flag(expires_at="2026-12-11"), 0), (_flag(expires_at="2026-12-09", references_count=0), 0),
                 (_flag(status="expired"), 1), (_flag(status="permanent", expires_at="2026-12-11"), 0))
        for entry, stale in cases:
            with self.subTest(entry=entry):
                self.assertEqual(_flag_metrics(entry, as_of="2026-12-10")["stale"], stale)
                self.assertEqual(_flag_metrics(entry, _flag("z"), as_of="2026-12-10")["stale"], stale)

    def test_missing_default_and_untested_branches(self) -> None:
        for value, missing in ((True, 0), (False, 1)):
            self.assertEqual(_flag_metrics(_flag(has_default=value))["missing_default"], missing)
        self.assertEqual(_flag_metrics({k: v for k, v in _flag().items() if k != "has_default"})["missing_default"], 1)
        for status, on, off, untested in (("active", True, True, 0), ("active", True, False, 1),
                                          ("permanent", False, True, 1), ("stale", False, False, 0),
                                          ("expired", True, False, 0)):
            with self.subTest(status=status, on=on, off=off):
                self.assertEqual(_flag_metrics(_flag(status=status, tested_on=on, tested_off=off))["untested_branches"],
                                 untested)

    def test_findings_order_levels_and_true_count(self) -> None:
        summary = _audit(_flag("a", status="stale", owner="", has_default=False, tested_on=False),
                         _flag("b", tested_off=False), undeclared=[{"key": "u", "file": "x.py", "line": 2}])
        self.assertEqual([(f.rule, f.level, f.path, f.line) for f in summary.findings], [
            ("undeclared_flag", "error", "x.py", 2), ("stale_flag", "error", None, None),
            ("missing_owner", "error", None, None), ("missing_default", "error", None, None),
            ("untested_branch", "warning", None, None)])
        self.assertEqual(summary.findings[-1].message, "flag b is not tested both on and off")
        self.assertEqual((summary.finding_count, dict(summary.metrics)), (5, {
            "flag_count": 2, "undeclared": 1, "stale": 1, "missing_owner": 1, "missing_default": 1,
            "untested_branches": 1, "dynamic": 0, "unreferenced": 0}))
        many = _audit(*(_flag(f"k{i}", owner="") for i in range(60)))
        self.assertEqual((many.finding_count, many.metrics["missing_owner"]), (60, 60))


class TestFlagAuditDynamicUnreferencedHardening(unittest.TestCase):
    def test_dynamic_references_are_optional_but_strict(self) -> None:
        self.assertEqual(_flag_metrics()["dynamic"], 0)
        self.assertEqual(_flag_metrics(dynamic_references=[])["dynamic"], 0)
        self.assertEqual(_flag_metrics(dynamic_references=[{"file": "a.py"}, {"file": "a.py"}])["dynamic"], 2)
        for value, pattern in ((None, "dynamic_references must be a JSON list"),
                               ({}, "dynamic_references must be a JSON list"),
                               ([[]], "dynamic reference must be a JSON dict"),
                               ([{"file": " "}], "dynamic reference file must be a non-empty path"),
                               ([{"file": "a.py", "line": 0}], "dynamic reference line must be a positive integer"),
                               ([{"file": "a.py", "line": None}], "dynamic reference.line must be a JSON int"),
                               ([{"file": "a.py", "expression": None}], "dynamic reference.expression must be a JSON str"),
                               ([{"file": "a.py", "expression": "a\0b"}],
                                "^flag_audit dynamic reference.expression must not contain NUL$")):
            with self.subTest(value=value), self.assertRaisesRegex(ReportParseError, pattern):
                _audit(dynamic_references=value)

    def test_dynamic_reference_file_must_be_relative(self) -> None:
        for path in ("/absolute/demo.py", "\\abs\\demo.py", "C:/abs.py", "z:abs.py", "../escape.py", "a/../b.py",
                     "a\\..", "a\x1fb.py", "a\x7fb.py"):
            with self.subTest(path=path), self.assertRaisesRegex(
                    ReportParseError, "^flag_audit dynamic reference file must be a relative path without a root, "
                                      "drive, '..' or control characters$"):
                _audit(dynamic_references=[{"file": path}])
        ok = ["a.py", "src/app.py", "web/a.tsx", "..hidden/a.py", "a..b.py", "a/b../c.py", "my dir/a.py", "a/C:b.py"]
        self.assertEqual([f.path for f in _audit(dynamic_references=[{"file": p} for p in ok]).findings], ok)

    def test_dynamic_findings_carry_path_line_and_expression(self) -> None:
        refs = [{"file": "a.py", "line": 3, "expression": " k "}, {"file": "b.py", "expression": " \t"},
                {"file": "c.py", "line": 1}]
        findings = _audit(dynamic_references=refs).findings
        self.assertEqual([(f.rule, f.level, f.message, f.path, f.line) for f in findings], [
            ("dynamic_flag", "warning", "dynamic flag lookup ` k ` cannot be audited", "a.py", 3),
            ("dynamic_flag", "warning", "dynamic flag lookup cannot be audited", "b.py", None),
            ("dynamic_flag", "warning", "dynamic flag lookup cannot be audited", "c.py", 1)])

    def test_unreferenced_counts_only_a_zero_reference_count_and_names_the_status(self) -> None:
        for count, want in ((0, 1), (1, 0), (None, 0)):
            fields = {} if count is None else {"references_count": count}
            with self.subTest(count=count):
                self.assertEqual(_flag_metrics(_flag(**fields))["unreferenced"], want)
        messages = {status: [f.message for f in _audit(_flag("k", status, references_count=0, tested_on=True))
                             .findings if f.rule == "unreferenced_flag"] for status in
                    ("active", "permanent", "stale", "expired")}
        self.assertEqual(messages, {
            "active": ["flag k is active but never referenced"],
            "permanent": ["flag k is permanent but never referenced"],
            "stale": ["flag k is stale and unreferenced: remove it from the registry"],
            "expired": ["flag k is expired and unreferenced: remove it from the registry"]})
        summary = _audit(_flag("k", "stale", references_count=0))
        self.assertEqual([(f.rule, f.level) for f in summary.findings], [("unreferenced_flag", "warning")])

    def test_new_bounds_are_opt_in_and_canonical_only_when_numeric(self) -> None:
        self.assertEqual([(t.key, t.metric, t.direction, t.default, t.opt_in) for t in FLAG_AUDIT.thresholds], [
            ("max_undeclared", "undeclared", "max", 0.0, False), ("max_stale", "stale", "max", 0.0, False),
            ("max_missing_owner", "missing_owner", "max", 0.0, False),
            ("max_missing_default", "missing_default", "max", 0.0, False),
            ("max_untested_branches", "untested_branches", "max", None, False),
            ("max_dynamic", "dynamic", "max", None, True), ("max_unreferenced", "unreferenced", "max", None, True)])
        raw = {"parser": "flag_audit", "path": "build/factonio/flag-audit.json"}
        base = {"max_undeclared": 0.0, "max_stale": 0.0, "max_missing_owner": 0.0, "max_missing_default": 0.0,
                "max_untested_branches": None}
        for thresholds, want in (({}, base), ({"max_dynamic": None}, base),
                                 ({"max_untested_branches": None, "max_unreferenced": None}, base),
                                 ({"max_dynamic": 0}, {**base, "max_dynamic": 0.0}),
                                 ({"max_unreferenced": 3, "max_stale": None},
                                  {**base, "max_stale": None, "max_unreferenced": 3.0})):
            with self.subTest(thresholds=thresholds):
                config = validate_report_config({**raw, "thresholds": thresholds}, hook_kind="flag_audit")
                self.assertEqual(dict(config.thresholds), want)

    def test_report_threshold_opt_in_must_be_a_bool_without_default(self) -> None:
        from factonio.foundation.ports import ReportThreshold

        self.assertEqual(ReportThreshold("min_x", "x", "min", None, True).opt_in, True)
        self.assertEqual(ReportThreshold("min_x", "x", "min", 5).opt_in, False)
        for default in (0, 0.0, 1):
            with self.subTest(default=default), self.assertRaisesRegex(ValueError, "opt_in requires a null default"):
                ReportThreshold("min_x", "x", "min", default, True)
        for flag in (1, 0, None, "yes"):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, "opt_in must be a boolean"):
                ReportThreshold("min_x", "x", "min", None, flag)


def span(span_id: str = SPAN, start: Any = 0, end: Any = 1_000_000, **extra: Any) -> dict[str, Any]:
    return {"traceId": TRACE, "spanId": span_id, "startTimeUnixNano": start, "endTimeUnixNano": end, **extra}


def otel(*spans: Any, resource: Any = None) -> bytes:
    entry: dict[str, Any] = {"scopeSpans": [{"spans": list(spans)}]}
    if resource is not None:
        entry["resource"] = {"attributes": [{"key": k, "value": {}} for k in resource]}
    return json.dumps({"resourceSpans": [entry]}).encode()


def otel_metrics(data: bytes) -> dict[str, Any]:
    return dict(OTEL.parse(data).metrics)


class TestOtelTracesMutationHardening(unittest.TestCase):
    def test_id_lengths_encodings_and_all_zero(self) -> None:
        trace_b64 = base64.b64encode(bytes.fromhex(TRACE)).decode()
        for trace, span_id in ((TRACE.upper(), SPAN), (trace_b64, base64.b64encode(bytes.fromhex(SPAN)).decode())):
            with self.subTest(trace=trace):
                self.assertEqual(otel_metrics(otel({**span(), "traceId": trace, "spanId": span_id}))["spans"], 1)
        bad_traces = (TRACE[:-1], TRACE + "1", "A" * 24, "AAAAAAAAAAAAAAAAAAAAAB==", trace_b64[:-2] + "A=",
                      "0" * 32, "A" * 22 + "==", trace_b64.replace("=", "-"))
        for trace in bad_traces:
            with self.subTest(trace=trace), self.assertRaisesRegex(ReportParseError, "traceId"):
                OTEL.parse(otel({**span(), "traceId": trace}))
        for span_id in ("A" * 12, "AAAAAAAAAAB=", SPAN[:-1], "0" * 16, "AAAAAAAAAAA="):
            with self.subTest(span_id=span_id), self.assertRaisesRegex(ReportParseError, "spanId"):
                OTEL.parse(otel(span(span_id)))
        for key, bad in (("traceId", "é" * 24), ("spanId", "é" * 12), ("parentSpanId", "é" * 12)):
            with self.subTest(key=key), self.assertRaisesRegex(ReportParseError, key):
                OTEL.parse(otel({**span(), key: bad}))

    def test_timestamp_bounds_and_order(self) -> None:
        top = 2**64 - 1
        for start, end, ms in ((0, 0, 0.0), (5, 5, 0.0), (str(top - 1), str(top), 1e-6), (0, top, top / 1e6),
                               ("0", "1000000", 1.0), ("00", "2", 2e-6)):
            with self.subTest(start=start, end=end):
                self.assertEqual(otel_metrics(otel(span(start=start, end=end)))["duration_ms"], ms)
        for start, end in ((-1, 0), (0, top + 1), (0, str(top + 1)), (1, 0), (True, 1), (0, "1" * 21), ("", 1),
                           (0, "-1"), (0, None), (0.0, 1)):
            with self.subTest(start=start, end=end), self.assertRaises(ReportParseError):
                OTEL.parse(otel(span(start=start, end=end)))

    def test_status_codes_and_omitted_status(self) -> None:
        for code, error in ((0, 0), (1, 0), (2, 1), ("STATUS_CODE_UNSET", 0), ("STATUS_CODE_OK", 0),
                            ("STATUS_CODE_ERROR", 1)):
            with self.subTest(code=code):
                self.assertEqual(otel_metrics(otel(span(status={"code": code})))["error_spans"], error)
        self.assertEqual(otel_metrics(otel(span(status={}), span(SPAN2)))["error_spans"], 0)
        for code in (3, -1, True, False, None, 2.0, "2", "STATUS_CODE_error", [2]):
            with self.subTest(code=code), self.assertRaisesRegex(ReportParseError, "status.code"):
                OTEL.parse(otel(span(status={"code": code})))

    def test_orphans_parents_and_findings(self) -> None:
        cases = ((span(parentSpanId=""), 0), (span(parentSpanId=SPAN2), 1), (span(parentSpanId=SPAN), 0))
        for record, orphans in cases:
            with self.subTest(record=record):
                summary = OTEL.parse(otel(record))
                self.assertEqual((summary.metrics["orphan_spans"], summary.finding_count), (orphans, orphans))
        summary = OTEL.parse(otel(span(name="a", status={"code": 2}), span(SPAN2, parentSpanId=SPAN, name="b")))
        self.assertEqual((summary.metrics["orphan_spans"], summary.metrics["error_spans"], summary.finding_count),
                         (0, 1, 1))
        self.assertEqual([(f.rule, f.level, f.message) for f in summary.findings], [("error_span", "error", "a")])
        both = OTEL.parse(otel(span(parentSpanId=SPAN2, status={"code": 2})))
        self.assertEqual([f.rule for f in both.findings], ["error_span", "orphan_span"])
        self.assertEqual(both.findings[0].message, "")
        foreign = json.loads(otel(span(SPAN2)))
        foreign["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"] = "f" * 32
        mixed = json.dumps({"resourceSpans": [*foreign["resourceSpans"], *json.loads(otel(span(
            parentSpanId=SPAN2)))["resourceSpans"]]}).encode()
        self.assertEqual((otel_metrics(mixed)["orphan_spans"], otel_metrics(mixed)["traces"]), (1, 2))

    def test_p95_index_and_empty_report(self) -> None:
        for n, want in ((1, 1), (2, 2), (19, 19), (20, 19), (21, 20)):
            data = otel(*(span(f"{i:016x}", end=i * 1_000_000) for i in range(1, n + 1)))
            with self.subTest(n=n):
                self.assertEqual((otel_metrics(data)["p95_duration_ms"], otel_metrics(data)["duration_ms"]),
                                 (float(want), float(n)))
        self.assertEqual(otel_metrics(b'{"resourceSpans": []}'), {"spans": 0, "traces": 0, "error_spans": 0,
                                                                   "orphan_spans": 0, "duration_ms": None,
                                                                   "p95_duration_ms": None})

    def test_attribute_presence_and_attribute_shapes(self) -> None:
        summary = OTEL.parse(otel(span(attributes=[{"key": "a", "value": {}}, {"key": "r", "value": {}}]),
                                  span(SPAN2), resource=("r",)))
        self.assertEqual(dict(summary.attribute_presence or {}), {"a": 1, "r": 2})
        self.assertEqual(dict(OTEL.parse(otel(span())).attribute_presence or {"x": 1}), {"x": 1})
        for attrs in ([{"key": "", "value": {}}], [{"key": "a", "value": None}], [{"key": None, "value": {}}], [1]):
            with self.subTest(attrs=attrs), self.assertRaisesRegex(ReportParseError, "attribute"):
                OTEL.parse(otel(span(attributes=attrs)))

    def test_framing_duplicates_and_legacy_scopes(self) -> None:
        one = otel(span())
        self.assertEqual(otel_metrics(one + b"\n\n" + otel(span(SPAN2)))["spans"], 2)
        self.assertEqual(otel_metrics(b"\n" + one + b"\n")["spans"], 1)
        for data, message in ((b"", "empty"), (b"\n \n", "empty"), (one + b"\n" + one, "repeats"),
                              (one + b"\n{", "line 2 is not valid JSON"), (one + b"\n[]", "document must be"),
                              (b'{"resourceSpans": [{"instrumentationLibrarySpans": []}]}', "legacy"),
                              (b'{"resourceSpans": [], "x": NaN}', "non-finite")):
            with self.subTest(message=message), self.assertRaisesRegex(ReportParseError, message):
                OTEL.parse(data)
        with mock.patch("factonio.adapters.reports.otel_traces.strict_json", side_effect=RecursionError), \
                self.assertRaisesRegex(ReportParseError, "not valid JSON: RecursionError"):
            OTEL.parse(one)
        legacy_and_scope = b'{"resourceSpans": [{"instrumentationLibrarySpans": [], "scopeSpans": []}]}'
        self.assertEqual(otel_metrics(legacy_and_scope)["spans"], 0)


class TestRequiredAttributesHardening(unittest.TestCase):
    RAW = {"parser": "otel_traces", "path": "s.json"}

    def _keys(self, value: Any) -> tuple[str, ...]:
        return validate_report_config({**self.RAW, "required_attributes": value}, hook_kind="o11y_check") \
            .required_attributes

    def test_key_and_list_bounds(self) -> None:
        self.assertEqual(self._keys(["b", "a"]), ("a", "b"))
        self.assertEqual(self._keys(["x" * 128]), ("x" * 128,))
        self.assertEqual(len(self._keys([f"k{i}" for i in range(32)])), 32)
        for bad in ([], ["x" * 129], [f"k{i}" for i in range(33)], ["a", "a"], [""], ["\x01"], [1], "ab"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, r"^report\.required_attributes must be"):
                self._keys(bad)
        self.assertEqual(validate_report_config(self.RAW, hook_kind="o11y_check").required_attributes, ())

    def test_opt_in_flag_and_config_record(self) -> None:
        with self.assertRaisesRegex(ValueError, "does not support required_attributes"):
            validate_report_config({"parser": "junit", "path": "j.xml", "required_attributes": ["a"]},
                                   hook_kind="custom")
        legacy = JunitReportParser()
        self.assertIs(validate_report_parser(legacy), legacy)
        legacy.supports_required_attributes = 1  # type: ignore[attr-defined]  # non-bool opt-in probe
        with self.assertRaisesRegex(ValueError, "must be a boolean"):
            validate_report_parser(legacy)
        self.assertEqual(ReportConfig("p", "x", {}, ("a", "b")).to_dict()["required_attributes"], ["a", "b"])
        self.assertNotIn("required_attributes", ReportConfig("p", "x", {}).to_dict())
        for bad in (("b", "a"), ("a", "a"), ("",)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ReportConfig("p", "x", {}, bad)

    def test_summary_attribute_presence(self) -> None:
        summary = ReportSummary("p", {}, (), 0, attribute_presence={"a": 0})
        self.assertEqual(dict(summary.attribute_presence or {}), {"a": 0})
        self.assertEqual(hash(summary), hash(ReportSummary("p", {}, (), 0)))
        for bad in ({"a": -1}, {"a": False}, {"": 0}, {"a": 1.0}, ["a"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "attribute_presence"):
                ReportSummary("p", {}, (), 0, attribute_presence=bad)  # type: ignore[arg-type]  # fail-closed probe

    def test_evaluation_and_loosening(self) -> None:
        config = validate_report_config({**self.RAW, "required_attributes": ["a", "b"]}, hook_kind="o11y_check")
        metrics = {"spans": 2, "traces": 1, "error_spans": 0, "orphan_spans": 0, "duration_ms": 1.0,
                   "p95_duration_ms": 1.0}

        def violations(presence: Any) -> list[str]:
            return hr.evaluate_report(config, ReportSummary("otel_traces", metrics, (), 0,
                                                            attribute_presence=presence))["violations"]

        self.assertEqual(violations({"a": 2, "b": 2}), [])
        self.assertEqual(violations({"a": 1, "b": 2}), ["required attribute `a` is missing on 1 of 2 spans"])
        self.assertEqual(violations({"b": 0}), ["required attribute `a` is missing on 2 of 2 spans",
                                                "required attribute `b` is missing on 2 of 2 spans"])
        self.assertEqual(violations(None), ["report parser 'otel_traces' reports no span attributes"])
        bare = validate_report_config(self.RAW, hook_kind="o11y_check")
        self.assertEqual(hr.evaluate_report(bare, ReportSummary("otel_traces", metrics, (), 0))["violations"], [])
        hook = {"name": "t", "kind": "o11y_check", "command": "true"}
        self.assertEqual(hr.report_loosening([hook], [hook]), [])
        base = {**hook, "report": {**self.RAW, "required_attributes": ["a", "b"]}}
        for live, want in ((["a", "b", "c"], []), (["b"], ["drops its committed report required attribute `a`"]),
                           (None, ["drops its committed report required attribute `a`",
                                   "drops its committed report required attribute `b`"])):
            report = dict(self.RAW) if live is None else {**self.RAW, "required_attributes": live}
            with self.subTest(live=live):
                self.assertEqual([f["reason"] for f in hr.report_loosening([base], [{**hook, "report": report}])],
                                 want)


class TestRequiredEventsHardening(unittest.TestCase):
    RAW = {"parser": "otel_traces", "path": "s.json"}

    def _events(self, value: Any) -> tuple[RequiredEvent, ...]:
        return validate_report_config({**self.RAW, "required_events": value}, hook_kind="o11y_check").required_events

    def test_config_bounds_and_canonical_form(self) -> None:
        self.assertEqual(self._events([{"name": "b", "attributes": ["y", "x", "y"]}, {"name": "a"}]),
                         (RequiredEvent("a"), RequiredEvent("b", ("x", "y"))))
        self.assertEqual(len(self._events([{"name": f"e{i}"} for i in range(16)])), 16)
        self.assertEqual(self._events([{"name": "x" * 128, "attributes": [f"k{i}" for i in range(32)]}])[0].name,
                         "x" * 128)
        self.assertEqual(self._events([{"name": "e", "attributes": []}]), (RequiredEvent("e"),))
        bad = ([], [{"name": f"e{i}"} for i in range(17)], [{"name": "x" * 129}], [{"name": ""}], [{"name": "\x01"}],
               [{"name": "e", "attributes": [f"k{i}" for i in range(33)]}], [{"name": "e", "attributes": ["x" * 129]}],
               [{"name": "e", "attributes": "a"}], [{"name": "e", "nam": 1}], [{"name": "e"}, {"name": "e"}], ["e"],
               {"name": "e"})
        for value in bad:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, r"^report\.required_events"):
                self._events(value)
        self.assertEqual(validate_report_config(self.RAW, hook_kind="o11y_check").required_events, ())
        self.assertEqual(ReportConfig("p", "x", {}, (), (RequiredEvent("a", ("k",)), RequiredEvent("b"))).to_dict()[
            "required_events"], [{"attributes": ["k"], "name": "a"}, {"attributes": [], "name": "b"}])
        self.assertNotIn("required_events", ReportConfig("p", "x", {}, ("a",)).to_dict())
        for events in ((RequiredEvent("b"), RequiredEvent("a")), (RequiredEvent("a"), RequiredEvent("a")), ("a",)):
            with self.subTest(events=events), self.assertRaisesRegex(ValueError, "required_events"):
                ReportConfig("p", "x", {}, (), events)  # type: ignore[arg-type]  # fail-closed probe
        for name, attrs in (("", ()), (None, ()), ("e", ("b", "a")), ("e", ("a", "a")), ("e", ("",)), ("e", ["a"])):
            with self.subTest(name=name, attrs=attrs), self.assertRaises(ValueError):
                RequiredEvent(name, attrs)  # type: ignore[arg-type]  # fail-closed probe

    def test_opt_in_flags(self) -> None:
        for parser, kind in (("junit", "custom"), ("flag_audit", "flag_audit")):
            with self.subTest(parser=parser), self.assertRaisesRegex(
                    ValueError, f"^report parser '{parser}' does not support required_events$"):
                validate_report_config({"parser": parser, "path": "j.json" if kind == "flag_audit" else "j.xml",
                                        "required_events": [{"name": "e"}]}, hook_kind=kind)
        self.assertIs(OTEL.supports_required_events, True)
        legacy = JunitReportParser()
        legacy.supports_required_events = 1  # type: ignore[attr-defined]  # non-bool opt-in probe
        with self.assertRaisesRegex(ValueError, "^report parser 'junit' supports_required_events must be a boolean$"):
            validate_report_parser(legacy)
        legacy.supports_required_events = True  # type: ignore[attr-defined]  # a bool opt-in passes metadata checks
        self.assertIs(validate_report_parser(legacy), legacy)
        with self.assertRaisesRegex(ValueError, "^report must be a mapping with parser, path and optional thresholds / "
                                                "required_attributes / required_events / quarantined_tests / journeys "
                                                "keys$"):
            validate_report_config({**self.RAW, "extra": 1}, hook_kind="o11y_check")

    def test_presence_value_types(self) -> None:
        for count, attrs in ((1, {}), (1, {"a": 1}), (2, {"a": 0})):
            with self.subTest(count=count, attrs=attrs):
                self.assertEqual(dict(EventPresence(count, attrs).attributes), attrs)
        for count, attrs in ((0, {}), (True, {}), (1.0, {}), (1, {"a": 2}), (1, {"a": -1}), (1, {"a": False}),
                             (1, {"": 1}), (1, {1: 1}), (1, [("a", 1)])):
            with self.subTest(count=count, attrs=attrs), self.assertRaisesRegex(ValueError, "^event presence"):
                EventPresence(count, attrs)  # type: ignore[arg-type]  # fail-closed probe
        seen = EventPresence(1, {})
        self.assertEqual(hash(seen), hash(EventPresence(1, {"a": 1})))
        summary = ReportSummary("p", {}, (), 0, event_presence={"e": seen})
        self.assertIsInstance(summary.event_presence, MappingProxyType)
        self.assertIsInstance(seen.attributes, MappingProxyType)
        self.assertEqual(hash(summary), hash(ReportSummary("p", {}, (), 0)))
        for bad in ({"e": 1}, {"": seen}, {1: seen}, [("e", seen)]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "^report event_presence"):
                ReportSummary("p", {}, (), 0, event_presence=bad)  # type: ignore[arg-type]  # fail-closed probe

    def test_parser_tallies_own_event_attributes(self) -> None:
        events = [{"name": "e", "timeUnixNano": 0, "attributes": [{"key": "a", "value": {}}]},
                  {"name": "e", "timeUnixNano": str(2**64 - 1)}, {"name": "f", "attributes": []}]
        summary = OTEL.parse(otel(span(events=events, attributes=[{"key": "s", "value": {}}]),
                                  span(SPAN2, events=[{"name": "e", "attributes": [{"key": "a", "value": {}}]}]),
                                  resource=("r",)))
        self.assertEqual({k: (v.count, dict(v.attributes)) for k, v in (summary.event_presence or {}).items()},
                         {"e": (3, {"a": 2}), "f": (1, {})})
        self.assertEqual(OTEL.parse(otel(span())).event_presence, {})
        for bad in ([{"name": ""}], [{"name": None}], [{}], [1], [{"name": "e", "timeUnixNano": 2**64}],
                    [{"name": "e", "timeUnixNano": None}], [{"name": "e", "attributes": [{"key": ""}]}],
                    [{"name": "e", "attributes": None}], {}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ReportParseError, "^otel span"):
                OTEL.parse(otel(span(events=bad)))

    def test_evaluation_and_loosening(self) -> None:
        config = validate_report_config({**self.RAW, "required_events": [{"name": "e", "attributes": ["a", "b"]},
                                                                         {"name": "f"}]}, hook_kind="o11y_check")
        metrics = {"spans": 1, "traces": 1, "error_spans": 0, "orphan_spans": 0, "duration_ms": 1.0,
                   "p95_duration_ms": 1.0}

        def violations(presence: Any, cfg: ReportConfig = config) -> list[str]:
            return hr.evaluate_report(cfg, ReportSummary("otel_traces", metrics, (), 0,
                                                         event_presence=presence))["violations"]

        full = {"e": EventPresence(2, {"a": 2, "b": 2}), "f": EventPresence(1, {})}
        self.assertEqual(violations(full), [])
        self.assertEqual(violations({**full, "e": EventPresence(2, {"a": 1, "b": 2})}),
                         ["required span event `e` attribute `a` is missing on 1 of 2 events"])
        self.assertEqual(violations({"e": EventPresence(2, {"b": 0})}), [
            "required span event `e` attribute `a` is missing on 2 of 2 events",
            "required span event `e` attribute `b` is missing on 2 of 2 events",
            "required span event `f` is absent from the report"])
        self.assertEqual(violations(None), ["report parser 'otel_traces' reports no span events"])
        self.assertEqual(violations(None, validate_report_config(self.RAW, hook_kind="o11y_check")), [])
        hook = {"name": "t", "kind": "o11y_check", "command": "true"}
        base = {**hook, "report": {**self.RAW, "required_events": [{"name": "e", "attributes": ["a", "b"]},
                                                                   {"name": "f"}]}}
        cases = (([{"name": "f"}, {"name": "e", "attributes": ["c", "b", "a"]}, {"name": "g"}], []),
                 ([{"name": "e", "attributes": ["b"]}, {"name": "f"}],
                  ["drops its committed report required event `e` attribute `a`"]),
                 ([{"name": "e"}], ["drops its committed report required event `e` attribute `a`",
                                    "drops its committed report required event `e` attribute `b`",
                                    "drops its committed report required event `f`"]),
                 (None, ["drops its committed report required event `e`",
                         "drops its committed report required event `f`"]))
        for live, want in cases:
            report = dict(self.RAW) if live is None else {**self.RAW, "required_events": live}
            with self.subTest(live=live):
                self.assertEqual([f["reason"] for f in hr.report_loosening([base], [{**hook, "report": report}])],
                                 want)


class TestChangedLineCoreHardening(unittest.TestCase):
    def test_report_rel_path(self) -> None:
        roots = ("/r/", "/x")
        cases: tuple[tuple[str, Optional[str]], ...] = (
            ("a.py", "a.py"), ("./a.py", "a.py"), ("a//./b.py", "a/b.py"), ("a\\b.py", "a/b.py"), ("/r/a.py", "a.py"),
            ("/x/s/a.py", "s/a.py"), ("\\x\\a.py", "a.py"), ("src/.git/x", "src/.git/x"), (".github/w", ".github/w"),
            ("/r", None), ("/rr/a.py", None), ("/y/a.py", None), ("", None), ("a\0", None), ("..", None),
            ("a/../b", None), (".git/c", None), (".factonio/c", None), ("./.git/c", None), (".", None), ("/", None))
        for path, want in cases:
            with self.subTest(path=path):
                self.assertEqual(hr.report_rel_path(path, roots), want)
        self.assertEqual(hr.report_rel_path("/a.py", ("/",)), "a.py")
        self.assertEqual(hr.report_rel_path("/x/a.py", ("\\x",)), "a.py")

    def test_hunk_added_lines(self) -> None:
        diff = ("diff --git a/f b/f\n@@ -1,2 +3,2 @@ def f():\n-x\n+y\n@@ -9 +10 @@\n@@ -5,3 +12,0 @@\n"
                "+@@ -1 +99 @@\n @@ -1 +98 @@\n@@ -0,0 +20,1 @@\n@@ -1 +30,11 @@")
        self.assertEqual(hr.hunk_added_lines(diff), frozenset({3, 4, 10, 20, *range(30, 41)}))
        self.assertEqual(hr.hunk_added_lines(""), frozenset())

    def test_apply_changed_line_coverage(self) -> None:
        base = ReportSummary("lcov", {"line_coverage": 50.0}, (ReportFinding("r", "error", "m"),), 3, {
            "/r/a.py": cov({1}, {2, 3}), "./a.py": cov({2}, {4}), "b.py": cov({1}, {5, 6}), "c.py": cov({1}, {2}),
            "/y/d.py": cov(set(), {1})})
        out = hr.apply_changed_line_coverage(base, {"a.py": frozenset({1, 2, 3, 9}), "b.py": None, "d.py": None},
                                             ("/r",))
        self.assertEqual(dict(out.metrics), {"line_coverage": 50.0, "changed_coverable_line_count": 6,
                                             "changed_covered_line_count": 3, "changed_line_coverage": 50.0})
        self.assertEqual(out.findings, (ReportFinding("r", "error", "m"),
                                        *(ReportFinding("uncovered_changed_line", "warning",
                                                        "changed line is not covered", p, n)
                                          for p, n in (("a.py", 3), ("b.py", 5), ("b.py", 6)))))
        self.assertEqual((out.parser, out.finding_count, out.line_coverage), ("lcov", 6, base.line_coverage))
        digested = ReportSummary("lcov", {}, (), 1, base.line_coverage, findings_digest="a" * 64)
        changed: dict[str, Optional[frozenset[int]]] = {"a.py": frozenset({1, 2, 3, 9}), "b.py": None, "d.py": None}
        want = hr.apply_changed_line_coverage(digested, changed, ("/r",)).findings_digest
        self.assertIsNotNone(out.findings_digest)
        self.assertRegex(want or "", "^[0-9a-f]{64}$")
        self.assertNotIn(want, (out.findings_digest, "a" * 64,
                                hr.apply_changed_line_coverage(digested, {"a.py": None}, ("/r",)).findings_digest))
        self.assertEqual(hr.apply_changed_line_coverage(digested, {"c.py": frozenset({1})}, ("/r",)).findings_digest,
                         "a" * 64)
        none = hr.apply_changed_line_coverage(base, {"c.py": frozenset({3}), "z.py": None}, ("/r",))
        self.assertEqual({k: none.metrics[k] for k in ("changed_line_coverage", "changed_coverable_line_count",
                                                       "changed_covered_line_count")}, {
            "changed_line_coverage": 100.0, "changed_coverable_line_count": 0, "changed_covered_line_count": 0})
        self.assertEqual(hr.mapped_report_paths(base, ("/r",)), frozenset({"a.py", "b.py", "c.py"}))
        for bad in (ReportSummary("lcov", {}, (), 0), ReportSummary("lcov", {}, (), 0, {"/y/a": cov({1}, set())})):
            with self.subTest(bad=bad), self.assertRaisesRegex(ReportParseError, "line data|maps"):
                hr.apply_changed_line_coverage(bad, {}, ("/r",))

    def test_findings_are_sorted_and_capped_with_the_true_count(self) -> None:
        summary = ReportSummary("lcov", {}, (), 0, {"b": cov(set(), set(range(1, 16))), "a": cov({1}, set(range(2, 16)))})
        out = hr.apply_changed_line_coverage(summary, {"a": None, "b": None}, ())
        self.assertEqual([(f.path, f.line) for f in out.findings],
                         [*(("a", n) for n in range(2, 16)), *(("b", n) for n in range(1, 7))])
        self.assertEqual((out.finding_count, out.metrics["changed_covered_line_count"]), (29, 1))
        self.assertEqual(out.metrics["changed_line_coverage"], 100.0 / 30)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e", "-c", "commit.gpgsign=false", *args],
                          cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class TestChangedLineShellHardening(unittest.TestCase):
    """`changed_lines` / `gate_report` against one shared temp git repo (base commit + committed, staged, worktree
    and untracked changes)."""

    tmp: Any
    repo: Path
    base: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="factonio-mh-reports-")
        cls.repo = repo = Path(cls.tmp.name) / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        for rel, text in (("a.py", "1\n2\n3\n"), ("b c.py", "1\n"), ("README.md", "x\n"), ("gone.py", "1\n")):
            (repo / rel).write_text(text, encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "base")
        cls.base = _git(repo, "rev-parse", "HEAD")
        (repo / "a.py").write_text("1\nTWO\n3\n4\n", encoding="utf-8")
        _git(repo, "commit", "-qam", "head")
        (repo / "b c.py").write_text("1\n2\n", encoding="utf-8")
        (repo / "README.md").write_text("y\n", encoding="utf-8")
        (repo / "gone.py").unlink()
        (repo / "new.py").write_text("n\n", encoding="utf-8")
        (repo / ".gitignore").write_text("ignored.py\nout/\n", encoding="utf-8")
        (repo / "ignored.py").write_text("i\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_changed_lines(self) -> None:
        paths = {"a.py", "b c.py", "gone.py", "zz.py"}
        want = {"a.py": frozenset({2, 4}), "b c.py": frozenset({2}), "new.py": None, ".gitignore": None}
        with mock.patch.dict(os.environ, {"GIT_DIR": "/nonexistent", "GIT_WORK_TREE": "/nonexistent"}):
            self.assertEqual(hr.changed_lines(self.repo, self.base, paths), want)
        self.assertEqual(hr.changed_lines(self.repo, None, paths), {
            "b c.py": frozenset({2}), "new.py": None, ".gitignore": None})
        self.assertEqual(hr.changed_lines(self.repo, "HEAD", ()), {"new.py": None, ".gitignore": None})
        for bad, why in (("no-such-ref", "merge-base failed \\(exit [1-9][0-9]*\\): .*no-such-ref"),
                         ("-p", "must not start with")):
            with self.subTest(bad=bad), self.assertRaisesRegex(RuntimeError, why):
                hr.changed_lines(self.repo, bad, paths)

    def test_gate_report_hands_the_findings_digest_to_outcome_meta_only(self) -> None:
        xml = "<testsuite><testcase name='a'><failure/></testcase></testsuite>"
        config = validate_report_config({"parser": "junit", "path": "out/j.xml"}, hook_kind="custom")
        (self.repo / "out").mkdir(exist_ok=True)
        for text, timed_out, want in ((xml, False, {"findings_digest": PARSER.parse(xml.encode()).findings_digest}),
                                      ("<testsuite><testcase name='a'/></testsuite>", False, {"findings_digest": None}),
                                      (xml, True, {}), ("<bad", False, {}), (None, False, {})):
            with self.subTest(text=text, timed_out=timed_out):
                if text is not None:
                    (self.repo / "out" / "j.xml").write_text(text, encoding="utf-8")
                meta: dict[str, Any] = {}
                gated = hr.gate_report(self.repo, config, timed_out=timed_out, outcome_meta=meta)
                self.assertEqual(meta, want)
                self.assertNotIn("findings_digest", gated)
                self.assertFalse(os.path.lexists(self.repo / "out" / "j.xml"))
        self.assertRegex(PARSER.parse(xml.encode()).findings_digest or "", "^[0-9a-f]{64}$")

    def _gate(self, text: Optional[str], thresholds: dict[str, Any], base: Optional[str] = None,
              timed_out: bool = False) -> dict[str, Any]:
        out = self.repo / "out"
        out.mkdir(exist_ok=True)
        if text is not None:
            (out / "c.info").write_text(text, encoding="utf-8")
        config = validate_report_config({"parser": "lcov", "path": "out/c.info", "thresholds": thresholds},
                                        hook_kind="custom")
        try:
            return hr.gate_report(self.repo, config, timed_out=timed_out, base_ref=base)
        finally:
            self.assertFalse(os.path.lexists(out / "c.info"))

    def test_gate_report_fills_changed_metrics_only_when_bounded(self) -> None:
        text = f"SF:a.py\nDA:1,0\nDA:2,1\nDA:4,0\nend_of_record\nSF:{self.repo}/new.py\nDA:1,1\nend_of_record\n"
        res = self._gate(text, {"min_changed_line_coverage": 60}, self.base)
        self.assertEqual((res["ok"], res["error_code"], res["errors"]), (True, None, []))
        self.assertEqual({k: res["metrics"][k] for k in ("changed_line_coverage", "changed_coverable_line_count",
                                                         "changed_covered_line_count")}, {
            "changed_line_coverage": 100.0 * 2 / 3, "changed_coverable_line_count": 3, "changed_covered_line_count": 2})
        self.assertEqual((res["finding_count"], res["findings"]), (1, [{
            "rule": "uncovered_changed_line", "level": "warning", "message": "changed line is not covered",
            "path": "a.py", "line": 4}]))
        failing = self._gate(text, {"min_changed_line_coverage": 70}, self.base)
        self.assertEqual((failing["ok"], failing["violations"]), (False, [
            f"changed_line_coverage {100.0 * 2 / 3:.15g} is below min_changed_line_coverage 70"]))
        head = self._gate(text, {"min_changed_line_coverage": 100})  # base None: diff vs HEAD
        self.assertEqual((head["ok"], head["metrics"]["changed_coverable_line_count"]), (True, 1))
        unbounded = self._gate(text, {}, "no-such-ref")
        self.assertEqual((unbounded["ok"], unbounded["metrics"]["changed_line_coverage"]), (True, None))

    def test_gate_report_failures(self) -> None:
        bound = {"min_changed_line_coverage": 0}
        good = "SF:a.py\nDA:1,1\nend_of_record\n"
        cases: tuple[tuple[Optional[str], Optional[str], bool, str, str], ...] = (
            (good, "no-such-ref", False, "diff_unavailable", "changed lines since no-such-ref: git merge-base"),
            (good, "-x", False, "diff_unavailable", "since -x"),
            ("SF:/elsewhere/a.py\nDA:1,1\nend_of_record\n", None, False, "invalid", "cannot gate changed lines"),
            ("SF:a.py\nDA:1,1\n", None, False, "invalid", "not a valid lcov report"),
            (None, None, False, "missing", "did not write"),
            (good, None, True, "not_run", "timed out"))
        for text, base, timed_out, code, why in cases:
            with self.subTest(code=code, base=base):
                res = self._gate(text, bound, base, timed_out)
                self.assertEqual((res["ok"], res["error_code"], res["metrics"]), (False, code, {}))
                self.assertIn(why, res["errors"][0])
        self.assertEqual(hr.REPORT_ERROR_CODES[-1], "diff_unavailable")

    def test_gate_report_byte_cap_symlinks_and_git_spawn_failures(self) -> None:
        cap = LCOV.max_bytes
        self.assertEqual(self._gate(" " * (cap + 1), {})["error_code"], "too_large")
        self.assertEqual(self._gate(" " * cap, {})["error_code"], "invalid")
        (self.repo / "out").mkdir(exist_ok=True)
        os.symlink(self.repo / "a.py", self.repo / "out" / "c.info")
        self.assertEqual(self._gate(None, {})["error_code"], "unreadable")

        def timeout(argv: list[str], **_: Any) -> Any:
            raise subprocess.TimeoutExpired(argv, 60)

        with use_runner(timeout), self.assertRaisesRegex(RuntimeError, "merge-base failed \\(exit 128\\)"):
            hr.changed_lines(self.repo, None, ())


def _q(test: str = "t", expires_at: str = "2027-01-31", **fields: Any) -> dict[str, Any]:
    return {"test": test, "owner": "o", "expires_at": expires_at, "reason": "r", **fields}


class TestJunitQuarantineMutationHardening(unittest.TestCase):
    """`ports.QuarantinedTest` / ``ReportConfig.quarantined_tests``, `registries._quarantined_tests` and the
    quarantine gate, hand-off and loosening of `harness/reports.py`."""

    JUNIT = {"parser": "junit", "path": "out/j.xml"}
    DAY = date(2027, 1, 1)

    def _config(self, *entries: dict[str, Any]) -> ReportConfig:
        raw = {**self.JUNIT, "quarantined_tests": list(entries)} if entries else dict(self.JUNIT)
        return validate_report_config(raw, hook_kind="custom")

    def test_field_bounds_and_strict_dates(self) -> None:
        for name, limit in (("test", 256), ("owner", 128), ("reason", 256)):
            self.assertEqual(len(getattr(QuarantinedTest(**_q(**{name: "x" * limit})), name)), limit)
            for bad in ("x" * (limit + 1), "", " x", "x ", "a\tb", 1):
                with self.subTest(name=name, bad=bad), self.assertRaisesRegex(ValueError, f"^quarantined test {name} "):
                    QuarantinedTest(**_q(**{name: bad}))
        self.assertEqual(QuarantinedTest(**_q(test="a b")).test, "a b")
        self.assertEqual(parse_iso_date("2024-02-29"), date(2024, 2, 29))
        for bad in ("2023-02-29", "2024-2-29", "20240229", "2024-02-29 ", 20240229, None, "\u0662024-02-29"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_iso_date(bad))
        self.assertEqual(QuarantinedTest(**_q(expires_at="2024-02-29")).expires_on(), date(2024, 2, 29))
        with self.assertRaisesRegex(ValueError, "^quarantined test expires_at must be a calendar date YYYY-MM-DD$"):
            QuarantinedTest(**_q(expires_at="2024-02-30"))

    def test_config_order_cap_and_canonical_bytes(self) -> None:
        self.assertEqual(self._config().to_dict(), {**self.JUNIT, "thresholds": {
            "max_errors": 0.0, "max_failures": 0.0, "min_tests": 1.0}})
        config = self._config(_q("b"), _q("a", owner="p"))
        self.assertEqual(config.to_dict()["quarantined_tests"], [
            {"expires_at": "2027-01-31", "owner": "p", "reason": "r", "test": "a"},
            {"expires_at": "2027-01-31", "owner": "o", "reason": "r", "test": "b"}])
        many = [_q(f"t{i:02}") for i in range(64)]
        self.assertEqual(len(self._config(*many).quarantined_tests), 64)
        for entries in ([*many, _q("u")], []):
            with self.subTest(n=len(entries)), self.assertRaisesRegex(ValueError, "list of 1 to 64"):
                validate_report_config({**self.JUNIT, "quarantined_tests": entries}, hook_kind="custom")
        with self.assertRaisesRegex(ValueError, "test ids must be unique"):
            self._config(_q("a"), _q("a", owner="p"))
        for keys in ({"test", "owner", "expires_at"}, {"test", "owner", "expires_at", "reason", "x"}):
            with self.subTest(keys=keys), self.assertRaisesRegex(ValueError, r"\[0\] must be an object"):
                self._config({k: _q(x="1")[k] for k in keys})
        items = tuple(QuarantinedTest(**_q(f"t{i:02}")) for i in range(65))
        self.assertEqual(len(ReportConfig("junit", "j.xml", {}, (), (), items[:64]).quarantined_tests), 64)
        for bad in (items, items[1::-1], (items[0], items[0])):
            with self.subTest(n=len(bad)), self.assertRaisesRegex(ValueError, "sorted by distinct test"):
                ReportConfig("junit", "j.xml", {}, (), (), bad)
        self.assertIs(PARSER.supports_quarantined_tests, True)
        self.assertFalse(hasattr(OTEL, "supports_quarantined_tests"))
        legacy = JunitReportParser()
        legacy.supports_quarantined_tests = 1  # type: ignore[misc]  # non-bool opt-in probe
        with self.assertRaisesRegex(ValueError, "supports_quarantined_tests must be a boolean$"):
            validate_report_parser(legacy)
        with self.assertRaisesRegex(ValueError, "^report parser 'otel_traces' does not support quarantined_tests$"):
            validate_report_config({"parser": "otel_traces", "path": "s.json", "quarantined_tests": [_q()]},
                                   hook_kind="o11y_check")

    def test_state_active_ids_and_evaluation(self) -> None:
        day = self.DAY
        self.assertEqual([hr.quarantine_state(e, day) for e in (date(2026, 12, 31), day, date(2027, 4, 1),
                                                                date(2027, 4, 2))],
                         [hr.EXPIRED_QUARANTINE, None, None, hr.QUARANTINE_HORIZON_EXCEEDED])
        config = self._config(_q("b", "2027-01-01"), _q("a", "2026-12-31"), _q("c", "2027-04-02"), _q("d", "2027-04-01"))
        self.assertEqual(hr.active_quarantined_tests(config, day), ["b", "d"])
        for bad in (None, datetime(2027, 1, 1), "2027-01-01"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "as_of"):
                hr.active_quarantined_tests(config, bad)  # type: ignore[arg-type]  # fail-closed probe
        summary = ReportSummary("junit", {"tests": 1.0, "failures": 0.0, "errors": 0.0}, (), 0)
        res = hr.evaluate_report(config, summary, day)
        self.assertEqual((res["ok"], res["as_of"], res["quarantined_tests"]), (False, "2027-01-01", ["a", "b", "c", "d"]))
        self.assertEqual([v.split(":")[0] for v in res["violations"]], [hr.EXPIRED_QUARANTINE,
                                                                       hr.QUARANTINE_HORIZON_EXCEEDED])
        self.assertIn("more than 90 days after 2027-01-01", res["violations"][1])
        self.assertTrue(hr.evaluate_report(self._config(_q("b", "2027-01-01")), summary, day)["ok"])
        plain = hr.evaluate_report(self._config(), summary, None)
        self.assertEqual((plain["ok"], "as_of" in plain, "quarantined_tests" in plain), (True, False, False))
        with tempfile.TemporaryDirectory() as tmp:
            for entries, ok in (((_q("b", "2027-01-01"),), True), ((_q("a", "2026-12-31"),), False), ((), True)):
                (Path(tmp) / "out").mkdir(exist_ok=True)
                (Path(tmp) / "out" / "j.xml").write_text("<testsuite><testcase name='x'/></testsuite>")
                with self.subTest(entries=entries):
                    gated = hr.gate_report(Path(tmp), self._config(*entries), timed_out=False, as_of=day)
                    self.assertEqual((gated["ok"], gated.get("as_of"), gated.get("quarantined_tests")),
                                     (ok, "2027-01-01" if entries else None,
                                      [e["test"] for e in entries] if entries else None))

    def test_loosening(self) -> None:
        def hook(report: Any = None) -> dict[str, Any]:
            base = {"name": "p", "kind": "custom", "command": "true"}
            return base if report is None else {**base, "report": report}

        def reasons(base: Any, live: Any) -> list[str]:
            return [f["reason"] for f in hr.report_loosening([hook(base)], [hook(live)])]

        a, later = _q("a", "2027-01-31"), _q("a", "2027-02-01")
        with_a = {**self.JUNIT, "quarantined_tests": [a]}
        self.assertEqual(len(reasons(self.JUNIT, with_a)), 1)
        self.assertEqual(len(reasons(None, with_a)), 1)
        self.assertEqual(reasons(None, self.JUNIT), [])
        self.assertEqual(reasons(None, None), [])
        self.assertEqual(reasons(None, {**self.JUNIT, "path": "x"}), [])
        self.assertEqual(reasons(None, {**self.JUNIT, "path": "x", "quarantined_tests": []}),
                         ["adds a `report` declaring (invalid) `quarantined_tests`"])
        self.assertEqual(reasons(with_a, {**self.JUNIT, "quarantined_tests": [later]}),
                         ["extends its committed quarantine of test `a` from 2027-01-31 to 2027-02-01"])
        self.assertEqual(reasons({**self.JUNIT, "quarantined_tests": [later]}, with_a), [])
        self.assertEqual(reasons(with_a, with_a), [])
        self.assertEqual(reasons(with_a, self.JUNIT), [])
        moved = reasons(self.JUNIT, {**with_a, "path": "out/k.xml"})
        self.assertEqual((len(moved), moved[0].startswith("quarantines test `a`")), (2, True))
        self.assertEqual(hr.report_loosening([hook()], [{**hook(with_a), "name": "q"}]), [])


class TestJourneyReportHardening(unittest.TestCase):
    """`harness/reports.py` journey seams: the evaluation hand-off (`_journey_violations`, `with_unevaluated_journeys`,
    `gate_report` ``journey``), the bounded `read_evidence_file` and `ReportSummary.journey_evidence`."""

    HEAD = "c" * 40

    def setUp(self) -> None:
        from tests.test_journey_contracts import entry, evidence_doc, journey, report

        self.config = validate_report_config(report(journey(), journey(id="app.warm")), hook_kind="custom")
        self.doc = evidence_doc(entry(), entry(id="app.warm"), head=self.HEAD)
        self.run_ = hr.JourneyRun("journeys", date(2027, 1, 10), self.HEAD)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _write(self, text: str, rel: str = "build/journeys.json") -> Path:
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_summary_journey_evidence_is_typed(self) -> None:
        from factonio.foundation.journey_contract import JourneyEvidence

        evidence = JourneyEvidence(self.HEAD, ())
        self.assertIs(ReportSummary("journey_perf", {}, (), 0, journey_evidence=evidence).journey_evidence, evidence)
        self.assertIsNone(ReportSummary("journey_perf", {}, (), 0).journey_evidence)
        for bad in ("x", {}, (), 0):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "journey_evidence must be None"):
                ReportSummary("journey_perf", {}, (), 0, journey_evidence=bad)  # type: ignore[arg-type]  # bad input

    def test_violations_come_from_the_evaluation_or_fail_closed(self) -> None:
        summary = ReportSummary("journey_perf", {"journeys": 2, "samples": 10}, (), 0)
        self.assertEqual(hr.evaluate_report(self.config, summary)["violations"], [hr.JOURNEYS_NOT_EVALUATED])
        evaluation = {"journeys": [{"violations": [{"message": "a"}, {"message": "b"}]}, {"violations": []},
                                   {"violations": [{"message": "c"}]}]}
        res = hr.evaluate_report(self.config, summary, date(2027, 1, 10), evaluation)
        self.assertEqual((res["ok"], res["violations"]), (False, ["a", "b", "c"]))
        self.assertTrue(hr.evaluate_report(self.config, summary, None, {"journeys": [{"violations": []}]})["ok"])
        plain = validate_report_config({"parser": "sarif", "path": "o/l.sarif"}, hook_kind="static_check")
        self.assertEqual(hr._journey_violations(plain, None), [])

    def test_unevaluated_reports_fail_every_journey_as_invalid(self) -> None:
        failed = {"ok": False, "errors": ["first", "second"]}
        res = hr.with_unevaluated_journeys(self.config, failed, self.run_)
        self.assertEqual(set(res) - set(failed), {"journeys"})
        self.assertEqual([j["violations"] for j in res["journeys"]["journeys"]],
                         [[{"code": "invalid_evidence", "message": "invalid_evidence: first; second"}]] * 2)
        self.assertNotIn("ok", res["journeys"])
        self.assertEqual((res["journeys"]["as_of"], res["journeys"]["head_sha"]), ("2027-01-10", self.HEAD))
        self.assertIs(hr.with_unevaluated_journeys(self.config, failed, None), failed)
        done = {**failed, "journeys": {}}
        self.assertIs(hr.with_unevaluated_journeys(self.config, done, self.run_), done)
        plain = validate_report_config({"parser": "sarif", "path": "o/l.sarif"}, hook_kind="static_check")
        self.assertIs(hr.with_unevaluated_journeys(plain, failed, self.run_), failed)
        with self.assertRaises(AttributeError):  # frozen: a run's HEAD cannot change after the hook started
            self.run_.head_sha = None  # type: ignore[misc]  # the frozen-dataclass write under test
        with self.assertRaisesRegex(ValueError, "needs the host UTC as_of date"):
            hr.with_unevaluated_journeys(self.config, failed, hr.JourneyRun("j", datetime(2027, 1, 10), None))

    def test_gate_report_evaluates_journeys_on_the_run(self) -> None:
        self._write(json.dumps(self.doc))
        res = hr.gate_report(self.tmp, self.config, timed_out=False, journey=self.run_)
        self.assertEqual((res["ok"], res["error_code"], res["violations"]), (True, None, []))
        self.assertEqual([(j["hook"], j["verdict"]) for j in res["journeys"]["journeys"]], [("journeys", "met")] * 2)
        self.assertFalse((self.tmp / "build" / "journeys.json").exists())
        self._write(json.dumps(self.doc))
        stale = hr.gate_report(self.tmp, self.config, timed_out=False,
                               journey=hr.JourneyRun("journeys", date(2027, 1, 10), "d" * 40))
        self.assertEqual([v.split(":")[0] for v in stale["violations"]], ["stale_evidence"] * 2)
        self._write(json.dumps(self.doc))
        blind = hr.gate_report(self.tmp, self.config, timed_out=False)
        self.assertEqual((blind["ok"], blind["violations"], "journeys" in blind),
                         (False, [hr.JOURNEYS_NOT_EVALUATED], False))
        self._write(json.dumps(self.doc))
        timed = hr.gate_report(self.tmp, self.config, timed_out=True, journey=self.run_)
        self.assertEqual((timed["error_code"], timed["journeys"]["journeys"][0]["violations"][0]["code"]),
                         ("not_run", "invalid_evidence"))

    def test_evidence_files_are_bounded_regular_files(self) -> None:
        path = self._write("x" * 10, "e.json")
        self.assertEqual(hr.read_evidence_file(str(path), 10), b"x" * 10)
        with self.assertRaisesRegex(OSError, "exceeds 9 bytes"):
            hr.read_evidence_file(str(path), 9)
        (self.tmp / "link.json").symlink_to(path)
        (self.tmp / "dir.json").mkdir()
        for name in ("link.json", "dir.json", "absent.json"):
            with self.subTest(name=name), self.assertRaises(OSError):
                hr.read_evidence_file(str(self.tmp / name), 10)

    def test_evidence_file_evaluation_reports_why_it_failed(self) -> None:
        good = self._write(json.dumps(self.doc), "good.json")
        pairs = [("journeys", self.config)]
        res = hr.evaluate_evidence_file(pairs, str(good), date(2027, 1, 10), self.HEAD)
        self.assertEqual((res["ok"], [j["id"] for j in res["journeys"]]), (True, ["app.cold-open", "app.warm"]))
        bad = self._write("{", "bad.json")
        for path, why in ((bad, "invalid_evidence: the evidence file is not valid journey evidence: "),
                          (self.tmp / "absent.json", "invalid_evidence: the evidence file cannot be read: No such")):
            with self.subTest(why=why):
                res = hr.evaluate_evidence_file(pairs, str(path), date(2027, 1, 10), self.HEAD)
                self.assertFalse(res["ok"])
                self.assertTrue(res["journeys"][1]["violations"][0]["message"].startswith(why), res)
        nothing = ReportSummary("journey_perf", {}, (), 0)
        with mock.patch.object(type(hr.REPORT_PARSER_REGISTRY.get("journey_perf")), "parse", return_value=nothing):
            res = hr.evaluate_evidence_file(pairs, str(good), date(2027, 1, 10), self.HEAD)
        self.assertEqual(res["journeys"][0]["violations"][0]["message"],
                         "invalid_evidence: the journey_perf parser returned no journey evidence")


# The pure journey-loosening rules (`reports.journey_loosening`) are pinned case by case in their owning suite; importing
# the class here makes `tools/mutation_check.py` run them against every `reports.py` mutant.
from tests.test_journey_loosening import TestJourneyLooseningRules  # noqa: E402,F401  (collected by unittest)


if __name__ == "__main__":
    unittest.main()
