"""`/v2` Unit ``sidebar`` facts (`projections/sidebar.py`): which evidence belongs to the round a Unit is in now, its round
strip, reviewers, pull request status and lines changed, and that the list and the detail serve one object."""

from __future__ import annotations

import collections
import itertools
import json
import random
import sqlite3
import subprocess
import sys
import time
import unittest
from datetime import datetime
from typing import Any, Optional
from unittest import mock

from tests import test_land_gate_wiring as lg
from tests import test_specialist_attempts as sa
from tests import test_specialist_rerun as sr
from tests import test_v2_retry_limit as rl
from tests import test_v2_specialists as sp
from tests import test_v2_workstreams as fx
from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections import workstreams as ws  # noqa: E402
from factonio.projections.retry_limit import RetryInputs  # noqa: E402
from factonio.trail.reserved_rows import RoundLink, TrailLinks  # noqa: E402
from factonio.verification.retry_charges import RetryRecords  # noqa: E402
from tests.test_v2_retry_history import _decided, _done_runs, _iso, _reviewer  # noqa: E402
from tests.test_v2_retry_history import _receipt as _unrecorded  # noqa: E402  # a receipt that does not say when it ran
from tests.test_v2_workstreams import OTHER_SHA, SHA, T0, _card, _gate, _pr, _schemas, _verified_pr_unit  # noqa: E402

KEY = "pr:acme/api#7"
STAGES = ["build", "mechanical_verification", "ai_verification", "merge_gate"]
DIFF = {"added": 120, "removed": 4, "files": 3, "generated": 20, "head_sha": SHA}
WORDS = {"pass": "passed", "fail": "failed", "warn": "passed with a warning or inconclusive", "running": "running", "pending": "not finished",
         "needs_input": "needs input"}
SERVED_DIFF = {k: v for k, v in DIFF.items() if k != "head_sha"}


def _receipt(at: float, *args: Any, **kw: Any) -> dict[str, Any]:
    """A receipt recorded ``at``, or live since then, with the start of its local checks as Mechanical Verification records it."""
    receipt = _unrecorded(at, *args, **kw)
    if receipt["live"]:
        return {**receipt, "check_groups": {"harness": {"state": "running", "started_at": _iso(at), "duration_s": None}}}
    return {**receipt, "local_run": {"started_at": _iso(at - (receipt["duration_s"] or 0)), "reuses": None}}


def _ms(seconds: float) -> int:
    return int(seconds * 1000)


