"""Journey contracts (Unit 1): the strict ``report.journeys`` schema of a required, schema-v4 ``journey_perf`` hook
(`foundation/journey_contract.py`, `registries.validate_report_config`, `harness/schema.py`), the canonical config
round trip, the probe-file rule of `harness check`, the read-only `harness journeys` listing and the fail-closed
evaluation stub (every contracted journey is ``evaluation_unavailable`` until evidence evaluation lands)."""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from pathlib import Path
from typing import Any

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _make_repo, harness_cli

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.journey_contract import MIN_SAMPLES_FOR, validate_journey, validate_journeys
from factonio.foundation.ports import ReportSummary
from factonio.foundation.registries import validate_report_config
from factonio.harness import schema as hs
from factonio.harness.reports import evaluate_report


def journey(**overrides: Any) -> dict[str, Any]:
    """A valid proxy journey contract; ``overrides`` replace (``None`` deletes) top-level keys."""
    raw: dict[str, Any] = {
        "id": "app.cold-open", "trigger": "user opens the sidebar",
        "end_boundary": {"description": "first workstream row rendered", "signal": "sidebar.rows"},
        "scope": "proxy", "proxy_of": "desktop sidebar cold open", "provider": "none", "phase": "first_useful_result",
        "cache": "cold", "metric": "latency", "statistic": "max", "unit": "ms", "target": 2000,
        "target_comparison": "lt", "workload": {"description": "seeded home", "scale": {"workstreams": 177}},
        "concurrency": 1, "environment": "ci linux x86_64",
        "samples": {"min": 5, "warmup": 1, "max_failures": 0, "timeout_ms": 10000},
        "probe": "tools/probe.py", "fixtures": ["fixtures/home/**"],
    }
    for key, value in overrides.items():
        if value is None:
            raw.pop(key, None)
        else:
            raw[key] = value
    return raw


def report(*journeys: dict[str, Any], path: str = "build/journeys.json") -> dict[str, Any]:
    return {"parser": "journey_perf", "path": path, "journeys": list(journeys) or [journey()]}


def hook(name: str = "journeys", **overrides: Any) -> dict[str, Any]:
    return {"name": name, "kind": "custom", "command": "python3 tools/probe.py", "optional": False,
            "report": report(), **overrides}


