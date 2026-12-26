"""Mechanical Verification while required remote CI is pending: local checks run at once, any local failure outranks the
wait, passed local work is combined with newer CI evidence without running again, and every reader of the resulting
receipt tells waiting from failing. Gate basics live in `tests/test_mechanical_verify_gate.py`.
"""

from __future__ import annotations

import copy
import sys
import unittest
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.orchestrator import mechanical_verify as omv
from factonio.orchestrator import run_mechanical_verify, spawn_verification_pair
from factonio.verification import formal as fv
from tests._harness_fixtures import _commit_all, _git, _write, approval_stubbed
from tests._mechanical_verify import (
    FORMAL, MECHANICAL_CHECKS, SHA, WORKSTREAM, _ci, _feature_repo, _receipt, _register_repo, start_change_base_stub,
)
from tests._repo_fixtures import TWO_VENDORS, _task_count
from tests.test_mechanical_verify_gate import _GateStub, _green, _receipt_rows, _RunnerSpy, _stacked_removal_repo

setUpModule = approval_stubbed(start_change_base_stub)

CI_WAIT = "remote CI pre-gate is pending"
SKIPPED = {"status": "skipped", "ran": False, "ok": True}
FAILED_CHECKS = {"mechanical_checks": {**MECHANICAL_CHECKS, "status": "fail", "ok": False, "hooks_ok": False},
                 "public_errors": ["Required hook 'arch' failed"]}


def _waiting(sha: str, *pending: str, **over: Any) -> dict[str, Any]:
    return _green(sha, **{"checks": {"passed": [], "failed": [], "pending": list(pending or ("ci",))},
                          "head_rollup_state": "PENDING", **over})


def _red(sha: str) -> dict[str, Any]:
    return _green(sha, checks={"passed": [], "failed": ["ci"], "pending": []}, head_rollup_state="FAILURE")


PENDING_CI = _ci("always", pr_gate_result=_waiting(SHA))


class _Pr:
    """PR #7 of a registered real checkout: ``verify`` counts forge reads (``gate``) and local runs (``spy``)."""

    def __init__(self, repo: Path, head: str, live: dict[str, Any]) -> None:
        self.repo, self.head, self.gate, self.spy = repo, head, _GateStub(live), _RunnerSpy()

    def verify(self, live: Optional[dict[str, Any]] = None, *, run: Any = run_mechanical_verify, **kw: Any) -> dict[str, Any]:
        self.gate.result = self.gate.result if live is None else live
        return run("acme/svc", WORKSTREAM, 7, **{"head_sha": self.head, "pr_gate_fn": self.gate,
                                                 "run_mechanical_checks_fn": self.spy, **kw})


@contextmanager
def _pr(policy: str = "always", *, harness: bool = True, specs: tuple[str, ...] = ()) -> Iterator[_Pr]:
    with isolated_hermes_home(stores=True) as home:
        repo, _, head = _feature_repo(home, harness=harness)
        _register_repo(repo, gate_verify_on_ci=policy, specs=specs)
        yield _Pr(repo, head, _waiting(head))


def _local_evidence(receipt: dict[str, Any]) -> dict[str, Any]:
    """Everything a receipt records but the remote CI result, the outcome derived with it and the asking round."""
    return {k: v for k, v in receipt.items() if k not in ("ci_gate", "status", "ok", "round_id")}


