"""Report Parser conformance suite: the shared `tests/contracts/report_contract.py` contract self-tested against an
in-test fake JSON parser (and shown to catch a parser that accepts non-finite numbers), plus the fail-closed rules of
`registries.validate_report_parser` / `registries.validate_report_config`. Built-in parsers join as further
`ReportContractTests` subclasses."""

from __future__ import annotations

import json
import sys
import unittest
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT
from tests.contracts.report_contract import ReportContractTests

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from factonio import registries
from factonio.ports import (
    MAX_REPORT_FINDINGS, ReportConfig, ReportFinding, ReportParseError, ReportSummary, ReportThreshold,
)
from factonio.registries import STACK_PACK_ID_RE, Registry, validate_report_config, validate_report_parser


def _reject_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name}")


class FakeJsonParser:
    """``{"version": 1, "bad": [str, ...], "good": number}``: one finding per ``bad`` entry, a ``good_score``."""

    id = "fake_json"
    suffixes: tuple[str, ...] = (".fake.json", ".fk.json")
    hook_kinds: tuple[str, ...] = ("custom", "static_check")
    max_bytes = 4096
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("max_bad_count", "bad_count", "max", 0),
        ReportThreshold("min_good_score", "good_score", "min", 80),
        ReportThreshold("max_size", "size", "max"),
    )

    def parse(self, data: bytes) -> ReportSummary:
        if not isinstance(data, bytes) or len(data) > self.max_bytes:
            raise ReportParseError(f"report must be at most {self.max_bytes} bytes")
        try:
            return self._summary(json.loads(data, parse_constant=_reject_constant), len(data))
        except ValueError as exc:
            raise ReportParseError(f"invalid fake report: {exc}") from exc

    def _summary(self, doc: Any, size: int) -> ReportSummary:
        if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("bad"), list):
            raise ValueError("needs version 1 and a bad list")
        bad = [str(b) for b in doc["bad"]]
        findings = tuple(ReportFinding("fake/bad", "error", b[:80], "src/x.py", 1) for b in bad[:MAX_REPORT_FINDINGS])
        return ReportSummary(self.id, {"bad_count": len(bad), "good_score": doc.get("good"), "size": size}, findings,
                             len(bad))


class NanTolerantParser(FakeJsonParser):
    """A defective parser: ``json.loads`` without ``parse_constant`` lets ``NaN`` through an ignored key."""

    def parse(self, data: bytes) -> ReportSummary:
        if not isinstance(data, bytes) or len(data) > self.max_bytes:
            raise ReportParseError("too large")
        try:
            return self._summary(json.loads(data), len(data))
        except ValueError as exc:
            raise ReportParseError(str(exc)) from exc


def install_parsers(test: unittest.TestCase, *parsers: Any) -> None:
    """Patch a fresh `registries.REPORT_PARSER_REGISTRY` holding only ``parsers`` for the duration of ``test``."""
    registry: Registry[Any] = Registry("report_parser", id_re=STACK_PACK_ID_RE)
    for parser in parsers:
        registry.register(parser.id, parser)
    patcher = mock.patch.object(registries, "REPORT_PARSER_REGISTRY", registry)
    patcher.start()
    test.addCleanup(patcher.stop)


VALID_FAKE_REPORTS = (
    b'{"version": 1, "bad": [], "good": 90}',
    b'{"version": 1, "bad": ["a", "b"], "good": 0, "extra": {"ignored": [true, null]}}\n',
    json.dumps({"version": 1, "bad": [f"b{i}" for i in range(25)], "good": 100.0}).encode(),
)


class TestFakeReportParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "fake_json"
    valid_reports = VALID_FAKE_REPORTS
    malformed_reports = (b'{"version": 2, "bad": [], "good": 1}', b'{"version": 1, "bad": {}, "good": 1}',
                         b'{"version": 1, "bad": [], "good": -1}', b'{"version": 1, "bad": [], "good": 1e400}',
                         b'{"version": 1, "bad": [], "good": true}')

    def setUp(self) -> None:
        install_parsers(self, FakeJsonParser())

    def test_fake_metrics_and_capped_findings(self) -> None:
        summary = FakeJsonParser().parse(VALID_FAKE_REPORTS[2])
        self.assertEqual((summary.finding_count, len(summary.findings)), (25, MAX_REPORT_FINDINGS))
        self.assertEqual(dict(summary.metrics), {"bad_count": 25, "good_score": 100.0,
                                                 "size": len(VALID_FAKE_REPORTS[2])})


class TestReportContractCatchesDefects(unittest.TestCase):
    def test_a_parser_accepting_non_finite_numbers_fails_the_contract(self) -> None:
        class Defective(ReportContractTests, unittest.TestCase):
            parser_id = "fake_json"
            valid_reports = VALID_FAKE_REPORTS

            def setUp(self) -> None:
                install_parsers(self, NanTolerantParser())

        result = unittest.TestResult()
        Defective("test_valid_reports_parse_into_immutable_deterministic_summaries").run(result)
        self.assertEqual((result.failures, result.errors), ([], []))
        Defective("test_malformed_and_non_finite_input_fails_closed").run(result)
        self.assertEqual(len(result.failures), len(VALID_FAKE_REPORTS) * 3, result.errors)


def _parser(**overrides: Any) -> Any:
    parser = FakeJsonParser()
    for name, value in overrides.items():
        setattr(parser, name, value)
    return parser


