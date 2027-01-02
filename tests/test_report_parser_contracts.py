"""Report Parser conformance suite: the shared `tests/contracts/report_contract.py` contract self-tested against an
in-test fake JSON parser (and shown to catch a parser that accepts non-finite numbers), plus the fail-closed rules of
`registries.validate_report_parser` / `registries.validate_report_config`. Built-in parsers join as further
`ReportContractTests` subclasses."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock
from xml.sax.saxutils import quoteattr

from tests._env import PLUGIN_ROOT
from tests.contracts.report_contract import ReportContractTests

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import registries
from factonio.foundation.ports import (
    MAX_REPORT_FINDINGS, EventPresence, QuarantinedTest, ReportConfig, ReportFinding, ReportParseError, ReportSummary,
    ReportThreshold, RequiredEvent,
)
from factonio.foundation.registries import STACK_PACK_ID_RE, Registry, validate_report_config, validate_report_parser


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

    def test_an_opt_in_threshold_is_canonical_only_when_set_to_a_number(self) -> None:
        warn = ReportThreshold("max_warn_count", "warn_count", "max", opt_in=True)
        install_parsers(self, _parser(thresholds=(*FakeJsonParser.thresholds, warn)))
        ok = {"parser": "fake_json", "path": "r.fake.json"}
        plain = {"max_bad_count": 0.0, "min_good_score": 80.0, "max_size": None}
        for thresholds in ({}, {"max_warn_count": None}):
            with self.subTest(thresholds=thresholds):
                config = validate_report_config({**ok, "thresholds": thresholds}, hook_kind="custom")
                self.assertEqual(config.to_dict(), {**ok, "thresholds": plain})
        for bound in (0, 2.5):
            with self.subTest(bound=bound):
                config = validate_report_config({**ok, "thresholds": {"max_warn_count": bound}}, hook_kind="custom")
                self.assertEqual(config.thresholds, {**plain, "max_warn_count": float(bound)})
        for bad in (-1, True, "1", float("nan")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "report.thresholds.max_warn_count"):
                validate_report_config({**ok, "thresholds": {"max_warn_count": bad}}, hook_kind="custom")

    def test_an_opt_in_threshold_is_a_boolean_without_a_default(self) -> None:
        self.assertIs(ReportThreshold("max_x", "x", "max").opt_in, False)
        self.assertIs(ReportThreshold("max_x", "x", "max", None, True).opt_in, True)
        with self.assertRaisesRegex(ValueError, "^report threshold max_x opt_in requires a null default$"):
            ReportThreshold("max_x", "x", "max", 0, opt_in=True)
        for flag in (1, 0, "true", None):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError,
                                                                 "^report threshold max_x opt_in must be a boolean$"):
                ReportThreshold("max_x", "x", "max", opt_in=flag)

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


def _dump(doc: Any) -> bytes:
    return json.dumps(doc).encode()


def sarif(*results: Any, rules: Any = None, **extra: Any) -> bytes:
    run: dict[str, Any] = {"tool": {"driver": {"name": "t", **({} if rules is None else {"rules": rules})}},
                           "results": list(results)}
    return _dump({"version": "2.1.0", "runs": [run], **extra})


def mutation(*statuses: str, **extra: Any) -> bytes:
    mutants = [{"id": str(i), "mutatorName": "M", "status": s, "location": {"start": {"line": i + 1, "column": 1}}}
               for i, s in enumerate(statuses)]
    return _dump({"schemaVersion": "2", "thresholds": {"high": 80, "low": 60}, "files": {"src/a.ts": {
        "language": "typescript", "source": "x", "mutants": mutants}}, **extra})


def fn(name: str, crap: float, line: int = 1, path: str = "core.py") -> dict[str, Any]:
    return {"path": path, "function": name, "line": line, "complexity": 2, "coverage": 0.5, "crap": crap}


def health(checked: Any = (), violations: Any = (), exempt: Any = (), errors: Any = (),
           dry: Any = None, **extra: Any) -> bytes:
    return _dump({"base": "origin/main", "files": ["core.py"], "checked": list(checked),
                  "violations": list(violations), "exempt": list(exempt), "errors": list(errors),
                  "dry": {"ran": False, "ok": True, "files": 0} if dry is None else dry, "ok": True, **extra})


def _attrs(attrs: dict[str, Any]) -> str:
    return "".join(f" {k}={quoteattr(str(v), {chr(10): '&#10;', chr(13): '&#13;'})}" for k, v in attrs.items())


def case(name: str = "t", outcome: str = "", message: Any = None, **attrs: Any) -> str:
    """A ``<testcase>``; ``outcome`` (``failure`` / ``error`` / ``skipped``) adds that child element."""
    child = f"<{outcome}{_attrs({} if message is None else {'message': message})}/>" if outcome else ""
    return f"<testcase{_attrs({'name': name, **attrs})}>{child}</testcase>"


def junit(*cases: str, root: str = "testsuite", prolog: str = "") -> bytes:
    return f'{prolog}<{root} tests="999" failures="0">{"".join(cases)}</{root}>'.encode()


def _parse(parser_id: str, data: bytes) -> ReportSummary:
    return registries.REPORT_PARSER_REGISTRY.get(parser_id).parse(data)


def _metrics(parser_id: str, data: bytes) -> dict[str, Any]:
    return dict(_parse(parser_id, data).metrics)


class TestSarifParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "sarif"
    valid_reports = (sarif(), sarif({"ruleId": "R", "level": "error", "message": {"text": "x"}}),
                     _dump({"version": "2.1.0", "runs": []}))
    malformed_reports = (
        _dump({"version": "2.0.0", "runs": []}), _dump({"version": 2.1, "runs": []}), _dump({"runs": []}),
        _dump({"version": "2.1.0"}), _dump({"version": "2.1.0", "runs": {}}), _dump({"version": "2.1.0", "runs": [1]}),
        _dump({"version": "2.1.0", "runs": [{}]}), _dump({"version": "2.1.0", "runs": [{"results": None}]}),
        sarif(1), sarif({"level": "fatal"}), sarif({"level": 1}), sarif({"kind": 1}),
        sarif({"suppressions": {}}), sarif({"suppressions": [1]}), sarif({"suppressions": [{"status": "maybe"}]}),
        sarif({"ruleIndex": 0}), sarif({"ruleIndex": 1}, rules=[{"id": "R"}]), sarif({"ruleIndex": -2}),
        sarif({"ruleIndex": True}, rules=[{"id": "R"}]), sarif({"rule": {"index": "0"}}), sarif({"ruleIndex": 0},
                                                                                              rules=[1]),
        sarif({"ruleIndex": 0}, rules=[{"defaultConfiguration": {"level": "fatal"}}]),
        sarif({"ruleId": "R"}, rules=[{"id": "R", "defaultConfiguration": []}]), sarif({"ruleId": "R"}, rules={}),
        sarif({"level": "error", "locations": [{"physicalLocation": {"region": {"startLine": 0}}}]}),
        sarif({"level": "error", "locations": [1]}), sarif({"level": "error", "message": "x"}),
    )


class TestSarifParserMetrics(unittest.TestCase):
    def test_levels_kinds_and_suppressions_bucket_every_result_once(self) -> None:
        results = (
            {"level": "error"}, {"level": "warning"}, {"level": "note"}, {"level": "none"}, {},
            {"kind": "pass", "level": "error"}, {"kind": "informational"}, {"kind": "fail", "level": "note"},
            {"suppressions": [{"kind": "inSource"}], "level": "error"},
            {"suppressions": [{"status": "accepted"}], "kind": "pass"},
            {"suppressions": [{"status": "rejected"}, {"status": "underReview"}], "level": "error"},
            {"suppressions": [], "level": "error"}, {"suppressions": [{"status": "rejected"}, {}]},
        )
        summary = _parse("sarif", sarif(*results))
        self.assertEqual(dict(summary.metrics), {"error_count": 3, "warning_count": 2, "note_count": 2,
                                                 "none_count": 3, "suppressed_count": 3, "total_count": 13})
        self.assertEqual(summary.finding_count, 7)
        self.assertEqual([f.level for f in summary.findings], ["error", "warning", "note", "warning", "note",
                                                               "error", "error"])

    def test_suppressed_results_still_reject_an_unknown_level(self) -> None:
        with self.assertRaises(ReportParseError):
            _parse("sarif", sarif({"suppressions": [{}], "level": "fatal"}))

    def test_rule_default_level_via_rule_index_rule_reference_and_rule_id(self) -> None:
        rules = [{"id": "E", "defaultConfiguration": {"level": "error"}}, {"id": "N", "defaultConfiguration":
                                                                           {"level": "note"}},
                 {"id": "D"}, {"id": "C", "defaultConfiguration": {"enabled": True}}]
        results = ({"ruleIndex": 0}, {"rule": {"index": 1}}, {"ruleId": "N"}, {"ruleId": "E", "ruleIndex": 1},
                   {"ruleIndex": 2}, {"ruleIndex": 3}, {"ruleId": "missing"}, {"ruleIndex": -1, "ruleId": "E"},
                   {"ruleIndex": 1, "level": "error"}, {"ruleIndex": 0, "kind": "pass"})
        self.assertEqual(_metrics("sarif", sarif(*results, rules=rules)),
                         {"error_count": 3, "warning_count": 3, "note_count": 3, "none_count": 1,
                          "suppressed_count": 0, "total_count": 10})
        self.assertEqual(_metrics("sarif", sarif({"ruleId": "E"}))["warning_count"], 1)

    def test_every_run_is_counted_and_unknown_keys_are_ignored(self) -> None:
        doc = {"version": "2.1.0", "$schema": "x", "runs": [{"results": [{"level": "error"}], "extra": [1]},
                                                             {"results": [{"level": "error", "x": {}}]}]}
        self.assertEqual(_metrics("sarif", _dump(doc))["error_count"], 2)

    def test_findings_carry_rule_level_message_and_first_location(self) -> None:
        location = {"physicalLocation": {"artifactLocation": {"uri": "src/a.py"}, "region": {"startLine": 7}}}
        result = {"ruleId": "R1", "level": "error", "message": {"text": "bad\r\nthing"},
                  "locations": [location, {"physicalLocation": {"artifactLocation": {"uri": "b.py"}}}]}
        bare = {"rule": {"id": "R2"}, "level": "note", "locations": []}
        summary = _parse("sarif", sarif(result, bare))
        self.assertEqual(summary.findings, (ReportFinding("R1", "error", "bad thing", "src/a.py", 7),
                                            ReportFinding("R2", "note", "", None, None)))


class TestKnownFieldsAreCheckedOnEveryPath(unittest.TestCase):
    """A malformed known field fails closed whatever the item's level, suppression, kind, status or finding rank."""

    def test_sarif_rejects_malformed_fields_on_every_classification_path(self) -> None:
        paths = ({}, {"level": "warning"}, {"level": "none"}, {"kind": "pass"}, {"suppressions": [{}]},
                 {"kind": "pass", "level": "error", "suppressions": [{"status": "accepted"}]})
        bad_fields = ({"ruleIndex": True}, {"ruleIndex": 99}, {"ruleIndex": -2}, {"rule": {"index": 99}},
                      {"ruleIndex": 0, "rule": {"index": 99}}, {"kind": 123}, {"message": "wrong type"},
                      {"message": {"text": 1}}, {"locations": {}}, {"locations": [1]}, {"ruleId": 1},
                      {"rule": {"id": 1}}, {"suppressions": [{"status": "maybe"}]},
                      {"locations": [{}, {"physicalLocation": {"region": {"startLine": 0}}}]})
        capped = [{"level": "warning"}] * MAX_REPORT_FINDINGS
        for path in paths:
            for bad in bad_fields:
                for prefix in ([], capped):
                    with self.subTest(path=path, bad=bad, capped=bool(prefix)), self.assertRaises(ReportParseError):
                        _parse("sarif", sarif(*prefix, {**path, **bad}, rules=[{"id": "R"}]))
        for bad in ({"ruleIndex": 0}, {"rule": {"index": 0}}):
            with self.subTest(bad=bad, rules=None), self.assertRaises(ReportParseError):
                _parse("sarif", sarif({**bad, "level": "warning"}))
        with self.assertRaises(ReportParseError):
            _parse("sarif", sarif({"ruleIndex": 0, "level": "error"},
                                  rules=[{"defaultConfiguration": {"level": "fatal"}}]))

    def test_sarif_checks_every_rule_suppression_and_location_whatever_a_result_references(self) -> None:
        fatal = {"id": "F", "defaultConfiguration": {"level": "fatal"}}
        cases = (
            sarif({"ruleIndex": 0}, rules=[{"id": None, "defaultConfiguration": {"level": "error"}}]),
            sarif({"ruleId": "R"}, rules=[{"id": "R", "defaultConfiguration": {"level": "note"}}, fatal]),
            sarif({"ruleId": "R"}, rules=[{"id": "R", "defaultConfiguration": {"level": "note"}}, None]),
            sarif(rules=[fatal]), sarif({"level": "error"}, rules=[{"id": "R"}, 1]),
            sarif({"level": "error"}, rules=[{"id": 1}]), sarif(rules=[{"defaultConfiguration": "error"}]),
            sarif({"level": "error", "suppressions": [{"status": "accepted"}, None]}),
            sarif({"level": "error", "suppressions": [{}, {"status": "maybe"}]}),
            sarif({"level": "error", "locations": [{}, None]}),
            sarif({"level": "error", "locations": [{}, {"physicalLocation": {"artifactLocation": {"uri": 1}}}]}),
        )
        for data in cases:
            with self.subTest(data=data), self.assertRaises(ReportParseError):
                _parse("sarif", data)
        rules = [{"id": "R", "defaultConfiguration": {"level": "note"}, "x": 1}, {"id": "R"}, {"name": "anon"}]
        self.assertEqual(_metrics("sarif", sarif({"ruleId": "R"}, {"ruleIndex": 2}, rules=rules))["note_count"], 1)

    def test_sarif_valid_fields_on_the_same_paths_still_parse(self) -> None:
        good = {"ruleIndex": 0, "rule": {"index": -1, "id": "R"}, "ruleId": "R", "message": {"text": "m"},
                "locations": [{"physicalLocation": {"region": {"startLine": 3}}}, {}]}
        results = ({**good, "level": "none"}, {**good, "kind": "pass"}, {**good, "suppressions": [{}]})
        self.assertEqual(_metrics("sarif", sarif(*results, rules=[{"id": "R"}])),
                         {"error_count": 0, "warning_count": 0, "note_count": 0, "none_count": 2,
                          "suppressed_count": 1, "total_count": 3})

    def test_mutation_v2_rejects_malformed_fields_on_every_mutant(self) -> None:
        bad_fields = ({"mutatorName": 1}, {"location": []}, {"location": {"start": {"line": 0}}},
                      {"location": {"start": {"line": "1"}}})
        survivors = [{"status": "Survived"}] * MAX_REPORT_FINDINGS
        for status in ("Killed", "Timeout", "Ignored", "Survived"):
            for bad in bad_fields:
                for prefix in ([], survivors):
                    mutants = [*prefix, {"status": status, **bad}]
                    with self.subTest(status=status, bad=bad, capped=bool(prefix)), \
                            self.assertRaises(ReportParseError):
                        _parse("mutation_v2", _dump({"schemaVersion": "2", "files": {"a": {"mutants": mutants}}}))

    def test_code_health_rejects_malformed_entries_past_the_finding_cap(self) -> None:
        violations = [fn(f"f{i}", 11.0, i + 1) for i in range(MAX_REPORT_FINDINGS)]
        cases = (health(violations=[*violations, {**fn("g", 11.0), "line": 0}]),
                 health(violations=[*violations, {**fn("g", 11.0), "crap": "x"}]),
                 health(violations=violations, errors=["e", 1]),
                 health(errors=[f"e{i}" for i in range(MAX_REPORT_FINDINGS)] + [None]))
        for data in cases:
            with self.subTest(data=data[-80:]), self.assertRaises(ReportParseError):
                _parse("code_health", data)