class TestJourneyContractSchema(unittest.TestCase):
    def test_a_valid_contract_round_trips_canonically(self) -> None:
        raw = journey(fixtures=["z/**", "a/*.json"], target_comparison=None,
                      workload={"description": "w", "scale": {"rows": 3, "cards": 2}},
                      ceiling={"value": 3000, "owner": "sidebar owner", "reason": "known slow path",
                               "review_by": "2027-01-31"}, production_slo="p99 < 1 s in prod")
        config = validate_report_config(report(raw), hook_kind="custom")
        canonical = config.to_dict()
        self.assertEqual(validate_report_config(canonical, hook_kind="custom"), config)
        self.assertEqual(validate_report_config(json.loads(json.dumps(canonical)), hook_kind="custom").to_dict(),
                         canonical)
        entry = canonical["journeys"][0]
        self.assertEqual(list(entry), sorted(entry))
        self.assertEqual((entry["target_comparison"], entry["target"], entry["fixtures"], entry["workload"]["scale"]),
                         ("le", 2000.0, ["a/*.json", "z/**"], {"cards": 2, "rows": 3}))
        self.assertEqual(entry["ceiling"], {"owner": "sidebar owner", "reason": "known slow path",
                                            "review_by": "2027-01-31", "value": 3000.0})
        self.assertEqual(canonical["thresholds"], {})
        self.assertNotIn("proxy_of", validate_journey(journey(scope="end_to_end", proxy_of=None)).to_dict())

    def test_strict_lt_is_distinct_from_the_le_default(self) -> None:
        lt, le = (validate_report_config(report(journey(target_comparison=c)), hook_kind="custom").to_dict()
                  for c in ("lt", "le"))
        self.assertNotEqual(lt, le)
        self.assertEqual(le, validate_report_config(report(journey(target_comparison=None)), hook_kind="custom")
                         .to_dict())

    def test_every_key_but_the_four_optional_ones_is_required(self) -> None:
        optional = {"proxy_of", "target_comparison", "production_slo", "ceiling"}
        for key in sorted(set(journey()) - optional):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_journey(journey(**{key: None}))
        for path in (("end_boundary", "signal"), ("workload", "scale"), ("samples", "timeout_ms"),
                     ("samples", "warmup")):
            raw = journey()
            del raw[path[0]][path[1]]
            with self.subTest(path=path), self.assertRaises(ValueError):
                validate_journey(raw)

    def test_malformed_or_ambiguous_contracts_fail_closed(self) -> None:
        ceiling = {"value": 3000, "owner": "o", "reason": "r", "review_by": "2027-01-31"}
        bad: dict[str, dict[str, Any]] = {
            "unknown key": {"extra": 1}, "proxy without proxy_of": {"proxy_of": None},
            "end_to_end with proxy_of": {"scope": "end_to_end"},
            "end_to_end simulated": {"scope": "end_to_end", "proxy_of": None, "provider": "simulated"},
            "unknown target_comparison": {"target_comparison": "lte"}, "unknown statistic": {"statistic": "p75"},
            "unknown scope": {"scope": "e2e"}, "unknown phase": {"phase": "done"}, "unknown cache": {"cache": "hot"},
            "metric other than latency": {"metric": "throughput"}, "unit other than ms": {"unit": "s"},
            "zero target": {"target": 0}, "negative target": {"target": -1}, "bool target": {"target": True},
            "string target": {"target": "2000"}, "nan target": {"target": float("nan")},
            "infinite target": {"target": float("inf")}, "overflowing target": {"target": 10**400},
            "ceiling equal to target": {"ceiling": {**ceiling, "value": 2000}},
            "ceiling below target": {"ceiling": {**ceiling, "value": 10}},
            "malformed review_by": {"ceiling": {**ceiling, "review_by": "2027-02-30"}},
            "loose review_by": {"ceiling": {**ceiling, "review_by": "2027-1-31"}},
            "unknown ceiling key": {"ceiling": {**ceiling, "renew": True}},
            "bad id": {"id": "App Open"}, "padded trigger": {"trigger": " opens "},
            "multi-line environment": {"environment": "a\nb"}, "empty trigger": {"trigger": ""},
            "bad signal": {"end_boundary": {"description": "d", "signal": "Rows Rendered"}},
            "zero concurrency": {"concurrency": 0}, "float concurrency": {"concurrency": 1.0},
            "bool concurrency": {"concurrency": True},
            "empty scale": {"workload": {"description": "w", "scale": {}}},
            "zero scale": {"workload": {"description": "w", "scale": {"rows": 0}}},
            "zero timeout": {"samples": {"min": 5, "warmup": 0, "max_failures": 0, "timeout_ms": 0}},
            "negative warmup": {"samples": {"min": 5, "warmup": -1, "max_failures": 0, "timeout_ms": 1}},
            "absolute probe": {"probe": "/tmp/probe.py"}, "dotdot probe": {"probe": "tools/../probe.py"},
            "git probe": {"probe": ".git/hooks/probe"}, "glob probe": {"probe": "tools/*.py"},
            "directory probe": {"probe": "tools/"}, "absolute fixture": {"fixtures": ["/etc/**"]},
            "duplicate fixture": {"fixtures": ["a/**", "a/**"]}, "git fixture": {"fixtures": [".git/**"]},
            "fixtures not a list": {"fixtures": "a/**"},
        }
        for why, overrides in bad.items():
            with self.subTest(why), self.assertRaises(ValueError):
                validate_journey(journey(**overrides))

    def test_percentiles_need_enough_samples_to_differ_from_the_maximum(self) -> None:
        self.assertEqual(dict(MIN_SAMPLES_FOR), {"p50": 2, "p90": 10, "p95": 20, "p99": 100, "max": 1})
        for statistic, least in MIN_SAMPLES_FOR.items():
            with self.subTest(statistic=statistic):
                ok = journey(statistic=statistic, samples={"min": least, "warmup": 0, "max_failures": 0,
                                                           "timeout_ms": 5})
                self.assertEqual(validate_journey(ok).samples_min, least)
                if least > 1:
                    with self.assertRaises(ValueError):
                        validate_journey(journey(statistic=statistic, samples={**ok["samples"], "min": least - 1}))

    def test_journey_lists_are_bounded_and_ids_unique(self) -> None:
        with self.assertRaises(ValueError):
            validate_journeys([])
        with self.assertRaises(ValueError):
            validate_journeys([journey(), journey()])
        with self.assertRaises(ValueError):
            validate_journeys([journey(id=f"j{i}") for i in range(33)])
        self.assertEqual([j.id for j in validate_journeys([journey(id="b"), journey(id="a")])], ["a", "b"])

    def test_journeys_belong_to_journey_perf_only_and_journey_perf_requires_them(self) -> None:
        with self.assertRaises(ValueError):
            validate_report_config({"parser": "journey_perf", "path": "build/j.json"}, hook_kind="custom")
        with self.assertRaises(ValueError):
            validate_report_config({"parser": "junit", "path": "b/j.xml", "journeys": [journey()]}, hook_kind="custom")
        for kind in ("o11y_check", "property_test", "static_check"):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                validate_report_config(report(), hook_kind=kind)
        with self.assertRaises(ValueError):
            validate_report_config({**report(), "thresholds": {"max_p95_ms": 1}}, hook_kind="custom")

    def test_the_documented_contract_example_validates(self) -> None:
        text = (PLUGIN_ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
        section = text.split("#### Contract schema", 1)[1].split("\n### ", 1)[0]
        blocks = section.split("```json\n")[1:]
        self.assertEqual(len(blocks), 1)
        contract = validate_journey(json.loads(blocks[0].split("```", 1)[0]))
        self.assertEqual((contract.statistic, contract.target, contract.target_comparison), ("max", 2000.0, "lt"))

    def test_legacy_reports_never_opt_in(self) -> None:
        for raw, kind in (({"parser": "junit", "path": "b/j.xml"}, "custom"),
                          ({"parser": "otel_traces", "path": "b/t.json"}, "o11y_check")):
            with self.subTest(parser=raw["parser"]):
                config = validate_report_config(raw, hook_kind=kind)
                self.assertEqual((config.journeys, "journeys" in config.to_dict()), ((), False))


class TestJourneyHookRules(unittest.TestCase):
    def test_a_journey_hook_must_be_required(self) -> None:
        self.assertEqual(hs.validate_hooks([hook()])[0]["report"]["journeys"][0]["id"], "app.cold-open")
        with self.assertRaisesRegex(ValueError, "must be required"):
            hs.validate_hooks([hook(optional=True)])

    def test_journey_ids_are_unique_across_the_manifest(self) -> None:
        other = hook("other", report=report(journey(), path="build/other.json"))
        with self.assertRaisesRegex(ValueError, "both declare journey 'app.cold-open'"):
            hs.validate_hooks([hook(), other])
        renamed = hook("other", report=report(journey(id="app.warm-open"), path="build/other.json"))
        self.assertEqual(len(hs.validate_hooks([hook(), renamed])), 2)

    def test_pathological_fixture_globs_fail_closed(self) -> None:
        with self.assertRaisesRegex(ValueError, "wildcards"):
            hs.validate_hooks([hook(report=report(journey(fixtures=["/".join(["*"] * 40)])))])

    def test_journey_perf_needs_a_schema_v4_manifest(self) -> None:
        phases = {key: [] for key in ("launch", "doctor", "drive", "evidence", "cleanup")}
        manifest = {"schema_version": 4, "phases": phases, "feature_map": [], "hooks": [hook()]}
        self.assertEqual(hs.validate_manifest(manifest), [])
        want = "hooks[0].report parser 'journey_perf' requires a schema_version 4 harness.json"
        self.assertIn(f"harness.json {want}", hs.validate_manifest({**manifest, "schema_version": 3}))
        self.assertIn(want, hs.hook_report_version_errors(None, [hook()]))


class TestEvaluationStub(unittest.TestCase):
    def test_every_contracted_journey_fails_closed_as_evaluation_unavailable(self) -> None:
        config = validate_report_config(report(journey(), journey(id="app.warm-open")), hook_kind="custom")
        res = evaluate_report(config, ReportSummary("journey_perf", {"journeys": 2, "samples": 40}, (), 0))
        self.assertFalse(res["ok"])
        self.assertEqual(res["violations"], [
            f"evaluation_unavailable: journey `{j}` evidence cannot be evaluated by this Factonio version"
            for j in ("app.cold-open", "app.warm-open")])


def _journey_repo(home: Path, hooks: list[dict[str, Any]]) -> Path:
    """A committed schema-v4 Harness (never approved) plus ``tools/probe.py``."""
    from factonio.harness import bootstrap_verify_harness

    repo = _make_repo(home)
    (repo / "tools").mkdir()
    (repo / "tools" / "probe.py").write_text("print('probe')\n", encoding="utf-8")
    res = bootstrap_verify_harness(str(repo), hooks=hooks)
    assert res["written"], res
    _commit_all(repo, "journey harness")
    return repo


class TestJourneyCheckAndListing(unittest.TestCase):
    def test_check_rejects_a_probe_that_is_not_a_regular_checkout_file(self) -> None:
        from factonio.harness import check_harness

        run = harness_cli()
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, [hook()])
            self.assertEqual(check_harness(str(repo))["manifest_errors"], [])
            want = "hook 'journeys' journey 'app.cold-open' probe 'tools/probe.py' is not a regular, non-symlink file"
            (home / "outside.py").write_text("x\n", encoding="utf-8")
            for why, swap in (("missing", lambda p: None), ("symlink", lambda p: p.symlink_to(home / "outside.py")),
                              ("directory", lambda p: p.mkdir())):
                with self.subTest(why):
                    probe = repo / "tools" / "probe.py"
                    if probe.is_dir() and not probe.is_symlink():
                        probe.rmdir()
                    elif os.path.lexists(probe):
                        probe.unlink()
                    swap(probe)
                    code, out, _ = run("harness", "check", str(repo), "--json")
                    payload = json.loads(out)
                    self.assertEqual(code, 1)
                    self.assertTrue(any(want in e for e in payload["manifest_errors"]), payload["manifest_errors"])
            (repo / "tools" / "probe.py").rmdir()
            os.symlink("../api", repo / "tools" / "linkdir")
            relinked = hook(report=report(journey(probe="tools/linkdir/server.py")))
            from factonio.harness.check import journey_probe_errors
            self.assertEqual(len(journey_probe_errors(repo, [relinked])), 1)

    def test_journeys_lists_contracts_read_only_without_approval(self) -> None:
        run = harness_cli()
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, [hook(), {"name": "lint", "kind": "static_check", "command": "true"}])
            before = sorted((str(p), p.stat().st_mtime_ns) for p in home.rglob("*") if not p.is_symlink())
            code, out, _ = run("harness", "journeys", str(repo), "--json")
            payload = json.loads(out)
            self.assertEqual((code, payload["ok"], payload["errors"]), (0, True, []))
            want = {"hook": "journeys", **validate_report_config(report(), hook_kind="custom").to_dict()["journeys"][0]}
            self.assertEqual(payload["journeys"], [want])
            self.assertEqual(sorted((str(p), p.stat().st_mtime_ns) for p in home.rglob("*") if not p.is_symlink()),
                             before, "harness journeys wrote nothing")
            code, text, _ = run("harness", "journeys", str(repo))
            self.assertEqual(code, 0)
            self.assertIn("app.cold-open [journeys]: max < 2000 ms (proxy, first_useful_result, cold, signal "
                          "sidebar.rows)", text)

    def test_journeys_is_empty_without_contracts_and_fails_on_an_invalid_harness(self) -> None:
        run = harness_cli()
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, [{"name": "lint", "kind": "static_check", "command": "true"}])
            code, out, _ = run("harness", "journeys", str(repo), "--json")
            self.assertEqual((code, json.loads(out)["journeys"], json.loads(out)["ok"]), (0, [], True))
            manifest_path = repo / ".factonio" / "harness.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            broken = copy.deepcopy(manifest)
            broken["hooks"].append(hook(optional=True))
            manifest_path.write_text(json.dumps(broken), encoding="utf-8")
            code, out, _ = run("harness", "journeys", str(repo), "--json")
            payload = json.loads(out)
            self.assertEqual((code, payload["ok"], payload["journeys"]), (1, False, []))
            self.assertTrue(any("must be required" in e for e in payload["errors"]), payload["errors"])
            (repo / ".factonio" / "verify.md").unlink()
            manifest_path.unlink()
            code, out, _ = run("harness", "journeys", str(repo), "--json")
            self.assertEqual((code, json.loads(out)["ok"]), (1, False))

    def test_text_listing_keeps_every_declared_bound_exactly(self) -> None:
        run = harness_cli()
        precise = journey(target=2000.001, ceiling={"value": 2500.0000125, "owner": "sidebar owner",
                                                    "reason": "projection rewrite", "review_by": "2027-01-01"})
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, [hook(report=report(precise))])
            code, text, _ = run("harness", "journeys", str(repo))
            self.assertEqual(code, 0, text)
            self.assertIn("max < 2000.001 ms (", text)
            self.assertIn("ceiling 2500.0000125 ms until 2027-01-01", text)