class TestPrecedence(unittest.TestCase):
    def test_each_local_blocker_outranks_the_ci_wait(self):
        blockers: dict[str, tuple[dict[str, Any], str]] = {
            "status": ({"mechanical_checks": {**MECHANICAL_CHECKS, "status": "fail"}}, "status is 'fail'"),
            "never run": ({"mechanical_checks": SKIPPED}, "skipped on a harnessed repository"),
            "formal failed": ({"formal_spec": {**FORMAL, "status": "fail"}}, "formal spec status is 'fail'"),
            "formal stale": ({"formal_spec": {**FORMAL, "in_sync": False}}, "without in_sync"),
            "loosened": ({"gate_loosening": {"checked": True, "loosened": True, "findings": ["x"]}}, "gate loosening"),
            "public error": ({"public_errors": ["lint failed"]}, "1 public_errors"),
            **{flag: ({"mechanical_checks": {**MECHANICAL_CHECKS, flag: False}}, flag)
               for flag in fv.MECHANICAL_CHECKS_FLAGS},
        }
        for label, (over, reason) in blockers.items():
            with self.subTest(label):
                receipt = _receipt(ci_gate=PENDING_CI, **over)
                self.assertEqual((receipt["status"], receipt["ok"], receipt["ci_gate"]["status"]),
                                 ("fail", False, "pending"))
                fail, waiting = fv.mechanical_verify_blocking_reasons(receipt)
                self.assertTrue(any(reason in r for r in fail), fail)
                self.assertEqual(waiting, [CI_WAIT])

    def test_clean_checks_wait_and_neither_blocked_outcome_validates_or_earns_a_fast_path(self):
        waiting = _receipt(ci_gate=PENDING_CI, scenarios=[])
        both = _receipt(ci_gate=PENDING_CI, formal_spec={**FORMAL, "status": "pending"}, scenarios=[])
        failed = _receipt(ci_gate=PENDING_CI, public_errors=["x"], scenarios=[])
        self.assertEqual([r["status"] for r in (waiting, both, failed)], ["pending", "pending", "fail"])
        self.assertEqual(fv.mechanical_verify_blocking_reasons(waiting), ([], [CI_WAIT]))
        self.assertEqual(fv.mechanical_verify_blocking_reasons(both), ([], [CI_WAIT, "formal spec is pending"]))
        for receipt in (waiting, both, failed):
            for forged in (receipt, {**receipt, "status": "pass", "ok": True}):
                self.assertFalse(fv.validate_mechanical_verify_receipt(forged, target_mode="pr", head_sha=SHA, pr_number=7)[0])
                self.assertFalse(fv.derive_fast_path_from_receipt(forged, rigor="standard")["fast_path_enabled"])

    def test_failed_ci_still_hides_local_results_and_a_historical_skipped_receipt_still_waits(self):
        red = _receipt(ci_gate=_ci("always", pr_gate_result=_red(SHA)), public_errors=["x"])
        self.assertEqual(fv.mechanical_verify_blocking_reasons(red), (["remote CI pre-gate status is 'fail'"], []))
        old = _receipt(ci_gate=PENDING_CI, harness_present=False, mechanical_checks=SKIPPED, formal_spec=None)
        self.assertEqual((old["status"], fv.mechanical_verify_blocking_reasons(old)), ("pending", ([], [CI_WAIT])))

    def test_local_proof_is_only_a_coherent_receipt_whose_checks_ran_and_passed(self):
        target = {"target_mode": "pr", "head_sha": SHA, "pr_number": 7, "base_branch": "main"}
        unharnessed = {"harness_present": False, "formal_spec": None, "mechanical_checks": {**SKIPPED, "ran": True}}
        green = _ci("always", pr_gate_result=_green(SHA))
        for good in (_receipt(), _receipt(ci_gate=green), _receipt(ci_gate=PENDING_CI),
                     _receipt(ci_gate=PENDING_CI, **unharnessed)):
            self.assertTrue(fv.has_passing_local_proof(good, **target))
        waiting = _receipt(ci_gate=PENDING_CI)
        bad = {
            "not a receipt": None,
            "never ran": _receipt(ci_gate=PENDING_CI, **{**unharnessed, "mechanical_checks": SKIPPED}),
            "failed": _receipt(ci_gate=PENDING_CI, public_errors=["x"]),
            "failure relabelled pending": {**_receipt(ci_gate=PENDING_CI, public_errors=["x"]), "status": "pending"},
            "formal pending": _receipt(ci_gate=PENDING_CI, formal_spec={**FORMAL, "status": "pending"}),
            "clean but recorded as failed": {**waiting, "status": "fail"},
            "waiting but recorded as passed": {**waiting, "status": "pass", "ok": True},
            "waiting but ok": {**waiting, "ok": True},
            "passed but not ok": {**_receipt(), "ok": False},
            "CI wait claims ok": {**waiting, "ci_gate": {**PENDING_CI, "ok": True}},
            "CI failed": {**_receipt(), "ci_gate": {**PENDING_CI, "status": "fail"}},
            "CI unknown": {**_receipt(), "ci_gate": {**PENDING_CI, "status": "odd", "ok": True}},
            "no CI result": {k: v for k, v in _receipt().items() if k != "ci_gate"},
            "malformed timing": {**waiting, "duration_s": -1},
            "waiting with ok 0": {**waiting, "ok": 0},
            "CI wait with ok 0": {**waiting, "ci_gate": {**waiting["ci_gate"], "ok": 0}},
            "passed with ok 1": {**_receipt(), "ok": 1},
            "CI skipped with ok 1": {**_receipt(), "ci_gate": {**_receipt()["ci_gate"], "ok": 1}},
            "CI passed with ok 1": {**_receipt(ci_gate=green), "ci_gate": {**green, "ok": 1}},
        }
        for label, receipt in bad.items():
            with self.subTest(label):
                self.assertFalse(fv.has_passing_local_proof(receipt, **target))
        for other in ({"head_sha": "b" * 40}, {"pr_number": 8}, {"base_branch": "dev"}):
            with self.subTest(other):
                self.assertFalse(fv.has_passing_local_proof(waiting, **{**target, **other}))