class TestExplicitNullIsNotAbsent(unittest.TestCase):
    """An absent known field takes its default; an explicit JSON ``null`` on it is malformed and fails closed."""

    def test_sarif_explicit_null_on_any_known_field_is_rejected(self) -> None:
        located = {"physicalLocation": {"artifactLocation": {"uri": "a"}, "region": {"startLine": 1}}}
        results = (
            {"level": "error", "suppressions": [{"status": None}]}, {"level": None}, {"suppressions": None},
            {"kind": None}, {"ruleIndex": None}, {"rule": None}, {"rule": {"index": None}}, {"rule": {"id": None}},
            {"ruleId": None}, {"message": None}, {"message": {"text": None}}, {"locations": None},
            {"locations": [{"physicalLocation": None}]}, {"locations": [{"physicalLocation": {"artifactLocation": None}}]},
            {"locations": [{"physicalLocation": {"artifactLocation": {"uri": None}}}]},
            {"locations": [{"physicalLocation": {"region": None}}]},
            {"locations": [{"physicalLocation": {"region": {"startLine": None}}}]}, {"locations": [located, None]},
        )
        for result in results:
            with self.subTest(result=result), self.assertRaises(ReportParseError):
                _parse("sarif", sarif(result, rules=[{"id": "R"}]))
        runs = ({"tool": None}, {"tool": {"driver": None}}, {"tool": {"driver": {"rules": None}}})
        rules = ([{"id": None}], [{"id": "R", "defaultConfiguration": None}],
                 [{"id": "R", "defaultConfiguration": {"level": None}}], [None])
        for run in runs:
            with self.subTest(run=run), self.assertRaises(ReportParseError):
                _parse("sarif", _dump({"version": "2.1.0", "runs": [{**run, "results": [{"level": "note"}]}]}))
        for rule_list in rules:
            with self.subTest(rules=rule_list), self.assertRaises(ReportParseError):
                _parse("sarif", sarif({"ruleId": "R"}, {"ruleIndex": 0}, rules=rule_list))

    def test_sarif_null_suppression_status_never_hides_an_error(self) -> None:
        self.assertEqual(_metrics("sarif", sarif({"level": "error", "suppressions": [{}]}))["suppressed_count"], 1)
        with self.assertRaises(ReportParseError):
            _parse("sarif", sarif({"level": "error", "suppressions": [{"status": None}]}))

    def test_mutation_v2_explicit_null_on_any_known_field_is_rejected(self) -> None:
        def doc(mutant: Any = None, files: Any = None, **top: Any) -> bytes:
            mutant = {"status": "Survived", "mutatorName": "M", "location": {"start": {"line": 1}}, **(mutant or {})}
            return _dump({"schemaVersion": "2", "files": {"a": {"mutants": [mutant]}} if files is None else files,
                          **top})
        _parse("mutation_v2", doc())
        cases = (doc({"status": None}), doc({"mutatorName": None}), doc({"location": None}),
                 doc({"location": {"start": None}}), doc({"location": {"start": {"line": None}}}),
                 doc(files={"a": {"mutants": None}}), doc(files={"a": None}), doc(files={"a": {"mutants": [None]}}),
                 _dump({"schemaVersion": "2", "files": None}), doc(schemaVersion=None))
        for data in cases:
            with self.subTest(data=data), self.assertRaises(ReportParseError):
                _parse("mutation_v2", data)

    def test_code_health_explicit_null_on_any_non_nullable_field_is_rejected(self) -> None:
        base = json.loads(health([fn("f", 1.0)], [fn("f", 1.0)], [fn("f", 1.0)], ["e"]))
        cases = [{**base, key: None} for key in ("checked", "violations", "exempt", "errors", "dry")]
        cases += [{**base, "dry": {"ran": None, "ok": True}}, {**base, "dry": {"ran": True, "ok": None}},
                  {**base, "errors": [None]}, *({**base, kind: [None]} for kind in ("checked", "violations", "exempt"))]
        cases += [{**base, kind: [{**fn("f", 1.0), field: None}]} for kind in ("checked", "violations", "exempt")
                  for field in ("path", "function", "line", "crap")]
        for doc in cases:
            with self.subTest(doc=doc), self.assertRaises(ReportParseError):
                _parse("code_health", _dump(doc))
        lineless = {k: v for k, v in fn("f", 1.0).items() if k != "line"}
        self.assertEqual(_metrics("code_health", health([lineless, {**fn("g", 2.0), "coverage": None}]))
                         ["worst_crap"], 2.0)


class TestMutationV2ParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "mutation_v2"
    valid_reports = (mutation("Killed", "Survived"), mutation(), _dump({"schemaVersion": "2.1", "files": {}}))
    malformed_reports = (
        *(_dump({"schemaVersion": v, "files": {}}) for v in ("1", "3", "20", "", 2, None, "2x", "1.2")),
        _dump({"files": {}}), _dump({"schemaVersion": "2"}), _dump({"schemaVersion": "2", "files": []}),
        _dump({"schemaVersion": "2", "files": {"a": []}}), _dump({"schemaVersion": "2", "files": {"a": {}}}),
        _dump({"schemaVersion": "2", "files": {"a": {"mutants": [1]}}}), mutation("killed"), mutation("Unknown"),
        _dump({"schemaVersion": "2", "files": {"a": {"mutants": [{}]}}}),
        _dump({"schemaVersion": "2", "files": {"a": {"mutants": [{"status": "Survived", "location": {
            "start": {"line": 0}}}]}}}),
        _dump({"schemaVersion": "2", "files": {"a": {"mutants": [{"status": "NoCoverage", "mutatorName": 1}]}}}),
    )


class TestMutationV2ParserMetrics(unittest.TestCase):
    def test_every_status_is_counted_and_the_score_recomputed(self) -> None:
        statuses = ("Killed", "Killed", "Timeout", "Survived", "NoCoverage", "CompileError", "RuntimeError",
                    "Ignored", "Pending", "Killed")
        metrics = _metrics("mutation_v2", mutation(*statuses, mutationScore=100.0, ok=True))
        self.assertEqual(metrics, {"killed_count": 3, "survived_count": 1, "timeout_count": 1,
                                   "no_coverage_count": 1, "compile_error_count": 1, "runtime_error_count": 1,
                                   "ignored_count": 1, "pending_count": 1, "mutant_count": 10,
                                   "mutation_score": 100.0 * 4 / 6})

    def test_score_is_null_without_detected_or_surviving_mutants(self) -> None:
        for statuses in ((), ("Ignored", "CompileError", "RuntimeError", "Pending")):
            with self.subTest(statuses=statuses):
                self.assertIsNone(_metrics("mutation_v2", mutation(*statuses))["mutation_score"])
        self.assertEqual(_metrics("mutation_v2", mutation("Timeout"))["mutation_score"], 100.0)
        self.assertEqual(_metrics("mutation_v2", mutation("NoCoverage"))["mutation_score"], 0.0)

    def test_survived_and_no_coverage_mutants_are_findings_across_files(self) -> None:
        doc = {"schemaVersion": "2.0", "files": {
            "a.ts": {"mutants": [{"status": "Survived", "mutatorName": "Eq", "location": {"start": {"line": 4}}},
                                 {"status": "Killed", "mutatorName": "Eq"}]},
            "b.ts": {"mutants": [{"status": "NoCoverage"}]}}}
        summary = _parse("mutation_v2", _dump(doc))
        self.assertEqual(summary.findings, (ReportFinding("Eq", "Survived", "Eq Survived", "a.ts", 4),
                                            ReportFinding("", "NoCoverage", "mutant NoCoverage", "b.ts", None)))
        self.assertEqual(summary.finding_count, 2)


class TestCodeHealthParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "code_health"
    valid_reports = (health(), health([fn("f", 2.0), fn("g", 30.0, 9)], [fn("g", 30.0, 9)], errors=["x.py: boom"]),
                     _dump({k: v for k, v in json.loads(health()).items() if k != "dry"}))
    malformed_reports = (
        _dump({**json.loads(health()), "checked": None}),
        _dump({k: v for k, v in json.loads(health()).items() if k != "errors"}),
        _dump({k: v for k, v in json.loads(health()).items() if k != "exempt"}),
        _dump({k: v for k, v in json.loads(health()).items() if k != "violations"}),
        health(checked=[1]), health(checked=[{**fn("f", 1.0), "crap": -1}]),
        health(checked=[{**fn("f", 1.0), "crap": "3"}]), health(checked=[{**fn("f", 1.0), "crap": True}]),
        health(checked=[{**fn("f", 1.0), "crap": None}]), health(checked=[{**fn("f", 1.0), "path": None}]),
        health(checked=[{**fn("f", 1.0), "line": 0}]), health(violations=[{"function": "f"}]),
        health(exempt=[{"crap": 1}]), health(errors=[1]), _dump({**json.loads(health()), "errors": "boom"}),
        health(dry={"ran": 1, "ok": True}), health(dry={"ran": True, "ok": "no"}), health(dry={"ran": True}),
        health(dry=[]), health(checked=[{**fn("f", 1.0), "crap": 10**400}]),
    )


class TestCodeHealthParserMetrics(unittest.TestCase):
    def test_metrics_come_from_raw_items_not_the_tool_ok(self) -> None:
        checked = [fn("a", 3.0), fn("b", 42.0, 5), fn("c", 12.5, 9), fn("b", 7.0, 5, "other.py")]
        report = health(checked, [fn("c", 12.5, 9)], [fn("b", 42.0, 5)], ["x.py: SyntaxError"], ok=True)
        summary = _parse("code_health", report)
        self.assertEqual(dict(summary.metrics), {"checked_count": 4, "violation_count": 1, "error_count": 1,
                                                 "worst_crap": 12.5, "dry_failed": 0})
        self.assertEqual(summary.findings, (ReportFinding("crap", "error", "c CRAP 12.5", "core.py", 9),
                                            ReportFinding("error", "error", "x.py: SyntaxError")))
        self.assertEqual(summary.finding_count, 2)

    def test_worst_crap_is_zero_when_every_checked_function_is_exempt(self) -> None:
        self.assertEqual(_metrics("code_health", health([fn("b", 42.0)], exempt=[fn("b", 42.0)]))["worst_crap"], 0.0)
        self.assertEqual(_metrics("code_health", health())["worst_crap"], 0.0)

    def test_dry_failed_only_when_the_clone_check_ran_and_failed(self) -> None:
        for ran, ok, failed in ((True, False, 1), (True, True, 0), (False, True, 0), (False, False, 0)):
            with self.subTest(ran=ran, ok=ok):
                dry = {"ran": ran, "ok": ok, "files": 1, "output": "clones"}
                self.assertEqual(_metrics("code_health", health(dry=dry, ok=True))["dry_failed"], failed)

    def test_dry_failed_is_undefined_without_a_dry_key(self) -> None:
        doc = {k: v for k, v in json.loads(health([fn("f", 1.0)])).items() if k != "dry"}
        self.assertEqual(_metrics("code_health", _dump(doc)), {"checked_count": 1, "violation_count": 0,
                                                              "error_count": 0, "worst_crap": 1.0, "dry_failed": None})

    def test_parses_the_real_tool_output(self) -> None:
        report = {"base": None, "files": ["a.py"], "checked": [fn("f", 1.0)], "violations": [], "exempt": [],
                  "errors": [], "dry": {"ran": True, "ok": True, "files": 1, "exit_code": 0, "output": ""},
                  "ok": True}
        self.assertEqual(_metrics("code_health", json.dumps(report, indent=2, sort_keys=True).encode())
                         ["checked_count"], 1)

    def test_parses_output_of_running_the_real_tool(self) -> None:
        """``coverage`` is the only field the tool emits as ``null`` (no coverage report); it is never read."""
        tool = PLUGIN_ROOT / "tools" / "code_health_check.py"
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.py").write_text("def f(x):\n    return 1 if x else 2\n", encoding="utf-8")
            Path(tmp, "cov.json").write_text(json.dumps({"files": {"a.py": {"executed_lines": [1, 2],
                                                                           "missing_lines": []}}}), encoding="utf-8")
            for extra in ([], ["--coverage-json", str(Path(tmp, "cov.json"))]):
                proc = subprocess.run([sys.executable, str(tool), "--root", tmp, "--files", "a.py", "--no-dry",
                                       "--json", *extra], capture_output=True, check=True)
                with self.subTest(coverage=bool(extra)):
                    entry = json.loads(proc.stdout)["checked"][0]
                    self.assertEqual(entry["coverage"] is None, not extra)
                    self.assertEqual(_metrics("code_health", proc.stdout),
                                     {"checked_count": 1, "violation_count": 0, "error_count": 0,
                                      "worst_crap": entry["crap"], "dry_failed": 0})


XXE = ('<!DOCTYPE testsuite [<!ENTITY e SYSTEM "file:///etc/passwd">]>', "&e;")
LAUGHS = '<!DOCTYPE testsuite [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'


class TestJunitParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "junit"
    valid_reports = (
        junit(), junit(case(), case("f", "failure", "boom", classname="a.B", file="a.py", line=3)),
        junit(junit(case(), root="testsuite").decode(), root="testsuites", prolog='<?xml version="1.0"?>\n'),
    )
    malformed_reports = (
        junit(prolog=XXE[0]), junit(prolog=LAUGHS), junit(prolog="<!DOCTYPE testsuite>"),
        junit(f"<testcase name='x'>{XXE[1]}</testcase>", prolog=XXE[0]), b"<testsuite>&e;</testsuite>",
        b'<!DOCTYPE t [<!ENTITY % p SYSTEM "http://127.0.0.1/x">%p;]><testsuite/>',
        junit(prolog='<?xml version="1.0" encoding="factonio-nope"?>'),
        junit(prolog='<?xml version="1.0" encoding="shift_jis"?>'), b"<testsuite>\xff</testsuite>",
        junit(root="testsuitez"), junit(root="Testsuite"), b"<testcase/>", b"<a><testsuite/></a>",
        b'<j:testsuite xmlns:j="urn:x"/>', b"<testsuite><testcase></testsuite>", b"<testsuite/><testsuite/>",
        b"<testsuite>", b'<testsuite a="1" a="2"/>', b"<testsuite>\x1b</testsuite>",
        *(junit(case(line=bad)) for bad in ("0", "-1", "+1", "1.5", " 1", "1 ", "", "x", "0x1", "\u0663", "1e3")),
        junit(case(), case(line="0", outcome="skipped")), junit(case(line="9" * 5000)),
    )


