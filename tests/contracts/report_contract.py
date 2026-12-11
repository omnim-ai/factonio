"""Shared `ports.ReportParser` conformance contract, self-tested by `tests/test_report_parser_contracts.py` and run
against every built-in parser.

Mix `ReportContractTests` into a ``unittest.TestCase`` and set ``parser_id``, ``valid_reports`` (well-formed JSON
object reports, at least one) and ``malformed_reports`` (format-specific bytes ``parse`` must reject: wrong version,
missing or mistyped fields); a parser requiring config keys sets them, already canonical, in ``required_config``. The parser is looked up in `registries.REPORT_PARSER_REGISTRY` at call time, so a
self-test may patch in a fresh registry. Every case is pure: bytes in, an immutable `ports.ReportSummary` out.
"""

from __future__ import annotations

import builtins
import dataclasses
import operator
import sys
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import registries
from factonio.foundation.ports import MAX_REPORT_FINDINGS, ReportParseError, ReportParser, ReportSummary

# Malformed for every JSON report format: empty, undecodable, truncated, non-object and non-finite input.
COMMON_MALFORMED: tuple[Any, ...] = (
    b"", b"   ", b"\xff\xfe\x00", b"not json", b"{", b"[]", b"null", b"1", b'"x"', b"{}", b'{"a": NaN}',
    "{}", None,
)
NON_FINITE_LITERALS: tuple[bytes, ...] = (b"NaN", b"Infinity", b"-Infinity")


def with_extra_key(report: bytes, literal: bytes) -> bytes:
    """``report`` (a non-empty JSON object) with one more, otherwise ignored, key holding ``literal``."""
    body = report.rstrip()
    return body[:-1] + b', "factonio_contract_extra": ' + literal + b"}"


class ReportContractTests:
    parser_id: str
    valid_reports: tuple[bytes, ...]
    malformed_reports: tuple[Any, ...] = ()
    required_config: dict[str, Any] = {}

    # Provided by unittest.TestCase.
    assertEqual: Any
    assertIs: Any
    assertIsInstance: Any
    assertLessEqual: Any
    assertRaises: Any
    assertTrue: Any
    subTest: Any

    @property
    def parser(self) -> Any:
        return registries.REPORT_PARSER_REGISTRY.get(self.parser_id)

    def test_registered_once_and_conforms_to_the_port(self) -> None:
        self.assertIsInstance(self.parser, ReportParser)
        self.assertEqual(self.parser.id, self.parser_id)
        self.assertEqual(registries.REPORT_PARSER_REGISTRY.ids().count(self.parser_id), 1)
        self.assertIs(registries.validate_report_parser(self.parser), self.parser)

    def test_a_minimal_config_fills_every_published_default(self) -> None:
        defaults = {t.key: None if t.default is None else float(t.default) for t in self.parser.thresholds
                    if not t.opt_in}
        for kind in self.parser.hook_kinds:
            for suffix in self.parser.suffixes:
                with self.subTest(kind=kind, suffix=suffix):
                    raw = {"parser": self.parser_id, "path": f"reports/out{suffix}", **self.required_config}
                    config = registries.validate_report_config(raw, hook_kind=kind)
                    self.assertEqual(config.to_dict(), {**raw, "thresholds": defaults})

    def test_valid_reports_parse_into_immutable_deterministic_summaries(self) -> None:
        metrics = {t.metric for t in self.parser.thresholds}
        self.assertTrue(self.valid_reports, "the contract needs at least one valid report")
        for data in self.valid_reports:
            with self.subTest(data=data[:80]):
                summary = self.parser.parse(data)
                self.assertIsInstance(summary, ReportSummary)
                self.assertEqual(summary.parser, self.parser_id)
                self.assertEqual(metrics - set(summary.metrics), set(), "every threshold metric is reported")
                self.assertLessEqual(len(summary.findings), MAX_REPORT_FINDINGS)
                self.assertEqual(self.parser.parse(data), summary)
                with self.assertRaises(TypeError):
                    operator.setitem(summary.metrics, "factonio_contract", 0)
                frozen_field = "finding_count"
                with self.assertRaises(dataclasses.FrozenInstanceError):
                    setattr(summary, frozen_field, 0)

    def test_parse_opens_no_file(self) -> None:
        with mock.patch.object(builtins, "open", side_effect=AssertionError("parse opened a file")):
            for data in self.valid_reports:
                self.parser.parse(data)

    def test_malformed_and_non_finite_input_fails_closed(self) -> None:
        non_finite = tuple(with_extra_key(data, lit) for data in self.valid_reports for lit in NON_FINITE_LITERALS)
        for data in (*COMMON_MALFORMED, *non_finite, *self.malformed_reports):
            with self.subTest(data=data if not isinstance(data, bytes) else data[:80]):
                with self.assertRaises(ReportParseError):
                    self.parser.parse(data)

    def test_input_over_max_bytes_fails_closed_and_the_cap_itself_parses(self) -> None:
        data, cap = self.valid_reports[0], self.parser.max_bytes
        self.assertIsInstance(self.parser.parse(data + b" " * (cap - len(data))), ReportSummary)
        with self.assertRaises(ReportParseError):
            self.parser.parse(data + b" " * (cap + 1 - len(data)))