def _said(side: dict[str, Any]) -> list[str]:
    """What the accessible text says of each round and assessment, after what holds of any Unit: a past box carries no result, and
    its words name no outcome."""
    rounds = side["rounds"]
    shown = [b for b in rounds["boxes"] if b["kind"] == "round"]
    assert all((b["result"] is None) != b["current"] for b in shown), rounds
    said: list[str] = rounds["description"].removeprefix(f"{rounds['label']}. ").split(", ")
    assert [w for w in said if w != "earlier round" and not w.startswith("assessment")] == [
        WORDS.get(b["result"], "result unknown") for b in shown if b["current"]], rounds
    return said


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
    for unit in detail["units"]:
        _said(unit["sidebar"])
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

    def test_a_retry_that_names_neither_change_nor_repository_clears_the_old_card_and_is_the_next_round(self):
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
                    self.assertEqual(_boxes(side)[:2], [("round", 1, None), ("round", 2, first)])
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
        self.assertEqual(_boxes(_side([*cards, *done, *later], retries=records, **kw))[:2], [("round", 1, None), ("round", 2, "running")])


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
        logged = {**self.first, "decision_id": "d2", "ts": _iso(T0 + 560), "ci_gate": {**self.first["ci_gate"], "status": "pass"},
                  "local_run": {**self.first["local_run"], "reuses": "d1"}}
        side = self._again(logged)
        self.assertEqual((_statuses(side)[2:], side["reviewers"]), (_statuses(before)[2:], before["reviewers"]))
        ran = {**logged, "local_run": {"started_at": _iso(T0 + 500), "reuses": None}}
        self.assertEqual(_statuses(self._again(ran))[2:], ["pending", "pending"])

    def test_only_a_round_recorded_as_handed_back_to_the_run_stays_current_whenever_its_cards_end(self):
        def links(*receipts: str) -> TrailLinks:
            return TrailLinks(dict.fromkeys(("d_round", "t_vc", "t_vb"), RoundLink("t_b1", ("d1", *receipts))))

        passed, reviews = _receipt(T0 + 560, decision="d2"), {KEY: self._review(T0 + 10)}
        ci = {**passed, "decision_id": "d3", "ts": _iso(T0 + 700), "local_run": {**passed["local_run"], "reuses": "d2"}}
        for name, ended in (("running", None), ("before the run", T0 + 400), ("in its second", T0 + 500), ("later", T0 + 900)):
            self.cards[2].update(status="done" if ended else "running", verdict="pass" if ended else None, completed_at=ended)
            before = _side(self.cards, **{**self.kw, "specialist_reviews": reviews})
            for linked in ("d2", "d3"):  # Verify acted on the run's own receipt, or on a later CI result over the same checks
                with self.subTest(name, linked=linked):
                    side = self._again(passed, specialist_reviews=reviews, receipts=[self.first, passed, ci], links=links(linked))
                    self.assertEqual((side["stages"][2], side["reviewers"]), (before["stages"][2], before["reviewers"]))
            with self.subTest(name, linked=None):
                side = self._again(passed, specialist_reviews=reviews, links=links("d9"))
                self.assertEqual((_statuses(side)[2], set(_states(side).values())), ("pending", {"not_started"}))

    def test_a_new_build_after_it_opens_the_next_round_and_the_closed_one_carries_no_result(self):
        self.cards[1]["verdict"] = "reject"
        for ended in ("pass", "fail"):
            for target in ({"pr": _pr()}, {}):
                with self.subTest(ended=ended, target=target):
                    side = self._again(_receipt(T0 + 560, ended, decision="d2"), _card("t_b2", "build", "ready", T0 + 1000, **target))
                    self.assertEqual((_statuses(side), _boxes(side)[:2]),
                                     (["pending"] * 4, [("round", 1, None), ("round", 2, "pending")]))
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

    def test_each_retry_is_a_round_and_the_words_say_only_that_the_past_ones_happened(self):
        cards = [*self._rejected(2), _card("t_b9", "build", "running", T0 + 9000, pr=_pr())]
        side = _side(cards)
        self.assertEqual(_boxes(side), [("round", 1, None), ("round", 2, None), ("round", 3, "running"),
                                        ("remaining", 4, None)])
        self.assertEqual(side["rounds"]["description"], "Round 3 of 4. earlier round, earlier round, running")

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
                self.assertEqual(rounds["description"].count("earlier round"), n - 1)  # hidden rounds are still said

    def test_an_archived_retry_is_still_a_round(self):
        cards = _stamped([*self._rejected(1), _card("t_b1", "build", "archived", T0 + 1000, pr=_pr()),
                          _card("t_b2", "build", "running", T0 + 2000, pr=_pr())])
        # What the board read passes: the Unit's budget counts archived Builds (`WorkstreamFacts.budgets`).
        for used, want in ((2, [("round", 1, None), ("round", 2, None), ("round", 3, "running"), ("remaining", 4, None)]),
                           (1, [("round", 1, None), ("round", 2, "running"), ("remaining", 3, None), ("remaining", 4, None)])):
            with self.subTest(used=used):  # one that cost no Retry continues its round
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
        self.assertEqual(rounds["description"].count("earlier round"), 4)
        loose = [*old, _card("t_x", "build", "done", T0 + 5000, pr=_pr())]  # a Build no budget counts costs nothing
        self.assertEqual(_side(loose, meta={"units": {"a": units["a"]}})["rounds"]["current"], 3)

    def _ended(self, how: str, verdict: str, review: Optional[dict[str, Any]], **gate: Any) -> dict[str, Any]:
        """A Unit whose AI checks said ``verdict``, after its Change ``how`` (landed by Factonio, or only seen on the forge)."""
        cards, kw = _verified(**({"state": how} if how != "landed" else {}), **gate)
        cards[1]["verdict"] = verdict
        if how == "landed":
            kw["meta"]["merged_prs"] = [{"repo": "acme/api", "number": 7}]
        side = _side(cards, **kw, **({} if review is None else {"specialist_reviews": {KEY: review}}))
        self.assertEqual(side["pr_status"], "merged" if how == "landed" else how)
        return side

    def test_the_last_round_of_a_merge_keeps_its_result_only_without_a_review_or_with_a_usable_one(self):
        def landed(state: str, *reviewers: tuple[str, str], **over: Any) -> dict[str, Any]:
            decided = _decided(state, [_reviewer(f"r{n}", role, said) for n, (role, said) in enumerate(reviewers)])
            decided["review"].update({"round": None} if not reviewers else {}, **over)
            return {**decided, "landed": True}

        ok, bad = ("required", "pass"), ("required", "reject")
        for name, review, passed, rejected in (
                ("no review applied", None, "pass", "fail"),
                ("usable", landed("pass", ok), "pass", "fail"),
                ("accepted", landed("countersigned", bad, failing_reviewer_ids=["r0"]), "warn", "fail"),
                ("advice", landed("pass", ok, ("advisory", "reject")), "pass", "fail"),
                ("not recorded", landed("not_recorded"), "unknown", "unknown"),
                ("round gone or superseded", landed("blocked"), "unknown", "unknown"),
                ("unresolved", landed("blocked", bad), "unknown", "unknown"),
                *((said, landed("pass", ok, ("required", said)), "unknown", "unknown") for said in ("pending", "missing", "malformed", "stale"))):
            for verdict, want in (("pass", passed), ("reject", rejected)):
                for how in ("landed", "merged"):
                    with self.subTest(name, verdict=verdict, how=how):
                        side = self._ended(how, verdict, review)
                        self.assertEqual((_boxes(side), _said(side)), ([("round", 1, want)], [WORDS.get(want, "result unknown")]))
        control = self._ended("closed", "reject", landed("blocked", bad))
        self.assertEqual(_boxes(control), [("round", 1, "fail")])

    def test_a_closed_pull_request_is_not_running_whatever_was_last_stored_of_it(self):
        ci = {"checks": [{"name": "ci", "status": "running"}]}
        self.assertEqual(_boxes(self._ended("open", "pass", None, ci=ci))[0], ("round", 1, "running"))
        for verdict, ai, want in (("pass", "pass", "pass"), ("reject", "fail", "fail")):
            with self.subTest(verdict=verdict):
                side = self._ended("closed", verdict, None, ci=ci)
                self.assertEqual((_statuses(side), _boxes(side)), (["pass", "pass", ai, "unknown"], [("round", 1, want)]))
                self.assertNotIn("running", side["rounds"]["description"])
        for n, phase in enumerate(("build", "verify-code")):
            with self.subTest(phase=phase):  # nor is a Card nobody ended
                cards, kw = _verified(state="closed")
                cards[n].update(status="running", verdict=None, completed_at=None)
                side = _side(cards[:n + 1], **kw)
                self.assertNotIn("running", [*_statuses(side), _boxes(side)[0][2]])

    def test_an_assessed_round_is_the_last_one_again_once_its_change_ended(self):
        for state, want in (("open", None), ("closed", "fail"), ("merged", "fail")):
            with self.subTest(state=state):
                cards, kw = _verified(state=state)
                cards[1]["verdict"] = "reject"
                assess = {**_card("t_a1", "assess", "done", T0 + 900), "skills": '["factonio:assess"]'}
                inputs = RetryInputs(None, 3, [*cards, assess], cards, {}, {"t_a1": "retry-assessment:u1:t_b1"}, None, None)
                side = _side(cards, retry=inputs, **kw)
                self.assertEqual((_boxes(side)[0], _boxes(side)[1][:2], side["rounds"]["boxes"][1]["current"]),
                                 (("round", 1, want), ("assessment", 1), state == "open"))

    def test_a_current_round_whose_reviews_nobody_can_read_is_never_a_warning(self):
        def side(verdict: str, decided: dict[str, Any]) -> dict[str, Any]:
            cards, kw = _verified()
            cards[1]["verdict"] = verdict
            return _side(cards, specialist_reviews={KEY: decided}, **kw)

        for name, reviewers in (("nobody left", []), ("only advice left", [_reviewer("ux", "advisory", "stale")]),
                                ("another one left", [_reviewer("ux", "required", "stale")])):
            for verdict, want in (("pass", "unknown"), ("reject", "fail")):
                with self.subTest(name, verdict=verdict):
                    self.assertEqual(_boxes(side(verdict, _decided("blocked", reviewers)))[0], ("round", 1, want))
        self.assertEqual(_boxes(side("pass", _decided("blocked", [_reviewer("ux", "required", "missing")])))[0][2], "warn")  # still owed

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

    def test_a_retry_apart_borrows_reviewers_from_its_own_unit_only_and_follows_a_later_linked_retry(self):
        cards, kw = _verified()
        decided = _decided("blocked", [{**_reviewer("sec", "required", "reject"), "findings": ["old finding"]}])
        decided["review"]["round"]["ts"] = _iso(T0 + 70)
        kw.update(specialist_reviews={KEY: decided}, repo_policies={"acme/api": ("ask", "squash", "acme-api"),
                                                                    "acme/web": ("ask", "squash", "acme-web")})
        apart = {**_card("t_b2", "build", "done", T0 + 1000), "unit": "u1"}
        for name, retry, owed, results in (
                ("same Repository", {**apart, "repo_stamp": "acme/api"}, ["sec"], [None, "pending"]),
                ("no Repository", apart, ["sec"], [None, "pending"]),
                ("another Repository", {**apart, "repo_stamp": "acme/web"}, [], [None, "pending"]),  # its Retry is counted by name
                ("another Unit", {**apart, "unit": "u2"}, [], ["pending"])):
            with self.subTest(name):
                units = _units([*cards, retry], **kw)
                own = units["card:t_b2"]
                self.assertEqual([i["id"] for i in own["reviewers"]["items"]], owed)
                self.assertEqual(own["reviewers"] == units[KEY]["reviewers"], bool(owed))
                self.assertEqual([r for kind, _, r in _boxes(own) if kind == "round"], results)
        linked = _stamped([_card("t_b3", "build", "running", T0 + 2000, pr=_pr())])
        units = _units([*cards, apart, *linked], **kw)
        self.assertEqual({k: v for k, v in units["card:t_b2"].items() if k not in ("pr_status", "created_ms")},
                         {k: v for k, v in units[KEY].items() if k not in ("pr_status", "created_ms")})
        self.assertEqual((_boxes(units[KEY])[2], units["card:t_b2"]["pr_status"]), (("round", 3, "running"), "none"))
        kw["meta"]["change_gates"] = [{**_gate(), "state": "closed"}]  # closing brings back nothing the retry had cleared
        self.assertEqual(_side(cards, **kw)["reviewers"]["items"][0]["state"], "reject")  # control: without the retry it stays
        units = _units([*cards, apart], **kw)
        self.assertEqual([units[k]["reviewers"]["items"][0]["state"] for k in (KEY, "card:t_b2")], ["not_started"] * 2)
        self.assertEqual(_boxes(units[KEY])[:2], _boxes(units["card:t_b2"])[:2])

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
        _said(unit["sidebar"])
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
        self.assertEqual([b["result"] for b in after["rounds"]["boxes"] if b["kind"] == "round"][0], None)
        self.assertNotEqual(after["revision"], before["revision"])

    def test_rerunning_a_passing_advisory_reviewer_leaves_the_current_round_rejected(self):
        cards = lg._round(lg.POLICY)
        lg._finish(cards["sdk"], "reject", "sdk", findings=["removed Client.close"])
        lg._finish(cards["maint"], "pass", "maint")
        self.assertEqual(_boxes(self._sidebar())[0], ("round", 1, "fail"))
        sa.rerun("maint")
        after = self._sidebar()
        self.assertEqual(_boxes(after)[:2], [("round", 1, None), ("round", 2, "fail")])
        self.assertEqual(after["rounds"]["description"], "Round 2 of 4. earlier round, failed")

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

    def test_a_late_verify_of_the_older_build_never_brings_it_back_while_its_replacement_waits(self):
        from factonio.orchestrator import spawn_verification_pair
        from hermes_cli.kanban_db_connect import connect_closing
        from tests._env import write_spec
        from tests._repo_fixtures import _complete
        from tests.test_verify_identity import _answer, _pull

        write_spec(sp.WS)
        lg._round(lg.POLICY)
        body = "- Unit: `u1`\n- Repository: `acme/sample` (`/r`)\n"
        with connect_closing(db_path=self.home / "kanban.db") as conn:
            conn.execute("UPDATE tasks SET body = ? WHERE id = 't_b21'", (body,))
            conn.commit()

        def verify() -> list[str]:
            gate = {"ok": True, "pr_number": 21, "repo": lg.REPO, "state": "OPEN", "head_sha": lg.SHA, "base_branch": "main",
                    "checks": {"passed": [], "failed": [], "pending": []}, "checks_green": True, "head_rollup_state": "SUCCESS",
                    "has_required_checks": False}
            local = {"harness_present": False, "mechanical_checks": {"status": "pass", "ran": True, "ok": True}}
            with mock.patch("factonio.adapters.forges.github.run_gh", side_effect=lambda *_a, **_k: _answer(_pull(lg.SHA, "main", "b" * 40))):
                res = spawn_verification_pair("acme-sample", sp.WS, 21, head_sha=lg.SHA, unit="u1", impl_card_id="t_b21",
                                              gate_verify_on_ci="never", run_mechanical_checks_fn=lambda *_a, **_k: local,
                                              pr_gate_fn=lambda *_a, **_k: gate)
            self.assertTrue(res["ok"], res)
            return [str(c) for c in res["spawned_cards"]]

        def sides() -> dict[str, dict[str, Any]]:
            client = self._client()
            units = client.get(f"{fx.API}/v2/workstreams/{sp.WS}").json()["units"]
            [row] = client.get(f"{fx.API}/v2/workstreams").json()["workstreams"]
            self.assertEqual([u["sidebar"] for u in units], [u["sidebar"] for u in row["units"]])
            return {u["key"]: u["sidebar"] for u in units}

        time.sleep(1.1)
        fx._fixtures()[1]._insert_cards(self.home / "kanban.db", sp.WS, [
            {"id": "t_b2", "title": "[build] replacement", "status": "ready", "skill": "factonio:build", "offset": 1000, "body": body}])
        time.sleep(1.1)
        before = sides()
        self.assertEqual(len(before), 2)
        cards = verify()
        for step in ("created", "completed"):
            with self.subTest(step):
                if step == "completed":
                    for card in cards:
                        _complete(card, "reject", repo=lg.REPO, pr_number=21, head_sha=lg.SHA, findings=["late finding"])
                now = sides()
                self.assertEqual({k: (_statuses(v), set(_states(v).values()) or {"not_started"}, _boxes(v)) for k, v in now.items()},
                                 {k: (["pending"] * 4, {"not_started"}, _boxes(v)) for k, v in before.items()})
                self.assertNotIn("late finding", json.dumps(now))
        with connect_closing(db_path=self.home / "kanban.db") as conn:  # control: without a replacement they are its own results
            conn.execute("DELETE FROM tasks WHERE id = 't_b2'")
            conn.commit()
        [alone] = sides().values()
        self.assertEqual(_statuses(alone)[:3], ["pass", "skipped", "fail"])

    def test_no_acceptance_or_withdrawal_shows_in_a_past_round_and_the_current_one_shows_what_is_in_force(self):
        from factonio.repos import countersign
        from tests.test_countersign import _FakeForge, _SpecialistFixture

        def sign() -> None:
            self.signed = _SpecialistFixture._sign(expected_head_sha=lg.SHA)["countersign"]["id"]

        def withdraw() -> None:
            with mock.patch.object(countersign, "repo_forge", _FakeForge()):
                countersign.revoke_countersign(lg.REPO, 21, self.signed, why="no longer accepted", actor="cli")

        def shown() -> tuple[list[Any], bool]:
            side = self._sidebar()
            [sdk] = [i for i in side["reviewers"]["items"] if i["id"] == "sdk"]
            self.assertEqual(sdk["verdict"], "reject")
            return [r for kind, _, r in _boxes(side) if kind == "round"], sdk["accepted"]

        for name, before, after, ended in (("kept", (sign,), (), True), ("withdrawn after", (sign,), (withdraw,), False),
                                           ("withdrawn before", (sign, withdraw), (), False), ("accepted after", (), (sign,), True),
                                           ("accepted and withdrawn after", (), (sign, withdraw), False), ("never", (), (), False)):
            with self.subTest(name):
                self.setUp()
                cards = lg._round(lg.POLICY)
                lg._finish(cards["sdk"], "reject", "sdk", findings=["removed Client.close"])
                lg._finish(cards["maint"], "pass", "maint")
                accepted = False
                for act in before:
                    act()
                    accepted = act is sign
                    self.assertEqual(shown(), (["warn" if accepted else "fail"], accepted))
                lg._finish(sa.rerun("maint"), "pass", "maint")
                self.assertEqual(shown(), ([None, "warn" if accepted else "fail"], accepted))
                for act in after:
                    act()
                    accepted = act is sign
                    self.assertEqual(shown(), ([None, "warn" if accepted else "fail"], accepted))
                self.assertEqual(accepted, ended)
                sa.rerun("sdk")  # the signature covers no replacement
                self.assertEqual(_boxes(self._sidebar())[:3], [("round", 1, None), ("round", 2, None), ("round", 3, "running")])