class TestJunitParserMetrics(unittest.TestCase):
    def test_counts_are_recomputed_from_testcases_at_any_depth(self) -> None:
        inner = junit(case("a"), case("b", "skipped"), "<properties><testcase name='deep'/></properties>")
        report = junit(inner.decode(), case("c", "failure"), case("d", "error"), root="testsuites")
        self.assertEqual(_metrics("junit", report), {"tests": 5, "passed": 2, "failures": 1, "errors": 1,
                                                     "skipped": 1})
        self.assertEqual(_metrics("junit", junit()), {"tests": 0, "passed": 0, "failures": 0, "errors": 0,
                                                      "skipped": 0})

    def test_error_beats_failure_beats_skipped_and_only_direct_children_classify(self) -> None:
        cases = ("<testcase name='ef'><failure/><error/><skipped/></testcase>",
                 "<testcase name='fs'><skipped/><failure/><failure/></testcase>",
                 "<testcase name='s'><system-out>x</system-out><skipped/></testcase>",
                 "<testcase name='nested'><system-out><failure/><error/></system-out></testcase>",
                 "<testcase name='p'><system-err/></testcase>")
        summary = _parse("junit", junit(*cases))
        self.assertEqual(dict(summary.metrics), {"tests": 5, "passed": 2, "failures": 1, "errors": 1, "skipped": 1})
        self.assertEqual([(f.rule, f.message) for f in summary.findings], [("error", "ef"), ("failure", "fs")])

    def test_findings_name_the_case_and_the_classifying_message_in_document_order(self) -> None:
        cases = (case("t1", "failure", "boom", classname="pkg.Mod", file="tests/m.py", line="07"),
                 "<testcase name='t2' classname='C'><failure message='first'/><failure message='second'/>"
                 "<error message='err'/></testcase>",
                 "<testcase name='t3'><error message='e'/><failure message='f'/></testcase>",
                 case("t4", "error", classname=""), case("t5", "failure", ""), case("ok", classname="C"),
                 "<testcase name='t6'><error message='a &amp; b &lt;&#65;&gt;'/></testcase>", case("skip", "skipped", "why"))
        summary = _parse("junit", junit(*cases))
        self.assertEqual(summary.findings, (
            ReportFinding("failure", "error", "pkg.Mod.t1: boom", "tests/m.py", 7),
            ReportFinding("error", "error", "C.t2: err"), ReportFinding("error", "error", "t3: e"),
            ReportFinding("error", "error", "t4"), ReportFinding("failure", "error", "t5"),
            ReportFinding("error", "error", "t6: a & b <A>")))
        self.assertEqual(summary.finding_count, 6)
        nameless = _parse("junit", b"<testsuite><testcase classname='C'><failure/></testcase></testsuite>")
        self.assertEqual(nameless.findings, (ReportFinding("failure", "error", "C"),))

    def test_nested_testcase_findings_keep_start_tag_order_under_the_cap(self) -> None:
        nested = junit(f"<testcase name='outer'><failure/>{case('inner', 'error')}</testcase>")
        self.assertEqual([f.message for f in _parse("junit", nested).findings], ["outer", "inner"])
        inners = "".join(case(f"inner{i}", "error") for i in range(20))
        summary = _parse("junit", junit(f"<testcase name='outer'><failure/>{inners}</testcase>"))
        self.assertEqual([f.message for f in summary.findings], ["outer", *(f"inner{i}" for i in range(19))])
        self.assertEqual(summary.finding_count, 21)

    def test_dtds_and_entities_are_rejected_before_any_expansion_or_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp, "secret.txt")
            secret.write_text("factonio-secret", encoding="utf-8")
            xxe = f'<!DOCTYPE testsuite [<!ENTITY e SYSTEM "{secret.as_uri()}">]>'
            cases = (junit("<testcase name='&e;'><failure message='&e;'/></testcase>", prolog=xxe),
                     junit(case(), prolog=LAUGHS), junit(prolog=f'<!DOCTYPE testsuite SYSTEM "{secret.as_uri()}">'),
                     f'<!DOCTYPE t [<!ENTITY % p SYSTEM "{secret.as_uri()}">%p;]><testsuite/>'.encode(),
                     junit(prolog='<!DOCTYPE testsuite [<!ELEMENT testsuite ANY>]>'))
            for data in cases:
                with self.subTest(data=data[:60]), self.assertRaisesRegex(ReportParseError, "DOCTYPE") as ctx:
                    _parse("junit", data)
                self.assertNotIn("factonio-secret", str(ctx.exception))
        with self.assertRaisesRegex(ReportParseError, "not valid XML: ExpatError"):
            _parse("junit", b"<testsuite><testcase name='&e;'/></testsuite>")

    def test_encodings_decode_or_fail_closed(self) -> None:
        body = junit(case("\u00e9", "failure"))
        utf16 = '<?xml version="1.0" encoding="UTF-16"?>'.encode("utf-16") + body.decode().encode("utf-16")[2:]
        latin = b'<?xml version="1.0" encoding="ISO-8859-1"?>' + body.decode().encode("latin-1")
        for data in (body, utf16, latin, b"\xef\xbb\xbf" + body):
            with self.subTest(data=data[:40]):
                self.assertEqual(_parse("junit", data).findings[0].message, "\u00e9")
        for data in (body.decode().encode("latin-1"), junit(prolog='<?xml version="1.0" encoding="utf-7"?>')):
            with self.subTest(data=data[:40]), self.assertRaises(ReportParseError):
                _parse("junit", data)

    def test_line_attribute_is_a_positive_decimal(self) -> None:
        for raw, line in (("1", 1), ("42", 42), ("0012", 12), (None, None)):
            with self.subTest(raw=raw):
                attrs = {} if raw is None else {"line": raw}
                self.assertEqual(_parse("junit", junit(case(outcome="failure", **attrs))).findings[0].line, line)


# Verbatim `coverage json` / `coverage lcov` output of coverage 7.8.0 for a 5-statement module with one missed line.
COVERAGE_PY_SAMPLE = (
    b'{"meta": {"format": 3, "version": "7.8.0", "timestamp": "2026-12-09T18:49:21.241942", "branch_coverage": false, '
    b'"show_contexts": false}, "files": {"m.py": {"executed_lines": [1, 2, 3, 6], "summary": {"covered_lines": 4, '
    b'"num_statements": 5, "percent_covered": 80.0, "percent_covered_display": "80", "missing_lines": 1, '
    b'"excluded_lines": 0}, "missing_lines": [4], "excluded_lines": [], "functions": {"f": {"executed_lines": [2, 3], '
    b'"summary": {"covered_lines": 2, "num_statements": 3, "percent_covered": 66.66666666666667, '
    b'"percent_covered_display": "67", "missing_lines": 1, "excluded_lines": 0}, "missing_lines": [4], '
    b'"excluded_lines": []}}, "classes": {}}}, "totals": {"covered_lines": 4, "num_statements": 5, '
    b'"percent_covered": 80.0, "percent_covered_display": "80", "missing_lines": 1, "excluded_lines": 0}}')
LCOV_SAMPLE = b"SF:m.py\nDA:1,1\nDA:2,1\nDA:3,1\nDA:4,0\nDA:6,1\nLF:5\nLH:4\nFN:1,4,f\nFNDA:1,f\nFNF:1\nFNH:1\nend_of_record"
# The host gate fills the changed-line metrics (`harness.reports.apply_changed_line_coverage`); parsers emit null.
CHANGED_NONE = {"changed_line_coverage": None, "changed_coverable_line_count": None, "changed_covered_line_count": None}
SAMPLE_METRICS = {"file_count": 1, "line_count": 5, "covered_line_count": 4, "line_coverage": 80.0, **CHANGED_NONE}


def lcov(*records: str, prefix: str = "TN:\n") -> bytes:
    """An LCOV tracefile of ``records``, each the body of one ``SF`` block (``"<path>\\n<record lines>"``)."""
    return (prefix + "".join(f"SF:{record}\nend_of_record\n" for record in records)).encode()


def coverage_py(files: Any, fmt: Any = 3, **extra: Any) -> bytes:
    return _dump({"meta": {"format": fmt, "version": "7.8.0"}, "files": files, **extra})


def _line_sets(parser_id: str, data: bytes) -> dict[str, tuple[set[int], set[int]]]:
    coverage = _parse(parser_id, data).line_coverage
    assert coverage is not None
    return {path: (set(lines.covered), set(lines.missed)) for path, lines in coverage.items()}


class TestLcovParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "lcov"
    valid_reports = (
        lcov("src/a.py\nDA:1,1\nDA:2,0\nLF:2\nLH:1"), LCOV_SAMPLE, lcov("a.c\nFN:1,f\nBRDA:1,0,0,-\nDA:1,3,abc=="),
        lcov("x", "x\nDA:4,0", prefix=""), b"\n\nTN:t\r\nSF:C:\\src\\a.c\r\nDA:1,0\r\nend_of_record\r\n",
        lcov("a\nDA:1,18446744073709551615\nDA:2,0000000000000000001\nDA:3,0000000000000000000"),
    )
    malformed_reports = (
        b"DA:1,1\n", b"end_of_record\n", b"LF:1\n" + lcov("a"), lcov("a") + b"end_of_record\n",
        b"SF:a\nSF:b\nend_of_record\n", b"SF:a\nDA:1,1\n", lcov("a") + b"SF:b\n", b"TN:\n", b"\n \n",
        lcov("\nDA:1,1"), lcov(" "), *(lcov(f"a\nDA:{da}") for da in ("0,1", "-1,0", "1,-1", "1,x", "1", "1,1.0",
                                                                     "1,2,3,4", "", "1,1e3")),
        lcov("a\nnonsense"), lcov("a\nda:1,1"), lcov("a\n:1"), lcov("a\nDA 1,1"), lcov("a") + b"end_of_record \n",
        b"SF:a\xff\nend_of_record\n", b"SF:a\x00\nend_of_record\n", b"\xef\xbb\xbfSF:a\nend_of_record\n",
        lcov("a").decode().encode("utf-16"),
    )


class TestLcovParserMetrics(unittest.TestCase):
    def test_real_tool_output_recomputes_metrics_and_ignores_lf_lh(self) -> None:
        self.assertEqual(_metrics("lcov", LCOV_SAMPLE), SAMPLE_METRICS)
        self.assertEqual(_line_sets("lcov", LCOV_SAMPLE), {"m.py": ({1, 2, 3, 6}, {4})})
        lying = lcov("a\nDA:1,0\nDA:2,0\nLF:100\nLH:100")
        self.assertEqual(_metrics("lcov", lying), {"file_count": 1, "line_count": 2, "covered_line_count": 0,
                                                   "line_coverage": 0.0, **CHANGED_NONE})

    def test_duplicate_records_merge_and_any_hit_covers_a_line(self) -> None:
        data = lcov("a.py\nDA:1,0\nDA:2,0\nDA:3,5", "b.py\nDA:1,0", "a.py\nDA:1,2\nDA:2,0\nDA:4,0", "a.py\nDA:4,0")
        self.assertEqual(_line_sets("lcov", data), {"a.py": ({1, 3}, {2, 4}), "b.py": (set(), {1})})
        self.assertEqual(_metrics("lcov", data), {"file_count": 2, "line_count": 5, "covered_line_count": 2,
                                                  "line_coverage": 40.0, **CHANGED_NONE})

    def test_hit_counts_are_unbounded_decimal_integers(self) -> None:
        data = lcov("a\nDA:1,1000000000000000000\nDA:2,18446744073709551615\nDA:3,0000000000000000001\n"
                    "DA:4,0000000000000000000")
        self.assertEqual(_line_sets("lcov", data), {"a": ({1, 2, 3}, {4})})
        self.assertEqual(_metrics("lcov", data), {"file_count": 1, "line_count": 4, "covered_line_count": 3,
                                                  "line_coverage": 75.0, **CHANGED_NONE})

    def test_nothing_instrumented_is_an_undefined_coverage(self) -> None:
        self.assertEqual(_metrics("lcov", lcov("a.py\nFNF:0", "b.py")), {
            "file_count": 2, "line_count": 0, "covered_line_count": 0, "line_coverage": None, **CHANGED_NONE})

    def test_each_malformed_shape_names_its_rule(self) -> None:
        cases = {"outside an SF block": b"TN:\nDA:1,1\n", "nested": b"SF:a\nSF:b\nend_of_record\n",
                 "truncated": b"SF:a\nDA:1,1", "no SF record": b"TN:x\n", "non-empty path": b"SF:\nend_of_record\n",
                 "<positive line>": lcov("a\nDA:0,1"), "TAG:value": lcov("a\nhello"), "UTF-8": b"\xc3(",
                 "NUL": b"SF:\x00\nend_of_record\n"}
        for message, data in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(ReportParseError, message):
                _parse("lcov", data)


class TestCoveragePyParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "coverage_py"
    valid_reports = (
        COVERAGE_PY_SAMPLE, coverage_py({"a.py": {"executed_lines": [], "missing_lines": []}}, fmt=2),
        coverage_py({"a.py": {"executed_lines": [1], "missing_lines": [2], "excluded_lines": "ignored"}},
                    totals=None, extra_unknown=[1]),
    )
    malformed_reports = (
        _dump({"files": {"a": {"executed_lines": [], "missing_lines": []}}}),
        *(coverage_py({"a": {"executed_lines": [], "missing_lines": []}}, fmt=f) for f in (1, 4, 3.0, "3", None, True)),
        _dump({"meta": None, "files": {}}), coverage_py({}), coverage_py([]), coverage_py(None),
        _dump({"meta": {"format": 3}}),
        *(coverage_py({"a": entry}) for entry in (
            None, [], {}, {"executed_lines": [1]}, {"missing_lines": [1]}, {"executed_lines": None, "missing_lines": []},
            {"executed_lines": "1", "missing_lines": []}, {"executed_lines": [0], "missing_lines": []},
            {"executed_lines": [-2], "missing_lines": []}, {"executed_lines": [1.0], "missing_lines": []},
            {"executed_lines": [True], "missing_lines": []}, {"executed_lines": [None], "missing_lines": []},
            {"executed_lines": [1, 2], "missing_lines": [2]})),
        coverage_py({"": {"executed_lines": [], "missing_lines": []}}),
        coverage_py({"a\u0000b": {"executed_lines": [], "missing_lines": []}}),
    )


class TestCoveragePyParserMetrics(unittest.TestCase):
    def test_real_tool_output_recomputes_metrics_and_ignores_summaries(self) -> None:
        self.assertEqual(_metrics("coverage_py", COVERAGE_PY_SAMPLE), SAMPLE_METRICS)
        self.assertEqual(_line_sets("coverage_py", COVERAGE_PY_SAMPLE), {"m.py": ({1, 2, 3, 6}, {4})})
        lying = coverage_py({"a.py": {"executed_lines": [1], "missing_lines": [2, 3], "excluded_lines": [4],
                                      "summary": {"percent_covered": 100}}}, totals={"percent_covered": 100})
        self.assertEqual(_metrics("coverage_py", lying), {"file_count": 1, "line_count": 3, "covered_line_count": 1,
                                                          "line_coverage": 100.0 / 3, **CHANGED_NONE})

    def test_files_sum_and_nothing_instrumented_is_undefined(self) -> None:
        data = coverage_py({"a.py": {"executed_lines": [3, 1, 1], "missing_lines": [2]},
                            "b.py": {"executed_lines": [], "missing_lines": [7]}})
        self.assertEqual(_line_sets("coverage_py", data), {"a.py": ({1, 3}, {2}), "b.py": (set(), {7})})
        self.assertEqual(_metrics("coverage_py", data)["line_coverage"], 50.0)
        empty = coverage_py({"a.py": {"executed_lines": [], "missing_lines": []}})
        self.assertEqual(_metrics("coverage_py", empty), {"file_count": 1, "line_count": 0, "covered_line_count": 0,
                                                          "line_coverage": None, **CHANGED_NONE})

    def test_a_line_both_executed_and_missing_fails_closed(self) -> None:
        with self.assertRaisesRegex(ReportParseError, "both executed and missing"):
            _parse("coverage_py", coverage_py({"a.py": {"executed_lines": [1, 5], "missing_lines": [5]}}))