class TestRepeatAndUpgrade(unittest.TestCase):
    def test_pending_repeats_change_and_turn_green_on_one_local_run_under_each_required_policy(self):
        for policy, rigor in (("always", "standard"), ("auto", "high")):
            with self.subTest(policy=policy), _pr(policy) as pr:
                first = pr.verify(rigor=rigor)
                receipt = first["receipt"]
                self.assertEqual((first["status"], first["ok"], first["reused"], first["reasons"]),
                                 ("pending", False, False, [CI_WAIT]))
                self.assertEqual((receipt["harness_present"], receipt["mechanical_checks"]["status"],
                                  [h["name"] for h in receipt["hook_results"]]), (True, "pass", ["arch", "props"]))
                for timed in (receipt, receipt["ci_gate"], receipt["mechanical_checks"], *receipt["hook_results"]):
                    self.assertIsInstance(timed["duration_s"], float)

                again = pr.verify(rigor=rigor)
                self.assertEqual((again["decision_id"], again["reused"], again["status"], again["ok"], again["reasons"]),
                                 (first["decision_id"], True, "pending", False, [CI_WAIT]))
                self.assertIsNone(again["verification_mode"])
                self.assertEqual((pr.gate.calls, pr.spy.calls, len(_receipt_rows())), (2, 1, 1))

                changed = pr.verify(_waiting(pr.head, "ci", "e2e"), rigor=rigor)
                passed = pr.verify(_green(pr.head), rigor=rigor)
                for res, status, ci in ((changed, "pending", "pending"), (passed, "pass", "pass")):
                    self.assertEqual((res["status"], res["reused"], res["receipt"]["ci_gate"]["status"]),
                                     (status, False, ci))
                    self.assertEqual(_local_evidence(res["receipt"]), _local_evidence(receipt))
                self.assertEqual(changed["receipt"]["ci_gate"]["checks_pending"], 2)
                self.assertEqual((pr.gate.calls, pr.spy.calls), (4, 1))
                rows = {r["id"]: (r["result"], r["evidence"]) for r in _receipt_rows()}
                started = rows[first["decision_id"]][1]["local_run"]["started_at"]
                self.assertIsInstance(started, str)
                runs = {"started_at": started, "reuses": None}, *[{"started_at": started, "reuses": first["decision_id"]}] * 2
                self.assertEqual(rows, {r["decision_id"]: (r["status"], {**r["receipt"], "local_run": run})
                                        for r, run in zip((first, changed, passed), runs, strict=True)})

    def test_an_earlier_pass_never_answers_a_current_required_wait(self):
        with _pr() as pr:
            exempt = pr.verify(gate_verify_on_ci="never")
            self.assertEqual((exempt["status"], exempt["ci_required"]), ("pass", False))
            waiting = pr.verify()
            green = pr.verify(_green(pr.head))
            rerunning = pr.verify(_waiting(pr.head))
            self.assertEqual([(r["status"], r["reused"]) for r in (waiting, green, rerunning)],
                             [("pending", False), ("pass", False), ("pending", False)])
            for res in (waiting, green, rerunning):
                self.assertEqual(_local_evidence(res["receipt"]), _local_evidence(exempt["receipt"]))
            self.assertEqual((pr.spy.calls, len({r["id"] for r in _receipt_rows()})), (1, 4))

    def test_a_policy_change_alone_is_new_ci_evidence(self):
        with _pr("auto") as pr:
            first = pr.verify(rigor="high")
            other = pr.verify(rigor="high", gate_verify_on_ci="always")
            self.assertEqual((other["status"], other["reused"], pr.spy.calls), ("pending", False, 1))
            self.assertNotEqual(other["decision_id"], first["decision_id"])

    def test_no_card_starts_until_green_ci_and_then_without_another_local_run(self):
        with _pr(specs=(WORKSTREAM,)) as pr:
            high = {"run": spawn_verification_pair, "rigor": "high", "panel_models": TWO_VENDORS}
            for _ in range(2):
                blocked = pr.verify(**high)
                self.assertEqual((blocked["ok"], blocked["blocked_by"], blocked["mechanical_verify_status"]),
                                 (False, "mechanical_verification", "pending"))
                self.assertEqual((blocked["spawned_cards"], blocked["panel"], _task_count()), ([], None, 0))
            released = pr.verify(_green(pr.head), **high)
            self.assertTrue(released["ok"], released)
            self.assertEqual((len(released["spawned_cards"]), pr.spy.calls), (3, 1))

    def test_a_comparison_without_a_harness_is_reused_too(self):
        with _pr(harness=False) as pr:
            first = pr.verify()
            self.assertEqual((first["status"], first["receipt"]["harness_present"],
                              first["receipt"]["mechanical_checks"]["status"]), ("pending", False, "skipped"))
            self.assertEqual((pr.verify()["reused"], pr.verify(_green(pr.head))["status"], pr.spy.calls), (True, "pass", 1))

    def test_a_reused_receipt_keeps_the_base_it_compared_and_its_escaped_watched_paths(self):
        with _pr() as pr:
            pr.spy.override = {"watched_file_changes": ["a`b\\c.py"], "optional_not_run": ["optional hook 'x' did not run"]}
            compared = _git(pr.repo, "rev-parse", "origin/main")
            first = pr.verify()["receipt"]
            _write(pr.repo, "README.md", "moved\n")
            _git(pr.repo, "update-ref", "refs/remotes/origin/main", _commit_all(pr.repo, "base moves"))
            passed = pr.verify(_green(pr.head))
            self.assertEqual((passed["status"], pr.spy.calls, passed["receipt"]["base_sha"]), ("pass", 1, compared))
            self.assertEqual(_local_evidence(passed["receipt"]), _local_evidence(first))


