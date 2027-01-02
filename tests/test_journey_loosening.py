"""Journey-contract Gate Loosening (Unit 3): the pure `harness/reports.py:journey_loosening` rules (semantic identity edits,
directional bounds, removed / moved / invalid journeys, pinned ``probe`` / ``fixtures`` paths) and their wiring into
`detect_harness_gate_loosening`, which `harness check`, `harness audit` and Mechanical Verification share."""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _write, approve_test_repo, harness_cli
from tests import test_journey_contracts as jc

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness.reports import journey_loosening
from factonio.harness.loosening import detect_harness_gate_loosening, merge_gate
from factonio.harness.schema import any_match, unchecked_gate


_journey_repo, hook, journey, report = jc._journey_repo, jc.hook, jc.journey, jc.report


def _hooks(**overrides: Any) -> list[dict[str, Any]]:
    return [hook(report=report(journey(**overrides)))]


def _reasons(base: list[dict[str, Any]], live: list[dict[str, Any]], changed: Any = ()) -> list[str]:
    return [f["reason"] for f in journey_loosening(base, live, None if changed is None else list(changed), match=any_match)]


def _ceiling(**overrides: Any) -> dict[str, Any]:
    return {"value": 3000, "owner": "OWNER-TEXT", "reason": "REASON-TEXT", "review_by": "2027-01-31", **overrides}


IDENTITY_EDITS: dict[str, dict[str, Any]] = {
    "trigger": {"trigger": "SECRET-TRIGGER clicks"},
    "end_boundary": {"end_boundary": {"description": "first workstream row rendered", "signal": "sidebar.spinner"}},
    "scope": {"scope": "end_to_end", "proxy_of": None},
    "proxy_of": {"proxy_of": "another surface"},
    "provider": {"provider": "simulated"},
    "phase": {"phase": "completion"},
    "cache": {"cache": "warm"},
    "statistic": {"statistic": "p50"},
    "workload.description": {"workload": {"description": "tiny home", "scale": {"workstreams": 177}}},
    "workload.scale": {"workload": {"description": "seeded home", "scale": {"workstreams": 177, "cards": 9}}},
    "concurrency": {"concurrency": 8},
    "environment": {"environment": "laptop"},
    "production_slo": {"production_slo": "p99 < 1 s"},
    "samples.warmup": {"samples": {"min": 5, "warmup": 3, "max_failures": 0, "timeout_ms": 10000}},
    "probe": {"probe": "tools/other_probe.py"},
}

LOOSENINGS: dict[str, dict[str, Any]] = {
    "raises `target` from 2000 to 2000.001 ms": {"target": 2000.001},
    "relaxes `target_comparison` from `lt` to `le`": {"target_comparison": "le"},
    "lowers `samples.min` from 5 to 4": {"samples": {"min": 4, "warmup": 1, "max_failures": 0, "timeout_ms": 10000}},
    "lowers `workload.scale.workstreams` from 177 to 176": {
        "workload": {"description": "seeded home", "scale": {"workstreams": 176}}},
    "raises `samples.max_failures` from 0 to 1": {
        "samples": {"min": 5, "warmup": 1, "max_failures": 1, "timeout_ms": 10000}},
    "raises `samples.timeout_ms` from 10000 to 10001 ms": {
        "samples": {"min": 5, "warmup": 1, "max_failures": 0, "timeout_ms": 10001}},
    "drops its `fixtures` glob `fixtures/home/**`": {"fixtures": []},
    "adds a `ceiling`": {"ceiling": _ceiling()},
}

TIGHTENINGS: dict[str, dict[str, Any]] = {
    "lower target": {"target": 1999.999},
    "more and stricter samples": {"samples": {"min": 6, "warmup": 1, "max_failures": 0, "timeout_ms": 9999}},
    "larger workload": {"workload": {"description": "seeded home", "scale": {"workstreams": 500}}},
    "added fixtures glob": {"fixtures": ["fixtures/home/**", "fixtures/more/*.json"]},
}