# Verbatim `gcovr --cobertura-pretty` (gcovr 8.9) and `jacoco report --xml` (JaCoCo 0.8.12) output for a C / Java
# file with one branch half taken (the gcovr source root shortened to /repo, the JaCoCo method counters trimmed).
GCOVR_SAMPLE = b"""<?xml version='1.0' encoding='utf-8'?>
<!DOCTYPE coverage SYSTEM 'https://github.com/cobertura/cobertura/blob/e5eea8679ebce047ec6ccdfdbf6cf2c14b376875/cobertura/src/site/htdocs/xml/coverage-04.dtd'>
<coverage line-rate="0.75" branch-rate="0.5" lines-covered="3" lines-valid="4" branches-covered="1" branches-valid="2" complexity="0.0" timestamp="1796937988" version="gcovr 8.9">
  <sources>
    <source>/repo</source>
  </sources>
  <packages>
    <package name="" line-rate="0.75" branch-rate="0.5" complexity="0.0">
      <classes>
        <class name="m_c" filename="m.c" line-rate="0.75" branch-rate="0.5" complexity="0.0">
          <methods>
            <method name="f" signature="" line-rate="0.6666666666666666" branch-rate="0.5" complexity="0.0">
              <lines>
                <line number="1" hits="1" branch="false"/>
                <line number="2" hits="1" branch="true" condition-coverage="50% (1/2)">
                  <conditions>
                    <condition number="0" type="jump" coverage="50%"/>
                  </conditions>
                </line>
                <line number="3" hits="0" branch="false"/>
              </lines>
            </method>
            <method name="main" signature="" line-rate="1.0" branch-rate="1.0" complexity="0.0">
              <lines>
                <line number="5" hits="1" branch="false"/>
              </lines>
            </method>
          </methods>
          <lines>
            <line number="1" hits="1" branch="false"/>
            <line number="2" hits="1" branch="true" condition-coverage="50% (1/2)">
              <conditions>
                <condition number="0" type="jump" coverage="50%"/>
              </conditions>
            </line>
            <line number="3" hits="0" branch="false"/>
            <line number="5" hits="1" branch="false"/>
          </lines>
        </class>
      </classes>
    </package>
  </packages>
</coverage>
"""
JACOCO_SAMPLE = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" '
    b'"report.dtd"><report name="JaCoCo Coverage Report"><sessioninfo id="dev02-5ca7b714" start="1796938008582" '
    b'dump="1796938008654"/><package name="demo"><class name="demo/M" sourcefilename="M.java"><method name="f" '
    b'desc="(I)I" line="4"><counter type="LINE" missed="1" covered="1"/></method></class><sourcefile name="M.java">'
    b'<line nr="2" mi="3" ci="0" mb="0" cb="0"/><line nr="4" mi="0" ci="4" mb="1" cb="1"/>'
    b'<line nr="5" mi="2" ci="0" mb="0" cb="0"/><line nr="7" mi="6" ci="0" mb="0" cb="0"/>'
    b'<counter type="INSTRUCTION" missed="11" covered="4"/><counter type="BRANCH" missed="1" covered="1"/>'
    b'<counter type="LINE" missed="3" covered="1"/></sourcefile><counter type="LINE" missed="3" covered="1"/>'
    b'</package><counter type="LINE" missed="3" covered="1"/></report>')
JACOCO_METRICS = {"file_count": 1, "line_count": 4, "covered_line_count": 1, "line_coverage": 25.0,
                  "branch_count": 2, "covered_branch_count": 1, "branch_coverage": 50.0}


def cobertura(*classes: str, sources: tuple[str, ...] = (), prolog: str = "", root: str = "coverage") -> bytes:
    """A Cobertura report of ``classes`` (``"<filename>|<number>:<hits>,..."`` or raw XML) below ``sources``."""
    def render(spec: str) -> str:
        if spec.startswith("<"):
            return spec
        filename, _, lines = spec.partition("|")
        body = "".join(f'<line number="{n}" hits="{h}"/>' for n, h in (item.split(":") for item in lines.split(",") if item))
        return f"<class name='c' filename={quoteattr(filename)}><lines>{body}</lines></class>"
    roots = "".join(f"<source>{s}</source>" for s in sources)
    return (f"{prolog}<{root} line-rate='1.0'><sources>{roots}</sources><packages><package name='p'><classes>"
            f"{''.join(map(render, classes))}</classes></package></packages></{root}>").encode()


def jacoco(*body: str, prolog: str = "", root: str = "report") -> bytes:
    return f"{prolog}<{root} name='r'>{''.join(body)}</{root}>".encode()


def jpkg(name: str, *files: str) -> str:
    """A JaCoCo ``<package>`` of ``files`` (``"<name>|<nr>:<mi>:<ci>:<mb>:<cb>,..."``)."""
    def render(spec: str) -> str:
        fname, _, lines = spec.partition("|")
        body = "".join("<line nr='{}' mi='{}' ci='{}' mb='{}' cb='{}'/>".format(*item.split(":"))
                       for item in lines.split(",") if item)
        return f"<sourcefile name={quoteattr(fname)}>{body}</sourcefile>"
    return f"<package name={quoteattr(name)}>{''.join(map(render, files))}</package>"


SECRET_DTDS = ('<!DOCTYPE {root} [<!ENTITY e SYSTEM "{uri}">]>', '<!DOCTYPE {root} [<!ENTITY e "x">]>',
               '<!DOCTYPE {root} [<!ELEMENT {root} ANY>]>', '<!DOCTYPE other SYSTEM "{uri}">',
               '<!DOCTYPE {root} [<!ENTITY % p SYSTEM "{uri}">%p;]>', '<!DOCTYPE {root} [<!NOTATION n SYSTEM "x">]>',
               '<!DOCTYPE {root} [<!ENTITY u SYSTEM "{uri}" NDATA n>]>')


class TestCoberturaParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "cobertura"
    valid_reports = (
        GCOVR_SAMPLE, cobertura("a.py|1:1,2:0"), cobertura("a.py|1:0", "b.py|", sources=("/r", "/s")),
        cobertura("a.py|1:18446744073709551615", sources=(".",), prolog='<!DOCTYPE coverage SYSTEM "x.dtd">'),
        cobertura("<class filename='a.py'/>", prolog='<?xml version="1.0"?><!DOCTYPE coverage>'),
    )
    malformed_reports = (
        cobertura(), cobertura("a.py|1:1", root="report"), cobertura("a.py|1:1", root="Coverage"),
        b"<coverage><class filename='a'/></coverage><coverage/>", b"<coverage><class filename='a'></coverage>",
        cobertura("<class filename=''/>"), cobertura("<class/>"), cobertura("<class filename=' '/>"),
        cobertura("<class filename='a'><class filename='b'/></class>"),
        cobertura("a|1:1", "<lines><line number='1' hits='1'/></lines>"),
        *(cobertura(f"a|{line}") for line in ("0:1", "-1:1", "1:-1", "1:x", "x:1", "1.0:1", "1:1.5", " 1:1", "1: 1",
                                              "1:", ":1", f"{'9' * 19}:1", "\u0663:1", "1:+1", "1:1e3")),
        cobertura("<class filename='a'><line hits='1'/></class>"), cobertura("<class filename='a'><line number='1'/>"
                                                                             "</class>"),
        *(cobertura("a|1:1", prolog=dtd.format(root="coverage", uri="file:///etc/passwd")) for dtd in SECRET_DTDS),
        cobertura("<class filename='&e;'/>", prolog='<!DOCTYPE coverage SYSTEM "x.dtd">'),
        cobertura("a|1:1", prolog='<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">'),
        cobertura("a|1:1", prolog='<?xml version="1.0" encoding="utf-7"?>'), b"<coverage>\xff</coverage>",
    )


class TestJacocoParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "jacoco"
    valid_reports = (
        JACOCO_SAMPLE, jacoco(jpkg("", "A.java|1:0:0:0:0")), jacoco("<group name='g'>", jpkg("p", "B.java"), "</group>"),
        jacoco(jpkg("p", "A.java"), prolog='<!DOCTYPE report PUBLIC "-//JACOCO//DTD Report 1.1//EN" "report.dtd">'),
        jacoco(jpkg("p", "A.java|1:1:0:0:0").replace(" mb='0' cb='0'", "")),
    )
    malformed_reports = (
        jacoco(), jacoco(jpkg("p")), jacoco(jpkg("p", "A.java"), root="coverage"), jacoco("<sourcefile name='A'/>"),
        jacoco("<package><sourcefile name='A'/></package>"), jacoco(jpkg("p", "|")), jacoco(jpkg("p", " |")),
        jacoco("<package name='p'><sourcefile name='A'><sourcefile name='B'/></sourcefile></package>"),
        jacoco(jpkg("p", "A.java").replace("</package>", "<package name='q'/></package>")),
        jacoco(jpkg("p", "A.java"), "<line nr='1'/>"),
        jacoco("<package name='p'><sourcefile name='A'><line mi='1'/></sourcefile></package>"),
        *(jacoco(jpkg("p", f"A.java|{line}")) for line in (
            "0:1:0:0:0", "-1:1:0:0:0", "1:-1:0:0:0", "1:1:x:0:0", "1:1:0:1.0:0", "1:1:0:0:+1", "1: 1:0:0:0",
            f"1:{'9' * 19}:0:0:0", "1::0:0:0", "\u0663:1:0:0:0")),
        *(jacoco(jpkg("p", "A.java"), prolog=dtd.format(root="report", uri="file:///etc/passwd")) for dtd in SECRET_DTDS),
        jacoco("<package name='&e;'/>", prolog='<!DOCTYPE report SYSTEM "report.dtd">'),
        jacoco(jpkg("p", "A.java"), prolog="<!DOCTYPE coverage>"),
    )


def _xml_parsers_reject_dtds(test: unittest.TestCase, pid: str, root: str, data: Any) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        secret = Path(tmp, "secret.txt")
        secret.write_text("factonio-secret", encoding="utf-8")
        for dtd in SECRET_DTDS:
            report = data(dtd.format(root=root, uri=secret.as_uri()))
            with test.subTest(dtd=dtd), test.assertRaisesRegex(ReportParseError, "DOCTYPE|entity") as ctx:
                _parse(pid, report)
            test.assertNotIn("factonio-secret", str(ctx.exception))


def _xml_parsers_require_strict_utf8(test: unittest.TestCase, pid: str, data: Any) -> None:
    """``data(prolog, filename)`` parses only as NUL-free strict UTF-8: expat must not switch encodings on a
    declaration."""
    for prolog in ("", '<?xml version="1.0" encoding="utf-8"?>', '\ufeff<?xml version="1.0" encoding="UTF-8"?>'):
        with test.subTest(prolog=prolog):
            test.assertEqual(_parse(pid, data(prolog, "\xe9.c")).metrics["file_count"], 1)
    latin, utf16 = '<?xml version="1.0" encoding="ISO-8859-1"?>', '<?xml version="1.0" encoding="UTF-16"?>'
    for report, message in ((data(latin, "\xe9.c").decode().encode("latin-1"), "is not valid UTF-8$"),
                            (data(utf16, "a.c").decode().encode("utf-16"), "is not valid UTF-8$"),
                            (data(utf16, "a.c").decode().encode("utf-16-le"), "must not contain NUL$"),
                            (data(utf16, "a.c"), "must not declare an encoding other than UTF-8$"),
                            (data(latin, "a.c"), "must not declare an encoding other than UTF-8$")):
        with test.subTest(report=report[:60]), test.assertRaisesRegex(ReportParseError, f"^{pid} report {message}"):
            _parse(pid, report)


class TestCoberturaParserMetrics(unittest.TestCase):
    def test_real_gcovr_output_merges_method_and_class_lines_and_ignores_rates(self) -> None:
        self.assertEqual(_metrics("cobertura", GCOVR_SAMPLE), SAMPLE_METRICS | {"line_count": 4,
                                                                                "covered_line_count": 3,
                                                                                "line_coverage": 75.0})
        self.assertEqual(_line_sets("cobertura", GCOVR_SAMPLE), {"/repo/m.c": ({1, 2, 5}, {3})})

    def test_classes_of_one_file_merge_and_any_hit_covers_a_line(self) -> None:
        data = cobertura("a.py|1:0,2:0,3:5", "b.py|1:0", "a.py|1:2,2:0,4:0", "a.py|4:000", "c.py|")
        self.assertEqual(_line_sets("cobertura", data), {"a.py": ({1, 3}, {2, 4}), "b.py": (set(), {1}),
                                                          "c.py": (set(), set())})
        self.assertEqual(_metrics("cobertura", data), {"file_count": 3, "line_count": 5, "covered_line_count": 2,
                                                       "line_coverage": 40.0, **CHANGED_NONE})
        self.assertEqual(_metrics("cobertura", cobertura("a|"))["line_coverage"], None)

    def test_one_source_root_prefixes_relative_filenames_only(self) -> None:
        data = cobertura("a.c|1:1", "/abs/b.c|1:1", "C:\\w\\c.c|1:1", "\\\\s\\d.c|1:1", "/e/f.c|1:0",
                         sources=(" /repo/ ", "  "))
        self.assertEqual(set(_line_sets("cobertura", data)),
                         {"/repo/a.c", "/abs/b.c", "C:\\w\\c.c", "\\\\s\\d.c", "/e/f.c"})
        self.assertEqual(set(_line_sets("cobertura", cobertura("./a.c|1:1", sources=(".",)))), {"././a.c"})
        self.assertEqual(set(_line_sets("cobertura", cobertura("a.c|1:1", "a.c|2:0"))), {"a.c"})
        nested = b"<coverage><source>/x</source><sources><source>\n/repo\n</source></sources>" \
                 b"<class filename='a'><lines><line number='1' hits='1'/></lines></class></coverage>"
        self.assertEqual(set(_line_sets("cobertura", nested)), {"/repo/a"})

    def test_several_source_roots_keep_metrics_but_no_line_data(self) -> None:
        data = cobertura("a.c|1:1,2:0", "/abs/b.c|1:1", sources=("/r1", "/r2"))
        summary = _parse("cobertura", data)
        self.assertIsNone(summary.line_coverage)
        self.assertEqual(dict(summary.metrics), {"file_count": 2, "line_count": 3, "covered_line_count": 2,
                                                 "line_coverage": 200.0 / 3, **CHANGED_NONE})
        absolute = cobertura("/r1/a.c|1:1", "C:/r2/b.c|1:0", sources=("/r1", "C:/r2"))
        self.assertEqual(set(_line_sets("cobertura", absolute)), {"/r1/a.c", "C:/r2/b.c"})
        from factonio.harness import reports as hr

        with self.assertRaisesRegex(ReportParseError, "no per-file line data"):
            hr.mapped_report_paths(summary, ("/r1",))
        self.assertEqual(hr.mapped_report_paths(_parse("cobertura", GCOVR_SAMPLE), ("/repo",)), {"m.c"})

    def test_repeated_relative_filename_under_several_roots_fails_closed(self) -> None:
        # /r1/a.py and /r2/a.py each covering one of two lines must not merge into 100%.
        with self.assertRaisesRegex(ReportParseError, "^cobertura report has duplicate relative filenames"):
            _parse("cobertura", cobertura("a.py|1:1,2:0", "a.py|1:0,2:1", sources=("/r1", "/r2")))
        for sources in ((), ("/r1",)):
            with self.subTest(sources=sources):
                self.assertEqual(_metrics("cobertura", cobertura("a.py|1:1,2:0", "a.py|2:1", sources=sources))
                                 ["line_coverage"], 100.0)

    def test_expanded_source_paths_share_one_budget(self) -> None:
        from factonio.adapters.reports.cobertura import MAX_EXPANDED_PATH_CHARS

        root = "/" + "r" * (2**20 - 4) + "/"  # 16 keys of len(root) - 1 + 1 + 2 chars fill the 16 MiB budget exactly
        names = [f"f{i:x}" for i in range(16)]
        self.assertEqual(MAX_EXPANDED_PATH_CHARS, 16 * 2**20)
        self.assertEqual(len(_line_sets("cobertura", cobertura(*(f"{n}|1:1" for n in names), sources=(root,)))), 16)
        with self.assertRaisesRegex(ReportParseError, "^cobertura report expands source paths past 16777216"):
            _parse("cobertura", cobertura(*(f"{n}|1:1" for n in [*names[:-1], "f0x"]), sources=(root,)))

    def test_report_must_be_nul_free_strict_utf8(self) -> None:
        _xml_parsers_require_strict_utf8(self, "cobertura", lambda prolog, name: cobertura(f"{name}|1:1", prolog=prolog))

    def test_dtds_and_entities_are_rejected_before_any_expansion_or_fetch(self) -> None:
        _xml_parsers_reject_dtds(self, "cobertura", "coverage", lambda dtd: cobertura("a|1:1", prolog=dtd))
        behind_dtd = '<!DOCTYPE coverage SYSTEM "x">'  # expat drops undeclared attribute entities behind one
        for data in (cobertura("<class filename='a&e;'/>", prolog=behind_dtd), cobertura("a|1&e;0:1", prolog=behind_dtd),
                     cobertura("<class filename='a'>&e;</class>", prolog=behind_dtd)):
            with self.subTest(data=data[-60:]), self.assertRaisesRegex(ReportParseError, "entity"):
                _parse("cobertura", data)
        amp = "<class filename='a&amp;&#98;&#x63;&lt;'><lines><line number='1' hits='1'/></lines></class>"
        self.assertEqual(set(_line_sets("cobertura", cobertura(amp, prolog=behind_dtd))), {"a&bc<"})
        with self.assertRaisesRegex(ReportParseError, "not valid XML: ExpatError"):
            _parse("cobertura", cobertura("<class filename='&e;'/>"))

    def test_each_malformed_shape_names_its_rule(self) -> None:
        cases = {"root must be coverage": cobertura("a|1:1", root="report"), "has no class": cobertura(),
                 "must not nest": cobertura("<class filename='a'><class filename='b'/></class>"),
                 "line outside a class": cobertura("<lines><line number='1' hits='1'/></lines>"),
                 "positive number": cobertura("a|0:1"), "non-empty path": cobertura("<class/>"),
                 "must be bytes": "<coverage/>", "exceeds": b" " * (16 * 1024 * 1024 + 1)}
        for message, data in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(ReportParseError, message):
                _parse("cobertura", data)  # type: ignore[arg-type]  # fail-closed probe of a str report