class TestValidateReportParser(unittest.TestCase):
    def test_well_formed_parser_metadata_passes_unchanged(self) -> None:
        parser = FakeJsonParser()
        self.assertIs(validate_report_parser(parser), parser)
        score = ReportThreshold("min_x_score", "x_score", "min", 100)
        self.assertEqual(validate_report_parser(_parser(thresholds=(score,), hook_kinds=("mutation",))).id, "fake_json")

    def test_malformed_parser_metadata_fails_closed(self) -> None:
        bad_score = ReportThreshold("min_x_score", "x_score", "min", 100.5)
        bad_percent = ReportThreshold("max_cover_percent", "cover_percent", "max", 101)
        dup = ReportThreshold("max_bad_count", "bad_count", "max", 1)
        cases: tuple[dict[str, Any], ...] = (
            {"id": "Fake"}, {"id": "1fake"}, {"id": 1}, {"id": "f" * 33},
            {"suffixes": ()}, {"suffixes": ("json",)}, {"suffixes": (".JSON",)}, {"suffixes": (".a", ".a")},
            {"suffixes": [".json"]}, {"suffixes": (".a/b",)},
            {"hook_kinds": ()}, {"hook_kinds": ("nope",)}, {"hook_kinds": ["custom"]},
            {"hook_kinds": ("custom", "custom")}, {"hook_kinds": (["custom"],)},
            {"max_bytes": 0}, {"max_bytes": -1}, {"max_bytes": True}, {"max_bytes": 1.5}, {"max_bytes": None},
            {"thresholds": list(FakeJsonParser.thresholds)}, {"thresholds": ("max_bad_count",)},
            {"thresholds": (*FakeJsonParser.thresholds, dup)}, {"thresholds": (bad_score,)},
            {"thresholds": (bad_percent,)},
        )
        for overrides in cases:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                validate_report_parser(_parser(**overrides))
        for not_a_parser in (None, object(), "fake_json"):
            with self.subTest(parser=not_a_parser), self.assertRaisesRegex(ValueError, "must implement"):
                validate_report_parser(not_a_parser)


class TestValidateReportConfig(unittest.TestCase):
    def setUp(self) -> None:
        install_parsers(self, FakeJsonParser())

    def test_defaults_fill_and_explicit_values_override_or_unbound(self) -> None:
        config = validate_report_config({"parser": "fake_json", "path": "out/r.fk.json"}, hook_kind="static_check")
        self.assertEqual(config, ReportConfig("fake_json", "out/r.fk.json",
                                              {"max_bad_count": 0.0, "min_good_score": 80.0, "max_size": None}))
        raw = {"parser": "fake_json", "path": "r.fake.json",
               "thresholds": {"max_bad_count": 3, "min_good_score": None, "max_size": 10.5}}
        config = validate_report_config(raw, hook_kind="custom")
        self.assertEqual(list(config.to_dict()["thresholds"].items()),
                         [("max_bad_count", 3.0), ("max_size", 10.5), ("min_good_score", None)])
        self.assertIs(type(config.thresholds["max_bad_count"]), float)
        self.assertEqual(validate_report_config({**raw, "thresholds": {"min_good_score": 100}}, hook_kind="custom")
                         .thresholds["min_good_score"], 100.0)
        self.assertEqual(raw["thresholds"], {"max_bad_count": 3, "min_good_score": None, "max_size": 10.5})

    def test_invalid_configs_fail_closed(self) -> None:
        ok = {"parser": "fake_json", "path": "r.fake.json"}
        paths = (None, "", "/r.fake.json", "a/../r.fake.json", "./r.fake.json", "a//r.fake.json", "r.fake.json/",
                 "*.fake.json", "a\\r.fake.json", "a r.fake.json", ".git/r.fake.json", ".factonio/r.fake.json",
                 "sub/.factonio/r.fake.json", "holdout/r.fake.json", "r.json", "r.fake.json.bak", 1)
        thresholds = (None, [], "x", {"max_unknown": 1}, {1: 2}, {"max_bad_count": -1}, {"max_bad_count": True},
                      {"max_bad_count": float("nan")}, {"max_bad_count": float("inf")}, {"max_bad_count": "1"},
                      {"max_bad_count": 10**400}, {"min_good_score": 100.5})
        cases: tuple[Any, ...] = (
            None, [], "fake_json", {}, {"parser": "fake_json"}, {"path": "r.fake.json"}, {**ok, "extra": 1},
            {**ok, "parser": "sarif"}, {**ok, "parser": 1}, {**ok, "parser": None},
            *({**ok, "path": p} for p in paths), *({**ok, "thresholds": t} for t in thresholds),
        )
        for raw in cases:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_report_config(raw, hook_kind="custom")
        for kind in ("mutation", "formal_spec", "", None):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "supports only custom, static_check"):
                validate_report_config(ok, hook_kind=kind)

    def test_an_invalid_registered_parser_or_an_empty_registry_fails_closed(self) -> None:
        install_parsers(self, _parser(thresholds=()))
        with self.assertRaisesRegex(ValueError, "^report.thresholds must be a mapping with keys among none$"):
            validate_report_config({"parser": "fake_json", "path": "r.fake.json", "thresholds": {"max_x": 1}},
                                   hook_kind="custom")
        install_parsers(self, _parser(max_bytes=0))
        with self.assertRaisesRegex(ValueError, "max_bytes"):
            validate_report_config({"parser": "fake_json", "path": "r.fake.json"}, hook_kind="custom")
        install_parsers(self)
        with self.assertRaisesRegex(RuntimeError, "no report_parser adapter is registered"):
            validate_report_config({"parser": "fake_json", "path": "r.fake.json"}, hook_kind="custom")


if __name__ == "__main__":
    unittest.main()