class TestJourneyLooseningRules(unittest.TestCase):
    def test_an_unchanged_contract_is_never_flagged(self) -> None:
        self.assertEqual(_reasons(_hooks(), copy.deepcopy(_hooks())), [])

    def test_every_identity_field_edit_is_loosening_without_echoing_free_text(self) -> None:
        for label, edit in IDENTITY_EDITS.items():
            with self.subTest(field=label):
                reasons = _reasons(_hooks(), _hooks(**edit))
                self.assertIn(f"changes its identity field `{label}`", reasons)
                self.assertNotIn("SECRET", " ".join(reasons))

    def test_each_weaker_bound_is_one_finding_naming_both_values(self) -> None:
        for reason, edit in LOOSENINGS.items():
            with self.subTest(reason=reason):
                self.assertEqual(_reasons(_hooks(), _hooks(**edit)), [reason])

    def test_tightening_and_new_journeys_or_hooks_are_free(self) -> None:
        for label, edit in TIGHTENINGS.items():
            with self.subTest(case=label):
                self.assertEqual(_reasons(_hooks(), _hooks(**edit)), [])
        le = _hooks(target_comparison="le")
        self.assertEqual(_reasons(le, _hooks(target_comparison="lt")), [])
        added = [hook(report=report(journey(), journey(id="app.new", probe="tools/new.py"))),
                 hook(name="more", report=report(journey(id="app.other")))]
        self.assertEqual(_reasons(_hooks(), added, changed=["tools/new.py"]), [])
        self.assertEqual(_reasons([], _hooks(), changed=["tools/probe.py"]), [])

    def test_ceiling_direction(self) -> None:
        base = _hooks(ceiling=_ceiling())
        self.assertEqual(_reasons(base, _hooks()), [])  # removed
        for free in (_ceiling(value=2500), _ceiling(review_by="2027-01-01"),
                     _ceiling(owner="new owner", reason="new reason")):
            self.assertEqual(_reasons(base, _hooks(ceiling=free)), [], free)
        self.assertEqual(_reasons(base, _hooks(ceiling=_ceiling(value=3000.5, review_by="2027-02-01"))),
                         ["raises `ceiling.value` from 3000 to 3000.5 ms",
                          "moves `ceiling.review_by` later from 2027-01-31 to 2027-02-01"])
        self.assertNotIn("TEXT", " ".join(_reasons(base, _hooks(ceiling=_ceiling(value=4000)))))

    def test_removed_moved_invalid_and_duplicated_journeys(self) -> None:
        base = _hooks()
        self.assertEqual(journey_loosening(base, [hook(report=report(journey(id="app.other")))], [], match=any_match),
                         [{"hook": "journeys", "journey": "app.cold-open", "reason": "removes the journey"}])
        self.assertEqual(_reasons(base, [{"name": "journeys", "kind": "custom", "command": "true"}]),
                         ["removes the journey"])
        moved = [hook(report=report(journey(id="app.other"))), hook(name="perf", report=report(journey()))]
        self.assertEqual(journey_loosening(base, moved, [], match=any_match),
                         [{"hook": "journeys", "journey": "app.cold-open", "reason": "moves the journey to hook 'perf'"}])
        invalid = "replaces hook 'journeys''s journey contracts with invalid ones"
        for live in (_hooks(target=0), _hooks(statistic="p99"), [hook(optional=True)], [hook(report="junk")]):
            self.assertEqual(_reasons(base, live), [invalid], live)
        twice = [hook(), hook(name="perf", report=report(journey()))]
        self.assertEqual(_reasons(base, twice), ["declares the journey more than once"])

    def test_an_invalid_or_journey_free_base_protects_nothing(self) -> None:
        for base in (_hooks(target=0), [hook(optional=True)], [{"name": "x", "kind": "custom", "command": "true"}],
                     [{"name": "j", "kind": "custom", "command": "t", "report": {"parser": "junit", "path": "r.xml"}}],
                     ["not a hook", {"name": " "}], [{**hook(), "name": " "}]):
            self.assertEqual(journey_loosening(base, [], None, match=any_match), [], base)

    def test_pinned_probe_and_fixture_changes_cover_both_rename_sides(self) -> None:
        base = _hooks()
        pinned = "changes its pinned `probe` / `fixtures` file(s) "
        self.assertEqual(_reasons(base, base, ["tools/probe.py", "src/app.py"]), [pinned + "tools/probe.py"])
        # a rename appears as its deleted old path and its added new path: either side alone is enough
        self.assertEqual(_reasons(base, base, ["fixtures/home/a.json"]), [pinned + "fixtures/home/a.json"])
        self.assertEqual(_reasons(base, base, ["fixtures/home/new/b.json", "elsewhere/b.json"]),
                         [pinned + "fixtures/home/new/b.json"])
        moved_fixtures = _hooks(fixtures=["fixtures/home/**", "data/*.csv"])
        self.assertEqual(_reasons(base, moved_fixtures, ["data/x.csv"]), [pinned + "data/x.csv"])
        many = [f"fixtures/home/{i}.json" for i in range(7)]
        self.assertEqual(_reasons(base, base, many),
                         [pinned + ", ".join(sorted(many)[:5]) + " (+2 more)"])
        self.assertEqual(_reasons(base, base, many[:5]), [pinned + ", ".join(many[:5])])
        self.assertEqual(_reasons(base, base, ["src/app.py"]), [])

    def test_a_failed_path_comparison_fails_closed(self) -> None:
        self.assertEqual(_reasons(_hooks(), _hooks(), None),
                         ["cannot compare its pinned `probe` / `fixtures` files with the base"])
        self.assertEqual(_reasons([], _hooks(), None), [])