class TestAcceptedVerdict(unittest.TestCase):
    def test_an_accepted_ai_rejection_shows_in_the_current_round_and_never_in_a_past_one(self):
        def row(at: float) -> dict[str, Any]:
            return {"id": "d_cs", "decision": "countersign_rejection", "actor": "cli", "result": "countersigned", "is_superseded": False,
                    "ts": _iso(at), "evidence": {"schema_version": 1, "repo": "acme/api", "change_id": 7, "head_sha": SHA,
                                                 "verify_card_ids": ["t_vc"], "panel_id": None}}

        cards = [_card("t_b1", "build", "done", T0, pr=_pr()),
                 _card("t_vc", "verify-code", "done", T0 + 100, pr=_pr(), parents=["t_b1"], verdict="reject"),
                 _card("t_vb", "verify-behavior", "done", T0 + 100, pr=_pr(), parents=["t_b1"], verdict="pass"),
                 _card("t_b2", "build", "running", T0 + 1000, pr=_pr())]
        for trail, current in (([], "fail"), ([row(T0 + 200)], "warn"), ([row(T0 + 2000)], "warn")):
            with self.subTest(trail=trail):
                kw = {"receipts": [_receipt(T0 + 90, decision="d1")], "meta": {"governing_trail": trail}}
                self.assertEqual(_boxes(_side(cards[:3], **kw))[0], ("round", 1, current))
                self.assertEqual(_boxes(_side(cards, **kw))[:2], [("round", 1, None), ("round", 2, "running")])


LANES = ("verify_code_task_id", "verify_behavior_task_id")


class _Change(sr.Fx):
    """A real Unit ``u1`` on Change #7: its finished Build, then Verify through the real producers. ``local_runs`` counts how
    often the local checks really ran."""

    def __init__(self, home: Any) -> None:
        from factonio.orchestrator import spawn_build_card

        self.home, self.forge, self.unit = home, sr._Forge(), sr.UNIT
        self.repo, self.base, self.head = sr._feature_repo(home)
        sr._register_repo(self.repo, specs=(sr.WS,), max_retries=5)
        sr._set_repo_field("acme-svc", specialist_reviewers=sr.SPECIALISTS)
        sr.known_workstream(sr.WS)
        self.forge.live = sr.ChangeBase("main", self.base, self.head, None)  # type: ignore[assignment]
        self.local_runs, self.seen = 0, dict[str, dict[str, Any]]()
        self.build = spawn_build_card("acme/svc", sr.WS, "U", "b", unit=sr.UNIT)["task_id"]
        sr._complete(self.build, None, repo="acme/svc", pr_number=7, head_sha=self.head)

    def force(self, card: str, status: str) -> None:
        """The board as if a worker had moved ``card``; the edit leaves no event, so no warm read could notice it."""
        from factonio.projections import memo

        sa.set_card(card, status)
        memo.clear()

    def retry(self, wait: float = 1.1) -> str:
        """A replacement Build, still queued; `finish` ends it on the same Change."""
        from factonio.orchestrator import spawn_build_card

        time.sleep(wait)  # the board dates its Cards to the second
        out = spawn_build_card("acme/svc", sr.WS, "U", "again", unit=sr.UNIT, idempotency_key="again")
        self.build = str(out["task_id"])
        return self.build

    def finish(self, moved: bool = True) -> None:
        if moved:
            git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t"]
            subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "fix"], check=True)
            self.head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
            self.forge.live = sr.ChangeBase("main", self.base, self.head, None)  # type: ignore[assignment]
        sr._complete(self.build, None, repo="acme/svc", pr_number=7, head_sha=self.head)

    def snapshot(self, ci: str = "passed", state: str = "OPEN") -> dict[str, Any]:
        from factonio.trail.gate_snapshots import capture_gate_snapshot

        gate = {"ok": True, "pr_number": 7, "repo": "acme/svc", "state": state, "head_sha": self.head, "base_branch": "main",
                "checks": {k: ["ci"] if k == ci else [] for k in ("passed", "failed", "pending")}, "checks_green": ci == "passed",
                "head_rollup_state": {"passed": "SUCCESS", "failed": "FAILURE", "pending": "PENDING"}[ci], "has_required_checks": True,
                "check_details": [{"name": "ci", "status": {"passed": "pass", "failed": "fail", "pending": "running"}[ci]}]}
        capture_gate_snapshot(gate, repo_slug="acme-svc", forge="github", change_id=7, entry_has_required_checks=True)
        return gate

    def verify(self, ci: str, **kw: Any) -> dict[str, Any]:
        """One Verify request while CI reads ``ci``; ``seen`` keeps what the sidebar showed while it read CI and while its
        local checks ran."""
        from factonio.orchestrator import spawn_verification_pair

        gate = self.snapshot(ci)

        def read(*_a: Any, **_k: Any) -> dict[str, Any]:
            self.seen["reading CI"] = self.sidebar()
            return gate

        def local(*_a: Any, **_k: Any) -> dict[str, Any]:
            self.local_runs += 1
            self.seen["checking"] = self.sidebar()
            return {"harness_present": False, "mechanical_checks": {"status": "pass", "ran": True, "ok": True}}

        return spawn_verification_pair("acme/svc", sr.WS, 7, head_sha=self.head, unit=sr.UNIT, impl_card_id=self.build,
                                       gate_verify_on_ci="always", pr_gate_fn=read, run_mechanical_checks_fn=local, **kw)

    def end(self, how: str, round_id: Optional[str] = None) -> None:
        """The pull request ends: ``merged`` or ``closed`` as the forge says, or ``landed`` by Factonio, on ``round_id``'s review."""
        from factonio import trail

        if how != "landed":
            self.snapshot(state=how.upper())
            return
        review = {"specialist_review": {"state": "pass", "round_id": round_id, "policy_revision": self.row["evidence"]["specialists"]["policy_revision"]}} if round_id else {}
        trail.log_decision("land_change", workstream=sr.WS, repo_slug="acme-svc", phase="merge", why="merged", result="merged", evidence={
            "change_id": 7, "repo": "acme/svc", "head_sha": self.head, "landed_sha": "c" * 40, **review})

    def begin(self) -> None:
        """A full Verify, whose Cards all wait."""
        out = self.verify("passed")
        assert out["ok"], out
        self.row = max(sr._trail_rows("spawn_verify"), key=lambda r: str(r["ts"]))
        self.round_id = self.row["id"]
        self.cards = {r["id"]: r["card_id"] for r in (self.row["evidence"].get("specialists") or {"reviewers": ()})["reviewers"]}

    def finish_checks(self, code: str = "pass") -> None:
        for lane, verdict in zip(LANES, (code, "pass"), strict=True):
            sr._complete(self.row["evidence"][lane], verdict, repo="acme/svc", pr_number=7, head_sha=self.head, findings=["f"] if verdict == "reject" else [])

    def review(self, sdk: str = "reject", wait: float = 1.1) -> dict[str, Any]:
        """A full Verify whose AI checks and ``maint`` passed and ``sdk`` said ``sdk``; what the sidebar then shows."""
        self.begin()
        self.finish_checks()
        self.settle("sdk", sdk)
        self.settle("maint", "pass")
        time.sleep(wait)  # the board dates its Cards to the second
        return self.sidebar()

    def sidebar(self) -> dict[str, Any]:
        """The entry of the pull request: list and detail, from a warm read and then a cold one, all equal."""
        from factonio.projections import memo

        client, read = fx._client()[1], list[Any]()
        for cold in (False, True):
            if cold:
                memo.clear()
            units = client.get(f"{fx.API}/v2/workstreams/{sr.WS}").json()["units"]
            [row] = client.get(f"{fx.API}/v2/workstreams").json()["workstreams"]
            assert [u["sidebar"] for u in row["units"]] == [u["sidebar"] for u in units]
            read.append([u["sidebar"] for u in units])
        assert read[0] == read[1], read
        for sidebar in read[1]:
            _said(sidebar)
        self.units = {u["key"]: u["sidebar"] for u in units}
        self.offers = {r["id"]: r["rerun_action"] for r in (units[0]["specialist_review"] or {}).get("reviewers", ())}
        self.full = {r["id"]: r["state"] for r in (units[0]["specialist_review"] or {}).get("reviewers", ())}
        side: dict[str, Any] = next(u["sidebar"] for u in units if u["key"].startswith("pr:"))
        return side

    def rerun(self, reviewer: str) -> str:
        """The owner reruns ``reviewer`` from the Dashboard with the offer it serves; the new Card."""
        action = self.offers[reviewer]
        res = fx._client()[1].post(f"{fx.API}/specialists/rerun", json={
            **action["pins"], "why": "Look again.", "confirmed": True, "idempotency_key": f"{reviewer}-{action['pins']['expected_attempt']}"})
        assert res.status_code == 201, res.text
        return str(res.json()["card_id"])


def _states(side: dict[str, Any]) -> dict[str, str]:
    return {i["id"]: i["state"] for i in side["reviewers"]["items"]}


def _agrees(case: unittest.TestCase, side: dict[str, Any]) -> None:
    """The current box says what the stages and the required reviewers beside it show."""
    shown = _statuses(side)
    marks = {*shown[:3], *(s for s in shown[3:] if s in ("running", "fail"))}
    for item in side["reviewers"]["items"]:
        if item["role"] == "required":
            marks.add("warn" if item["accepted"] else {"reject": "fail", "pending": "running", "queued": "running", "not_started": "pending"}.get(item["state"], item["state"]))
    want = next((m for m in ("running", "fail", "warn") if m in marks), "pass" if marks <= {"pass", "skipped"} else "pending")
    box = next(b for b in reversed(side["rounds"]["boxes"]) if b["kind"] == "round")
    if box["current"]:
        case.assertEqual(box["result"], "unknown" if want == "pending" and side["pr_status"] in ("merged", "closed") else want)