class TestLocalFailure(unittest.TestCase):
    def test_a_stacked_change_deleting_its_base_gate_fails_now_with_zero_cards(self):
        with isolated_hermes_home(stores=True) as home:
            repo, head = _stacked_removal_repo(home)
            _register_repo(repo, gate_verify_on_ci="always")
            pr = _Pr(repo, head, _waiting(head, base_branch="stack-base"))
            res = pr.verify(run=spawn_verification_pair)
            receipt = res["mechanical_verify_receipt"]
            self.assertEqual((res["blocked_by"], res["mechanical_verify_status"], res["spawned_cards"], _task_count()),
                             ("mechanical_verification", "fail", [], 0))
            self.assertEqual((receipt["base_ref"], receipt["gate_loosening"]["loosened"], receipt["ci_gate"]["status"]),
                             ("origin/stack-base", True, "pending"))
            self.assertIn("gate loosening detected against the base ref", res["mechanical_verify_reasons"])
            self.assertEqual([r["result"] for r in _receipt_rows()], ["fail"])

    def test_green_ci_never_upgrades_a_failed_local_result(self):
        with _pr() as pr:
            pr.spy.override = FAILED_CHECKS
            failed = pr.verify()
            self.assertEqual((failed["status"], failed["public_errors"]), ("fail", FAILED_CHECKS["public_errors"]))
            self.assertEqual((pr.verify(_green(pr.head))["status"], pr.spy.calls), ("fail", 2))
            pr.spy.override = None
            self.assertEqual((pr.verify()["status"], pr.spy.calls), ("pass", 3))

    def test_an_unresolved_base_is_a_failure_not_a_wait(self):
        with _pr() as pr:
            pr.verify()
            for base in (None, "", " main"):
                with self.subTest(base=base):
                    res = pr.verify(_waiting(pr.head, base_branch=base))
                    self.assertEqual((res["status"], res["reused"], res["base_branch"], pr.spy.calls),
                                     ("fail", False, None, 1))
                    self.assertIn("base_unresolved", res["public_errors"][0])

    def test_red_ci_starts_nothing_even_with_a_cached_pass_and_a_forced_rerun(self):
        with _pr() as pr:
            self.assertEqual(pr.verify(_green(pr.head))["status"], "pass")
            for live in (_red(pr.head), _waiting("e" * 40), _green("e" * 40)):
                for force in (False, True):
                    with self.subTest(live=live["head_sha"][:4], force=force):
                        res = pr.verify(live, force_rerun=force)
                        self.assertEqual((res["status"], res["head_sha"], res["receipt"]["ci_gate"]["status"],
                                          res["receipt"]["mechanical_checks"]["ran"]), ("fail", pr.head, "fail", False))
            self.assertEqual(pr.spy.calls, 1)

    def test_an_unpinnable_head_under_required_ci_runs_nothing_and_earns_no_receipt(self):
        with _pr() as pr:
            for live in (_waiting(pr.head, head_sha=None), _green("abc123"), {"ok": False, "error": "forge down"}):
                with self.subTest(live=live):
                    res = pr.verify(live, head_sha=None)
                    self.assertEqual((res["status"], res["decision_id"], res["receipt"], res["head_sha"]),
                                     ("fail", None, None, None))
                    self.assertTrue(res["reasons"])
            self.assertEqual((pr.spy.calls, _receipt_rows()), (0, []))