class TestJacocoParserMetrics(unittest.TestCase):
    def test_real_jacoco_output_recomputes_line_and_branch_coverage_ignoring_counters(self) -> None:
        summary = _parse("jacoco", JACOCO_SAMPLE)
        self.assertEqual((dict(summary.metrics), summary.line_coverage), (JACOCO_METRICS, None))
        self.assertEqual(_metrics("jacoco", jacoco(jpkg("p", "A.java|1:0:0:0:0"))), {
            "file_count": 1, "line_count": 0, "covered_line_count": 0, "line_coverage": None, "branch_count": 0,
            "covered_branch_count": 0, "branch_coverage": None})

    def test_nested_groups_merge_repeated_lines_once(self) -> None:
        dup = jpkg("p", "A.java|1:2:0:2:0,2:1:0:0:0")
        data = jacoco("<group name='g1'><group name='g2'>", jpkg("p", "A.java|1:0:2:1:1,3:0:0:0:0"), "</group>",
                      dup, "</group>", "<group name='g3'>", jpkg("q", "A.java|1:1:0:0:0"), dup, "</group>",
                      jpkg("", "B.java|9:0:1:0:4,9:1:0:2:2"))
        self.assertEqual(_metrics("jacoco", data), {
            "file_count": 3, "line_count": 4, "covered_line_count": 2, "line_coverage": 50.0, "branch_count": 6,
            "covered_branch_count": 5, "branch_coverage": 500.0 / 6})

    def test_branch_coverage_threshold_gates(self) -> None:
        from factonio.harness import evaluate_report

        config = validate_report_config({"parser": "jacoco", "path": "target/site/jacoco/jacoco.xml",
                                         "thresholds": {"min_branch_coverage": 60, "min_line_coverage": 20}},
                                        hook_kind="code_health")
        self.assertEqual(evaluate_report(config, _parse("jacoco", JACOCO_SAMPLE))["violations"],
                         ["branch_coverage 50 is below min_branch_coverage 60"])
        with self.assertRaisesRegex(ValueError, "keys among min_line_coverage, min_branch_coverage$"):
            validate_report_config({"parser": "jacoco", "path": "j.xml", "thresholds": {
                "min_changed_line_coverage": 80}}, hook_kind="custom")

    def test_report_must_be_nul_free_strict_utf8(self) -> None:
        _xml_parsers_require_strict_utf8(self, "jacoco", lambda prolog, name: jacoco(jpkg("p", name), prolog=prolog))

    def test_dtds_and_entities_are_rejected_before_any_expansion_or_fetch(self) -> None:
        _xml_parsers_reject_dtds(self, "jacoco", "report", lambda dtd: jacoco(jpkg("p", "A.java"), prolog=dtd))

    def test_each_malformed_shape_names_its_rule(self) -> None:
        cases = {"root must be report": jacoco(root="coverage"), "has no sourcefile": jacoco(jpkg("p")),
                 "package needs a name": jacoco("<package/>"),
                 "must not nest in another package": jacoco("<package name='a'><package name='b'/></package>"),
                 "directly in a package": jacoco("<sourcefile name='A'/>"),
                 "line outside a sourcefile": jacoco("<package name='p'><line nr='1'/></package>"),
                 "nr must be a positive integer": jacoco(jpkg("p", "A|0:0:0:0:0")),
                 "line cb must be a non-negative integer": jacoco(jpkg("p", "A|1:0:0:0:-1")),
                 "non-empty path": jacoco(jpkg("p", " |"))}
        for message, data in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(ReportParseError, message):
                _parse("jacoco", data)


def flag(key: str = "f", status: str = "active", **fields: Any) -> dict[str, Any]:
    """A clean flag_audit flag (owned, defaulted, tested both ways) with ``fields`` overriding."""
    return {"key": key, "status": status, "owner": "team", "has_default": True, "tested_on": True, "tested_off": True,
            **fields}


def flag_audit(flags: Any = (), undeclared: Any = (), **extra: Any) -> bytes:
    return _dump({"schema_version": 1, "flags": list(flags), "undeclared_references": list(undeclared), **extra})


FLAG_ZERO = {"flag_count": 0, "undeclared": 0, "stale": 0, "missing_owner": 0, "missing_default": 0,
             "untested_branches": 0, "dynamic": 0, "unreferenced": 0}


class TestFlagAuditParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "flag_audit"
    valid_reports = (
        flag_audit(), flag_audit([flag()]),
        flag_audit([flag("a", expires_at="2026-12-31", references_count=0), flag("b", "stale", owner=" ")],
                   [{"key": "x", "file": "a.py", "line": 3}, {"key": "y", "file": "b.go"}], as_of="2026-12-10",
                   tool={"totals": "ignored"}),
        _dump({"schema_version": 1, "flags": [{"key": "k", "status": "permanent"}], "undeclared_references": []}),
        flag_audit(dynamic_references=[]),
        flag_audit(dynamic_references=[{"file": "a.py"}, {"file": "b.ts", "line": 2, "expression": "", "col": 1}]),
    )
    malformed_reports = (
        *(flag_audit(schema_version=v) for v in (0, 2, 1.0, "1", True, None)),
        _dump({"flags": [], "undeclared_references": []}),
        _dump({"schema_version": 1, "undeclared_references": []}), _dump({"schema_version": 1, "flags": []}),
        _dump({"schema_version": 1, "flags": None, "undeclared_references": []}),
        _dump({"schema_version": 1, "flags": {}, "undeclared_references": []}),
        _dump({"schema_version": 1, "flags": [], "undeclared_references": None}),
        flag_audit([1]), flag_audit([{"status": "active"}]), flag_audit([flag(" ")]), flag_audit([flag("")]),
        flag_audit([flag(1)]), flag_audit([flag("a\u0000b")]), flag_audit([flag(status="retired")]),
        flag_audit([{"key": "k"}]), flag_audit([flag(status=None)]), flag_audit([flag(), flag()]),
        *(flag_audit([flag(**{field: None})]) for field in (
            "owner", "expires_at", "references_count", "has_default", "tested_on", "tested_off")),
        flag_audit([flag(owner=1)]), flag_audit([flag(owner="a\u0000")]),
        *(flag_audit([flag(references_count=v)]) for v in (-1, 1.0, "2", True)),
        *(flag_audit([flag(**{field: v})]) for field in ("has_default", "tested_on", "tested_off") for v in (1, "true")),
        flag_audit([flag(expires_at="2026-12-31")]), flag_audit([flag(expires_at="2026-12-31")], as_of=None),
        *(flag_audit([flag(expires_at=d)], as_of="2026-12-10") for d in (
            "2026-02-30", "20261231", "2026-1-01", "2026-12-31T00:00", " 2026-12-31", "2026-12-31\n", 20261231,
            "\u0662\u0660\u0662\u0666-12-31")),
        flag_audit(as_of="2026-13-01"), flag_audit(as_of=None), flag_audit(as_of=""),
        flag_audit(undeclared=[1]), flag_audit(undeclared=[{"file": "a.py"}]), flag_audit(undeclared=[{"key": "k"}]),
        flag_audit(undeclared=[{"key": "k", "file": ""}]), flag_audit(undeclared=[{"key": "k", "file": "a\u0000"}]),
        *(flag_audit(undeclared=[{"key": "k", "file": "a.py", "line": v}]) for v in (0, -1, None, 1.5, "2", True)),
        *(flag_audit().decode().encode(encoding) for encoding in ("utf-16", "utf-32", "utf-16-le", "utf-32-be")),
        flag_audit([flag("\u00e9")]).replace(b"\\u00e9", b"\xe9"),
        *(flag_audit(dynamic_references=v) for v in (None, {}, "a.py", [1], [None], [{}], [{"line": 1}])),
        *(flag_audit(dynamic_references=[{"file": f}]) for f in (None, "", " ", "a\u0000", 1)),
        *(flag_audit(dynamic_references=[{"file": f}])
          for f in ("/absolute/demo.py", "\\abs\\demo.py", "C:/abs.py", "c:abs.py", "../escape.py", "a/../b.py",
                    "a\\..\\b.py", "a/..", "..", "a\tb.py", "a\nb.py", "a\u007fb.py")),
        *(flag_audit(dynamic_references=[{"file": "a.py", "line": v}]) for v in (0, -1, None, 1.5, "2", True)),
        *(flag_audit(dynamic_references=[{"file": "a.py", "expression": v}]) for v in (None, 1, ["x"], "a\u0000")),
    )


class TestFlagAuditParserMetrics(unittest.TestCase):
    def test_metrics_and_findings_are_recomputed_from_raw_items(self) -> None:
        data = flag_audit(
            [flag("on"), flag("old", "stale", owner=" ", has_default=False),
             flag("gone", "expired", references_count=0, tested_on=False),
             {k: v for k, v in flag("late", "permanent", expires_at="2026-12-09").items() if k != "owner"},
             flag("ok", expires_at="2026-12-10"),
             {"key": "bare", "status": "active"}],
            [{"key": "x", "file": "src/a.py", "line": 7}, {"key": "y", "file": "b.ts"}],
            as_of="2026-12-10", stale=0, flag_count=99)
        summary = _parse("flag_audit", data)
        self.assertEqual(dict(summary.metrics), {"flag_count": 6, "undeclared": 2, "stale": 2, "missing_owner": 3,
                                                 "missing_default": 2, "untested_branches": 1, "dynamic": 0,
                                                 "unreferenced": 1})
        self.assertEqual(summary.findings, (
            ReportFinding("undeclared_flag", "error", "flag x is referenced but not declared", "src/a.py", 7),
            ReportFinding("undeclared_flag", "error", "flag y is referenced but not declared", "b.ts", None),
            ReportFinding("stale_flag", "error", "flag old is stale but still referenced"),
            ReportFinding("missing_owner", "error", "flag old has no owner"),
            ReportFinding("missing_default", "error", "flag old declares no default"),
            ReportFinding("stale_flag", "error", "flag late expired on 2026-12-09 (as of 2026-12-10) but still referenced"),
            ReportFinding("missing_owner", "error", "flag late has no owner"),
            ReportFinding("missing_owner", "error", "flag bare has no owner"),
            ReportFinding("missing_default", "error", "flag bare declares no default"),
            ReportFinding("untested_branch", "warning", "flag bare is not tested both on and off"),
            ReportFinding("unreferenced_flag", "warning",
                          "flag gone is expired and unreferenced: remove it from the registry")))
        self.assertEqual(summary.finding_count, 11)

    def test_stale_needs_a_reference_and_a_retired_status_or_a_past_expiry(self) -> None:
        cases = (
            (flag(status="stale"), 1), (flag(status="expired", references_count=3), 1),
            (flag(status="stale", references_count=0), 0), (flag(status="permanent"), 0),
            (flag(expires_at="2026-12-09"), 1), (flag(expires_at="2026-12-10"), 0), (flag(expires_at="2027-01-01"), 0),
            (flag(expires_at="2026-12-09", references_count=0), 0), (flag(expires_at="2025-12-31", references_count=1), 1),
        )
        for entry, stale in cases:
            with self.subTest(entry=entry):
                self.assertEqual(_metrics("flag_audit", flag_audit([entry], as_of="2026-12-10"))["stale"], stale)
        finding = _parse("flag_audit", flag_audit([flag("k", expires_at="2026-01-01")], as_of="2026-12-10")).findings
        self.assertEqual(finding, (ReportFinding("stale_flag", "error",
                                                 "flag k expired on 2026-01-01 (as of 2026-12-10) but still referenced"),))
        self.assertEqual(_metrics("flag_audit", flag_audit([flag(status="stale")], as_of="2026-12-10"))["stale"], 1)

    def test_untested_branches_count_only_live_flags_missing_either_side(self) -> None:
        for status in ("active", "permanent", "stale", "expired"):
            for on, off in ((True, True), (True, False), (False, True), (None, None)):
                fields = {k: v for k, v in (("tested_on", on), ("tested_off", off)) if v is not None}
                entry = {**{k: v for k, v in flag(status=status).items() if k not in ("tested_on", "tested_off")},
                         **fields}
                want = int(status in ("active", "permanent") and not (on is True and off is True))
                with self.subTest(status=status, on=on, off=off):
                    self.assertEqual(_metrics("flag_audit", flag_audit([entry]))["untested_branches"], want)

    def test_dynamic_references_and_unreferenced_flags_are_counted_warnings(self) -> None:
        dynamic = [{"file": "src/a.py", "line": 4, "expression": "prefix + name"}, {"file": "web/b.ts"},
                   {"file": "c.go", "line": 1, "expression": " "}]
        flags = [flag("a", references_count=0), flag("p", "permanent", references_count=0),
                 flag("s", "stale", references_count=0), flag("e", "expired", references_count=0),
                 flag("used", references_count=2), flag("unknown")]
        summary = _parse("flag_audit", flag_audit(flags, dynamic_references=dynamic))
        self.assertEqual(dict(summary.metrics), {**FLAG_ZERO, "flag_count": 6, "dynamic": 3, "unreferenced": 4})
        self.assertEqual(summary.findings, (
            ReportFinding("unreferenced_flag", "warning", "flag a is active but never referenced"),
            ReportFinding("unreferenced_flag", "warning", "flag p is permanent but never referenced"),
            ReportFinding("unreferenced_flag", "warning", "flag s is stale and unreferenced: remove it from the registry"),
            ReportFinding("unreferenced_flag", "warning",
                          "flag e is expired and unreferenced: remove it from the registry"),
            ReportFinding("dynamic_flag", "warning", "dynamic flag lookup `prefix + name` cannot be audited",
                          "src/a.py", 4),
            ReportFinding("dynamic_flag", "warning", "dynamic flag lookup cannot be audited", "web/b.ts", None),
            ReportFinding("dynamic_flag", "warning", "dynamic flag lookup cannot be audited", "c.go", 1)))
        self.assertEqual(summary.finding_count, 7)

    def test_opt_in_dynamic_and_unreferenced_bounds_gate_only_when_set(self) -> None:
        from factonio.harness import evaluate_report

        raw = {"parser": "flag_audit", "path": "build/factonio/flag-audit.json"}
        summary = _parse("flag_audit", flag_audit([flag("a", references_count=0)],
                                                  dynamic_references=[{"file": "a.py"}, {"file": "b.py"}]))
        default = validate_report_config(raw, hook_kind="flag_audit")
        self.assertNotIn("max_dynamic", default.to_dict()["thresholds"])
        self.assertTrue(evaluate_report(default, summary)["ok"])
        bounded = validate_report_config({**raw, "thresholds": {"max_dynamic": 1, "max_unreferenced": 0}},
                                         hook_kind="flag_audit")
        self.assertEqual(evaluate_report(bounded, summary)["violations"],
                         ["dynamic 2 exceeds max_dynamic 1", "unreferenced 1 exceeds max_unreferenced 0"])
        loose = validate_report_config({**raw, "thresholds": {"max_dynamic": 2, "max_unreferenced": 1}},
                                       hook_kind="flag_audit")
        self.assertTrue(evaluate_report(loose, summary)["ok"])

    def test_an_empty_report_passes_the_defaults_and_unknown_keys_are_ignored(self) -> None:
        self.assertEqual(_metrics("flag_audit", flag_audit()), FLAG_ZERO)
        extra = flag_audit([flag(description="x", default="on")], [{"key": "k", "file": "a.py", "col": 2}], v=1)
        self.assertEqual(_metrics("flag_audit", extra), {**FLAG_ZERO, "flag_count": 1, "undeclared": 1})
        config = validate_report_config({"parser": "flag_audit", "path": "build/factonio/flag-audit.json"},
                                        hook_kind="flag_audit")
        parser = registries.REPORT_PARSER_REGISTRY.get("flag_audit")
        self.assertEqual(config.thresholds, {t.key: t.default for t in parser.thresholds if not t.opt_in})
        self.assertEqual([t.key for t in parser.thresholds], ["max_undeclared", "max_stale", "max_missing_owner",
                                                               "max_missing_default", "max_untested_branches",
                                                               "max_dynamic", "max_unreferenced"])
        for kind in ("custom", "code_health", "static_check"):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError,
                                                                 "report parser 'flag_audit' supports only flag_audit"):
                validate_report_config({"parser": "flag_audit", "path": "a.json"}, hook_kind=kind)
        with self.assertRaisesRegex(ValueError, "max_undeclared, max_stale, max_missing_owner, max_missing_default, "
                                                "max_untested_branches, max_dynamic, max_unreferenced$"):
            validate_report_config({"parser": "flag_audit", "path": "a.json", "thresholds": {"max_bogus": 0}},
                                   hook_kind="flag_audit")