class TestRecordedRuns(unittest.TestCase):
    """Which local run each result belongs to, through the real Verify, board, Decision Trail and both reads."""

    def _change(self) -> _Change:
        home = self.enterContext(isolated_hermes_home(stores=True))
        change = _Change(home)
        for target in ("rerun_target", "verify_identity"):
            self.enterContext(mock.patch(f"factonio.orchestrator.{target}.inspect_forge_change_base", lambda _r, _c: change.forge.live))
        self.enterContext(mock.patch("factonio.orchestrator.rerun_target.repo_forge", lambda _r: change.forge))
        return change

    def test_a_ci_result_read_again_keeps_every_result_and_a_new_local_run_does_not(self):
        change = self._change()
        before = change.review()
        self.assertEqual((_statuses(before)[2], _states(before)), ("pass", {"sdk": "reject", "maint": "pass"}))
        for ci in ("pending", "passed", "pending", "passed"):
            with self.subTest(ci=ci):
                change.verify(ci, mechanical_only=True)
                now = change.sidebar()
                self.assertEqual((now["stages"][2], now["reviewers"], now["revision"]),
                                 (before["stages"][2], before["reviewers"], before["revision"]))
                self.assertEqual((change.seen["reading CI"]["stages"][2], change.seen["reading CI"]["reviewers"]),
                                 (before["stages"][2], before["reviewers"]))
        self.assertEqual((_statuses(now), _boxes(now), change.local_runs), (_statuses(before), _boxes(before), 1))
        change.verify("passed", mechanical_only=True)  # reused as it is: nothing is even recorded
        self.assertEqual(change.seen["reading CI"]["revision"], before["revision"])
        self.assertEqual(change.sidebar(), now)
        change.verify("failed", mechanical_only=True)
        self.assertEqual((_statuses(change.sidebar())[1:], change.local_runs), (["fail", "pending", "pending"], 1))
        change.verify("passed", mechanical_only=True)
        for side in (change.seen["checking"], change.sidebar()):
            self.assertEqual((_statuses(side)[2:], set(_states(side).values())), (["pending"] * 2, {"not_started"}))
        self.assertEqual((change.local_runs, change.seen["checking"]["revision"]), (2, change.sidebar()["revision"]))

    def test_a_run_retires_what_was_created_before_it_within_the_same_second_and_not_what_was_created_for_it(self):
        from factonio.trail import mechanical_verify_from_trail
        from hermes_cli.kanban_db_connect import connect_closing

        def same_second() -> None:
            """The AI Cards of the newest round as the board dates them when they were created in the second its newest run started."""
            [run] = mechanical_verify_from_trail([sr.WS])[sr.WS]
            second = int(datetime.fromisoformat(run["local_run"]["started_at"]).timestamp())
            row = max(sr._trail_rows("spawn_verify"), key=lambda r: str(r["ts"]))
            with connect_closing(db_path=change.home / "kanban.db") as conn:
                for lane in LANES:
                    conn.execute("UPDATE tasks SET created_at = ?, completed_at = CASE WHEN completed_at IS NULL THEN NULL ELSE ? END "
                                 "WHERE id = ?", (second, second, row["evidence"][lane]))
                conn.commit()

        change = self._change()
        self.assertEqual(_statuses(change.review())[2], "pass")
        change.verify("pending", mechanical_only=True)
        same_second()
        self.assertEqual(_statuses(change.sidebar())[2], "pass")  # only CI was read again
        for ci, checks in (("failed", "fail"), ("passed", "skipped")):
            with self.subTest(ci=ci):
                change.verify(ci, mechanical_only=True)
                same_second()
                side = change.sidebar()
                self.assertEqual((_statuses(side), set(_states(side).values())), (["pass", checks, "pending", "pending"], {"not_started"}))
                self.assertEqual({(s["started_ms"], s["ended_ms"]) for s in side["stages"][2:]}, {(None, None)})
        self.assertTrue((made := change.verify("passed"))["ok"], made)
        for card in made["spawned_cards"]:
            sa.set_card(card, "running")
        same_second()
        side = change.sidebar()
        self.assertEqual((_statuses(side)[:3], set(_states(side).values())), (["pass", "skipped", "running"], {"queued"}))

    def test_every_lane_of_a_panel_is_linked_to_the_receipts_of_its_own_workstream_and_unit_its_round_stood_on(self):
        from factonio import trail
        from factonio.trail.reserved_rows import NO_LINKS, round_links_on
        from factonio.trail.store import query_trail_ro, resolve_db_path

        def log(decision: str, name: str = sr.WS, card: str = "t_b1", **evidence: Any) -> dict[str, Any]:
            return trail.log_decision(decision, workstream=name, repo_slug="acme-svc", phase="verify", card_id=card, why="w", result="recorded", evidence=evidence)

        self.enterContext(isolated_hermes_home(stores=True))
        run, again, foreign, elsewhere = (log("mechanical_verify", name, unit=unit)["id"] for name, unit in (
            (sr.WS, "u1"), (sr.WS, "u1"), (sr.WS, "u2"), ("other", "u1")))
        lanes = [{"verify_code_task_id": "t_c1", "verify_behavior_task_id": None}, {"verify_code_task_id": "t_c2"}, "x", {"verify_behavior_task_id": "t_b"}]
        first = log("spawn_verify", unit="u1", verify_code_task_id="t_c1", panel_lanes=lanes, mechanical_verify_decision_id=run)["id"]
        torn = log("spawn_verify", card="", unit="u1", verify_code_task_id="t_c1", panel_lanes=1)["id"]
        other = log("spawn_verify", "other", unit="u1", verify_code_task_id="t_o", mechanical_verify_decision_id=elsewhere)["id"]
        for name, round_id, receipt in ((sr.WS, first, foreign), (sr.WS, first, elsewhere), (sr.WS, first, "d_gone"), (sr.WS, "d_gone", run),
                                        ("other", first, elsewhere), (sr.WS, first, again)):
            log("reuse_verify", name, round_id=round_id, mechanical_verify_decision_id=receipt)
        asked = {card: log(decision, card=card)["ts"] for decision, card in (("spawn_assessment", "t_a"), ("spawn_build", "t_b1"))}
        log("spawn_build", replayed=True)
        conn = query_trail_ro(resolve_db_path(None))
        empty = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        self.addCleanup(empty.close)
        mine = dict.fromkeys((first, "t_c1", "t_c2", "t_b"), RoundLink("t_b1", (run, again)))
        self.assertEqual(round_links_on(conn, [sr.WS]), ({**mine, torn: RoundLink("", ())}, dict.fromkeys((run, again, foreign), "t_b1"), asked))
        self.assertEqual(round_links_on(conn, [sr.WS, "other"]).rounds, {**mine, torn: RoundLink("", ()), **dict.fromkeys((other, "t_o"), RoundLink("t_b1", (elsewhere,)))})
        self.assertEqual((round_links_on(None, [sr.WS]), round_links_on(empty, [sr.WS])), (NO_LINKS, NO_LINKS))

    def test_a_round_handed_back_to_a_new_run_keeps_its_results_whichever_second_its_cards_end_in(self):
        for wait in (0.0, 1.1):
            with self.subTest(wait=wait):
                change = self._change()
                change.begin()
                lanes = [change.row["evidence"][k] for k in LANES]
                for lane in lanes:
                    change.force(lane, "running")
                for reviewer in ("sdk", "maint"):
                    change.settle(reviewer, "pass")
                before = change.sidebar()
                change.verify("failed", mechanical_only=True)
                self.assertEqual(set(_states(change.sidebar()).values()), {"not_started"})
                time.sleep(1.02 - time.time() % 1)  # the board dates its Cards to the second
                again = change.verify("passed")
                self.assertTrue(again["round_reused"], again)
                self.assertEqual(change.seen["checking"]["stages"][2]["status"], "pending")  # nothing says yet that it comes back
                side = change.sidebar()
                self.assertEqual((side["stages"][2], side["reviewers"]), (before["stages"][2], before["reviewers"]))
                time.sleep(wait)
                change.finish_checks()
                side = change.sidebar()
                self.assertEqual((_statuses(side)[2], _states(side), _boxes(side)[0]), ("pass", {"sdk": "pass", "maint": "pass"}, ("round", 1, "pass")))
                self.assertIsNotNone(side["stages"][2]["ended_ms"])
                [reuse] = sr._trail_rows("reuse_verify")
                self.assertEqual((reuse["workstream"], reuse["card_id"], reuse["evidence"]["unit"], reuse["evidence"]["head_sha"], reuse["evidence"]["round_id"]),
                                 (sr.WS, change.build, sr.UNIT, change.head, change.round_id))
                for ci in ("pending", "passed"):  # only CI is read again
                    change.verify(ci, mechanical_only=True)
                    self.assertEqual((change.sidebar()["stages"][2], change.sidebar()["reviewers"]), (side["stages"][2], side["reviewers"]))
                change.verify("failed", mechanical_only=True)
                change.verify("passed", mechanical_only=True)  # a new run that was handed nothing
                side = change.sidebar()
                self.assertEqual((_statuses(side)[2:], set(_states(side).values())), (["pending"] * 2, {"not_started"}))

    def test_a_reuse_the_trail_refuses_never_fails_verify_and_one_that_changes_nothing_is_not_recorded(self):
        from factonio import trail

        change = self._change()
        change.begin()
        change.force(change.row["evidence"][LANES[0]], "running")
        self.assertTrue(change.verify("passed")["round_reused"])  # on the receipt the round was started on
        self.assertEqual(sr._trail_rows("reuse_verify"), [])
        change.verify("failed", mechanical_only=True)
        with mock.patch.object(trail, "log_decision_idempotent", side_effect=sqlite3.OperationalError("locked")), \
                self.assertLogs("factonio.orchestrator", "WARNING"):
            self.assertTrue(change.verify("passed")["round_reused"])
        self.assertEqual(_statuses(change.sidebar())[2], "pending")
        for _ in range(2):  # recorded once
            self.assertTrue(change.verify("passed")["round_reused"])
        self.assertEqual((len(sr._trail_rows("reuse_verify")), _statuses(change.sidebar())[2]), (1, "running"))

    def test_nothing_that_ends_after_a_reviewer_rerun_puts_a_result_in_the_past_box(self):
        for late, wait in (("checks", 0.0), ("checks", 1.1), ("sdk", 0.0), ("sdk", 1.1)):
            with self.subTest(late=late, wait=wait):
                change = self._change()
                change.begin()
                change.settle("maint", "pass")
                if late == "checks":
                    change.settle("sdk", "pass")
                else:
                    change.finish_checks()
                time.sleep(1.02 - time.time() % 1)
                change.sidebar()
                change.rerun("maint")
                before = change.sidebar()
                time.sleep(wait)
                if late == "checks":
                    change.finish_checks()
                else:
                    change.settle("sdk", "pass")
                for side, now in ((before, "pending" if late == "checks" else "running"), (change.sidebar(), "pass")):  # advice still running holds nothing
                    self.assertEqual((_boxes(side)[:2], _said(side)), ([("round", 1, None), ("round", 2, now)], ["earlier round", WORDS[now]]))

    def test_the_last_round_after_every_ending_and_the_past_ones_before_it(self):
        from factonio import trail

        def end(change: _Change, how: str, sdk: str) -> None:
            if how in ("merged", "closed"):
                change.snapshot(state=how.upper())
                return
            review = {"state": "pass" if sdk == "pass" else "countersigned", "round_id": "d_gone" if how == "round gone" else change.round_id,
                      "policy_revision": change.row["evidence"]["specialists"]["policy_revision"]} if how != "no review" else None
            trail.log_decision("land_change", workstream=sr.WS, repo_slug="acme-svc", phase="merge", why="merged", result="merged", evidence={
                "change_id": 7, "repo": "acme/svc", "head_sha": change.head, "landed_sha": "c" * 40, **({"specialist_review": review} if review else {})})

        for how, passed, rejected in (("merged", "unknown", "unknown"), ("no review", "unknown", "unknown"), ("round gone", "unknown", "unknown"),
                                      ("landed", "pass", "warn"), ("closed", "pass", "fail")):
            for sdk, want in (("pass", passed), ("reject", rejected)):
                with self.subTest(how, sdk=sdk):
                    change = self._change()
                    self.assertEqual(_boxes(change.review(sdk, wait=0))[0], ("round", 1, "pass" if sdk == "pass" else "fail"))
                    end(change, how, sdk)
                    self.assertEqual(_boxes(change.sidebar()), [("round", 1, want)])
        change = self._change()
        change.review()
        change.settle("sdk", "pass", change.rerun("sdk"))
        self.assertEqual(_boxes(change.sidebar())[:2], [("round", 1, None), ("round", 2, "pass")])
        end(change, "landed", "pass")
        self.assertEqual(_boxes(change.sidebar()), [("round", 1, None), ("round", 2, "pass")])
        self.assertEqual(change.full, {"sdk": "pass", "maint": "pass"})

    def test_a_merged_unit_no_reviewer_applied_to_keeps_either_result_whoever_merged_it(self):
        from factonio import trail

        for code, want in (("pass", "pass"), ("reject", "fail")):
            for how in ("factonio", "forge"):
                with self.subTest(code=code, how=how):
                    change = self._change()
                    sr._set_repo_field("acme-svc", specialist_reviewers=[])
                    change.begin()
                    change.finish_checks(code)
                    before = change.sidebar()
                    if how == "forge":
                        change.snapshot(state="MERGED")
                    else:
                        trail.log_decision("land_change", workstream=sr.WS, repo_slug="acme-svc", phase="merge", why="merged", result="merged",
                                           evidence={"change_id": 7, "repo": "acme/svc", "head_sha": change.head, "landed_sha": "c" * 40})
                    after = change.sidebar()
                    self.assertEqual((after["pr_status"], after["reviewers"]["state"]), ("merged", "not_applicable"))
                    self.assertEqual((_boxes(before)[0], _boxes(after), _said(after)), (("round", 1, want), [("round", 1, want)], [WORDS[want]]))

    def test_no_ending_brings_back_what_a_newer_run_or_a_queued_retry_had_retired(self):
        def handed_back(change: _Change) -> None:
            change.force(change.row["evidence"][LANES[0]], "running")
            change.verify("failed", mechanical_only=True)
            self.assertTrue(change.verify("passed")["round_reused"])
            change.force(change.row["evidence"][LANES[0]], "done")

        histories: dict[str, tuple[Any, list[str], str, str]] = {  # what follows a passed round, its Checks and AI, the round open and ended
            "nothing": (lambda c: None, ["skipped", "pass"], "pass", "pass"), "handed back": (handed_back, ["skipped", "pass"], "pass", "pass"),
            "failed": (lambda c: c.verify("failed", mechanical_only=True), ["fail", "pending"], "fail", "fail"),
            "failed, passed": (lambda c: [c.verify(ci, mechanical_only=True) for ci in ("failed", "passed")], ["skipped", "pending"], "pending", "unknown"),
            "queued retry": (lambda c: c.retry(wait=0), ["pending", "pending"], "pending", "pending")}
        for name, (act, shown, live, ended) in histories.items():
            for how in ("merged", "landed", "closed"):
                with self.subTest(name, how=how):
                    change = self._change()
                    sr._set_repo_field("acme-svc", specialist_reviewers=[])
                    change.begin()
                    change.finish_checks()
                    act(change)
                    before = change.sidebar()
                    self.assertEqual((_statuses(before)[1:3], _boxes(before)[before["rounds"]["current"] - 1][2]), (shown, live))
                    change.end(how)
                    after = change.sidebar()
                    self.assertEqual((after["pr_status"], after["stages"][1:3]), ("closed" if how == "closed" else "merged", before["stages"][1:3]))
                    self.assertEqual(_boxes(after)[after["rounds"]["current"] - 1][2], ended)

    def test_a_landing_shows_the_reviews_it_names_and_nothing_else_a_newer_run_had_retired(self):
        for how, states in (("landed", {"sdk": "pass", "maint": "pass"}), ("closed", {"sdk": "not_started", "maint": "not_started"})):
            with self.subTest(how):
                change = self._change()
                change.review("pass", wait=0)
                change.verify("failed", mechanical_only=True)
                change.verify("passed", mechanical_only=True)
                before = change.sidebar()
                self.assertEqual((_statuses(before)[2], set(_states(before).values())), ("pending", {"not_started"}))
                change.end(how, change.round_id)
                side = change.sidebar()
                self.assertEqual((side["stages"][1:3], _states(side), _boxes(side)), (before["stages"][1:3], states, [("round", 1, "unknown")]))

    def test_a_retry_of_the_same_commit_reads_the_checks_its_own_round_was_started_on_and_a_new_commit_never_does(self):
        for reviewers, moved, code, wait in ((True, False, "pass", 1.1), (False, False, "pass", 1.1), (False, False, "pass", 0), (False, False, "reject", 0),
                                             (True, True, "pass", 1.1), (False, True, "pass", 0)):
            with self.subTest(reviewers=reviewers, moved=moved, code=code, wait=wait):
                change = self._change()
                if not reviewers:
                    sr._set_repo_field("acme-svc", specialist_reviewers=[])

                def settle(verdict: str, change: _Change = change) -> None:
                    change.begin()
                    change.finish_checks(verdict)
                    for reviewer in change.cards:
                        change.settle(reviewer, "pass")

                settle("reject")
                first, checks = change.row["evidence"]["mechanical_verify_decision_id"], change.sidebar()["stages"][1]
                change.retry(wait)
                change.finish(moved)
                waiting = change.sidebar()
                self.assertEqual((_statuses(waiting)[:3], _boxes(waiting)[1]), (["pass", "pending", "pending"], ("round", 2, "pending")))
                settle(code)
                self.assertEqual(change.row["evidence"]["mechanical_verify_decision_id"] == first, not moved)
                side, want = change.sidebar(), "pass" if code == "pass" else "fail"
                self.assertEqual((_statuses(side)[:3], _boxes(side)[1]), (["pass", "skipped", want], ("round", 2, want)))
                self.assertEqual(side["stages"][1] == checks, not moved)
                change.verify("pending", mechanical_only=True)  # only CI is read again
                self.assertEqual([change.seen["reading CI"][k] for k in ("revision", "reviewers")], [side[k] for k in ("revision", "reviewers")])
                change.verify("passed", mechanical_only=True)
                self.assertEqual((change.sidebar()["stages"][2], change.sidebar()["reviewers"]), (side["stages"][2], side["reviewers"]))
                change.end("closed" if reviewers else "merged")
                self.assertEqual(_boxes(change.sidebar()), [("round", 1, None), ("round", 2, want)])

    def test_a_ci_result_read_before_a_retry_of_the_same_commit_is_not_its_own_even_within_one_second(self):
        for wait in (0, 1.1):
            with self.subTest(wait=wait):
                change = self._change()
                change.verify("failed", mechanical_only=True)
                self.assertEqual((_statuses(change.sidebar())[3], _boxes(change.sidebar())[0][2]), ("fail", "fail"))
                change.retry(wait)
                change.finish(moved=False)
                side = change.sidebar()
                self.assertEqual((_statuses(side), _boxes(side)[1]), (["pass", "pending", "pending", "pending"], ("round", 2, "pending")))
                change.snapshot("failed")
                self.assertEqual(_statuses(change.sidebar())[3], "fail")  # control: read again for it

    def test_removing_the_reviewers_never_softens_a_rejected_round(self):
        for left in ([], [r for r in sr.SPECIALISTS if r["id"] != "sdk"]):
            with self.subTest(left=len(left)):
                change = self._change()
                self.assertEqual(_boxes(change.review())[0], ("round", 1, "fail"))
                sr._set_repo_field("acme-svc", specialist_reviewers=left)
                side = change.sidebar()
                self.assertEqual((_boxes(side)[0], _said(side)), (("round", 1, "unknown"), ["result unknown"]))

    def test_a_pull_request_closed_while_its_stored_ci_ran_is_not_running(self):
        change = self._change()
        change.review("pass")
        change.snapshot("pending")
        self.assertEqual(_boxes(change.sidebar())[0], ("round", 1, "running"))
        change.snapshot("pending", state="CLOSED")
        side = change.sidebar()
        self.assertEqual((_statuses(side), _boxes(side)), (["pass", "skipped", "pass", "unknown"], [("round", 1, "pass")]))

    def test_the_rules_hold_after_every_step_of_a_real_unit(self):
        """Through the real producers, with the reruns the owner admits from the Dashboard."""
        change = self._change()
        change.begin()
        change.finish_checks()
        change.settle("sdk", "reject")
        rows = {r["id"]: r for r in change.sidebar()["reviewers"]["items"]}
        cards = dict[str, str]()

        def rerun(reviewer: str) -> None:
            cards[reviewer] = change.rerun(reviewer)

        steps: list[tuple[str, Any, Optional[str], int]] = [  # what happens, how, the only reviewer it may change (``*``: all), rounds after it
            ("fails", lambda: change.verify("failed", mechanical_only=True), "*", 1), ("handed back", lambda: change.verify("passed"), "*", 1),
            ("maint passes", lambda: change.settle("maint", "pass"), "maint", 1), ("rerun sdk", lambda: rerun("sdk"), "sdk", 2),
            ("CI pending", lambda: change.verify("pending", mechanical_only=True), None, 2), ("sdk passes", lambda: change.settle("sdk", "pass", cards["sdk"]), "sdk", 2),
            ("CI passes", lambda: change.verify("passed", mechanical_only=True), None, 2), ("rerun maint", lambda: rerun("maint"), "maint", 3),
            ("maint rejects", lambda: change.settle("maint", "reject", cards["maint"]), "maint", 3), ("rerun sdk again", lambda: rerun("sdk"), "sdk", 4),
            ("sdk rejects", lambda: change.settle("sdk", "reject", cards["sdk"]), "sdk", 4), ("retry", change.retry, "*", 5),
            ("merged", lambda: change.snapshot(state="MERGED"), "*", 5)]
        before = change.sidebar()
        for name, act, may, count in steps:
            with self.subTest(name):
                act()
                side = change.sidebar()  # list and detail, warm and cold; the past boxes and their words
                self.assertEqual((side["rounds"]["current"], [b[2] for b in _boxes(side) if b[0] == "round"][:-1]), (count, [None] * (count - 1)))
                if name != "merged":
                    now = {r["id"]: r for r in side["reviewers"]["items"]}
                    self.assertEqual({k: v for k, v in now.items() if may not in (k, "*")}, {k: v for k, v in rows.items() if may not in (k, "*")})
                    rows = now
                    _agrees(self, side)
                if may is None:
                    self.assertEqual((side["stages"][2], side["reviewers"]), (before["stages"][2], before["reviewers"]))
                if name == "handed back":
                    self.assertEqual((_statuses(side)[2], _states(side)), ("pass", {"sdk": "reject", "maint": "queued"}))
                for row in change.units.values():
                    self.assertEqual(row["reviewers"], side["reviewers"])
                before = side
        self.assertEqual({r["actor"] for r in sr._trail_rows("rerun_specialist")}, {"human"})

    def test_a_retry_that_names_no_change_owes_the_reviewers_of_its_pull_request_before_and_after_the_merge(self):
        for stamps in ("- Unit: `u1`\n", "- Unit: `u1`\n- Repository: `acme/svc` (`/r`)\n"):
            change = self._change()
            change.review()
            fx._fixtures()[1]._insert_cards(change.home / "kanban.db", sr.WS, [
                {"id": "t_b2", "title": "[build] again", "status": "ready", "skill": "factonio:build", "offset": 1000, "body": stamps}])
            for step in ("ready", "running", "blocked", "done", "merged"):
                with self.subTest(step, stamps=stamps):
                    if step == "merged":
                        change.snapshot(state="MERGED")
                    else:
                        change.force("t_b2", step)
                    change.sidebar()
                    self.assertEqual(len(change.units), 2)
                    pull, own = change.units["pr:acme/svc#7"], change.units["card:t_b2"]
                    results = [[b for b in _boxes(u) if b[0] == "round"] for u in (pull, own)]
                    self.assertEqual((results[0], results[0][0], len(results[0])), (results[1], ("round", 1, None), 2))
                    self.assertEqual((own["pr_status"], pull["reviewers"]), ("none", own["reviewers"]))
                    if step == "merged":  # nobody recorded who had to review it
                        self.assertEqual((own["reviewers"]["state"], own["reviewers"]["items"]), ("not_recorded", None))
                    else:
                        self.assertEqual([(i["id"], i["role"], i["state"]) for i in own["reviewers"]["items"]],
                                         [("sdk", "required", "not_started"), ("maint", "advisory", "not_started")])

    def test_a_reviewer_rerun_after_a_failed_verify_is_shown_and_the_others_stay_not_started(self):
        change = self._change()
        change.review()
        change.verify("failed")
        red = change.sidebar()
        self.assertEqual((_states(red), _boxes(red)[0]), ({"sdk": "not_started", "maint": "not_started"}, ("round", 1, "fail")))
        rerun = change.tool(change_id=7)
        self.assertTrue(rerun["ok"], rerun)
        shown = [red]
        for state in ("queued", "pending", "pass"):
            with self.subTest(state=state):
                if state == "pending":
                    change.force(rerun["card_id"], "running")
                elif state == "pass":
                    change.settle("sdk", "pass", rerun["card_id"])
                side = change.sidebar()
                self.assertEqual(_states(side), {"sdk": state, "maint": "not_started"})
                self.assertEqual(change.full, {"sdk": "pass" if state == "pass" else "pending", "maint": "pass"})
                self.assertEqual(_boxes(side)[:2], [("round", 1, None), ("round", 2, "fail" if state == "pass" else "running")])
                self.assertEqual((side["reviewers"]["passed"], _statuses(side)[1:]), (int(state == "pass"), ["fail", "pending", "pending"]))
                shown.append(side)
        self.assertNotEqual(shown[1]["revision"], red["revision"])

    def test_a_build_that_waits_for_its_verify_is_not_finished_whoever_must_review_it(self):
        change = self._change()
        side = change.sidebar()
        self.assertEqual((_statuses(side), _boxes(side)[0]), (["pass", "pending", "pending", "pending"], ("round", 1, "pending")))
        self.assertEqual(side["rounds"]["description"], "Round 1 of 6. not finished")

    def test_the_merge_gate_is_not_reached_before_the_checks_whatever_ci_says(self):
        change = self._change()
        sr._set_repo_field("acme-svc", specialist_reviewers=[])
        change.verify("passed", mechanical_only=True)
        self.assertEqual((_statuses(change.seen["checking"]), _statuses(change.seen["reading CI"])),
                         (["pass", "running", "pending", "pending"],) * 2)
        cards = _verified_pr_unit()[:1]
        for check, want in (("running", "pending"), ("queued", "pending"), ("pass", "pending"), ("fail", "fail")):
            with self.subTest(check=check):
                self.assertEqual(_statuses(_side(cards, meta={"change_gates": [_gate(check=check)]}))[3], want)
        cards, kw = _verified(ci={"checks": [{"name": "ci", "status": "running"}]})
        self.assertEqual(_statuses(_side(cards, **kw))[3], "running")  # control: the checks passed, so CI is what it waits for



