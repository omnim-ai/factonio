"""`/v2` Unit ``sidebar`` facts (`projections/sidebar.py`): which evidence belongs to the round a Unit is in now, its round
strip, reviewers, pull request status and lines changed, and that the list and the detail serve one object."""

from __future__ import annotations

import json
import sys
import time
import unittest
from typing import Any, Optional

from tests import test_land_gate_wiring as lg
from tests import test_specialist_attempts as sa
from tests import test_specialist_rerun as sr
from tests import test_v2_retry_limit as rl
from tests import test_v2_specialists as sp
from tests import test_v2_workstreams as fx
from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections import workstreams as ws  # noqa: E402
from factonio.verification.retry_charges import RetryRecords  # noqa: E402
from tests.test_v2_retry_history import _decided, _done_runs, _iso, _receipt, _reviewer  # noqa: E402
from tests.test_v2_workstreams import OTHER_SHA, SHA, T0, _card, _gate, _pr, _schemas, _verified_pr_unit  # noqa: E402

KEY = "pr:acme/api#7"
STAGES = ["build", "mechanical_verification", "ai_verification", "merge_gate"]
DIFF = {"added": 120, "removed": 4, "files": 3, "generated": 20, "head_sha": SHA}
SERVED_DIFF = {k: v for k, v in DIFF.items() if k != "head_sha"}


def _ms(seconds: float) -> int:
    return int(seconds * 1000)


def _units(cards: list[dict[str, Any]], runs: Optional[dict[str, Any]] = None, **kw: Any) -> dict[str, dict[str, Any]]:
    """``{key: sidebar}`` of ``cards``, schema-validated and equal on the list and the detail."""
    runs = _done_runs([c for c in cards if c["status"] in ("running", "done")]) if runs is None else runs
    spans = {k: [(r["started_at"], r["ended_at"]) for r in v] for k, v in runs.items()}
    builds = [c for c in cards if c["phase"] == "build"]
    live = [c for c in cards if c["status"] != "archived"]
    kw = {"repo_policies": {"acme/api": ("ask", "squash", "acme-api")}, "builds": builds, **kw}
    detail = ws.project_workstream(fx._facts(live, attempts=ws.card_attempts(live, spans), runs=runs, **kw))
    _schemas().WorkstreamDetailResponse.model_validate(detail)
    summary = ws.summary_of(detail, [])
    for row in summary["units"]:
        _schemas().UnitSummaryV2.model_validate(row)
    assert [u["sidebar"] for u in summary["units"]] == [u["sidebar"] for u in detail["units"]]
    return {u["key"]: u["sidebar"] for u in detail["units"]}


def _side(cards: list[dict[str, Any]], runs: Optional[dict[str, Any]] = None, **kw: Any) -> dict[str, Any]:
    return _units(cards, runs, **kw)[KEY]


def _statuses(side: dict[str, Any]) -> list[str]:
    return [s["status"] for s in side["stages"]]


def _boxes(side: dict[str, Any]) -> list[tuple[str, int, Any]]:
    return [(b["kind"], b["index"], b["result"]) for b in side["rounds"]["boxes"]]


def _stamped(cards: list[dict[str, Any]], unit: str = "u1") -> list[dict[str, Any]]:
    return [{**c, "unit": unit, "repo_stamp": "acme/api"} for c in cards]