class TestLineCoverageThresholds(unittest.TestCase):
    def test_min_line_coverage_is_a_percentage_capped_at_100(self) -> None:
        for pid, suffix in (("lcov", ".info"), ("lcov", ".lcov"), ("coverage_py", ".json"), ("cobertura", ".xml")):
            raw = {"parser": pid, "path": f"out/c{suffix}"}
            for key in ("min_line_coverage", "min_changed_line_coverage"):
                for bound in (0, 80, 99.5, 100):
                    with self.subTest(pid=pid, key=key, bound=bound):
                        config = validate_report_config({**raw, "thresholds": {key: bound}}, hook_kind="code_health")
                        self.assertEqual(config.thresholds[key], float(bound))
                for bound in (100.01, 101, -1, True, "80", float("nan")):
                    with self.subTest(pid=pid, key=key, bound=bound), self.assertRaises(ValueError):
                        validate_report_config({**raw, "thresholds": {key: bound}}, hook_kind="custom")
            for kind in ("static_check", "mutation", "architecture"):
                with self.subTest(pid=pid, kind=kind), self.assertRaisesRegex(ValueError, "supports only code_health"):
                    validate_report_config(raw, hook_kind=kind)
        for bad in ({"max_line_coverage": 1}, {"max_changed_line_coverage": 1}, {"min_line_count": 1}):
            with self.subTest(bad=bad), self.assertRaisesRegex(
                    ValueError, "keys among min_line_coverage, min_changed_line_coverage$"):
                validate_report_config({"parser": "lcov", "path": "c.info", "thresholds": bad}, hook_kind="custom")

    def test_non_percentage_counts_stay_uncapped(self) -> None:
        config = validate_report_config({"parser": "mutation_v2", "path": "m.json", "thresholds": {
            "max_no_coverage_count": 500, "max_survived_count": 101}}, hook_kind="mutation")
        self.assertEqual((config.thresholds["max_no_coverage_count"], config.thresholds["max_survived_count"]),
                         (500.0, 101.0))
        with self.assertRaisesRegex(ValueError, "at most 100"):
            validate_report_config({"parser": "mutation_v2", "path": "m.json", "thresholds": {
                "min_mutation_score": 101}}, hook_kind="mutation")

    def test_non_coverage_parsers_carry_no_line_coverage(self) -> None:
        self.assertIsNone(_parse("junit", junit(case())).line_coverage)
        self.assertIsNone(_parse("mutation_v2", mutation("Killed")).line_coverage)


T1, T2 = "0" * 31 + "1", "ab" * 16
S1, S2, S3 = "0" * 15 + "1", "0" * 15 + "2", "cd" * 8


def b64(hex_id: str) -> str:
    return base64.b64encode(bytes.fromhex(hex_id)).decode()


def attr(key: str) -> dict[str, Any]:
    return {"key": key, "value": {"stringValue": "v"}}


def otel_span(span_id: str = S1, trace: str = T1, start: Any = "1000000", end: Any = "6000000",
              **extra: Any) -> dict[str, Any]:
    """One OTLP/JSON span (default: 5 ms, root, UNSET status)."""
    return {"traceId": trace, "spanId": span_id, "name": f"span-{span_id[-2:]}", "startTimeUnixNano": start,
            "endTimeUnixNano": end, **extra}


def otel(*spans: Any, resource: tuple[str, ...] = ("service.name",)) -> dict[str, Any]:
    """One ``ExportTraceServiceRequest`` with a single resource (its attribute keys) and scope."""
    return {"resourceSpans": [{"resource": {"attributes": [attr(k) for k in resource]},
                               "scopeSpans": [{"scope": {"name": "demo"}, "spans": list(spans)}]}]}


def jsonl(*docs: Any) -> bytes:
    return "\n".join(json.dumps(doc) for doc in docs).encode() + b"\n"


ROOT_SPAN = otel_span(attributes=[attr("http.route")])
CHILD_SPAN = otel_span(S2, start=2000000, end=4000000, parentSpanId=S1)
OTEL_DEMO = _dump(otel(ROOT_SPAN, CHILD_SPAN))


class TestOtelTracesParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "otel_traces"
    valid_reports = (
        OTEL_DEMO, _dump({"resourceSpans": []}), json.dumps(otel(ROOT_SPAN), indent=2).encode(),
        jsonl(otel(CHILD_SPAN), otel(ROOT_SPAN)), _dump({"resourceSpans": [{}], "unknown": [1]}),
    )
    malformed_reports = (
        _dump({"resourceSpans": None}), _dump({"resourceSpans": {}}), _dump({"resourceSpans": [1]}),
        _dump({"resourceSpans": [{"instrumentationLibrarySpans": []}]}), jsonl(otel(ROOT_SPAN), [1]),
        json.dumps(otel(ROOT_SPAN), indent=2).encode()[:-3], b"\x00" + OTEL_DEMO,
        *(_dump(otel(span)) for span in (
            {k: v for k, v in ROOT_SPAN.items() if k != key}
            for key in ("traceId", "spanId", "startTimeUnixNano", "endTimeUnixNano"))),
        *(_dump(otel(otel_span(**{key: value}))) for key, value in (
            ("trace", "0" * 32), ("trace", "1" * 31), ("trace", "g" * 32), ("trace", b64("0" * 32)), ("trace", 1),
            ("span_id", "0" * 16), ("span_id", " " + "1" * 15), ("span_id", S1 + "00"), ("span_id", b64(T1)),
            ("parentSpanId", "0" * 16), ("parentSpanId", None), ("trace", "é" * 24), ("span_id", "é" * 12),
            ("parentSpanId", "é" * 12), ("start", "-1"), ("start", -1), ("start", 1.5),
            ("start", "1e3"), ("start", "+1"), ("start", " 1"), ("end", str(2**64)), ("end", 2**64), ("end", "999"),
            ("start", True), ("status", {"code": 3}), ("status", {"code": "ERROR"}), ("status", {"code": True}),
            ("status", {"code": None}), ("status", {"code": 2.0}), ("status", []), ("status", None),
            ("attributes", [{"key": "", "value": {}}]), ("attributes", [{"key": 1, "value": {}}]),
            ("attributes", [{"value": {}}]), ("attributes", [{"key": "k"}]), ("attributes", [{"key": "k", "value": 1}]),
            ("attributes", ["k"]), ("attributes", {}), ("name", 7))),
        _dump(otel(ROOT_SPAN, ROOT_SPAN)), jsonl(otel(ROOT_SPAN), otel(otel_span(S1.upper(), end="9000000"))),
        _dump(otel(ROOT_SPAN, otel_span(b64(S1)))),
        _dump({"resourceSpans": [{"resource": {"attributes": [{"key": "", "value": {}}]}}]}),
        _dump({"resourceSpans": [{"scopeSpans": [{"spans": None}]}]}), _dump({"resourceSpans": [{"scopeSpans": [1]}]}),
    )


def _otel(data: bytes) -> ReportSummary:
    return _parse("otel_traces", data)


class TestOtelTracesParserMetrics(unittest.TestCase):
    def test_both_framings_measure_the_whole_report(self) -> None:
        want = {"spans": 2, "traces": 1, "error_spans": 0, "orphan_spans": 0, "duration_ms": 5.0,
                "p95_duration_ms": 5.0}
        child_first = jsonl(otel(CHILD_SPAN), {"resourceSpans": []}, otel(ROOT_SPAN))
        for data in (OTEL_DEMO, json.dumps(otel(ROOT_SPAN, CHILD_SPAN), indent=1).encode(), child_first,
                     b"\r\n\n  " + child_first.replace(b"\n", b"\r\n") + b"\n\n"):
            with self.subTest(data=data[:40]):
                summary = _otel(data)
                self.assertEqual((dict(summary.metrics), summary.findings, summary.finding_count), (want, (), 0))

    def test_hex_and_base64_ids_name_the_same_span_case_insensitively(self) -> None:
        hex_parent = otel_span(S3.upper(), trace=T2.upper())
        b64_child = otel_span(b64(S1), trace=b64(T2), parentSpanId=b64(S3), status={"code": "STATUS_CODE_OK"})
        summary = _otel(jsonl(otel(b64_child), otel(hex_parent)))
        self.assertEqual((summary.metrics["traces"], summary.metrics["orphan_spans"]), (1, 0))
        with self.assertRaisesRegex(ReportParseError, "repeats a"):
            _otel(_dump(otel(otel_span(S3, trace=T2), otel_span(b64(S3), trace=b64(T2)))))

    def test_orphans_errors_and_findings(self) -> None:
        spans = (otel_span(S1, name="ok"), otel_span(S2, parentSpanId=S3, name="lost holdout/x", status={"code": 2}),
                 otel_span(S3, trace=T2, name="other trace"), otel_span("0" * 15 + "4", parentSpanId="",
                                                                       status={"code": "STATUS_CODE_ERROR"}))
        summary = _otel(_dump(otel(*spans)))
        self.assertEqual({k: summary.metrics[k] for k in ("spans", "traces", "error_spans", "orphan_spans")},
                         {"spans": 4, "traces": 2, "error_spans": 2, "orphan_spans": 1})
        self.assertEqual([(f.rule, f.level, f.message, f.path, f.line) for f in summary.findings],
                         [("error_span", "error", "[withheld: barrier]", None, None), ("orphan_span", "error", "[withheld: barrier]",
                                                                             None, None),
                          ("error_span", "error", "span-04", None, None)])
        self.assertEqual(summary.finding_count, 3)
        many = _otel(_dump(otel(*(otel_span(f"{i:016x}", status={"code": 2}, parentSpanId="f" * 16)
                                  for i in range(1, 16)))))
        self.assertEqual((many.finding_count, len(many.findings)), (30, MAX_REPORT_FINDINGS))

    def test_nearest_rank_p95_and_max_duration(self) -> None:
        for n, p95 in ((1, 1), (19, 19), (20, 19), (21, 20), (40, 38), (100, 95), (101, 96)):
            spans = [otel_span(f"{i:016x}", start=0, end=i * 1_000_000) for i in range(1, n + 1)]
            with self.subTest(n=n):
                metrics = _otel(_dump(otel(*reversed(spans)))).metrics
                self.assertEqual((metrics["p95_duration_ms"], metrics["duration_ms"]), (p95, n))
        empty = _otel(_dump({"resourceSpans": []})).metrics
        self.assertEqual(dict(empty), {"spans": 0, "traces": 0, "error_spans": 0, "orphan_spans": 0,
                                       "duration_ms": None, "p95_duration_ms": None})
        top = _otel(_dump(otel(otel_span(start=0, end=2**64 - 1), otel_span(S2, start=5, end=5)))).metrics
        self.assertEqual((top["duration_ms"], top["p95_duration_ms"]), ((2**64 - 1) / 1e6, (2**64 - 1) / 1e6))

    def test_protobuf_json_omissions_take_their_defaults(self) -> None:
        bare = {"traceId": T1, "spanId": S1, "startTimeUnixNano": 1, "endTimeUnixNano": "1"}
        docs = ({"resourceSpans": [{"scopeSpans": [{"spans": [bare]}]}, {"scopeSpans": [{}]}, {}]},
                {"resourceSpans": [{"resource": {}, "scopeSpans": [{"spans": [{**bare, "status": {}}]}],
                                    "instrumentationLibrarySpans": [{"spans": [bare]}]}]})
        for doc in docs:
            with self.subTest(doc=doc):
                summary = _otel(_dump(doc))
                self.assertEqual((summary.metrics["spans"], summary.metrics["error_spans"], summary.metrics[
                    "duration_ms"]), (1, 0, 0.0))
                self.assertEqual(summary.attribute_presence, {})
        for code in (0, 1, "STATUS_CODE_UNSET", "STATUS_CODE_OK"):
            self.assertEqual(_otel(_dump(otel(otel_span(status={"code": code})))).metrics["error_spans"], 0)

    def test_attribute_presence_counts_spans_carrying_a_key_on_the_span_or_its_resource(self) -> None:
        doc = {"resourceSpans": [*otel(otel_span(attributes=[attr("a"), attr("service.name")]),
                                       otel_span(S2, attributes=[attr("a"), attr("a")]))["resourceSpans"],
                                 *otel(otel_span(S3), resource=("b",))["resourceSpans"]]}
        summary = _otel(_dump(doc))
        self.assertEqual(dict(summary.attribute_presence or {}), {"a": 2, "service.name": 2, "b": 1})
        with self.assertRaises(TypeError):
            summary.attribute_presence["a"] = 0  # type: ignore[index]  # read-only mapping proxy
        self.assertIsNone(_parse("junit", junit(case())).attribute_presence)

    def test_event_presence_counts_each_event_name_and_its_own_attributes_only(self) -> None:
        flag = "feature_flag.evaluation"
        doc = otel(otel_span(attributes=[attr("feature_flag.key")], events=[
                       {"name": flag, "timeUnixNano": "1500000", "attributes": [attr("feature_flag.key"),
                                                                              attr("feature_flag.result.variant")]},
                       {"name": flag, "timeUnixNano": 2_000_000, "attributes": [attr("feature_flag.key")]},
                       {"name": "exception"}]),
                   otel_span(S2, events=[{"name": flag, "attributes": [attr("feature_flag.key"), attr("feature_flag.key")]}]),
                   otel_span(S3, events=[]), resource=("service.name", "feature_flag.result.variant"))
        summary = _otel(_dump(doc))
        presence = {name: (seen.count, dict(seen.attributes)) for name, seen in (summary.event_presence or {}).items()}
        self.assertEqual(presence, {flag: (3, {"feature_flag.key": 3, "feature_flag.result.variant": 1}),
                                    "exception": (1, {})})
        self.assertEqual(summary.metrics["spans"], 3)
        with self.assertRaises(TypeError):
            summary.event_presence[flag] = EventPresence(1, {})  # type: ignore[index]  # read-only mapping proxy
        self.assertEqual(_otel(OTEL_DEMO).event_presence, {})
        self.assertIsNone(_parse("junit", junit(case())).event_presence)

    def test_each_malformed_span_event_fails_closed(self) -> None:
        name, nanos = "otel span event name must be a non-empty string", "otel span event timeUnixNano must be an integer"
        cases = (
            ("otel span.events must be a JSON list", {"name": "e"}), ("otel span.events must be a JSON list", None),
            ("otel span event must be a JSON dict", ["e"]),
            (name, [{"name": ""}]), (name, [{}]), (name, [{"name": 1}]), (name, [{"name": None}]),
            (nanos, [{"name": "e", "timeUnixNano": -1}]), (nanos, [{"name": "e", "timeUnixNano": None}]),
            (nanos, [{"name": "e", "timeUnixNano": str(2**64)}]),
            ("otel span event.attributes must be a JSON list", [{"name": "e", "attributes": {}}]),
            ("otel span event attribute key must be a non-empty string", [{"name": "e", "attributes": [{"value": {}}]}]),
            ("otel span event attribute value must be a JSON dict", [{"name": "e", "attributes": [{"key": "k"}]}]),
        )
        for message, events in cases:
            with self.subTest(events=events), self.assertRaisesRegex(ReportParseError, f"^{message}"):
                _otel(_dump(otel(otel_span(events=events))))

    def test_each_malformed_shape_names_its_rule(self) -> None:
        cases = {
            "empty": b" \n\t", "UTF-8": b"\xc3(", "NUL": OTEL_DEMO[:-1] + b'"\x00"}',
            "line 2 is not valid JSON": jsonl(otel(ROOT_SPAN)) + b"{\n",
            "resourceSpans must be a JSON list": _dump({"resourceSpans": "x"}),
            "legacy instrumentationLibrarySpans": _dump({"resourceSpans": [{"instrumentationLibrarySpans": []}]}),
            "document must be a JSON dict": jsonl(otel(ROOT_SPAN), "x"),
            "traceId must be a JSON str": _dump(otel({**ROOT_SPAN, "traceId": None})),
            "spanId must be 16 hex or base64 of 8 bytes": _dump(otel(otel_span("x" * 16))),
            "parentSpanId must not be all zero": _dump(otel(otel_span(parentSpanId=b64("0" * 16)))),
            "startTimeUnixNano must be an integer from 0 to 2\\*\\*64 - 1": _dump(otel(otel_span(start="1" * 21))),
            "must not precede": _dump(otel(otel_span(start=5, end=4))),
            "status.code must be one of": _dump(otel(otel_span(status={"code": -1}))),
            "attribute key must be a non-empty string": _dump(otel(otel_span(attributes=[{"key": "", "value": {}}]))),
            "attribute value must be a JSON dict": _dump(otel(otel_span(attributes=[{"key": "k", "value": []}]))),
            "repeats a \\(traceId, spanId\\)": jsonl(otel(ROOT_SPAN), otel(ROOT_SPAN)),
            "non-finite": jsonl(otel(ROOT_SPAN)) + b'{"x": NaN}\n',
            "not valid JSON: ValueError": b'{"resourceSpans": [], "x": ' + b"9" * 5000 + b"}",
        }
        for message, data in cases.items():
            with self.subTest(message=message), self.assertRaisesRegex(ReportParseError, message):
                _otel(data)
        # The C decoder's nesting limit is platform-dependent, so force the RecursionError deterministically.
        with mock.patch("factonio.adapters.reports.otel_traces.strict_json", side_effect=RecursionError), \
                self.assertRaisesRegex(ReportParseError, "^otel_traces report is not valid JSON: RecursionError$"):
            _otel(jsonl(otel(ROOT_SPAN)))