SEEDS = range(240)  # orders walked, up to 16 steps each
REVIEWERS = (("sdk", "required"), ("api", "required"), ("maint", "advisory"))


class _Walk:
    """One Unit walked through events, as the producers record them. It keeps the truth beside the facts: which Build and local
    run governs, and which of them each check Card and reviewer attempt was made for (``of``). ``pace`` scales its clock: at a
    small one the whole history falls in one second. Every third Unit has no reviewers."""

    def __init__(self, seed: int, pace: float = 1) -> None:
        self.pace, self.roster = pace, REVIEWERS if seed % 3 else ()
        self.random, self.now, self.ids = random.Random(seed), float(T0), itertools.count(1)
        self.cards: list[dict[str, Any]] = []
        self.receipts: list[dict[str, Any]] = []
        self.rounds: list[dict[str, Any]] = []
        self.reruns: list[dict[str, Any]] = []
        self.assessments: list[dict[str, Any]] = []
        self.links = TrailLinks({}, {}, {})
        self.decisions: list[dict[str, Any]] = []
        self.amendments: list[dict[str, Any]] = []
        self.merge_only: set[str] = set()
        self.of: dict[str, tuple[str, int]] = {}
        self.merged = self.landed = self.closed = self.amended = False
        self.run, self.reused, self.signed, self.heads = 0, 0, False, itertools.cycle((SHA, OTHER_SHA))
        self.head = next(self.heads)
        self.new_build("t_b1", pr=_pr(head=None))

    # --- what happens ---

    def new_build(self, cid: str, **kw: Any) -> None:
        stamp = f"- Retry decision: `{self.decisions[-1]['id']}`\n" if self.decisions and cid not in self.merge_only else ""
        self.build = _card(cid, "build", "ready", int(self.now), unit="u1", repo_stamp="acme/api", seq=next(self.ids), body=f"- Unit: `u1`\n{stamp}", **kw)
        self.cards.append(self.build)

    def add(self, phase: str, parent: str, run: int) -> dict[str, Any]:
        card = _card(f"t_{next(self.ids)}", phase, "running", int(self.now), unit="u1", repo_stamp="acme/api", parents=[parent], seq=next(self.ids),
                     pr=_pr(head=self.head) if phase != "verify-specialist" else None)
        self.cards.append(card)
        self.of[card["id"]] = (parent, run)
        return card

    def tick(self, seconds: float) -> None:
        self.now += seconds * self.pace

    def link(self, key: str, *receipts: Any, build: Any = "") -> None:
        old = self.links.rounds.get(key, RoundLink(build, ()))
        self.links.rounds[key] = old._replace(receipts=(*old.receipts, *receipts))  # type: ignore[index]

    def new_round(self, parent: str, run: int, receipt: str) -> None:
        round_id = f"d_r{next(self.ids)}"
        for key in (round_id, *(self.add(phase, parent, run)["id"] for phase in ("verify-code", "verify-behavior"))):
            self.link(key, receipt, build=parent)
        self.signed = False
        self.rounds.append({"id": round_id, "index": len(self.rounds) + 1, "ts": _iso(self.now), "build": parent,
                            "head_sha": self.head, "policy_revision": "e" * 64, "pr_number": 7, "rostered": True, "reviewers": [
                                {**_reviewer(rid, role, "pending"), "attempts": [self.attempt(rid, parent, run, 1)]} for rid, role in self.roster]})

    def attempt(self, rid: str, parent: str, run: int, number: int) -> dict[str, Any]:
        return {"attempt": number, "ts": _iso(self.now), "card_id": self.add("verify-specialist", parent, run)["id"], "state": "pending"}

    def open_cards(self) -> list[dict[str, Any]]:
        return [c for c in self.cards if c["phase"] != "build" and c["status"] == "running"]

    def finish_build(self) -> bool:
        if self.build["status"] == "done":
            return False
        if self.build["id"] not in self.merge_only and self.build["id"] != "t_b1" and self.random.random() < 0.5:  # else the same commit
            self.head = next(self.heads)
        self.build.update(status="done", completed_at=int(self.now), pr=_pr(head=self.head))
        return True

    def verify(self, status: str = "pass", took: float = 60) -> bool:
        """A new local run; a passed one hands back the round that is still open, else starts one. A retry of the same commit
        starts its first round on the receipt that passed before it."""
        mine = [c for c in self.open_cards() if self.of[c["id"]][0] == self.build["id"]]
        if self.build["status"] != "done" or status == "pass" and len(mine) < len(self.open_cards()):
            return False
        last = self.receipts[-1] if self.receipts else None
        if status == "pass" and last is not None and (last["status"], last["head_sha"]) == (status, self.head) and self.build["id"] not in self.merge_only \
                and self.links.receipts[last["decision_id"]] != self.build["id"]:
            self.reused += 1
            self.new_round(self.build["id"], self.run, last["decision_id"])
            return True
        self.run += 1
        took *= self.pace
        self.receipts.append({**_receipt(self.now + took, status, duration=took, decision=f"d_{next(self.ids)}", head=self.head, passed=2 if status == "pass" else 1),
                              "ci_gate": {"status": status}})
        self.now += took * 1.01
        self.links.receipts[self.receipts[-1]["decision_id"]] = self.build["id"]  # type: ignore[index]
        if status == "pass" and mine:
            for key in (self.rounds[-1]["id"], *(c["id"] for c in self.checks() if self.of[c["id"]][0] == self.build["id"])):
                self.link(key, self.receipts[-1]["decision_id"])
            newest = {a["card_id"] for r in self.rounds[-1]["reviewers"] for a in r["attempts"][-1:]}
            for card in self.cards:
                if card["id"] in newest or card in self.checks() and self.of[card["id"]][0] == self.build["id"]:
                    self.of[card["id"]] = (self.build["id"], self.run)
        elif status == "pass":
            self.new_round(self.build["id"], self.run, self.receipts[-1]["decision_id"])
        return True

    def verify_fails(self) -> bool:
        return self.verify("fail")

    def verify_at_once(self) -> bool:
        """A round whose AI checks end, and the next run starts and ends, all within one second."""
        if self.open_cards() or not self.verify():
            return False
        self.now = int(self.now) + 1.2 if self.pace == 1 else self.now
        for card in self.open_cards():
            card.update(created_at=int(self.now))
        for reviewer in self.rounds[-1]["reviewers"]:
            reviewer["attempts"][-1]["ts"] = _iso(self.now)
        self.rounds[-1]["ts"] = _iso(self.now)
        self.tick(0.2)
        self.finish_all()
        self.tick(0.2)
        return self.verify(self.random.choice(("pass", "fail")), took=0.1)

    def read_ci(self) -> bool:
        """CI read again over the same local checks (`mechanical_verify.mv_reuse`)."""
        last = self.receipts[-1] if self.receipts else None
        if last is None or last["status"] == "fail" or last["head_sha"] != self.head or self.build["status"] != "done":
            return False
        status = "pending" if last["status"] == "pass" else "pass"
        self.receipts.append({**last, "decision_id": f"d_{next(self.ids)}", "ts": _iso(self.now), "status": status, "ci_gate": {"status": status},
                              "local_run": {**last["local_run"], "reuses": last["local_run"]["reuses"] or last["decision_id"]}})
        self.links.receipts[self.receipts[-1]["decision_id"]] = self.build["id"]  # type: ignore[index]
        return True

    def finish_one(self) -> bool:
        if not (cards := self.open_cards()):
            return False
        self._finish(self.random.choice(cards))
        return True

    def finish_all(self) -> bool:
        cards = self.open_cards()
        for card in cards:
            self._finish(card)
        return bool(cards)

    def _finish(self, card: dict[str, Any]) -> None:
        verdict = self.random.choice(("pass", "pass", "reject"))
        card.update(status="done", completed_at=int(self.now), verdict=verdict)
        for attempt in (a for r in self.rounds for v in r["reviewers"] for a in v["attempts"] if a["card_id"] == card["id"]):
            attempt["state"] = verdict

    def rerun(self) -> bool:
        if not self.rounds or self.amended or self.build["status"] != "done" or self.rounds[-1]["build"] != self.build["id"]:
            return False
        settled = [r for r in self.rounds[-1]["reviewers"] if r["attempts"][-1]["state"] != "pending"]
        if not settled:
            return False
        who = self.random.choice(settled)
        who["attempts"].append(self.attempt(who["id"], self.build["id"], self.run, len(who["attempts"]) + 1))
        self.signed = self.signed and who["role"] != "required"
        self.reruns.append({"workstream": "ws-a", "card_id": who["attempts"][-1]["card_id"], "ts": _iso(self.now), "who": who["id"],
                            "evidence": {"round": {"unit": "u1"}}})
        return True

    def accept(self) -> bool:
        newest = [r["attempts"][-1] for r in self.rounds[-1]["reviewers"] if r["role"] == "required"] if self.rounds else []
        if not any(a["state"] == "reject" for a in newest) or any(a["state"] == "pending" for a in newest) or self.rounds[-1]["build"] != self.build["id"]:
            return False
        self.signed = True
        return True

    def withdraw(self) -> bool:
        signed, self.signed = self.signed, False
        return signed

    def merge(self) -> bool:
        """Merged on the forge: nothing records which review it landed on."""
        self.merged = self.build["status"] == "done" and not self.open_cards() and bool(self.rounds)
        return self.merged

    def land(self) -> bool:
        """Landed by Factonio, which recorded the review it landed on."""
        self.landed = bool(self.rounds) and (self.rounds[-1]["build"], self.rounds[-1]["head_sha"]) == (self.asked(), self.head) and self.merge()  # no other Build can land
        return self.landed

    def assess(self) -> bool:
        if self.build["status"] != "done" or self.open_cards() or not self.rounds:
            return False
        cid = f"t_a{next(self.ids)}"
        self.assessments.append({**_card(cid, "assess", "done", int(self.now), seq=next(self.ids)), "skills": '["factonio:assess"]', "build": self.asked(),
                                 "body": "- Repository: `acme/api` (`/r`)\n- Workstream: `ws-a`\n- Unit: `u1`\n"})
        self.links.asked[cid] = _iso(self.now)  # type: ignore[index]
        return True

    def asked(self) -> str:
        """The newest Build that repairs something."""
        return str([c["id"] for c in self.cards if c["phase"] == "build" and c["id"] not in self.merge_only][-1])

    def amend(self) -> bool:
        """The owner chose to amend the Specification after the newest assessment; the amendment ends at once, or never."""
        if self.amended or not self.assessments or self.assessments[-1]["build"] != self.asked() or self.build["status"] != "done" or self.open_cards():
            return False
        reason, choice = self.random.choice((("approach", "different_approach"), ("spec_conflict", "spec_conflict")))
        did, status = f"d_{next(self.ids):012x}", self.random.choice(("ready", "done", "done"))
        self.decisions.append({"id": did, "decision": "retry_limit_decision", "ts": _iso(self.now), "repo_slug": "acme-api", "why": "w", "evidence": {
            "schema": 1, "workstream": "ws-a", "unit": "u1", "choice": choice, "assessment_card_id": self.assessments[-1]["id"]}})
        self.amendments.append({**_card(f"t_d{next(self.ids)}", "define", status, int(self.now), seq=next(self.ids)), "body": (
            f"- Workstream: `ws-a`\n- Unit: `u1`\n- Amendment: `{reason}`\n- Amendment for decision: `{did}`\n"
            + (f"- Promise digest: `{'0' * 64}`\n" if reason == "approach" else ""))})
        self.amended = True
        return True

    def merge_only_build(self) -> bool:
        return self.replace(merge_only=True)

    def replace_apart(self) -> bool:
        return self.replace(apart=True)

    def replace(self, merge_only: bool = False, apart: Optional[bool] = None) -> bool:
        if self.build["status"] != "done" or merge_only and self.open_cards() or not merge_only and self.amended and self.amendments[-1]["status"] != "done":
            return False
        cid = f"t_b{next(self.ids) + 1}"
        if merge_only:
            self.merge_only.add(cid)
        else:
            self.run += 1  # nothing older counts for it
            self.amended = False
        apart = not merge_only and self.random.random() < 0.5 if apart is None else apart  # names no Change yet, so the board groups it apart
        self.new_build(cid, **({} if apart else {"pr": _pr(head=None)}))
        return True

    def late(self) -> bool:
        """A Verify of an older Build that overlapped its replacement."""
        older = [c["id"] for c in self.cards if c["phase"] == "build" and c["id"] not in self.merge_only and c is not self.build]
        if not older or self.build["id"] in self.merge_only or any(b == self.build["id"] for b, _ in self.of.values()):
            return False
        self.new_round(older[-1], -1, "d_late")
        return True

    # --- what it then is ---

    def counts(self, cid: str) -> bool:
        build, run = self.of[cid]
        kept = self.build["id"] in self.merge_only and not any(b == self.build["id"] for b, _ in self.of.values())
        return run == self.run and (kept or build == self.build["id"])

    def checks(self) -> list[dict[str, Any]]:
        newest = {(self.of[c["id"]][0], c["phase"]): c for c in self.cards if c["phase"].startswith("verify-") and c["phase"] != "verify-specialist"}
        return list(newest.values())

    def reached(self) -> bool:
        return not self.amended and (self.build["status"] == "done" or self.build["id"] in self.merge_only)

    def ai(self) -> str:
        cards = [c for c in self.checks() if self.counts(c["id"])] if self.reached() else []
        states = {"running" if c["status"] == "running" else c["verdict"] for c in cards}
        return "pending" if not states else "running" if "running" in states else "fail" if "reject" in states else "pass"

    def reviewers(self) -> dict[str, str]:
        out = dict.fromkeys((rid for rid, _ in self.roster), "not_started")
        for r in self.rounds[-1]["reviewers"] if self.rounds and self.reached() else ():
            if self.counts(r["attempts"][-1]["card_id"]):
                out[r["id"]] = r["attempts"][-1]["state"]
        return out

    def _review(self) -> dict[str, Any]:
        """The gate's own decision: the newest round decides, ``stale`` at another head."""
        def rows(shown: dict[str, Any]) -> list[dict[str, Any]]:
            return [{**r, "card_id": r["attempts"][-1]["card_id"], "state": r["attempts"][-1]["state"],
                     "verdict": r["attempts"][-1]["state"]} for r in shown["reviewers"]]

        if self.merged and not self.landed:
            decided = _decided("not_recorded", [])
            decided["review"].update(round=None)
            return {**decided, "landed": True}
        if not self.rounds:
            decided = _decided("blocked", [{**_reviewer(rid, role, "missing"), "verdict": None} for rid, role in self.roster])
            decided["review"]["round"] = None
            return decided
        last, reviewers = self.rounds[-1], rows(self.rounds[-1])
        if last["head_sha"] != self.head:
            reviewers = [{**r, "state": "stale", "verdict": None} for r in reviewers]
        required = {r["id"]: r["state"] for r in reviewers if r["role"] == "required"}
        state = "pass" if set(required.values()) == {"pass"} else "countersigned" if self.signed and "stale" not in required.values() else "blocked"
        decided = _decided(state, reviewers)
        decided["review"].update(round=last, history=[{**r, "reviewers": rows(r)} for r in self.rounds[:-1]],
                                 failing_reviewer_ids=[rid for rid, s in required.items() if s == "reject"])
        return {**decided, "landed": self.landed}

    def read(self, *live: dict[str, Any]) -> dict[str, dict[str, Any]]:
        records = RetryRecords(merge_only=frozenset(self.merge_only), reruns=self.reruns)
        outcome = [{"id": 1, "metadata": json.dumps({"outcome": "spec_conflict", "why": "w", "recommendation": "r"})}]
        inputs = RetryInputs({"slug": "acme-api", "repo": "acme/api"}, 3, [
            c for c in (*self.cards, *self.assessments, *self.amendments) if c["id"] not in self.merge_only], self.cards,
            {a["id"]: outcome for a in self.assessments}, {a["id"]: f"retry-assessment:u1:{a['build']}" for a in self.assessments},
            self.decisions, [], records=records)
        receipts = [*self.receipts, *live]
        return _units(self.cards, retries=records, retry=inputs, receipts=receipts, links=self.links,
                      specialist_reviews={KEY: self._review()} if self.roster else {},
                      meta={"mechanical_verifications": receipts[-1:], "change_gates": [
                          {**_gate(head=self.head), "state": "merged" if self.merged else "closed" if self.closed else "open"}]})

    def ended(self, how: str) -> dict[str, dict[str, Any]]:
        """What it shows if its pull request ends now, ``how``; the Unit itself goes on."""
        was = self.merged, self.landed, self.closed
        named = bool(self.rounds) and (self.rounds[-1]["build"], self.rounds[-1]["head_sha"]) == (self.asked(), self.head)
        self.merged, self.landed, self.closed = how != "closed", how == "landed" and named, how == "closed"
        try:
            return self.read()
        finally:
            self.merged, self.landed, self.closed = was