class TestJourneyLooseningGate(unittest.TestCase):
    """`detect_harness_gate_loosening` and the `harness check` / `audit` CLI on a committed journey harness."""

    def _edit(self, repo: Path, **overrides: Any) -> None:
        manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
        manifest["hooks"] = [h for h in manifest["hooks"] if h["name"] != "journeys"] + _hooks(**overrides)
        _write(repo, ".factonio/harness.json", json.dumps(manifest, indent=2))

    def test_loosened_contract_is_reported_by_check_and_audit(self) -> None:
        run = harness_cli()
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, _hooks())
            base = _git(repo, "rev-parse", "HEAD")
            self._edit(repo, target=2500)
            _commit_all(repo, "relax the target")
            entry = {"hook": "journeys", "journey": "app.cold-open", "reason": "raises `target` from 2000 to 2500 ms"}
            gate = detect_harness_gate_loosening(repo, base)
            self.assertEqual((gate["loosened"], gate["loosened_journeys"]), (True, [entry]))
            self.assertIn(f"Gate loosening: journey 'app.cold-open' of hook 'journeys' raises `target` from 2000 to "
                          f"2500 ms (vs {base[:12]})", gate["findings"])
            for argv in (("check", str(repo), "--base", base), ("audit", str(repo), "--base", base)):
                with self.subTest(argv=argv):
                    _, out, _ = run("harness", *argv, "--json")
                    payload = json.loads(out)
                    self.assertEqual(payload["gate_loosening"]["loosened_journeys"], [entry])
                    self.assertTrue(payload["gate_loosening"]["loosened"])
            code, _, _ = run("harness", "check", str(repo), "--base", base, "--json")
            self.assertEqual(code, 1)

    def test_tightening_keeps_the_gate_clean_and_legacy_repos_never_diff(self) -> None:
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, _hooks())
            base = _git(repo, "rev-parse", "HEAD")
            self._edit(repo, target=1500, ceiling=None)
            _write(repo, "src/app.py", "x = 1\n")
            _commit_all(repo, "tighten")
            gate = detect_harness_gate_loosening(repo, base)
            self.assertEqual((gate["loosened"], gate["loosened_journeys"], gate["findings"]), (False, [], []))
            legacy = _journey_repo(home / "legacy", [{"name": "lint", "kind": "static_check", "command": "true"}])
            with mock.patch("factonio.harness.loosening.changed_files") as probe:
                self.assertEqual(detect_harness_gate_loosening(legacy, "HEAD")["loosened_journeys"], [])
            probe.assert_not_called()

    def test_committed_rename_of_a_fixture_and_a_working_tree_probe_edit(self) -> None:
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, _hooks())
            _write(repo, "fixtures/home/seed.json", "{}\n")
            base = _commit_all(repo, "seed fixture")
            _git(repo, "mv", "fixtures/home/seed.json", "seed.json")
            _commit_all(repo, "move the fixture out of the pinned glob")
            reasons = [f["reason"] for f in detect_harness_gate_loosening(repo, base)["loosened_journeys"]]
            self.assertEqual(reasons, ["changes its pinned `probe` / `fixtures` file(s) fixtures/home/seed.json"])
            _write(repo, "tools/probe.py", "print('faster')\n")
            reasons = [f["reason"] for f in detect_harness_gate_loosening(repo)["loosened_journeys"]]
            self.assertEqual(reasons, ["changes its pinned `probe` / `fixtures` file(s) tools/probe.py"])

    def test_a_failed_git_comparison_flags_every_committed_journey(self) -> None:
        def broken(root: Path, sha: Any, **kw: Any) -> list[str]:
            kw["failed"].append("git diff")
            return []

        with isolated_hermes_home() as home:
            repo = _journey_repo(home, _hooks())
            with mock.patch("factonio.harness.loosening.changed_files", side_effect=broken):
                gate = detect_harness_gate_loosening(repo, "HEAD")
            self.assertEqual([f["reason"] for f in gate["loosened_journeys"]],
                             ["cannot compare its pinned `probe` / `fixtures` files with the base"])
            self.assertTrue(gate["loosened"])

    def test_existing_report_findings_stay_and_merge_gate_dedupes_journey_entries(self) -> None:
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, _hooks())
            base = _git(repo, "rev-parse", "HEAD")
            self._edit(repo, target=0)
            gate = detect_harness_gate_loosening(repo, base)
            self.assertEqual(gate["loosened_report_hooks"], ["journeys"])
            self.assertEqual([f["reason"] for f in gate["loosened_journeys"]],
                             ["replaces hook 'journeys''s journey contracts with invalid ones"])
            merged = merge_gate(gate, {**copy.deepcopy(gate), "loosened_journeys": [
                *gate["loosened_journeys"], {"hook": "h", "journey": "j", "reason": "r"}]})
            self.assertEqual(merged["loosened_journeys"],
                             [*gate["loosened_journeys"], {"hook": "h", "journey": "j", "reason": "r"}])
            self.assertEqual(merged["findings"], gate["findings"])
            self.assertEqual(merge_gate(unchecked_gate(None), gate)["loosened_journeys"], gate["loosened_journeys"])

    def test_mechanical_verify_and_run_mechanical_checks_report_structured_journeys(self) -> None:
        from factonio.harness import run_mechanical_checks, run_mechanical_verify_local
        from factonio.repos import add_repo

        entry = {"hook": "journeys", "journey": "app.cold-open", "reason": "raises `target` from 2000 to 2500 ms"}
        with isolated_hermes_home() as home:
            repo = _journey_repo(home, _hooks())
            base = _git(repo, "rev-parse", "HEAD")
            self._edit(repo, target=2500)
            head = _commit_all(repo, "relax the target")
            add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
            approve_test_repo("acme/svc")
            res = run_mechanical_verify_local("acme/svc", head_sha=head, base_ref=base)
            self.assertEqual((res["mechanical_checks"]["status"], res["gate_loosening"]["loosened"]), ("fail", True))
            self.assertEqual(res["gate_loosening"]["loosened_journeys"], [entry])
            self.assertIn(f"Gate loosening: journey 'app.cold-open' of hook 'journeys' raises `target` from 2000 to "
                          f"2500 ms (vs {base[:12]})", res["gate_loosening"]["findings"])
            mech = run_mechanical_checks("acme/svc", base_ref=base)
            self.assertFalse(mech["ok"])
            self.assertEqual((mech["gate_loosening"]["loosened"], mech["gate_loosening"]["loosened_journeys"]),
                             (True, [entry]))
            _git(repo, "rm", "-rq", ".factonio")
            gone = _commit_all(repo, "drop the harness")
            res = run_mechanical_verify_local("acme/svc", head_sha=gone, base_ref=base)
            self.assertEqual(res["mechanical_checks"]["status"], "fail")
            self.assertEqual(res["gate_loosening"]["loosened_journeys"],
                             [{"hook": "journeys", "journey": "app.cold-open", "reason": "removes the journey"}])
            self.assertIn("Gate loosening: .factonio/harness.json committed at the base was removed",
                          res["gate_loosening"]["findings"])

    def test_journey_free_mechanical_results_keep_their_legacy_shape(self) -> None:
        from factonio.harness import run_mechanical_checks, run_mechanical_verify_local
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            repo = _journey_repo(home, [{"name": "lint", "kind": "static_check", "command": "true"}])
            base = _git(repo, "rev-parse", "HEAD")
            add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
            approve_test_repo("acme/svc")
            res = run_mechanical_verify_local("acme/svc", head_sha=base, base_ref=base)
            self.assertEqual(res["gate_loosening"], {"checked": True, "loosened": False, "findings": []})
            self.assertNotIn("gate_loosening", run_mechanical_checks("acme/svc", base_ref=base))

    def test_setup_tamper_merge_and_scrub_keep_public_journey_entries(self) -> None:
        from factonio.harness import mechanical_verify as mv
        from factonio.harness.mechanical_checks import public_gate

        hidden = ("/secret/holdout",)
        raw = {"checked": True, "loosened": True, "findings": ["Gate loosening: x"], "loosened_journeys": [
            {"hook": "journeys", "journey": "app.cold-open", "reason": "changes /secret/holdout/a.json"}, "junk"]}
        scrubbed = {"hook": "journeys", "journey": "app.cold-open", "reason": "[withheld: barrier]"}
        self.assertEqual(public_gate(raw, ["removed"], hidden), {
            "checked": True, "loosened": True, "findings": ["removed", "Gate loosening: x"],
            "loosened_journeys": [scrubbed]})
        legacy = {"checked": True, "loosened": False, "findings": [], "loosened_journeys": []}
        self.assertEqual(public_gate(legacy, [], ()), {"checked": True, "loosened": False, "findings": []})
        second = {**raw, "loosened_journeys": [*raw["loosened_journeys"], {"hook": "h", "journey": "j", "reason": "r"}]}
        facade = mock.Mock()
        facade.return_value.detect_harness_gate_loosening.side_effect = [raw, second]
        with mock.patch.object(mv, "facade", facade), mock.patch.object(mv, "_removed_harness_files", return_value=[]):
            merged = mv._tamper_gate(Path("/w"), ("base", "head", "base"), hidden)
        self.assertEqual(merged["loosened_journeys"], [scrubbed, {"hook": "h", "journey": "j", "reason": "r"}])
        self.assertEqual(merged["findings"], ["Gate loosening: x"])
        facade.return_value.detect_harness_gate_loosening.side_effect = OSError("broken /w")
        with mock.patch.object(mv, "facade", facade):
            self.assertNotIn("loosened_journeys", mv._tamper_gate(Path("/w"), ("base",), hidden))
        result = {"public_errors": [], "formal_spec": {"errors": []}, "git_advisories": {},
                  "gate_loosening": {"findings": [], "loosened_journeys": [
                      {"hook": "h", "journey": "j", "reason": "changes /tmp/clone-1/x.json"}]}}
        out = mv._scrub_worktree_paths(result, ("/tmp/clone-1",), ())
        self.assertIn("changes /tmp/clone-1/x.json", json.dumps(out["gate_loosening"]))

if __name__ == "__main__":
    unittest.main()
