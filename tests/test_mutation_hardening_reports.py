"""Mutation-hardening tests for the pure Report Parsers under `adapters/reports/` (`junit`).

Kept pure and fast: `tools/mutation_check.py` reruns this module once per mutant. Each case pins one boundary or
operator a mutant would flip; behavior-level coverage lives in `test_report_parser_contracts.py`.
"""

from __future__ import annotations

import sys
import unittest
from typing import Any

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.adapters.reports.junit import JunitReportParser
from factonio.foundation.ports import ReportFinding, ReportParseError

PARSER = JunitReportParser()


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


if __name__ == "__main__":
    unittest.main()