class TestJourneyEvidenceStubAndCompatibility(unittest.TestCase):
    def test_evidence_without_any_journey_contract_fails_with_a_json_error(self) -> None:
        run = harness_cli()
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, [{"name": "lint", "kind": "static_check", "command": "true"}])
            for argv in (("harness", "journeys", str(repo), "--evidence", "build/journeys.json", "--json"),
                         ("harness", "journeys", "--evidence", "build/journeys.json", str(repo), "--json")):
                with self.subTest(argv=argv):
                    code, out, _ = run(*argv)
                    payload = json.loads(out)
                    self.assertEqual((code, payload["ok"], payload["journeys"]), (1, False, []))
                    self.assertIn("no journey contract is declared", payload["error"])
                    self.assertEqual(payload["errors"], [payload["error"]])
            code, text, _ = run("harness", "journeys", str(repo), "--evidence", "build/journeys.json")
            self.assertEqual(code, 1)
            self.assertIn("no journey contract is declared", text)
            code, out, _ = run("harness", "check", str(repo), "--evidence", "build/journeys.json", "--json")
            self.assertEqual((code, json.loads(out)["ok"]), (1, False))

    def test_evidence_for_declared_journeys_fails_closed_as_evaluation_unavailable(self) -> None:
        run = harness_cli()
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, [hook(report=report(journey(id="app.warm"), journey()))])
            evidence = repo / "build" / "journeys.json"
            evidence.parent.mkdir()
            evidence.write_text(json.dumps({"schema_version": 1, "head_sha": "a" * 40, "journeys": []}),
                                encoding="utf-8")
            code, out, _ = run("harness", "journeys", str(repo), "--evidence", str(evidence), "--json")
            payload = json.loads(out)
            self.assertEqual((code, payload["ok"]), (1, False))
            self.assertEqual([(j["id"], j["hook"], j["verdict"], [v["code"] for v in j["violations"]])
                              for j in payload["journeys"]],
                             [("app.cold-open", "journeys", "failed", ["evaluation_unavailable"]),
                              ("app.warm", "journeys", "failed", ["evaluation_unavailable"])])
            self.assertEqual(payload["errors"], [v["message"] for j in payload["journeys"] for v in j["violations"]])
            code, text, _ = run("harness", "journeys", str(repo), "--evidence", str(evidence))
            self.assertEqual(code, 1)
            self.assertIn("evaluation_unavailable: journey `app.warm`", text)
            code, out, _ = run("harness", "journeys", str(repo), "--json")
            self.assertEqual((code, json.loads(out)["ok"], len(json.loads(out)["journeys"])), (0, True, 2))

    def test_check_and_audit_always_report_an_empty_loosened_journeys_list(self) -> None:
        run = harness_cli()
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, [{"name": "lint", "kind": "static_check", "command": "true"}])
            for argv in (("check", str(repo)), ("check", str(repo), "--base", "HEAD"), ("audit", str(repo)),
                         ("audit", str(repo), "--base", "HEAD")):
                with self.subTest(argv=argv):
                    code, out, _ = run("harness", *argv, "--json")
                    gate = json.loads(out)["gate_loosening"]
                    self.assertEqual((code, gate["loosened"], gate["loosened_journeys"]), (0, False, []))


if __name__ == "__main__":
    unittest.main()