class TestRequiredAttributesConfig(unittest.TestCase):
    RAW = {"parser": "otel_traces", "path": "build/o11y/spans.json"}

    def test_only_an_opted_in_parser_takes_sorted_distinct_printable_keys(self) -> None:
        config = validate_report_config({**self.RAW, "required_attributes": ["service.name", "a b", "Z"]},
                                        hook_kind="o11y_check")
        self.assertEqual(config.required_attributes, ("Z", "a b", "service.name"))
        self.assertEqual(config.to_dict()["required_attributes"], ["Z", "a b", "service.name"])
        self.assertEqual(list(config.to_dict()), ["parser", "path", "thresholds", "required_attributes"])
        bare = validate_report_config(self.RAW, hook_kind="o11y_check")
        self.assertEqual((bare.required_attributes, list(bare.to_dict())), ((), ["parser", "path", "thresholds"]))
        keys = [f"k{i:02}" for i in range(32)]
        self.assertEqual(validate_report_config({**self.RAW, "required_attributes": [*reversed(keys)]},
                                                hook_kind="o11y_check").required_attributes, tuple(keys))
        self.assertEqual(validate_report_config({**self.RAW, "required_attributes": ["x" * 128]},
                                                hook_kind="o11y_check").required_attributes, ("x" * 128,))

    def test_invalid_required_attributes_fail_closed(self) -> None:
        for value in ([], ["a", "a"], [""], [1], [None], ["a\x1b"], ["a\nb"], ["\x7f"], ["x" * 129],
                      [f"k{i}" for i in range(33)], "a", None, {"a": 1}, [["a"]], ("a",)):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "^report.required_attributes must be"):
                validate_report_config({**self.RAW, "required_attributes": value}, hook_kind="o11y_check")
        for raw, kind in (({"parser": "sarif", "path": "a.sarif"}, "custom"),
                          ({"parser": "junit", "path": "a.xml"}, "custom"),
                          ({"parser": "flag_audit", "path": "a.json"}, "flag_audit")):
            with self.subTest(parser=raw["parser"]), self.assertRaisesRegex(
                    ValueError, f"^report parser '{raw['parser']}' does not support required_attributes$"):
                validate_report_config({**raw, "required_attributes": ["a"]}, hook_kind=kind)
        with self.assertRaisesRegex(ValueError, "supports only o11y_check hooks"):
            validate_report_config(self.RAW, hook_kind="custom")
        for bad in (("b", "a"), ("a", "a"), ("",), ["a"], (1,)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ReportConfig("otel_traces", "a.json", {}, bad)  # type: ignore[arg-type]  # fail-closed probe

    def test_opt_in_is_a_boolean_class_attribute(self) -> None:
        install_parsers(self, _parser(supports_required_attributes=True))
        raw = {"parser": "fake_json", "path": "r.fake.json", "required_attributes": ["k"]}
        self.assertEqual(validate_report_config(raw, hook_kind="custom").required_attributes, ("k",))
        for flag in (False, 1, "yes", None):
            install_parsers(self, _parser(supports_required_attributes=flag))
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                validate_report_config(raw, hook_kind="custom")
        for flag in (1, "yes", None):
            with self.subTest(flag=flag), self.assertRaisesRegex(ValueError, "must be a boolean"):
                validate_report_parser(_parser(supports_required_attributes=flag))

    def test_summary_attribute_presence_is_validated_and_read_only(self) -> None:
        summary = ReportSummary("p", {}, (), 0, attribute_presence={"a": 0, "b": 3})
        self.assertEqual(dict(summary.attribute_presence or {}), {"a": 0, "b": 3})
        self.assertIsNone(ReportSummary("p", {}, (), 0).attribute_presence)
        for bad in ({"a": -1}, {"a": True}, {"a": 1.0}, {"": 1}, {1: 1}, [("a", 1)], {"a": None}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "attribute_presence"):
                ReportSummary("p", {}, (), 0, attribute_presence=bad)  # type: ignore[arg-type]  # fail-closed probe


class TestRequiredEventsConfig(unittest.TestCase):
    RAW = {"parser": "otel_traces", "path": "build/o11y/spans.json"}

    def _events(self, value: Any) -> tuple[RequiredEvent, ...]:
        return validate_report_config({**self.RAW, "required_events": value}, hook_kind="o11y_check").required_events

    def test_events_are_sorted_by_name_with_deduplicated_sorted_attributes(self) -> None:
        raw = [{"name": "feature_flag.evaluation", "attributes": ["feature_flag.key", "feature_flag.result.variant",
                                                                 "feature_flag.key"]},
               {"name": "exception"}, {"name": "Z b", "attributes": []}]
        config = validate_report_config({**self.RAW, "required_events": raw}, hook_kind="o11y_check")
        self.assertEqual(config.required_events, (RequiredEvent("Z b"), RequiredEvent("exception"), RequiredEvent(
            "feature_flag.evaluation", ("feature_flag.key", "feature_flag.result.variant"))))
        self.assertEqual(config.to_dict()["required_events"], [
            {"attributes": [], "name": "Z b"}, {"attributes": [], "name": "exception"},
            {"attributes": ["feature_flag.key", "feature_flag.result.variant"], "name": "feature_flag.evaluation"}])
        self.assertEqual(list(config.to_dict()), ["parser", "path", "thresholds", "required_events"])
        both = validate_report_config({**self.RAW, "required_attributes": ["a"], "required_events": [{"name": "e"}]},
                                      hook_kind="o11y_check").to_dict()
        self.assertEqual(list(both), ["parser", "path", "thresholds", "required_attributes", "required_events"])
        bare = validate_report_config(self.RAW, hook_kind="o11y_check")
        self.assertEqual((bare.required_events, list(bare.to_dict())), ((), ["parser", "path", "thresholds"]))
        self.assertEqual(len(self._events([{"name": f"e{i:02}"} for i in range(16)])), 16)
        top = self._events([{"name": "x" * 128, "attributes": [f"k{i:02}" for i in range(32)]}])
        self.assertEqual((top[0].name, len(top[0].attributes)), ("x" * 128, 32))

    def test_invalid_required_events_fail_closed(self) -> None:
        for value in ([], [{"name": f"e{i}"} for i in range(17)], {"name": "e"}, "e", None, ({"name": "e"},)):
            with self.subTest(value=value), self.assertRaisesRegex(
                    ValueError, "^report.required_events must be a list of 1 to 16 event objects$"):
                self._events(value)
        for entry in ({}, {"name": ""}, {"name": 1}, {"name": "a\nb"}, {"name": "x" * 129}, {"name": "e", "x": 1},
                      "e", ["e"], None):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, r"^report\.required_events\[1\] must be"):
                self._events([{"name": "ok"}, entry])
        for attrs in ("a", None, {"a": 1}, [""], [1], ["a\x1b"], ["x" * 129], [f"k{i}" for i in range(33)]):
            with self.subTest(attrs=attrs), self.assertRaisesRegex(
                    ValueError, r"^report\.required_events\[0\]\.attributes must be"):
                self._events([{"name": "e", "attributes": attrs}])
        with self.assertRaisesRegex(ValueError, "^report.required_events names must be unique$"):
            self._events([{"name": "e"}, {"name": "e", "attributes": ["a"]}])
        for raw, kind in (({"parser": "sarif", "path": "a.sarif"}, "custom"),
                          ({"parser": "junit", "path": "a.xml"}, "custom"),
                          ({"parser": "flag_audit", "path": "a.json"}, "flag_audit")):
            with self.subTest(parser=raw["parser"]), self.assertRaisesRegex(
                    ValueError, f"^report parser '{raw['parser']}' does not support required_events$"):
                validate_report_config({**raw, "required_events": [{"name": "e"}]}, hook_kind=kind)
        with self.assertRaisesRegex(ValueError, "^report must be a mapping with parser, path and optional thresholds / "
                                                "required_attributes / required_events / quarantined_tests / journeys "
                                                "keys$"):
            validate_report_config({**self.RAW, "required_event": []}, hook_kind="o11y_check")

    def test_opt_in_is_a_boolean_class_attribute(self) -> None:
        install_parsers(self, _parser(supports_required_events=True))
        raw = {"parser": "fake_json", "path": "r.fake.json", "required_events": [{"name": "e"}]}
        self.assertEqual(validate_report_config(raw, hook_kind="custom").required_events, (RequiredEvent("e"),))
        for flag in (False, 1, "yes", None):
            install_parsers(self, _parser(supports_required_events=flag))
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                validate_report_config(raw, hook_kind="custom")
        for flag in (1, "yes", None):
            with self.subTest(flag=flag), self.assertRaisesRegex(
                    ValueError, "^report parser 'fake_json' supports_required_events must be a boolean$"):
                validate_report_parser(_parser(supports_required_events=flag))

    def test_value_types_validate_and_freeze(self) -> None:
        for bad in ({"name": ""}, {"name": 1}, {"name": "e", "attributes": ("b", "a")},
                    {"name": "e", "attributes": ("a", "a")}, {"name": "e", "attributes": ("",)},
                    {"name": "e", "attributes": ["a"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                RequiredEvent(**bad)
        for events in ((RequiredEvent("b"), RequiredEvent("a")), (RequiredEvent("a"), RequiredEvent("a", ("x",))),
                       ("a",), [RequiredEvent("a")]):
            with self.subTest(events=events), self.assertRaisesRegex(ValueError, "required_events"):
                ReportConfig("otel_traces", "a.json", {}, (), events)  # type: ignore[arg-type]  # fail-closed probe
        seen = EventPresence(2, {"a": 0, "b": 2})
        self.assertEqual((seen.count, dict(seen.attributes)), (2, {"a": 0, "b": 2}))
        with self.assertRaises(TypeError):
            seen.attributes["a"] = 1  # type: ignore[index]  # read-only mapping proxy
        for count, attrs in ((0, {}), (-1, {}), (True, {}), (1.0, {}), (2, {"a": 3}), (2, {"a": -1}),
                             (2, {"a": True}), (2, {"": 1}), (2, [("a", 1)])):
            with self.subTest(count=count, attrs=attrs), self.assertRaisesRegex(ValueError, "event presence"):
                EventPresence(count, attrs)  # type: ignore[arg-type]  # fail-closed probe
        summary = ReportSummary("p", {}, (), 0, event_presence={"e": seen})
        self.assertEqual(dict(summary.event_presence or {}), {"e": seen})
        self.assertIsNone(ReportSummary("p", {}, (), 0).event_presence)
        for bad in ({"e": 1}, {"": seen}, {1: seen}, [("e", seen)]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "event_presence"):
                ReportSummary("p", {}, (), 0, event_presence=bad)  # type: ignore[arg-type]  # fail-closed probe


def quarantine(test: str = "pkg.Suite.test_flaky", expires_at: str = "2027-01-31", **fields: Any) -> dict[str, Any]:
    return {"test": test, "owner": "team-core", "expires_at": expires_at, "reason": "flaky on CI (issue 42)",
            **fields}


class TestQuarantinedTestsConfig(unittest.TestCase):
    RAW = {"parser": "junit", "path": "build/junit.xml"}

    def _tests(self, value: Any) -> tuple[QuarantinedTest, ...]:
        return validate_report_config({**self.RAW, "quarantined_tests": value}, hook_kind="property_test"
                                      ).quarantined_tests

    def test_junit_takes_entries_sorted_by_test_and_canonical_bytes_appear_only_when_declared(self) -> None:
        config = validate_report_config({**self.RAW, "quarantined_tests": [quarantine("b c[1], d"), quarantine("a")]},
                                        hook_kind="custom")
        self.assertEqual([q.test for q in config.quarantined_tests], ["a", "b c[1], d"])
        self.assertEqual(list(config.to_dict()), ["parser", "path", "thresholds", "quarantined_tests"])
        self.assertEqual(config.to_dict()["quarantined_tests"][0], {
            "expires_at": "2027-01-31", "owner": "team-core", "reason": "flaky on CI (issue 42)", "test": "a"})
        bare = validate_report_config(self.RAW, hook_kind="custom")
        self.assertEqual(json.dumps(bare.to_dict()), json.dumps(
            {"parser": "junit", "path": "build/junit.xml",
             "thresholds": {"max_errors": 0.0, "max_failures": 0.0, "min_tests": 1.0}}))
        self.assertEqual(len(self._tests([quarantine(f"t{i:02}") for i in range(64)])), 64)
        top = self._tests([quarantine("x" * 256, owner="o" * 128, reason="r" * 256)])[0]
        self.assertEqual((len(top.test), len(top.owner), len(top.reason), top.expires_on().isoformat()),
                         (256, 128, 256, "2027-01-31"))
        self.assertEqual(self._tests([quarantine(expires_at="2028-02-29")])[0].expires_at, "2028-02-29")

    def test_invalid_quarantined_tests_fail_closed(self) -> None:
        for value in ([], [quarantine(f"t{i}") for i in range(65)], quarantine(), "t", None, (quarantine(),)):
            with self.subTest(value=value), self.assertRaisesRegex(
                    ValueError, "^report.quarantined_tests must be a list of 1 to 64 quarantine objects$"):
                self._tests(value)
        entry = quarantine()
        for bad in ({k: v for k, v in entry.items() if k != "owner"}, {**entry, "extra": 1}, "t", ["t"], None):
            with self.subTest(bad=bad), self.assertRaisesRegex(
                    ValueError, r"^report\.quarantined_tests\[1\] must be an object with exactly the keys "
                                "expires_at, owner, reason, test$"):
                self._tests([quarantine("ok"), bad])
        fields: dict[str, tuple[Any, ...]] = {
            "test": ("", " t", "t ", "a\nb", "a\rb", "a\0b", "a\x1bb", "x" * 257, 1, None),
            "owner": ("", " o", "o\t", "o" * 129, ["o"]),
            "reason": ("", "r\n", "r" * 257, 3),
            "expires_at": ("2026-02-30", "2026-13-01", "20260101", "2026-01-01T00:00:00Z", "2026-W01-1",
                           "2026-1-01", " 2026-01-01", "\u0662\u0660\u0662\u0666-01-01", "", 20260101, None)}
        for key, values in fields.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaisesRegex(
                        ValueError, rf"^report\.quarantined_tests\[0\]: quarantined test {key} must be"):
                    self._tests([quarantine(**{key: value})])
        with self.assertRaisesRegex(ValueError, "^report.quarantined_tests test ids must be unique$"):
            self._tests([quarantine("t"), quarantine("t", expires_at="2027-01-01")])
        for raw, kind in (({"parser": "sarif", "path": "a.sarif"}, "custom"),
                          ({"parser": "otel_traces", "path": "a.json"}, "o11y_check"),
                          ({"parser": "lcov", "path": "a.info"}, "custom")):
            with self.subTest(parser=raw["parser"]), self.assertRaisesRegex(
                    ValueError, f"^report parser '{raw['parser']}' does not support quarantined_tests$"):
                validate_report_config({**raw, "quarantined_tests": [quarantine()]}, hook_kind=kind)

    def test_opt_in_is_a_boolean_class_attribute(self) -> None:
        install_parsers(self, _parser(supports_quarantined_tests=True))
        raw = {"parser": "fake_json", "path": "r.fake.json", "quarantined_tests": [quarantine()]}
        self.assertEqual(len(validate_report_config(raw, hook_kind="custom").quarantined_tests), 1)
        for flag in (False, 1, "yes", None):
            install_parsers(self, _parser(supports_quarantined_tests=flag))
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                validate_report_config(raw, hook_kind="custom")
        for flag in (1, "yes", None):
            with self.subTest(flag=flag), self.assertRaisesRegex(
                    ValueError, "^report parser 'fake_json' supports_quarantined_tests must be a boolean$"):
                validate_report_parser(_parser(supports_quarantined_tests=flag))

    def test_value_types_validate(self) -> None:
        a, b = QuarantinedTest(**quarantine("a")), QuarantinedTest(**quarantine("b"))
        for tests in ((b, a), (a, a), ("a",), [a], tuple(QuarantinedTest(**quarantine(f"t{i:02}")) for i in range(65))):
            with self.subTest(tests=tests), self.assertRaisesRegex(ValueError, "quarantined_tests"):
                ReportConfig("junit", "a.xml", {}, (), (), tests)  # type: ignore[arg-type]  # fail-closed probe
        self.assertEqual(ReportConfig("junit", "a.xml", {}, (), (), (a, b)).quarantined_tests, (a, b))


def evidence(*journeys: dict[str, Any], **top: Any) -> bytes:
    sample = {"outcome": "success", "duration_ms": 12.5, "signal": "rows.rendered"}
    entry = {"id": "app.open", "scope": "proxy", "phase": "completion", "cache": "cold", "concurrency": 1,
             "warmup": 0, "workload_scale": {"rows": 3}, "samples": [sample, {"outcome": "timeout", "duration_ms": 9}]}
    doc = {"schema_version": 1, "head_sha": "a" * 40, "journeys": list(journeys) or [entry], **top}
    return _dump({k: v for k, v in doc.items() if v is not None})


_ENTRY = json.loads(evidence())["journeys"][0]
_CONTRACT = {"id": "app.open", "trigger": "t", "end_boundary": {"description": "d", "signal": "rows.rendered"},
             "scope": "end_to_end", "provider": "real", "phase": "completion", "cache": "cold", "metric": "latency",
             "statistic": "max", "unit": "ms", "target": 1, "workload": {"description": "w", "scale": {"rows": 3}},
             "concurrency": 1, "environment": "e", "samples": {"min": 1, "warmup": 0, "max_failures": 0,
                                                               "timeout_ms": 5}, "probe": "p.py", "fixtures": []}


class TestJourneyPerfParserContract(ReportContractTests, unittest.TestCase):
    parser_id = "journey_perf"
    required_config = {"journeys": [validate_report_config(
        {"parser": "journey_perf", "path": "a.json", "journeys": [_CONTRACT]}, hook_kind="custom").journeys[0].to_dict()]}
    valid_reports = (evidence(), evidence(journeys=[]), evidence(head_sha="b" * 64, extra={"ignored": True}),
                     evidence({**_ENTRY, "id": "b", "samples": []}, {**_ENTRY, "id": "a", "unknown": 1}))
    malformed_reports = (
        evidence(schema_version=2), evidence(schema_version="1"), evidence(schema_version=None),
        evidence(head_sha="A" * 40), evidence(head_sha="a" * 39), evidence(head_sha=None), evidence(journeys={}),
        evidence(_ENTRY, _ENTRY), evidence({**_ENTRY, "id": "Bad Id"}), evidence({**_ENTRY, "scope": None}),
        evidence({**_ENTRY, "concurrency": True}), evidence({**_ENTRY, "warmup": -1}),
        evidence({**_ENTRY, "concurrency": 1.5}), evidence({**_ENTRY, "workload_scale": {"rows": "3"}}),
        evidence({**_ENTRY, "workload_scale": []}), evidence({**_ENTRY, "samples": {}}),
        evidence({**_ENTRY, "samples": [{"outcome": "ok", "duration_ms": 1}]}),
        evidence({**_ENTRY, "samples": [{"outcome": "success", "duration_ms": -1}]}),
        evidence({**_ENTRY, "samples": [{"outcome": "success", "duration_ms": "1"}]}),
        evidence({**_ENTRY, "samples": [{"outcome": "success", "duration_ms": True}]}),
        evidence({**_ENTRY, "samples": [{"outcome": "success", "duration_ms": 10**400}]}),
        evidence({**_ENTRY, "samples": [{"outcome": "success", "duration_ms": 1, "signal": "Spinner Shown"}]}),
        evidence({**_ENTRY, "samples": [{"outcome": "success", "duration_ms": 1, "signal": None}]}),
        evidence({**_ENTRY, "samples": [1]}), "{}".encode("utf-16"), evidence().decode().encode("utf-32"),
    )

    def test_the_summary_counts_journeys_and_samples_and_keeps_raw_samples(self) -> None:
        from factonio.adapters.reports.journey_perf import parse_journey_evidence

        self.assertEqual(dict(_parse("journey_perf", evidence()).metrics), {"journeys": 1, "samples": 2})
        parsed = parse_journey_evidence(evidence({**_ENTRY, "id": "b"}, _ENTRY))
        self.assertEqual([e.id for e in parsed.journeys], ["app.open", "b"])
        self.assertEqual([(s.outcome, s.duration_ms, s.signal) for s in parsed.journeys[0].samples],
                         [("success", 12.5, "rows.rendered"), ("timeout", 9.0, None)])


class TestBuiltinReportParsers(unittest.TestCase):
    def test_registered_in_order_with_published_metadata(self) -> None:
        self.assertEqual(registries.REPORT_PARSER_REGISTRY.ids(),
                         ("sarif", "mutation_v2", "code_health", "junit", "lcov", "coverage_py", "flag_audit",
                          "otel_traces", "cobertura", "jacoco", "journey_perf"))
        expected = {
            "sarif": ((".sarif", ".sarif.json"), ("static_check", "architecture", "code_health", "custom",
                                                  "property_test"),
                      {"max_error_count": 0.0, "max_warning_count": None, "max_note_count": None,
                       "max_total_count": None}),
            "mutation_v2": ((".json",), ("mutation",), {"min_mutation_score": 80.0, "max_pending_count": 0.0,
                                                        "max_survived_count": None, "max_no_coverage_count": None}),
            "code_health": ((".json",), ("code_health",), {"max_violation_count": 0.0, "max_error_count": 0.0,
                                                           "max_dry_failed": None, "max_worst_crap": None}),
            "junit": ((".xml",), ("property_test", "custom"), {"max_failures": 0.0, "max_errors": 0.0,
                                                               "min_tests": 1.0}),
            "lcov": ((".info", ".lcov"), ("code_health", "property_test", "custom"),
                     {"min_line_coverage": None, "min_changed_line_coverage": None}),
            "coverage_py": ((".json",), ("code_health", "property_test", "custom"),
                            {"min_line_coverage": None, "min_changed_line_coverage": None}),
            "flag_audit": ((".json",), ("flag_audit",), {"max_undeclared": 0.0, "max_stale": 0.0, "max_missing_owner": 0.0,
                                                         "max_missing_default": 0.0, "max_untested_branches": None}),
            "otel_traces": ((".json", ".jsonl"), ("o11y_check",),
                            {"min_spans": 1.0, "max_error_spans": 0.0, "max_orphan_spans": 0.0,
                             "max_p95_duration_ms": None, "max_duration_ms": None}),
            "cobertura": ((".xml",), ("code_health", "property_test", "custom"),
                          {"min_line_coverage": None, "min_changed_line_coverage": None}),
            "jacoco": ((".xml",), ("code_health", "property_test", "custom"),
                       {"min_line_coverage": None, "min_branch_coverage": None}),
            "journey_perf": ((".json",), ("custom",), {}),
        }
        for pid, (suffixes, kinds, thresholds) in expected.items():
            parser = registries.REPORT_PARSER_REGISTRY.get(pid)
            with self.subTest(parser=pid):
                self.assertEqual((parser.suffixes, parser.hook_kinds, parser.max_bytes),
                                 (suffixes, kinds, 16 * 1024 * 1024))
                self.assertEqual({t.key: t.default for t in parser.thresholds if not t.opt_in}, thresholds)
                self.assertEqual({t.key: t.default for t in parser.thresholds if t.opt_in},
                                 {"max_dynamic": None, "max_unreferenced": None} if pid == "flag_audit" else {})
                self.assertIs(getattr(parser, "supports_required_attributes", False), pid == "otel_traces")
                self.assertIs(getattr(parser, "supports_required_events", False), pid == "otel_traces")
                self.assertIs(getattr(parser, "supports_quarantined_tests", False), pid == "junit")
                self.assertIs(getattr(parser, "supports_journeys", False), pid == "journey_perf")

    def test_findings_are_capped_with_the_true_count(self) -> None:
        cases = {
            "sarif": sarif(*({"level": "warning", "message": {"text": f"w{i}"}} for i in range(45))),
            "mutation_v2": mutation(*(["Survived"] * 30 + ["NoCoverage"] * 15 + ["Killed"] * 5)),
            "code_health": health(violations=[fn(f"f{i}", 11.0, i + 1) for i in range(40)],
                                  errors=[f"e{i}" for i in range(5)]),
            "flag_audit": flag_audit([flag(f"f{i}", owner="") for i in range(40)],
                                     [{"key": f"u{i}", "file": "a.py"} for i in range(5)]),
            "junit": junit(*(case(f"t{i}", "failure" if i % 3 else "error") for i in range(45)), case("ok")),
        }
        for pid, data in cases.items():
            with self.subTest(parser=pid):
                summary = _parse(pid, data)
                self.assertEqual((summary.finding_count, len(summary.findings)), (45, MAX_REPORT_FINDINGS))

    def test_finding_text_is_scrubbed_single_line_and_capped(self) -> None:
        cases = {
            "sarif": lambda text: sarif({"ruleId": text, "level": "error", "message": {"text": text}, "locations": [
                {"physicalLocation": {"artifactLocation": {"uri": text}}}]}),
            "mutation_v2": lambda text: _dump({"schemaVersion": "2", "files": {text: {"mutants": [
                {"status": "Survived", "mutatorName": text}]}}}),
            "code_health": lambda text: health(violations=[fn(text, 11.0, path=text)], errors=[text]),
            "flag_audit": lambda text: flag_audit([flag(text, status="stale", has_default=False)],
                                                  [{"key": text, "file": text, "line": 1}]),
            "junit": lambda text: junit(case(text, "failure", text, classname=text, file=text)),
        }
        texts = ("see holdout/s1.md", "ho\x1b[31mldout", "a\nb\rc\u2028d", "x" * 1000)
        for pid, build in cases.items():
            for text in texts:
                with self.subTest(parser=pid, text=text[:20]):
                    if pid == "junit" and "\x1b" in text:  # a C0 control character is not well-formed XML
                        self.assertRaises(ReportParseError, _parse, pid, build(text))
                        continue
                    for finding in _parse(pid, build(text)).findings:
                        for value in (finding.rule, finding.message, finding.path or ""):
                            self.assertNotIn("holdout", value.lower())
                            self.assertNotRegex(value, r"[\r\n\u2028\x1b]")
                            self.assertLessEqual(len(value), 240)
        long = _parse("code_health", health(errors=["y" * 1000])).findings[0].message
        self.assertEqual(long, "y" * 239 + "\u2026")
        self.assertEqual(_parse("code_health", health(errors=["a\nb holdout/x"])).findings[0].message, "[withheld: barrier]")

    def test_non_finite_and_oversized_input_fails_closed_before_decoding(self) -> None:
        bodies = (b'{"version": "2.1.0", "runs": [], "x": 1e400}', b'{"version": "2.1.0", "runs": [], "x": -Infinity}',
                  b"[" * 100000 + b"]" * 100000, b'{"x": ' + b"9" * 5000 + b"}")
        for pid in registries.REPORT_PARSER_REGISTRY.ids():
            for data in bodies:
                with self.subTest(parser=pid, data=data[:30]), self.assertRaises(ReportParseError):
                    _parse(pid, data)
            with self.subTest(parser=pid), mock.patch("json.loads") as loads, self.assertRaises(ReportParseError):
                _parse(pid, b" " * (16 * 1024 * 1024 + 1))
            loads.assert_not_called()


if __name__ == "__main__":
    unittest.main()