def _verified(**gate: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A Unit whose Build, Mechanical Verification and AI checks all passed, with a stored open Merge Gate."""
    receipt = _receipt(T0 + 60, decision="d1")
    return _stamped(_verified_pr_unit()), {"receipts": [receipt], "meta": {
        "mechanical_verifications": [receipt], "change_gates": [{**_gate(), **gate}]}}


class TestStages(unittest.TestCase):
    def test_a_verified_unit_serves_four_ordered_stages_with_measured_spans(self):
        cards, kw = _verified()
        side = _side(cards, **kw)
        self.assertEqual([s["stage"] for s in side["stages"]], STAGES)
        self.assertEqual(_statuses(side), ["pass", "pass", "pass", "pending"])
        build = side["stages"][0]
        self.assertEqual((build["started_ms"], build["ended_ms"], build["duration_seconds"]), (_ms(T0 + 1), _ms(T0 + 4), 3))
        self.assertEqual(side["created_ms"], _ms(T0))
        self.assertIsNone(side["stages"][3]["duration_seconds"])  # not reached: no time, never zero

    def test_spans_survive_the_merge_and_unrecorded_checks_read_unknown_not_unreached(self):
        cards, kw = _verified()
        before = _side(cards, **kw)["stages"]
        kw["meta"]["merged_prs"] = [{"repo": "acme/api", "number": 7}]
        merged = _side(cards, **kw)
        self.assertEqual((merged["pr_status"], _statuses(merged)), ("merged", ["pass"] * 4))
        self.assertEqual(merged["stages"][:3], before[:3])
        self.assertEqual(_statuses(_side(_verified_pr_unit()))[1], "unknown")  # AI ran, no receipt says how checks went
        self.assertEqual(_statuses(_side(cards[:1]))[1:], ["pending"] * 3)

    def test_a_failed_check_and_a_rejection_stay_on_their_own_stage(self):
        cards = _verified_pr_unit()
        cards[1]["verdict"] = "reject"
        failed = _receipt(T0 + 60, "fail", decision="d1", passed=1)
        side = _side(cards, receipts=[failed], meta={"mechanical_verifications": [failed]})
        self.assertEqual(_statuses(side)[:3], ["pass", "fail", "fail"])

    def test_a_build_retry_in_the_same_group_clears_every_later_stage_before_it_runs(self):
        cards, kw = _verified()
        for status, first in (("todo", "pending"), ("ready", "pending"), ("running", "running"), ("blocked", "fail")):
            with self.subTest(status=status):
                retry = _stamped([_card("t_b2", "build", status, T0 + 1000, pr=_pr())])
                side = _side([*cards, *retry], **kw)
                self.assertEqual(_statuses(side), [first, "pending", "pending", "pending"])
                self.assertEqual({(s["started_ms"], s["ended_ms"]) for s in side["stages"][1:]}, {(None, None)})

    def test_a_retry_grouped_apart_clears_the_old_card_at_once_and_only_for_its_own_unit(self):
        cards, kw = _verified()
        before = _side(cards, **kw)
        for status in ("ready", "running"):
            with self.subTest(status=status):
                retry = _stamped([_card("t_b2", "build", status, T0 + 1000)])  # names no Change yet
                side = _side([*cards, *retry], **kw)
                self.assertEqual(_statuses(side), ["pending" if status == "ready" else "running", *["pending"] * 3])
                self.assertNotEqual(side["revision"], before["revision"])
        for name, other in (("another Unit", _stamped([_card("t_b2", "build", "ready", T0 + 1000)], "u2")),
                            ("an older Build", _stamped([_card("t_b0", "build", "done", T0 - 1000)])),
                            ("no Unit", [_card("t_b2", "build", "ready", T0 + 1000)])):
            with self.subTest(name):
                self.assertEqual(_side([*cards, *other], **kw)["stages"], before["stages"])

    def test_verify_again_keeps_the_build_only_and_reports_the_live_clock(self):
        cards, kw = _verified()
        live = _receipt(T0 + 500, decision="", live=True)
        side = _side(cards, receipts=[*kw["receipts"], live], meta={**kw["meta"], "mechanical_verifications": [live]})
        self.assertEqual(_statuses(side), ["pass", "running", "pending", "pending"])
        self.assertEqual((side["stages"][1]["started_ms"], side["stages"][1]["ended_ms"]), (_ms(T0 + 500), None))

    def test_a_retry_that_names_neither_change_nor_repository_clears_the_old_card_and_keeps_its_rejection(self):
        cards, kw = _verified()
        cards[1]["verdict"] = "reject"
        for status, first in (("ready", "pending"), ("todo", "pending"), ("running", "running"), ("blocked", "fail")):
            with self.subTest(status=status):
                retry = {**_card("t_b2", "build", status, T0 + 1000), "unit": "u1"}
                units = _units([*cards, retry], **kw)
                self.assertEqual(len(units), 2)
                for side in units.values():
                    self.assertEqual(_statuses(side), [first, "pending", "pending", "pending"])
                    self.assertEqual({(s["started_ms"], s["ended_ms"]) for s in side["stages"][1:]}, {(None, None)})
                    self.assertEqual(_boxes(side)[:2], [("round", 1, "fail"), ("round", 2, first)])
                    self.assertEqual(side["rounds"]["label"], "Round 2 of 4")
        elsewhere = {**_card("t_o1", "build", "done", T0 + 5), "unit": "u1", "repo_stamp": "acme/web"}  # whose Unit is it?
        kw["repo_policies"] = {"acme/api": ("ask", "squash", "acme-api"), "acme/web": ("ask", "squash", "acme-web")}
        self.assertEqual(_statuses(_side([*cards, elsewhere, retry], **kw))[:3], ["pass", "pass", "fail"])

    def test_a_merge_only_build_keeps_the_evidence_of_a_commit_it_has_not_changed(self):
        cards, kw = _verified()
        kept = _side(cards, **kw)
        records = RetryRecords(merge_only=frozenset({"t_b2"}))
        for name, retry in (("running", _card("t_b2", "build", "running", T0 + 1000, pr=_pr(head=None))),
                            ("same head", _card("t_b2", "build", "done", T0 + 1000, pr=_pr()))):
            with self.subTest(name):
                side = _side([*cards, *_stamped([retry])], retries=records, **kw)
                self.assertEqual(side["stages"][1:3], kept["stages"][1:3])
                self.assertEqual((side["rounds"]["current"], side["reviewers"]), (1, kept["reviewers"]))
        moved = _stamped([_card("t_b2", "build", "done", T0 + 1000, pr=_pr(head=OTHER_SHA))])
        self.assertEqual(_statuses(_side([*cards, *moved], retries=records, **kw))[1:3], ["pending", "pending"])

    def test_the_round_of_a_merge_only_build_reads_what_its_stages_show(self):
        cards, kw = _verified()
        records = RetryRecords(merge_only=frozenset({"t_b2"}))
        for status, head, want in (("done", SHA, "pass"), ("running", None, "running"), ("blocked", None, "fail"),
                                   ("ready", None, "pending"), ("done", OTHER_SHA, "pending")):
            with self.subTest(status=status, head=head):
                merge = _stamped([_card("t_b2", "build", status, T0 + 1000, pr=_pr(head=head))])
                side = _side([*cards, *merge], retries=records, **kw)
                self.assertEqual((_boxes(side)[0], side["rounds"]["current"]), (("round", 1, want), 1))
        done = _stamped([_card("t_b2", "build", "done", T0 + 1000, pr=_pr())])
        cards[1]["verdict"] = "reject"
        self.assertEqual(_boxes(_side([*cards, *done], retries=records, **kw))[0][2], "fail")
        later = _stamped([_card("t_b3", "build", "running", T0 + 2000, pr=_pr())])
        self.assertEqual(_boxes(_side([*cards, *done, *later], retries=records, **kw))[:2], [("round", 1, "fail"), ("round", 2, "running")])


class TestVerifyAgain(unittest.TestCase):
    """A second Mechanical Verification of the same commit, after AI checks and a specialist review of the first."""

    def setUp(self) -> None:
        self.cards, self.kw = _verified()
        self.first = self.kw["receipts"][0]
        self.kw["specialist_reviews"] = {KEY: self._review(T0 + 70)}

    def _review(self, at: float, state: str = "reject") -> dict[str, Any]:
        decided = _decided("blocked" if state == "reject" else "pass",
                           [{**_reviewer("sec", "required", state), "findings": ["old finding"] if state == "reject" else []}])
        decided["review"]["round"]["ts"] = _iso(at)
        return decided

    def _again(self, receipt: dict[str, Any], *more: dict[str, Any], **kw: Any) -> dict[str, Any]:
        given = {**self.kw, "receipts": [self.first, receipt],
                 "meta": {**self.kw["meta"], "mechanical_verifications": [receipt]}, **kw}
        return _side([*self.cards, *_stamped(list(more))], **given)

    def _lanes(self, at: float, **kw: Any) -> list[dict[str, Any]]:
        return [_card(f"t_n{i}", phase, "done", at + i, pr=_pr(), parents=["t_b1"], verdict="pass", **kw)
                for i, phase in enumerate(("verify-code", "verify-behavior"))]

    def test_older_results_stay_history_while_the_run_goes_and_however_it_ends(self):
        before = _side(self.cards, **self.kw)
        self.assertEqual((_statuses(before)[2:], before["reviewers"]["items"][0]["first_finding"]), (["pass", "warn"], "old finding"))
        for name, receipt, checks in (("live", _receipt(T0 + 500, decision="", live=True), "running"),
                                      ("passed", _receipt(T0 + 560, decision="d2"), "pass"),
                                      ("failed", _receipt(T0 + 560, "fail", decision="d2", passed=1), "fail"),
                                      ("untimed", _receipt(T0 + 560, decision="d2", duration=None), "pass")):
            with self.subTest(name):
                side = self._again(receipt)
                self.assertEqual(_statuses(side), ["pass", checks, "pending", "pending"])
                self.assertEqual(side["stages"][0], before["stages"][0])
                self.assertEqual({(s["started_ms"], s["ended_ms"]) for s in side["stages"][2:]}, {(None, None)})
                self.assertNotIn("old finding", json.dumps(side))
                got = side["reviewers"]
                self.assertEqual((got["state"], got["passed"], got["items"][0]["state"], got["items"][0]["verdict"]),
                                 ("not_started", 0, "not_started", None))
                self.assertEqual(_boxes(side)[0], ("round", 1, "pending" if checks == "pass" else checks))
                self.assertNotEqual(side["revision"], before["revision"])

    def test_checks_and_reviews_of_the_new_run_count_and_a_review_it_still_owes_is_no_pass(self):
        second = _receipt(T0 + 560, decision="d2")
        reviewed = {"specialist_reviews": {KEY: self._review(T0 + 570, "pass")}}
        side = self._again(second, *self._lanes(T0 + 570), **reviewed)
        self.assertEqual((_statuses(side)[:3], _boxes(side)[0]), (["pass"] * 3, ("round", 1, "pass")))
        self.assertEqual((side["stages"][2]["started_ms"], side["reviewers"]["passed"]), (_ms(T0 + 571), 1))
        owed = self._again(second, *self._lanes(T0 + 570))
        self.assertEqual((_statuses(owed)[2], _boxes(owed)[0][2], owed["reviewers"]["state"]), ("pass", "pending", "not_started"))

    def test_a_ci_result_logged_again_over_the_same_local_proof_is_no_new_run(self):
        self.first["ci_gate"] = {"policy": "always", "required": True, "status": "pending"}
        before = _side(self.cards, **self.kw)
        logged = {**self.first, "decision_id": "d2", "ts": _iso(T0 + 560), "ci_gate": {**self.first["ci_gate"], "status": "pass"}}
        side = self._again(logged)
        self.assertEqual((_statuses(side)[2:], side["reviewers"]), (_statuses(before)[2:], before["reviewers"]))
        ran = {**logged, "duration_s": 61.0}
        self.assertEqual(_statuses(self._again(ran))[2:], ["pending", "pending"])

    def test_a_round_still_open_when_the_run_passed_is_handed_back_and_one_that_failed_hands_back_nothing(self):
        self.cards[2].update(status="running", verdict=None, completed_at=None)
        self.assertEqual(_statuses(self._again(_receipt(T0 + 560, decision="d2")))[2], "running")
        self.assertEqual(_statuses(self._again(_receipt(T0 + 560, "fail", decision="d2", passed=1)))[2], "pending")
        self.cards[2].update(status="done", verdict="pass", completed_at=T0 + 900)
        self.assertEqual(_statuses(self._again(_receipt(T0 + 560, decision="d2")))[2], "pass")

    def test_a_new_build_after_it_opens_the_next_round_and_the_closed_one_keeps_its_rejection(self):
        self.cards[1]["verdict"] = "reject"
        for ended in ("pass", "fail"):
            for target in ({"pr": _pr()}, {}):
                with self.subTest(ended=ended, target=target):
                    side = self._again(_receipt(T0 + 560, ended, decision="d2"), _card("t_b2", "build", "ready", T0 + 1000, **target))
                    self.assertEqual((_statuses(side), _boxes(side)[:2]),
                                     (["pending"] * 4, [("round", 1, "fail"), ("round", 2, "pending")]))
                    self.assertEqual(side["reviewers"]["state"], "not_started")


class TestRounds(unittest.TestCase):
    def _rejected(self, n: int, last: str = "reject") -> list[dict[str, Any]]:
        out = []
        for i in range(n):
            build, at = f"t_b{i}", T0 + 1000 * i
            out += [_card(build, "build", "done", at, pr=_pr()),
                    _card(f"t_v{i}", "verify-code", "done", at + 100, pr=_pr(), parents=[build],
                          verdict="reject" if i < n - 1 else last)]
        return out

    def test_the_first_attempt_counts_and_the_allowance_is_the_limit_plus_one_only_when_known(self):
        rounds = _side(self._rejected(1))["rounds"]
        self.assertEqual((rounds["current"], rounds["allowed"], rounds["label"], rounds["hidden"]), (1, 4, "Round 1 of 4", 0))
        self.assertEqual([(b["kind"], b["index"], b["current"]) for b in rounds["boxes"]],
                         [("round", 1, True), ("remaining", 2, False), ("remaining", 3, False), ("remaining", 4, False)])
        for limit, allowed in ((0, 1), (None, None), (True, None), (-1, None), ("3", None)):
            with self.subTest(limit=limit):
                got = _side(self._rejected(1), meta={"max_retries": limit})["rounds"]
                self.assertEqual((got["allowed"], len(got["boxes"])), (allowed, 1))

    def test_each_retry_is_a_round_with_its_own_result_and_the_words_say_them_all(self):
        cards = [*self._rejected(2), _card("t_b9", "build", "running", T0 + 9000, pr=_pr())]
        side = _side(cards)
        self.assertEqual(_boxes(side), [("round", 1, "fail"), ("round", 2, "fail"), ("round", 3, "running"),
                                        ("remaining", 4, None)])
        self.assertEqual(side["rounds"]["description"], "Round 3 of 4. failed, failed, running")

    def test_a_restart_spends_no_round(self):
        runs = {"t_b0": [{"started_at": T0 + 1, "ended_at": T0 + 9, "outcome": "crashed", "error": "died", "metadata": None},
                         {"started_at": T0 + 20, "ended_at": None, "outcome": None, "error": None, "metadata": None}]}
        side = _side([_card("t_b0", "build", "running", T0, pr=_pr(), completed_at=None)], runs)
        self.assertEqual((side["rounds"]["current"], side["stages"][0]["started_ms"]), (1, _ms(T0 + 20)))

    def test_long_history_hides_all_but_the_last_seven_and_past_the_limit_is_never_clipped(self):
        for n, hidden in ((8, 0), (9, 2), (12, 5)):
            with self.subTest(rounds=n):
                rounds = _side(self._rejected(n))["rounds"]
                self.assertEqual((rounds["current"], rounds["label"], rounds["hidden"]), (n, f"Round {n} - limit 4", hidden))
                self.assertEqual([b["index"] for b in rounds["boxes"]], list(range(hidden + 1, n + 1)))
                self.assertEqual(rounds["description"].count("failed"), n)  # hidden rounds are still said

    def test_an_archived_retry_is_still_a_round(self):
        cards = _stamped([*self._rejected(1), _card("t_b1", "build", "archived", T0 + 1000, pr=_pr()),
                          _card("t_b2", "build", "running", T0 + 2000, pr=_pr())])
        # What the board read passes: the Unit's budget counts archived Builds (`WorkstreamFacts.budgets`).
        for used, want in ((2, [("round", 1, "fail"), ("round", 2, "unknown"), ("round", 3, "running"), ("remaining", 4, None)]),
                           (1, [("round", 1, "fail"), ("round", 2, "running"), ("remaining", 3, None), ("remaining", 4, None)])):
            with self.subTest(used=used):  # one that cost no Retry continues its round, which keeps its result
                units = {"u1": {"card_ids": ["t_b0", "t_b1", "t_b2"], "retries": used}}
                self.assertEqual(_boxes(_side(cards, meta={"units": units})), want)

    def test_rounds_paid_by_an_earlier_budget_are_hidden_history_and_never_spend_this_one(self):
        old = _stamped(self._rejected(3))
        renamed = _stamped([_card("t_n0", "build", "done", T0 + 5000, pr=_pr()), _card("t_n1", "build", "running", T0 + 6000, pr=_pr())],
                           "u1-smaller")
        units = {"a": {"card_ids": ["t_b0", "t_b1", "t_b2"], "retries": 2}, "b": {"card_ids": ["t_n0", "t_n1"], "retries": 1}}
        rounds = _side([*old, *renamed], meta={"units": units})["rounds"]
        self.assertEqual((rounds["current"], rounds["label"], rounds["hidden"]), (2, "Round 2 of 4", 3))
        self.assertEqual([b["index"] for b in rounds["boxes"]], [1, 2, 3, 4])
        self.assertEqual(rounds["description"].count("failed"), 3)
        loose = [*old, _card("t_x", "build", "done", T0 + 5000, pr=_pr())]  # a Build no budget counts costs nothing
        self.assertEqual(_side(loose, meta={"units": {"a": units["a"]}})["rounds"]["current"], 3)

    def test_unreadable_reruns_leave_the_count_unknown(self):
        rounds = _side(self._rejected(1), retries=RetryRecords(reruns=None))["rounds"]
        self.assertEqual((rounds["current"], rounds["label"]), (None, "Rounds unknown"))
        self.assertNotIn("remaining", [b["kind"] for b in rounds["boxes"]])


class TestReviewers(unittest.TestCase):
    def _review(self, state: str, *reviewers: dict[str, Any], **review: Any) -> dict[str, Any]:
        cards, kw = _verified()
        decided = _decided(state, list(reviewers))
        decided["review"].update(review)
        return _side(cards, specialist_reviews={KEY: decided}, **kw)["reviewers"]

    def test_required_and_advice_differ_only_in_what_blocks(self):
        for role, state, blocks in (("required", "blocked", True), ("advisory", "pass", False)):
            with self.subTest(role=role):
                got = self._review(state, {**_reviewer("sec", role, "reject"), "findings": ["one", "two", "three"]},
                                   _reviewer("ux", "required", "pass"))
                self.assertEqual((got["passed"], got["total"]), (1, 2))
                item = got["items"][0]
                self.assertEqual((item["role"], item["verdict"], item["blocks"], item["accepted"], item["first_finding"],
                                  item["more_count"]), (role, "reject", blocks, False, "one", 2))
                self.assertEqual((item["active_seconds"], item["anchor_epoch_ms"]), (None, None))

    def test_an_accepted_rejection_keeps_its_verdict_and_counts_as_passed(self):
        got = self._review("countersigned", _reviewer("sec", "required", "reject"), failing_reviewer_ids=["sec"])
        self.assertEqual((got["passed"], got["items"][0]["accepted"], got["items"][0]["verdict"], got["items"][0]["blocks"]),
                         (1, True, "reject", False))

    def test_no_reviewers_an_unreadable_roster_and_a_never_started_review_are_distinct(self):
        cards, kw = _verified()
        none = _side(cards, **kw)["reviewers"]
        self.assertEqual(none, {"state": "not_applicable", "passed": 0, "total": 0, "items": []})
        unreadable = self._review("blocked", round=None)
        self.assertEqual(unreadable, {"state": "blocked", "passed": None, "total": None, "items": None})
        states = {s: self._review("blocked", _reviewer("sec", "required", s))["items"][0]["state"]
                  for s in ("missing", "crashed", "stale", "pending")}
        self.assertEqual(len(set(states.values())), 4)
        never = self._review("blocked", _reviewer("sec", "required", "missing"), round=None)["items"][0]
        self.assertEqual((never["state"], never["label"], never["blocks"]), ("not_started", "Not started", True))

    def test_a_new_build_or_verify_shows_the_same_reviewers_not_started_without_old_findings(self):
        cards, kw = _verified()
        decided = _decided("blocked", [{**_reviewer("sec", "required", "reject"), "findings": ["old finding"]}])
        decided["review"]["round"]["ts"] = _iso(T0 + 70)
        kw["specialist_reviews"] = {KEY: decided}
        self.assertEqual(_side(cards, **kw)["reviewers"]["items"][0]["first_finding"], "old finding")
        live = _receipt(T0 + 500, decision="", live=True)
        cases = {"build": ([*cards, *_stamped([_card("t_b2", "build", "ready", T0 + 1000)])], kw),
                 "verify": (cards, {**kw, "receipts": [*kw["receipts"], live],
                                    "meta": {**kw["meta"], "mechanical_verifications": [live]}})}
        for name, (now, given) in cases.items():
            with self.subTest(name):
                side = _side(now, **given)
                self.assertNotIn("old finding", json.dumps(side))
                got = side["reviewers"]
                self.assertEqual((got["state"], got["passed"], got["total"], got["items"][0]["state"],
                                  got["items"][0]["verdict"]), ("not_started", 0, 1, "not_started", None))


class TestChangeFacts(unittest.TestCase):
    def test_every_pull_request_status_is_distinct(self):
        cards = _verified_pr_unit()
        draft = {"mergeable": True, "draft": True}
        for want, gate in (("open", {}), ("draft", {"branch": draft}), ("closed", {"state": "closed", "branch": draft}),
                           ("merged", {"state": "merged", "branch": draft})):
            with self.subTest(want):
                self.assertEqual(_side(cards, meta={"change_gates": [{**_gate(), **gate}]})["pr_status"], want)
        self.assertEqual(_side(cards)["pr_status"], "unknown")
        [none] = _units([_card("t_b1", "build", "running", T0)]).values()
        local = {"repo": "acme/api", "branch": "feat-x", "head_sha": SHA, "base_branch": "main"}
        [branch] = _units([_card("t_b1", "build", "done", T0, local_target=local)]).values()
        self.assertEqual((none["pr_status"], none["diff"], branch["pr_status"]), ("none", None, "branch"))

    def test_lines_changed_outlive_a_new_head_a_new_round_and_the_merge_and_never_move_the_revision(self):
        cards, kw = _verified(diff=DIFF)
        side = _side(cards, **kw)
        self.assertEqual(side["diff"], SERVED_DIFF)
        plain, plain_kw = _verified()
        without = _side(plain, **plain_kw)
        self.assertEqual((without["diff"], without["revision"]), (None, side["revision"]))
        self.assertEqual({k: v for k, v in without.items() if k != "diff"}, {k: v for k, v in side.items() if k != "diff"})
        retry = _stamped([_card("t_b2", "build", "done", T0 + 1000, pr=_pr(head=OTHER_SHA))])
        self.assertEqual(_side([*cards, *retry], **kw)["diff"], SERVED_DIFF)
        kw["meta"]["merged_prs"] = [{"repo": "acme/api", "number": 7}]
        self.assertEqual(_side(cards, **kw)["diff"], SERVED_DIFF)

    def test_a_forge_outage_keeps_serving_the_last_read_size_and_draft_mark(self):
        down = {**_gate(ok=False, ready=False), "head_sha": None, "diff": DIFF, "error_kind": "timeout",
                "branch": {"mergeable": None, "draft": True}}
        side = _side(_verified_pr_unit(), meta={"change_gates": [down]})
        self.assertEqual((side["pr_status"], side["diff"]), ("draft", SERVED_DIFF))

    def test_unmeasured_generated_lines_are_null_and_a_malformed_size_is_wholly_unknown(self):
        for diff, want in (({**DIFF, "generated": None}, {**SERVED_DIFF, "generated": None}),
                           ({**DIFF, "generated": 0}, {**SERVED_DIFF, "generated": 0}),
                           ({**DIFF, "added": -1}, None), ({**DIFF, "files": True}, None), ("x", None)):
            with self.subTest(diff=diff):
                self.assertEqual(_side(_verified_pr_unit(), meta={"change_gates": [{**_gate(), "diff": diff}]})["diff"], want)

    def test_a_local_branch_serves_the_size_recorded_with_its_mechanical_verification(self):
        local = {"repo": "acme/api", "branch": "feat-x", "head_sha": SHA, "base_branch": "main"}
        receipt = {**_receipt(T0 + 60, decision="d1"), "target_mode": "local", "pr_number": None, "branch": "feat-x", "diff": DIFF}
        [side] = _units([_card("t_b1", "build", "done", T0, local_target=local)], receipts=[receipt]).values()
        self.assertEqual((side["pr_status"], side["diff"]), ("branch", SERVED_DIFF))

    def test_the_revision_is_stable_across_reads_and_clocks_and_moves_with_the_evidence(self):
        cards, kw = _verified()
        first = _side(cards, **kw)["revision"]
        again = _side(cards, **{**kw, "meta": {**kw["meta"], "change_gates": [_gate(at="2027-01-01T00:09:00+00:00")]}})
        self.assertEqual(first, again["revision"])
        newer = _receipt(T0 + 90, decision="d2")
        moved = _side(cards, receipts=[*kw["receipts"], newer], meta={**kw["meta"], "mechanical_verifications": [newer]})
        self.assertNotEqual(first, moved["revision"])


class TestServedReads(sp._Home):
    """The real stores, through `GET /v2/workstreams` and `GET /v2/workstreams/{workstream}`."""

    def _sidebar(self) -> dict[str, Any]:
        client = self._client()
        [row] = client.get(f"{fx.API}/v2/workstreams").json()["workstreams"]
        [unit] = client.get(f"{fx.API}/v2/workstreams/{sp.WS}").json()["units"]
        self.assertEqual(row["units"][0]["sidebar"], unit["sidebar"])
        return unit["sidebar"]

    def test_rerunning_one_reviewer_replaces_only_its_result_and_is_a_round(self):
        cards = lg._round(lg.POLICY)
        lg._finish(cards["sdk"], "reject", "sdk", findings=["removed Client.close"])
        lg._finish(cards["maint"], "pass", "maint")
        before = self._sidebar()
        self.assertEqual([(i["id"], i["state"]) for i in before["reviewers"]["items"]], [("sdk", "reject"), ("maint", "pass")])
        sa.rerun("sdk")
        after = self._sidebar()
        items = {i["id"]: i for i in after["reviewers"]["items"]}
        self.assertEqual(items["maint"], {i["id"]: i for i in before["reviewers"]["items"]}["maint"])
        self.assertIn(items["sdk"]["state"], ("queued", "pending"))
        self.assertEqual((items["sdk"]["verdict"], items["sdk"]["first_finding"]), (None, None))
        self.assertEqual(after["stages"][:2], before["stages"][:2])
        self.assertEqual(after["rounds"]["current"], before["rounds"]["current"] + 1)
        self.assertEqual([b["result"] for b in after["rounds"]["boxes"] if b["kind"] == "round"][0], "fail")
        self.assertNotEqual(after["revision"], before["revision"])

    def test_rerunning_a_passing_advisory_reviewer_leaves_the_closed_round_rejected(self):
        cards = lg._round(lg.POLICY)
        lg._finish(cards["sdk"], "reject", "sdk", findings=["removed Client.close"])
        lg._finish(cards["maint"], "pass", "maint")
        self.assertEqual(_boxes(self._sidebar())[0], ("round", 1, "fail"))
        sa.rerun("maint")
        after = self._sidebar()
        self.assertEqual(_boxes(after)[:2], [("round", 1, "fail"), ("round", 2, "fail")])
        self.assertEqual(after["rounds"]["description"], "Round 2 of 4. failed, failed")

    def test_a_real_second_verification_keeps_older_results_history_and_a_reused_one_changes_nothing(self):
        from factonio.orchestrator import run_mechanical_verify

        def verify(ci: str = "passed") -> tuple[str, bool]:
            gate = {"ok": True, "pr_number": 21, "repo": lg.REPO, "state": "OPEN", "head_sha": lg.SHA, "base_branch": "main",
                    "checks": {k: ["ci"] if k == ci else [] for k in ("passed", "failed", "pending")}, "checks_green": ci == "passed",
                    "head_rollup_state": {"passed": "SUCCESS", "failed": "FAILURE", "pending": "PENDING"}[ci],
                    "has_required_checks": True}
            local = {"harness_present": False, "mechanical_checks": {"status": "pass", "ran": True, "ok": True}}
            res = run_mechanical_verify("acme-sample", sp.WS, pr_number=21, head_sha=lg.SHA, gate_verify_on_ci="always",
                                        run_mechanical_checks_fn=lambda *_a, **_k: local, pr_gate_fn=lambda *_a, **_k: gate)
            return res["status"], res["reused"]

        self.assertEqual(verify(), ("pass", False))
        meta = {"repo": lg.REPO, "pr_number": 21, "head_sha": lg.SHA, "verdict": "pass", "findings": []}
        fx._fixtures()[1]._insert_cards(self.home / "kanban.db", sp.WS, [
            {"id": f"t_{kind}", "title": f"[verify:{kind}] acme/sample#21", "status": "done", "skill": f"factonio:verify-{kind}",
             "offset": 1000, "meta": meta} for kind in ("code", "behavior")])
        cards = lg._round(lg.POLICY)
        lg._finish(cards["sdk"], "reject", "sdk", findings=["old finding"])
        lg._finish(cards["maint"], "pass", "maint")
        before = self._sidebar()
        self.assertEqual((_statuses(before)[2], before["reviewers"]["items"][0]["state"]), ("pass", "reject"))
        self.assertEqual(verify(), ("pass", True))
        self.assertEqual(self._sidebar(), before)
        time.sleep(1.1)  # the board dates its Cards to the second
        self.assertEqual(verify("pending"), ("pending", False))  # only CI was read again: the local proof is the first run's
        waiting = self._sidebar()
        self.assertEqual((waiting["stages"][2], waiting["reviewers"]), (before["stages"][2], before["reviewers"]))
        self.assertEqual(verify("failed"), ("fail", False))
        after = self._sidebar()
        self.assertEqual((_statuses(after), after["stages"][0]), (["pass", "fail", "pending", "pending"], before["stages"][0]))
        self.assertEqual({i["state"] for i in after["reviewers"]["items"]}, {"not_started"})
        self.assertNotIn("old finding", json.dumps(after))


class TestAssessments(unittest.TestCase):
    def test_a_reviewer_rerun_after_an_assessment_is_the_next_round_and_the_assessment_stays_where_it_was(self):
        from factonio.projections import memo
        from factonio.repos.registry import update_repo

        def rounds() -> dict[str, Any]:
            memo.clear()
            client = fx._client()[1]
            [unit] = client.get(f"{fx.API}/v2/workstreams/{sr.WS}").json()["units"]
            [row] = client.get(f"{fx.API}/v2/workstreams").json()["workstreams"]
            self.assertEqual(row["units"][0]["sidebar"], unit["sidebar"])
            return unit["sidebar"]["rounds"]

        def strip(got: dict[str, Any]) -> list[tuple[str, int, Any, bool]]:
            return [(b["kind"], b["index"], b["result"], b["current"]) for b in got["boxes"]]

        with sr.fixture(max_retries=1) as fixture:
            sr.TestSharedRetries._reviewed(self, fixture, "reject", "reject")  # type: ignore[arg-type]  # shared helper
            assessment = fixture.tool(expected_attempt=2)["assessment_task_id"]
            sr._complete(assessment, None, outcome="verification_problem", why="w", recommendation="r")
            past = [("round", 1, "fail", False), ("round", 2, "fail", False)]
            self.assertEqual(strip(rounds()), [*past, ("assessment", 2, "pass", True)])
            update_repo("acme/svc", max_retries=3)
            rerun = fixture.tool(expected_attempt=2)
            self.assertTrue(rerun["ok"], rerun)
            got = rounds()
            self.assertEqual(strip(got), [*past, ("assessment", 2, "pass", False), ("round", 3, "running", True),
                                          ("remaining", 4, None, False)])
            self.assertEqual((got["label"], got["description"]),
                             ("Round 3 of 4", "Round 3 of 4. failed, failed, assessment done, running"))
            fixture.settle("sdk", "reject", rerun["card_id"])
            build = sr._build()
            self.assertTrue(build["ok"], build)
            got = rounds()
            self.assertEqual(strip(got), [*past, ("assessment", 2, "pass", False), ("round", 3, "fail", False),
                                          ("round", 4, "pending", True)])
            self.assertEqual(got["label"], "Round 4 of 4")

    def test_an_assessment_follows_its_round_and_a_chosen_amendment_clears_every_stage(self):
        api, tools = rl._Api(), rl._tools()
        with rl._home():
            card_id = rl._assessed(tools)
            rounds = api.unit()["sidebar"]["rounds"]
            self.assertEqual([(b["kind"], b["index"]) for b in rounds["boxes"]],
                             [("round", 1), ("round", 2), ("assessment", 2)])
            self.assertEqual((rounds["current"], rounds["allowed"], rounds["boxes"][-1]["current"]), (2, 2, True))
            rl._set(card_id, "running", started=T0)
            self.assertEqual(api.unit()["sidebar"]["rounds"]["label"], "Assessing 2 rounds")
            rl._complete(card_id, {"outcome": "spec_conflict", "why": "w", "recommendation": "r"})
            unit = api.unit()
            self.assertEqual(unit["sidebar"]["rounds"]["boxes"][-1]["result"], "pass")
            self.assertEqual(unit["sidebar"]["stages"][0]["status"], "pass")  # a recommendation alone clears nothing
            act = next(a for a in unit["actions"] if a.get("pins", {}).get("choice") == "spec_conflict")
            posted = api.post(rl._pins(act))
            self.assertEqual(posted.status_code, 201, posted.text)
            self.assertEqual({s["status"] for s in api.unit()["sidebar"]["stages"]}, {"pending"})


if __name__ == "__main__":
    unittest.main()