class TestEveryOrder(unittest.TestCase):
    """Many orders of what can happen to a Unit; the same rules hold after every step of each."""

    EVENTS = ("finish_build", "finish_build", "verify", "verify", "verify_fails", "read_ci", "finish_one", "finish_one", "finish_all",
              "finish_all", "finish_build", "verify", "rerun", "rerun", *["accept"] * 8, "withdraw", "assess", "assess", "merge_only_build",
              "replace", "replace_apart", "late", "verify_at_once", "merge", "land", "land", *["amend"] * 6)

    def _read(self, walk: _Walk) -> dict[str, Any]:
        """The entry of the pull request, after what holds of any single read."""
        rows = walk.read()  # validated, and equal on the list and the detail
        side = rows[KEY]
        for row in rows.values():  # a replacement grouped apart shows the same rounds and owes the same reviewers
            self.assertEqual([b for b in _boxes(row) if b[0] != "remaining"], [b for b in _boxes(side) if b[0] != "remaining"])
            self.assertEqual(*([(i["id"], i["role"]) for i in r["reviewers"]["items"] or ()] for r in (row, side)))
            self.assertEqual((row["reviewers"], row["stages"][:3]), (side["reviewers"], side["stages"][:3]))  # one current Build
            if not walk.merged:
                self.assertEqual(row["stages"], side["stages"])
        if walk.merged:
            [last] = [b for b in side["rounds"]["boxes"] if b["kind"] == "round" and b["index"] == side["rounds"]["current"]]
            if len(rows) > 1:  # its replacement is the Unit's last round now
                self.assertEqual(last["result"], "pending")
            elif not walk.roster or walk.landed and side["reviewers"]["state"] in ("pass", "countersigned"):
                _agrees(self, side)
            else:
                self.assertEqual(last["result"], "unknown")
        else:
            self.assertEqual((side["stages"][2]["status"], _states(side)), (walk.ai(), walk.reviewers()))
            _agrees(self, side)
        return side

    def _ends(self, walk: _Walk, how: str, before: dict[str, Any]) -> None:
        """Ending the pull request shows no Checks, AI or reviewer result it did not show just before, except what the landing
        names, and the round reads passed exactly when what is then shown passed."""
        rows = walk.ended(how)
        after = rows[KEY]
        for row in rows.values():
            self.assertEqual((row["reviewers"], row["stages"][:3], [b for b in _boxes(row) if b[0] != "remaining"]),
                             (after["reviewers"], after["stages"][:3], [b for b in _boxes(after) if b[0] != "remaining"]))
        for was, now in zip(before["stages"][1:3], after["stages"][1:3], strict=True):
            self.assertIn(now, (was, {**was, "status": "unknown"}) if was["status"] == "running" else (was,))
        if how == "closed":
            self.assertEqual(_states(after), _states(before))
        elif how == "merged" and walk.roster:
            self.assertIsNone(after["reviewers"]["items"])
        required = [i for i in after["reviewers"]["items"] or () if i["role"] == "required"]
        passed = after["reviewers"]["items"] is not None and all(i["state"] == "pass" for i in required) and {
            s["status"] for s in after["stages"][:3]} <= {"pass", "skipped"}
        [last] = [b for b in after["rounds"]["boxes"] if b["kind"] == "round" and b["index"] == after["rounds"]["current"]]
        self.assertEqual(last["result"] == "pass", passed)

    def _step(self, walk: _Walk, event: str, before: Optional[dict[str, Any]]) -> dict[str, Any]:
        side = self._read(walk)
        if before is not None:
            if event == "read_ci":
                self.assertEqual((side["stages"][2], side["reviewers"]), (before["stages"][2], before["reviewers"]))
                if before["stages"][1]["status"] != "pending":  # else it is the first run this Build has
                    self.assertEqual(side["revision"], before["revision"])
            if event == "rerun":
                who = walk.reruns[-1]["who"]
                self.assertEqual({**_states(before), who: None}, {**_states(side), who: None})
                self.assertEqual((side["stages"][:3], side["rounds"]["current"]), (before["stages"][:3], before["rounds"]["current"] + 1))
                self.assertNotEqual(side["revision"], before["revision"])
        if walk.merged:
            return side
        reading = {**_unrecorded(walk.now, decision="", live=True, head=walk.head), "check_groups": {"harness": {"state": "queued", "started_at": None}}}
        live = walk.read(reading)[KEY]  # a Verify that still reads CI has not replaced anything
        self.assertEqual((live["stages"][2], live["reviewers"], live["revision"]), (side["stages"][2], side["reviewers"], side["revision"]))
        return side

    def test_the_rules_hold_after_every_step_of_many_orders(self):
        """Each order twice: spread over minutes, and with all of it in one second, where every status must be the same."""
        def shown(side: dict[str, Any]) -> Any:
            return _statuses(side), side["reviewers"]["state"], [(i["id"], i["state"], i["verdict"]) for i in side["reviewers"]["items"] or ()], side["rounds"]

        happened: collections.Counter[str] = collections.Counter()
        for seed in SEEDS:
            walk, quick, trace = _Walk(seed), _Walk(seed, pace=1e-4), ["build"]
            with self.subTest(seed=seed, trace=trace):
                side = self._step(walk, "build", None)
                while len(trace) < 16 and not (walk.merged and (trace[-1] == "replace_apart" or walk.amended)):
                    for one in (walk, quick):
                        one.tick(100)
                        event = "withdraw" if one.signed and one.random.random() < 0.4 else one.random.choice(self.EVENTS)
                        done = (not one.merged or event == "replace_apart") and getattr(one, event)()  # a merge ends everything else
                    if done:
                        trace.append(event)
                        happened[event] += 1
                        side = self._step(walk, event, side)
                        self.assertEqual(shown(self._read(quick)), shown(side))
                        if not walk.merged:
                            how = ("merged", "landed", "closed")[(seed + len(trace)) % 3]
                            happened[how] += 1
                            self._ends(walk, how, side)
                happened["reused"] += walk.reused
        self.assertEqual(set(happened), {*self.EVENTS, "merged", "landed", "closed", "reused"})
        self.assertGreater(min(happened.values()), 20, happened)
        self.assertLess(quick.now, T0 + 1)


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
            past = [("round", 1, None, False), ("round", 2, None, False)]
            self.assertEqual(strip(rounds()), [*past, ("assessment", 2, "pass", True)])
            update_repo("acme/svc", max_retries=3)
            rerun = fixture.tool(expected_attempt=2)
            self.assertTrue(rerun["ok"], rerun)
            got = rounds()
            self.assertEqual(strip(got), [*past, ("assessment", 2, "pass", False), ("round", 3, "running", True),
                                          ("remaining", 4, None, False)])
            self.assertEqual((got["label"], got["description"]),
                             ("Round 3 of 4", "Round 3 of 4. earlier round, earlier round, assessment done, running"))
            fixture.settle("sdk", "reject", rerun["card_id"])
            build = sr._build()
            self.assertTrue(build["ok"], build)
            got = rounds()
            self.assertEqual(strip(got), [*past, ("assessment", 2, "pass", False), ("round", 3, None, False),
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

    def test_a_build_that_follows_the_chosen_amendment_counts_at_once_on_every_entry_of_its_unit(self):
        from factonio.projections import memo
        from tests import test_retry_limit as limit

        def shown() -> list[dict[str, Any]]:
            """Each entry's ``sidebar``: list and detail, warm and cold."""
            read = []
            for cold in (False, True):
                if cold:
                    memo.clear()
                units = api.client.get(f"{rl.API}/v2/workstreams/{rl.WS}").json()["units"]
                [row] = [r for r in api.client.get(f"{rl.API}/v2/workstreams").json()["workstreams"] if r["workstream"] == rl.WS]
                read += [[u["sidebar"] for u in units], [u["sidebar"] for u in row["units"]]]
            self.assertEqual(read, [read[0]] * 4)
            return read[0]

        for choice, reason in (("different_approach", "approach"), ("spec_conflict", "spec_conflict")):
            for wait in (0.0, 1.1):
                with self.subTest(choice=choice, wait=wait), rl._home():
                    api, tools = rl._Api(), rl._tools()
                    assessment = rl._assessed(tools)
                    rl._seed([limit._define_card()], {})
                    rl._complete(assessment, {"outcome": "spec_conflict", "why": "w", "recommendation": "r"})
                    act = next(a for a in api.unit()["actions"] if a.get("pins", {}).get("choice") == choice)
                    time.sleep(1.02 - time.time() % 1)  # the board dates its Cards to the second
                    self.assertEqual(api.post(rl._pins(act)).status_code, 201)
                    amendment = limit._amend(tools, reason)
                    rl._complete(amendment["task_id"], {"phase": "define", "planned_units": 1})
                    self.assertEqual({s["status"] for side in shown() for s in side["stages"]}, {"pending"})
                    time.sleep(wait)
                    build = rl._call_tool(tools, "factonio_spawn_build", repo=rl.REPO, workstream=rl.WS, title="Amended", body="Build it", unit="u1")
                    rl._set(build["task_id"], "running", started=T0)
                    sides = shown()
                    self.assertEqual(len(sides), 2)
                    for side in sides:
                        self.assertEqual((_statuses(side), side["stages"][0]["started_ms"]), (["running", "pending", "pending", "pending"], _ms(T0)))


if __name__ == "__main__":
    unittest.main()