class TestInvalidation(unittest.TestCase):
    def _rewrite(self, first: dict[str, Any], result: str = "pending", **over: Any) -> None:
        """Supersede the recorded receipt by one with ``over``, as a historical or damaged row."""
        from factonio.trail import log_decision

        log_decision("mechanical_verify", workstream=WORKSTREAM, repo_slug="acme-svc", phase="verify", why="x",
                     evidence={**copy.deepcopy(first["receipt"]), **over}, result=result, supersedes_id=first["decision_id"])

    def test_a_forced_rerun_another_unit_and_another_base_run_their_own_checks(self):
        with _pr() as pr:
            _git(pr.repo, "update-ref", "refs/remotes/origin/dev", "refs/remotes/origin/main")
            runs = [pr.verify(), pr.verify(force_rerun=True), pr.verify(unit="api"),
                    pr.verify(_waiting(pr.head, base_branch="dev"))]
            self.assertEqual([(r["status"], r["reused"]) for r in runs], [("pending", False)] * 4)
            self.assertEqual((pr.spy.calls, len({r["decision_id"] for r in runs})), (4, 4))
            self.assertEqual((pr.verify(_waiting(pr.head), unit="api")["decision_id"], pr.spy.calls), (runs[2]["decision_id"], 4))

    def test_a_skipped_contradictory_or_rebound_receipt_is_never_reused(self):
        cases: dict[str, dict[str, Any]] = {
            "CI-only placeholder": {"mechanical_checks": SKIPPED, "harness_present": False, "hook_results": [],
                                    "required_hooks": []},
            "hidden failure": {"public_errors": ["lint failed"]},
            "trail result disagrees": {"result": "pass"},
            "another stage": {"stage": "unit"},
            "another binding": {"binding_revision": "r_other"},
        }
        for label, over in cases.items():
            for green in (False, True):
                with self.subTest(label, green=green), _pr() as pr:
                    self._rewrite(pr.verify(), **over)
                    res = pr.verify(_green(pr.head) if green else None)
                    self.assertEqual((res["status"], res["reused"], pr.spy.calls),
                                     ("pass" if green else "pending", False, 2))

    def test_journey_evidence_is_reused_only_for_its_base_and_day(self):
        from tests.test_journey_receipts import _journey_feature_repo, _today

        review_by = _today() + timedelta(days=10)
        with isolated_hermes_home(stores=True) as home:
            repo, base, head = _journey_feature_repo(home, review_by=review_by.isoformat())
            _git(repo, "update-ref", "refs/remotes/origin/main", base)
            _register_repo(repo, gate_verify_on_ci="always")
            pr = _Pr(repo, head, _waiting(head))
            with mock.patch.object(omv, "mv_current_base", return_value=base):
                first = pr.verify()
                self.assertEqual((first["status"], first["receipt"]["journey_base_sha"]), ("pending", base))
                self.assertEqual((pr.verify()["reused"], pr.spy.calls), (True, 1))
                passed = pr.verify(_green(head))
                self.assertEqual(_local_evidence(passed["receipt"]), _local_evidence(first["receipt"]))
                self.assertEqual((passed["status"], pr.spy.calls), ("pass", 1))
                with mock.patch.object(omv, "utc_today", return_value=review_by + timedelta(days=1)):
                    self.assertEqual((pr.verify(_waiting(head))["reused"], pr.spy.calls), (False, 2))
            with mock.patch.object(omv, "mv_current_base", return_value="c" * 40):
                self.assertEqual((pr.verify()["reused"], pr.spy.calls), (False, 3))


class TestConsumers(unittest.TestCase):
    def test_live_progress_shows_local_work_beside_the_wait_and_clears(self):
        from factonio.trail import read_live_check_progress
        from factonio.trail.live_progress import live_checks_dir
        from tests.test_mechanical_verify_live_progress import _Observer

        with _pr() as pr:
            observer = _Observer()
            self.assertEqual(pr.verify(run_mechanical_checks_fn=observer)["status"], "pending")
            last = observer.seen[-1][0]
            self.assertEqual((last["live"], last["status"], last["mechanical_checks"], last["ci_gate"]["status"]),
                             (True, "running", "running", "pending"))
            self.assertEqual({h["name"]: h["status"] for h in last["hooks"]}, {"arch": "pass", "props": "pass"})
            self.assertEqual((read_live_check_progress([WORKSTREAM]).get(WORKSTREAM, []), list(live_checks_dir().iterdir())),
                             ([], []))

    def test_audit_treats_the_wait_as_waiting_and_a_failure_as_open_until_a_pass(self):
        from factonio.trail import audit_trail_evidence

        def kinds(res: dict[str, Any]) -> list[str]:
            return [f["kind"] for f in audit_trail_evidence(workstream=WORKSTREAM)["findings"]
                    if f["decision_id"] == res["decision_id"]]

        loosened = {"gate_loosening": {"checked": True, "loosened": True, "findings": ["skip_test added"]}}
        with _pr() as pr:
            pr.spy.override = loosened
            failed = pr.verify()
            pr.spy.override = None
            waiting = pr.verify()
            self.assertEqual((failed["status"], waiting["status"]), ("fail", "pending"))
            self.assertEqual((kinds(failed), kinds(waiting)), (["unclosed_escalation"], []))
            passed = pr.verify(_green(pr.head))
            self.assertEqual((kinds(failed), kinds(waiting), kinds(passed)), ([], [], []))

    def test_cards_unit_stage_round_and_hold_agree_and_keep_both_outcomes(self):
        from factonio import trail
        from factonio.metrics.workstream_summary.holds import receipt_checks
        from tests.test_v2_retry_history import _unit
        from tests.test_v2_workstreams import _verified_pr_unit
        from tests.test_watchdog_metrics_api import _client, _load_plugin_api

        stale = {**FORMAL, "status": "fail", "in_sync": False, "stale_count": 1}
        for want, over in (("pending", {}), ("fail", {"formal_spec": stale})):
            with self.subTest(want), isolated_hermes_home(stores=True):
                receipt = _receipt(repo="acme/api", ci_gate=PENDING_CI, **over)
                trail.log_decision("mechanical_verify", workstream="t1", repo_slug="acme-api", phase="verify", why="x",
                                   evidence=receipt, result=receipt["status"])
                client = _client(_load_plugin_api(f"factonio_test_mv_pending_ci_{want}"))
                body = client.get("/api/plugins/factonio/cards?workstream=t1").json()
                [gate] = body["workstreams"]["t1"]["mechanical_verifications"]
                formal = "fail" if over else "pass"
                self.assertEqual((gate["status"], gate["ok"], gate["live"], gate["mechanical_checks"],
                                  gate["formal_spec"], gate["ci_gate"]["status"]),
                                 (want, False, False, "pass", formal, "pending"))
                checks = receipt_checks(gate)
                self.assertEqual((checks["status"], checks["blocked"]), (want, True))
                unit = _unit(_verified_pr_unit(), receipts=[gate], meta={"mechanical_verifications": [gate]})
                mech = unit["rounds"][0]["mechanical"]
                self.assertEqual((unit["spine"][1], unit["stage_flow"][1]["status"], mech["state"], mech["formal"],
                                  mech["harness_passed"]), (want, want, want, formal, 2))
                self.assertEqual({(c["group"], c["state"]) for c in unit["checks"]},
                                 {("harness", "pass"), ("formal", formal)})


if __name__ == "__main__":
    unittest.main()
