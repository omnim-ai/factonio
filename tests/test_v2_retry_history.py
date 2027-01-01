"""`/v2` Unit retry and rerun history (sidebar retries Unit 1, `retry-projection`): the additive
`UnitSummaryV2.retry_summary`, `CardV2.superseded` / `earlier_runs` and `RoundV2.mechanical`, the required specialist
hold on the Merge Gate, the thin reads behind them and their wire schemas."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import subprocess
import sys
import time
import unittest
from datetime import datetime, timezone
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.metrics.workstream_summary.evidence import round_plan  # noqa: E402
from factonio.projections import memo  # noqa: E402
from factonio.projections import unit_history as uh  # noqa: E402
from factonio.projections import workstreams as ws  # noqa: E402
from factonio.projections.workstream_reads import load_runs, load_stop_events  # noqa: E402
from factonio.trail import receipt_history_from_trail  # noqa: E402
from tests.test_v2_workstreams import (  # noqa: E402
    API, OTHER_SHA, SHA, T0, _card, _client, _facts as _board_facts, _gate, _home, _kinds, _pr, _schemas, _verified_pr_unit,
)

MANUAL_RECLAIM = "manual_reclaim: switched model"


def _facts(cards: list[dict[str, Any]], **kw: Any) -> ws.WorkstreamFacts:
    from factonio.ledger.builds import builds
    from factonio.verification.retry_charges import RetryRecords
    from tests._repo_fixtures import seed_build

    history: list[Any] = []
    for i, card in enumerate(cards, 1):
        if card["phase"] == "build":
            seed_build("ws-a", card["id"], card.get("unit"), repository="acme/api",
                       created=int(card.get("created_at") or 0), seq=i, events=history)
    kw.setdefault("retries", RetryRecords(histories={"ws-a": builds(history)}))
    return _board_facts(cards, **kw)


def _run(start: Any, end: Optional[float] = None, outcome: Optional[str] = "completed", **kw: Any) -> dict[str, Any]:
    return {"started_at": start, "ended_at": end, "outcome": outcome, "error": None, "metadata": None, **kw}


def _done_runs(cards: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """One completed run per card (a running card's open), so nothing is a rerun."""
    return {c["id"]: [_run(c["created_at"] + 1, None if c["status"] == "running" else c["created_at"] + 4,
                           None if c["status"] == "running" else "completed")] for c in cards}


def _detail(cards: list[dict[str, Any]], runs: Optional[dict[str, list[dict[str, Any]]]] = None,
            **kw: Any) -> dict[str, Any]:
    runs = _done_runs(cards) if runs is None else runs
    spans = {k: [(r["started_at"], r["ended_at"]) for r in v] for k, v in runs.items()}
    detail = ws.project_workstream(_facts(cards, attempts=ws.card_attempts(cards, spans), runs=runs, **kw))
    _schemas().WorkstreamDetailResponse.model_validate(detail)
    summary = ws.summary_of(detail, [])
    # List and detail agree by construction: the summary is a slice of the same detail.
    assert [u["retry_summary"] for u in summary["units"]] == [u["retry_summary"] for u in detail["units"]]
    return detail


def _unit(cards: list[dict[str, Any]], runs: Optional[dict[str, list[dict[str, Any]]]] = None,
          **kw: Any) -> dict[str, Any]:
    return _detail(cards, runs, **kw)["units"][0]


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def _receipt(at: float, status: str = "pass", *, decision: str, head: str = SHA, number: int = 7,
             repo: str = "acme/api", passed: int = 2, total: int = 2, formal: Optional[str] = "pass",
             duration: Any = 60.0, live: bool = False) -> dict[str, Any]:
    """One public `mechanical_verifications` / history receipt (`live_progress.public_gate` shape)."""
    hooks = [{"name": f"h{i}", "kind": "static_check", "optional": False, "status": "pass" if i < passed else "fail",
              "duration_s": 1.0} for i in range(total)]
    hooks += [{"name": "formal", "kind": "formal_spec", "optional": False, "status": "pass", "duration_s": 2.0},
              {"name": "extra", "kind": "static_check", "optional": True, "status": "fail", "duration_s": 1.0}]
    return {"decision_id": None if live else decision, "ts": _iso(at), "repo": repo, "repo_slug": repo.replace("/", "-"),
            "target_mode": "pr", "pr_number": number, "branch": None, "head_sha": head,
            "status": "running" if live else status, "ok": status == "pass", "harness_present": True,
            "mechanical_checks": status, "formal_spec": formal, "live": live, "duration_s": None if live else duration,
            "hooks": hooks, "check_group_durations": {"harness": None, "formal": None, "ci": None},
            **({"started_at": _iso(at)} if live else {})}


def _plan(rounds: list[list[dict[str, Any]]]) -> Any:
    """`evidence.round_plan` of PR #7's ``rounds`` (no run heads)."""
    return round_plan("pr", 7, None, rounds, {})


def _two_rounds(second: str = "running") -> list[dict[str, Any]]:
    """Round 1: a Build and a rejecting Code Check; round 2: a retry Build (``second``)."""
    return [_card("t_b1", "build", "done", T0, pr=_pr()),
            _card("t_v1", "verify-code", "done", T0 + 100, pr=_pr(), parents=["t_b1"], verdict="reject"),
            _card("t_b2", "build", second, T0 + 1000, pr=_pr(head=OTHER_SHA))]


class TestRetrySummary(unittest.TestCase):
    def test_build_and_review_share_one_clock_within_a_board_second(self):
        from dataclasses import replace
        from factonio.metrics.card_scope import recorded_attempts, show_checks
        from tests._repo_fixtures import seed_build, seed_review

        for fraction, expected in ((.25, ("attention", "Rejected")), (.75, ("running", "Building"))):
            with self.subTest(fraction=fraction):
                events: list[Any] = []
                for at in sorted((fraction, .5)):
                    if at == fraction:
                        seed_build("ws-a", "t_r", "u1", repository="acme/api", created=int(T0), seq=1, events=events)
                    else:
                        seed_review("ws-a", dict(code="t_c", behavior="t_b"), repository="acme/api", change=7, head=SHA,
                                    unit="u1", verdicts=dict(code="reject", behavior="pass"), events=events)
                records = recorded_attempts({"ws-a": [replace(e, at=_iso(T0 + (fraction if e.type == "attempt.started" else .5)))
                                                       for e in events]})
                retry = _card("t_r", "build", "running", T0, pr=_pr(), unit="u1")
                page = {"cards": [retry.copy()], "counts": {}}
                cards = [retry]
                show_checks(records, page, {"ws-a": cards}, whole=True)
                self.assertEqual(page["cards"], cards)
                self.assertEqual(retry["created_at"], T0 + fraction)
                unit = _unit(cards, retries=records)
                self.assertEqual((unit["state"], unit["badge"]), expected)

    def test_a_clean_first_pass_serves_null_and_empty_history(self):
        unit = _unit(_verified_pr_unit())
        self.assertIsNone(unit["retry_summary"])
        self.assertEqual({(c["superseded"], len(c["earlier_runs"])) for r in unit["rounds"] for c in r["cards"]},
                         {(False, 0)})
        self.assertIsNone(unit["rounds"][0]["mechanical"])  # no attributable receipt: nothing invented

    def test_a_proven_interruption_restart_is_one_round_zero_retries_one_rerun_and_only_the_new_clock(self):
        cards = [_card("t_b1", "build", "running", T0, pr=_pr(), completed_at=None)]
        runs = {"t_b1": [_run(T0 + 5, T0 + 65, "reclaimed", error=MANUAL_RECLAIM), _run(T0 + 600)]}
        unit = _unit(cards, runs)
        self.assertEqual(unit["retry_summary"], {"used": 0, "limit": 3, "rounds": ["running"], "reruns": 1})
        [card] = unit["rounds"][0]["cards"]
        self.assertEqual(card["earlier_runs"], [{"label": "Interrupted", "tone": "warn", "active_seconds": 60,
                                                 "display_status": None}])
        self.assertEqual((card["active_seconds"], card["anchor_epoch_ms"]), (0, int((T0 + 600) * 1000)))
        self.assertEqual(unit["live_anchors_ms"], [int((T0 + 600) * 1000)])

    def test_a_restart_spends_no_retry_and_leaves_a_rerun_in_one_round(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr())]
        runs = {"t_b1": [_run(T0 + 5, T0 + 50, "crashed", error="worker died"), _run(T0 + 60, T0 + 90)]}
        summary = _unit(cards, runs)["retry_summary"]
        self.assertEqual((summary["used"], summary["reruns"], len(summary["rounds"])), (0, 1, 1))

    def test_retries_count_rounds_oldest_first_against_the_configured_limit_never_max_rounds(self):
        unit = _unit(_two_rounds())
        self.assertEqual(unit["retry_summary"], {"used": 1, "limit": 3, "rounds": ["fail", "running"], "reruns": 0})
        self.assertEqual(unit["retry"], {"round": 2, "max_rounds": 4})  # the legacy field keeps its meaning
        for max_retries, limit in ((0, 0), (None, None), (True, None), ("3", None), (-1, None)):
            with self.subTest(max_retries=max_retries):
                got = _unit(_two_rounds(), meta={"max_retries": max_retries})["retry_summary"]
                self.assertEqual(got["limit"], limit)

    def test_used_past_the_limit_is_not_clipped_and_a_settled_pass_reads_pass(self):
        cards = []
        for i in range(6):
            build = f"t_b{i}"
            cards.append(_card(build, "build", "done", T0 + 1000 * i, pr=_pr()))
            cards.append(_card(f"t_v{i}", "verify-code", "done", T0 + 1000 * i + 100, pr=_pr(), parents=[build],
                               verdict="pass" if i == 5 else "reject" if i % 2 else "inconclusive"))
        summary = _unit(cards)["retry_summary"]
        self.assertEqual((summary["used"], summary["limit"]), (5, 3))
        # The newest round's Mechanical Verification has no receipt: missing evidence never reads as success.
        self.assertEqual(summary["rounds"], ["warn", "fail", "warn", "fail", "warn", "pending"])

    def test_superseded_standard_checks_count_once_and_parallel_panel_lanes_never_do(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr()),
                 _card("t_c1", "verify-code", "done", T0 + 10, pr=_pr(), parents=["t_b1"], verdict="reject",
                       review_seq=0, review_latest=False),
                 _card("t_c2", "verify-code", "done", T0 + 20, pr=_pr(), parents=["t_b1"], verdict="pass"),
                 _card("t_k1", "verify-behavior", "done", T0 + 21, pr=_pr(), parents=["t_b1"], verdict="reject"),
                 _card("t_b2", "build", "done", T0 + 1000, pr=_pr()),
                 _card("t_p1", "verify-code", "done", T0 + 1010, pr=_pr(), parents=["t_b2"], verdict="pass",
                       panel_id="vp_0123abcdef"),
                 _card("t_p2", "verify-code", "running", T0 + 1011, pr=_pr(), parents=["t_b2"], panel_id="vp_0123abcdef",
                       completed_at=None)]
        unit = _unit(cards)
        flags = {c["id"]: c["superseded"] for r in unit["rounds"] for c in r["cards"]}
        self.assertEqual({k for k, v in flags.items() if v}, {"t_c1"})
        self.assertEqual(len(unit["rounds"][1]["cards"]), 3)  # both lanes still served
        self.assertEqual(unit["retry_summary"], {"used": 1, "limit": 3, "rounds": ["fail", "running"], "reruns": 1})
        self.assertEqual(unit["rounds"][0]["verdicts"], {"verify-code": "pass", "verify-behavior": "reject"})

    def test_a_blocked_check_replaced_by_a_pass_never_governs_and_a_new_build_keeps_the_round_mark(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr()),
                 _card("t_c1", "verify-code", "blocked", T0 + 10, pr=_pr(), parents=["t_b1"], verdict="reject",
                       review_seq=0, review_latest=False),
                 _card("t_c2", "verify-code", "done", T0 + 20, pr=_pr(), parents=["t_b1"], verdict="pass")]
        receipt = _receipt(T0 + 50, decision="d1")
        unit = _unit(cards, receipts=[receipt], meta={"mechanical_verifications": [receipt]})
        self.assertEqual(unit["spine"][:3], ["pass", "pass", "pass"])
        self.assertEqual(unit["stage_flow"][2]["status"], "pass")
        self.assertEqual(unit["retry_summary"], {"used": 0, "limit": 3, "rounds": ["pass"], "reruns": 1})
        self.assertEqual({c["id"]: c["superseded"] for c in unit["rounds"][0]["cards"]},
                         {"t_b1": False, "t_c1": True, "t_c2": False})
        # The same round, once a new Build starts, keeps its mark: current and history fold one selection.
        retried = [*cards, _card("t_b2", "build", "running", T0 + 1000, pr=_pr(head=OTHER_SHA), completed_at=None)]
        summary = _unit(retried, receipts=[receipt], meta={"mechanical_verifications": [receipt]})["retry_summary"]
        self.assertEqual(summary["rounds"], ["pass", "running"])

    def test_earlier_runs_are_safe_words_oldest_first_and_invalid_spans_are_null(self):
        runs = [_run(T0, T0 + 30, "blocked", error="/home/alice/secret traceback"), _run(T0 + 40, T0 + 20, "crashed"),
                _run("x", T0 + 50, "spawn_failed"), _run(T0 + 60, None, None), _run(T0 + 70, T0 + 75, "mystery")]
        got = uh.earlier_runs([*runs, _run(T0 + 100)], "done")
        self.assertEqual([(r["label"], r["tone"], r["active_seconds"]) for r in got],
                         [("Blocked", "bad", 30), ("Crashed", "bad", None), ("Failed to start", "bad", None),
                          ("Ended", "muted", None), ("Ended", "muted", 5)])
        self.assertNotIn("alice", json.dumps(got))
        # Each run speaks for its own recorded block, never the Card's current one.
        waits = [_run(T0, T0 + 30, "blocked", block_kind="needs_input"), _run(T0 + 40, T0 + 50, "blocked", block_kind="capability"),
                 _run(T0 + 60, T0 + 70, "dependency_wait"), _run(T0 + 80, T0 + 90, "crashed", block_kind="needs_input")]
        self.assertEqual([(r["label"], r["tone"], r["display_status"]) for r in uh.earlier_runs(waits, "ready")],
                         [("Needs input", "warn", "needs_input"), ("Blocked", "bad", None), ("Waiting", "muted", "waiting"),
                          ("Crashed", "bad", None)])
        self.assertEqual(len(uh.earlier_runs(runs, "ready")), 5)  # a queued Card's runs are all earlier

    def test_a_required_specialist_rejection_marks_its_round_and_an_advisory_one_never_does(self):
        cards = _verified_pr_unit()
        for role, mark, state in (("required", "fail", "blocked"), ("advisory", None, "pass")):
            with self.subTest(role=role):
                reviewers = [_reviewer("sec", role, "reject")]  # advisory reviewers never change the gate state
                review = {"round": {"head_sha": SHA}, "reviewers": reviewers, "history": [], "state": state}
                self.assertEqual(uh.specialist_marks(review, _plan([cards])), [mark])
        countersigned = {"round": {"head_sha": SHA}, "reviewers": [_reviewer("sec", "required", "reject")],
                         "history": [], "state": "countersigned"}
        self.assertEqual(uh.specialist_marks(countersigned, _plan([cards])), ["warn"])
        foreign = {"round": {"head_sha": OTHER_SHA}, "reviewers": [_reviewer("sec", "required", "reject")],
                   "history": [], "state": "blocked"}
        # Another revision's rejection never correlates (no fail), but the blocked live gate caps the current round.
        self.assertEqual(uh.specialist_marks(foreign, _plan([cards])), ["warn"])
        self.assertEqual(uh.specialist_marks({**foreign, "state": "pass"}, _plan([cards])), [None])


class TestEvidenceAwareMarks(unittest.TestCase):
    """Current and earlier rounds share one mark: verdict evidence, Panel consensus and a governing-head receipt."""

    def test_completed_checks_without_verdicts_never_read_pass_and_keep_their_mark_after_a_new_build(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr()),
                 _card("t_c1", "verify-code", "done", T0 + 10, pr=_pr(), parents=["t_b1"], review_seq=0, review_latest=False),
                 _card("t_c2", "verify-code", "done", T0 + 20, pr=_pr(), parents=["t_b1"])]
        receipt = _receipt(T0 + 50, decision="d1")
        kw: dict[str, Any] = {"receipts": [receipt], "meta": {"mechanical_verifications": [receipt]}}
        self.assertEqual(_unit(cards, **kw)["retry_summary"]["rounds"], ["pending"])
        retried = [*cards, _card("t_b2", "build", "running", T0 + 1000, pr=_pr(head=OTHER_SHA), completed_at=None)]
        self.assertEqual(_unit(retried, **kw)["retry_summary"]["rounds"], ["pending", "running"])

    def test_an_inconclusive_panel_round_stays_warn_once_a_new_build_starts(self):
        from dataclasses import replace
        from factonio.metrics.card_scope import recorded_attempts, show_checks
        from tests._repo_fixtures import seed_build, seed_panel

        events: list[Any] = []
        seed_build("ws-a", "t_b1", None, repository="acme/api", created=int(T0), seq=1, events=events)
        seed_panel("ws-a", {"openai": "t_p1", "anthropic": "t_p2"}, "t_behavior", build="t_b1", repository="acme/api",
                   change=7, head=SHA, verdicts={"t_p1": "pass", "t_p2": "inconclusive", "t_behavior": "pass"}, events=events)
        records = recorded_attempts({"ws-a": [replace(e, at=_iso(T0 + 10)) for e in events]})
        cards = [_card("t_b1", "build", "done", T0, pr=_pr())]
        show_checks(records, {"cards": cards.copy(), "counts": {}}, {"ws-a": cards}, whole=True)
        failed, passed = _receipt(T0 + 30, "fail", decision="d1", passed=1), _receipt(T0 + 50, decision="d2")
        kw: dict[str, Any] = {"receipts": [failed, passed], "meta": {"mechanical_verifications": [passed]}}
        unit = _unit(cards, **kw)
        self.assertEqual((unit["panel"]["consensus"], unit["retry_summary"]["rounds"]), ("inconclusive", ["warn"]))
        retried = [*cards, _card("t_b2", "build", "running", T0 + 1000, pr=_pr(head=OTHER_SHA), completed_at=None)]
        self.assertEqual(_unit(retried, **kw)["retry_summary"]["rounds"], ["warn", "running"])

    def test_a_superseded_checks_revision_never_lends_its_receipt_to_the_governing_head(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr(head=OTHER_SHA)),
                 _card("t_c1", "verify-code", "blocked", T0 + 10, pr=_pr(), parents=["t_b1"], verdict="reject",
                       review_seq=0, review_latest=False),
                 _card("t_c2", "verify-code", "done", T0 + 20, pr=_pr(head=OTHER_SHA), parents=["t_b1"], verdict="pass")]
        receipt = _receipt(T0 + 50, decision="d1")  # at the superseded check's revision only
        unit = _unit(cards, receipts=[receipt], meta={"mechanical_verifications": [receipt]})
        self.assertIsNone(unit["rounds"][0]["mechanical"])
        self.assertEqual((unit["spine"][1], unit["retry_summary"]["rounds"]), ("pending", ["pending"]))
        # Governing sources that disagree name no exact head: nothing governs.
        split = [*cards[:1], {**cards[2], "pr": _pr()}]
        unit = _unit(split, receipts=[receipt], meta={"mechanical_verifications": [receipt]})
        self.assertEqual((unit["rounds"][0]["mechanical"], unit["spine"][1]), (None, "pending"))


class TestRoundMechanical(unittest.TestCase):
    def test_two_receipts_of_an_earlier_build_stay_there_and_a_receiptless_retry_has_none(self):
        old, new = _receipt(T0 + 200, "fail", decision="d1", passed=1), _receipt(T0 + 400, decision="d2")
        unit = _unit(_two_rounds(), receipts=[old, new], meta={"mechanical_verifications": [new]})
        first, second = (r["mechanical"] for r in unit["rounds"])
        self.assertEqual(first, {"state": "pass", "harness_passed": 2, "harness_total": 2, "formal": "pass",
                                 "duration_seconds": 60.0, "earlier_runs": [
                                     {"state": "fail", "harness_passed": 1, "harness_total": 2, "formal": "pass",
                                      "duration_seconds": 60.0}], "run_counts": _counts(1)})
        self.assertIsNone(second)
        self.assertEqual(unit["stage_flow"][1]["status"], "pending")  # agrees: no current receipt
        self.assertEqual(unit["retry_summary"]["reruns"], 1)

    def test_a_live_rerun_governs_the_current_round_over_the_receipt_it_replaces(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr())]
        done, live = _receipt(T0 + 100, "fail", decision="d1", passed=0), _receipt(T0 + 300, decision="", live=True)
        unit = _unit(cards, receipts=[done, live], meta={"mechanical_verifications": [live]})
        mech = unit["rounds"][0]["mechanical"]
        self.assertEqual((mech["state"], mech["duration_seconds"], len(mech["earlier_runs"])), ("running", None, 1))
        self.assertEqual(unit["stage_flow"][1]["status"], "running")
        self.assertEqual(unit["retry_summary"], {"used": 0, "limit": 3, "rounds": ["running"], "reruns": 1})
        # Repeated polls of the same live run are one execution, never reruns.
        again = _unit(cards, receipts=[done, {**live, "updated_at": "x"}],
                      meta={"mechanical_verifications": [{**live, "updated_at": "x"}]})
        self.assertEqual(again["retry_summary"]["reruns"], 1)

    def test_foreign_targets_repositories_revisions_and_pre_build_receipts_are_never_borrowed(self):
        cards = _two_rounds("done")
        stray = [_receipt(T0 + 200, decision="d_pr", number=8), _receipt(T0 + 210, decision="d_repo", repo="zeta/web"),
                 _receipt(T0 + 220, decision="d_head", head="c" * 40), _receipt(T0 - 50, decision="d_early")]
        unit = _unit(cards, receipts=stray)
        self.assertEqual([r["mechanical"] for r in unit["rounds"]], [None, None])
        self.assertEqual(unit["retry_summary"]["reruns"], 0)  # never replaced executions of this Unit

    def test_a_late_receipt_for_the_previous_revision_never_governs_the_current_round(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr()),
                 _card("t_b2", "build", "done", T0 + 1000, pr=_pr(head=OTHER_SHA)),
                 _card("t_c2", "verify-code", "done", T0 + 1100, pr=_pr(head=OTHER_SHA), parents=["t_b2"], verdict="pass")]
        late = _receipt(T0 + 1200, decision="d_late")  # recorded after round 2 started, for round 1's head
        for current in (late, _receipt(T0 + 1300, decision="", live=True)):  # nor a live run of that revision
            with self.subTest(live=current["live"]):
                unit = _unit(cards, receipts=[late, current] if current["live"] else [late],
                             meta={"mechanical_verifications": [current]})
                self.assertEqual([r["mechanical"] for r in unit["rounds"]], [None, None])
                self.assertEqual((unit["spine"][1], unit["stage_flow"][1]["status"]), ("pending", "pending"))
                self.assertNotIn("h0", [c["name"] for c in unit["checks"]])
                self.assertFalse(unit["fast_path"])
                self.assertEqual(unit["retry_summary"]["rounds"], ["pending", "pending"])
        # The current round's own newest receipt governs instead, and every current view agrees with it.
        own = _receipt(T0 + 1150, "fail", decision="d_own", head=OTHER_SHA, passed=1)
        unit = _unit(cards, receipts=[own, late], meta={"mechanical_verifications": [late]})
        self.assertEqual((unit["rounds"][1]["mechanical"]["state"], unit["rounds"][1]["mechanical"]["earlier_runs"]),
                         ("fail", []))
        self.assertEqual((unit["spine"][1], unit["retry_summary"]["rounds"][-1]), ("fail", "fail"))

    def test_a_receipt_recorded_after_the_governing_one_is_never_an_earlier_run_or_a_rerun(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr(head=OTHER_SHA)),
                 _card("t_c1", "verify-code", "blocked", T0 + 10, pr=_pr(), parents=["t_b1"], verdict="reject",
                       review_seq=0, review_latest=False),
                 _card("t_c2", "verify-code", "done", T0 + 20, pr=_pr(head=OTHER_SHA), parents=["t_b1"], verdict="pass")]
        governing = _receipt(T0 + 50, decision="d_b", head=OTHER_SHA)
        late = _receipt(T0 + 60, "fail", decision="d_a", passed=0)  # the superseded revision, after the governing one
        unit = _unit(cards, receipts=[governing, late], meta={"mechanical_verifications": [governing]})
        self.assertEqual((unit["rounds"][0]["mechanical"]["state"], unit["rounds"][0]["mechanical"]["earlier_runs"]),
                         ("pass", []))
        self.assertEqual(unit["retry_summary"]["reruns"], 1)  # the superseded Code Check only
        early = {**late, "ts": _iso(T0 + 40)}  # the same failure before the governing receipt was replaced by it
        unit = _unit(cards, receipts=[early, governing], meta={"mechanical_verifications": [governing]})
        self.assertEqual([r["state"] for r in unit["rounds"][0]["mechanical"]["earlier_runs"]], ["fail"])
        self.assertEqual(unit["retry_summary"]["reruns"], 2)

    def test_harness_counts_exclude_formal_and_optional_hooks_and_formal_and_time_stay_distinct(self):
        self.assertEqual(uh.mechanical_run(_receipt(T0, decision="d", passed=3, total=4)),
                         {"state": "pass", "harness_passed": 3, "harness_total": 4, "formal": "pass",
                          "duration_seconds": 60.0})
        for formal, served in (("skipped", "skipped"), (None, None), ("pending", None), ("fail", "fail")):
            with self.subTest(formal=formal):
                self.assertEqual(uh.mechanical_run(_receipt(T0, decision="d", formal=formal))["formal"], served)
        for duration, served in ((0, 0.0), (None, None), (float("nan"), None), (-1, None), (True, None)):
            with self.subTest(duration=duration):
                self.assertEqual(uh.mechanical_run(_receipt(T0, decision="d", duration=duration))["duration_seconds"],
                                 served)


def _reviewer(rid: str, role: str, state: str) -> dict[str, Any]:
    return {"id": rid, "name": rid, "role": role, "state": state, "verdict": state, "reason": None, "findings": [],
            "model": None, "card_id": None, "head_sha": SHA, "brief_sha256": None, "action": None}


def _decided(state: str, reviewers: list[dict[str, Any]]) -> dict[str, Any]:
    review = {"state": state, "reason": "x", "reviewers": reviewers, "history": [], "countersignable": False,
              "failing_reviewer_ids": [], "policy_revision": "e" * 64, "countersign_id": None,
              "round": {"id": "d_round", "index": 1, "head_sha": SHA, "policy_revision": "e" * 64, "pr_number": 7,
                        "rostered": True}}
    return {"repo": "acme/api", "review": review, "live_head": SHA, "change_id": 7, "target_base": "main"}


class TestSpecialistHold(unittest.TestCase):
    def _ready(self, review: Optional[dict[str, Any]]) -> dict[str, Any]:
        reviews = {} if review is None else {"pr:acme/api#7": review}
        return _unit(_verified_pr_unit(), meta={"change_gates": [_gate()]}, specialist_reviews=reviews)

    def test_a_required_block_holds_landing_with_green_checks_and_leaves_ai_untouched(self):
        clear = self._ready(None)
        self.assertEqual((clear["spine"], clear["merge_state"], clear["merge_gate"]["ready_to_land"]),
                         (["pass", "pending", "pass", "pending"], "ready", True))
        held = self._ready(_decided("blocked", [_reviewer("sec", "required", "reject")]))
        self.assertEqual((held["spine"], held["merge_state"], held["merge_gate"]["state"]),
                         (["pass", "pending", "pass", "warn"], "held", "warn"))
        self.assertFalse(held["merge_gate"]["ready_to_land"])
        self.assertEqual(_kinds(held)["land_change"]["disabled_reason"], "A required specialist review blocks landing.")
        self.assertEqual((held["stage_flow"][2], held["rounds"], held["panel"]),
                         (clear["stage_flow"][2], clear["rounds"], clear["panel"]))
        self.assertEqual(held["specialist_review"]["state"], "blocked")  # the existing payload, unchanged

    def test_advisory_only_findings_and_cleared_reviews_never_hold_or_tint(self):
        for state in ("pass", "countersigned", "not_applicable"):
            with self.subTest(state=state):
                unit = self._ready(_decided(state, [_reviewer("ux", "advisory", "reject")]))
                self.assertEqual((unit["spine"][3], unit["merge_state"], unit["merge_gate"]["ready_to_land"]),
                                 ("pending", "ready", True))
                self.assertIsNone(unit["retry_summary"])

    def test_unavailable_or_unsettled_required_reviews_never_read_as_a_passed_round(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr()), _card("t_b2", "build", "done", T0 + 1000, pr=_pr()),
                 _card("t_c2", "verify-code", "done", T0 + 1100, pr=_pr(), parents=["t_b2"], verdict="pass")]
        receipt = _receipt(T0 + 1200, decision="d_current")
        expected = {"pass": "pass", "pending": "running", "stale": "warn", "missing": "warn", "not_started": "warn",
                    "reject": "fail", "inconclusive": "warn", "mystery": "fail"}
        for state, mark in expected.items():
            with self.subTest(state=state):
                review = _decided("pass" if state == "pass" else "blocked", [_reviewer("sec", "required", state)])
                unit = _unit(cards, receipts=[receipt], meta={"mechanical_verifications": [receipt],
                                                              "change_gates": [_gate()]},
                             specialist_reviews={"pr:acme/api#7": review})
                self.assertEqual(unit["spine"][:3], ["pass", "pass", "pass"])  # green built-in checks
                self.assertEqual(unit["retry_summary"]["rounds"][-1], mark)
                self.assertEqual(unit["merge_gate"]["ready_to_land"], state == "pass")
        # A blocked decision without a round or reviewer rows (no tracked Verify round) still holds its round.
        bare = _decided("blocked", [])
        bare["review"]["round"] = None
        unit = _unit(cards, receipts=[receipt], meta={"mechanical_verifications": [receipt], "change_gates": [_gate()]},
                     specialist_reviews={"pr:acme/api#7": bare})
        self.assertEqual(unit["retry_summary"]["rounds"][-1], "warn")
        unpinned = {"state": "blocked", "round": None, "reviewers": [_reviewer("sec", "required", "missing")],
                    "history": []}
        # Required reviewers with no recorded round: no round has a review of its own, so none reads cleared.
        self.assertEqual(uh.specialist_marks(unpinned, _plan([cards[:1], cards[1:]])), ["warn", "warn"])


    def test_a_same_head_build_never_takes_the_earlier_rounds_required_rejection(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr()),
                 _card("t_c0", "verify-code", "done", T0 + 5, pr=_pr(), parents=["t_b1"], verdict="pass",
                       review_seq=0, review_latest=False, review_passed=False),
                 _card("t_c1", "verify-code", "done", T0 + 10, pr=_pr(), parents=["t_b1"], verdict="pass")]
        decided = _decided("blocked", [_reviewer("sec", "required", "reject")])
        decided["review"]["round"]["ts"] = _iso(T0 + 30)  # reviewed in Round 1's Build window
        receipt = _receipt(T0 + 50, decision="d_first")
        kw: dict[str, Any] = {"receipts": [receipt], "meta": {"mechanical_verifications": [receipt]},
                              "specialist_reviews": {"pr:acme/api#7": decided}}
        self.assertEqual(_unit(cards, **kw)["retry_summary"]["rounds"], ["fail"])
        retried = [*cards, _card("t_b2", "build", "running", T0 + 1000, pr=_pr(), completed_at=None)]
        self.assertEqual(_unit(retried, **kw)["retry_summary"]["rounds"], ["fail", "running"])
        # Recorded only after the retry started, the first review of Round 1's head still holds Round 1.
        decided["review"]["round"]["ts"] = _iso(T0 + 2000)
        self.assertEqual(_unit(retried, **kw)["retry_summary"]["rounds"], ["fail", "running"])
        rounds = _plan([cards, retried[3:]])
        review = {"state": "blocked", "round": {"head_sha": SHA, "ts": _iso(T0 + 1100)},
                  "reviewers": [_reviewer("sec", "required", "reject")],
                  "history": [{"head_sha": SHA, "ts": _iso(T0 + 30), "reviewers": [_reviewer("sec", "required", "pass")]}]}
        self.assertEqual(uh.specialist_marks(review, rounds), [None, "fail"])  # each round keeps its own result
        # A time that cannot place the result holds only the rounds at its head without a review of their own.
        for ts in (None, "not a time", _iso(T0 - 10)):
            with self.subTest(ts=ts):
                untimed = {**review, "round": {"head_sha": SHA, "ts": ts}}
                self.assertEqual(uh.specialist_marks(untimed, rounds), [None, "fail"])
                cleared = {**review, "round": {"head_sha": SHA, "ts": ts}, "reviewers": [], "state": "pass",
                           "history": [{**review["history"][0], "reviewers": [_reviewer("sec", "required", "reject")]}]}
                self.assertEqual(uh.specialist_marks(cleared, rounds), ["fail", None])


class TestWireSchemas(unittest.TestCase):
    def test_additions_validate_strictly_and_older_payloads_still_do(self):
        s = _schemas()
        s.RetrySummaryV2.model_validate({"used": 0, "limit": None, "rounds": ["pass"], "reruns": 1})
        for bad in ({"used": 0, "limit": 3, "rounds": ["pass"], "reruns": 0}, {"used": -1, "limit": 3, "rounds": ["pass"], "reruns": 1},
                    {"used": 1, "limit": 3, "rounds": [], "reruns": 0}, {"used": True, "limit": 3, "rounds": ["pass"], "reruns": 0},
                    {"used": 1, "limit": 3, "rounds": ["done"], "reruns": 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                s.RetrySummaryV2.model_validate(bad)
        run = {"state": "pass", "harness_passed": 1, "harness_total": 2, "formal": None, "duration_seconds": None}
        s.MechanicalRoundV2.model_validate({**run, "earlier_runs": [run]})
        for over in ({"harness_passed": 3}, {"duration_seconds": float("inf")}, {"duration_seconds": -1},
                     {"formal": "pending"}, {"earlier_runs": []}):
            with self.subTest(over=over), self.assertRaises(ValueError):
                s.MechanicalRunV2.model_validate({**run, **over})
        for label in ("", "  ", "x" * 41, "a\x00"):
            with self.subTest(label=label), self.assertRaises(ValueError):
                s.EarlierRunV2.model_validate({"label": label, "tone": "bad", "active_seconds": None})
        older = {"id": "t_1", "phase": "build", "title": "t", "status": "done", "verdict": None, "vendor": None,
                 "model_short": None, "active_seconds": None, "anchor_epoch_ms": None, "panel_id": None}
        self.assertEqual(s.CardV2.model_validate(older).model_dump()["earlier_runs"], [])
        detail = _unit(_verified_pr_unit())
        legacy = {k: v for k, v in detail.items() if k != "retry_summary"}
        legacy["rounds"] = [{k: v for k, v in r.items() if k != "mechanical"} for r in detail["rounds"]]
        s.UnitDetailV2.model_validate(legacy)

    def test_openapi_describes_the_additions_on_both_gets(self):
        api, client = _client()
        spec = client.get("/openapi.json").json()
        schemas = spec["components"]["schemas"]
        self.assertIn("retry_summary", schemas["UnitSummaryV2"]["properties"])
        self.assertIn("retry_summary", schemas["UnitDetailV2"]["properties"])
        self.assertEqual(set(schemas["RetrySummaryV2"]["properties"]), {"used", "limit", "rounds", "reruns"})
        self.assertTrue({"superseded", "earlier_runs"} <= set(schemas["CardV2"]["properties"]))
        self.assertIn("mechanical", schemas["RoundV2"]["properties"])
        self.assertEqual(set(schemas["MechanicalRoundV2"]["properties"]) - set(schemas["MechanicalRunV2"]["properties"]),
                         {"earlier_runs", "run_counts"})
        for path, model in ((f"{API}/v2/workstreams", "WorkstreamListResponse"),
                            (f"{API}/v2/workstreams/{{workstream}}", "WorkstreamDetailResponse")):
            responses = spec["paths"][path]["get"]["responses"]
            self.assertEqual(responses["200"]["content"]["application/json"]["schema"]["$ref"],
                             f"#/components/schemas/{model}")
            for code in ("404", "422", "503"):
                self.assertEqual(responses[code]["content"]["application/json"]["schema"]["$ref"],
                                 "#/components/schemas/V2Error")


class TestThinReads(unittest.TestCase):
    def test_runs_carry_outcome_and_budget_evidence_only_where_a_rule_reads_it(self):
        conn = sqlite3.connect(":memory:")
        conn.executescript("CREATE TABLE tasks (id TEXT, tenant TEXT); CREATE TABLE task_runs (id INTEGER PRIMARY KEY, "
                           "task_id TEXT, started_at INTEGER, ended_at INTEGER, outcome TEXT, metadata TEXT, error TEXT);"
                           "INSERT INTO tasks VALUES ('t_1', 'ws-a'), ('t_2', 'ws-b');")
        rows = [("t_1", 1, 2, "crashed", '{"exit_kind": "x"}', "boom"), ("t_1", 3, 4, "completed", '{"big": 1}', "e"),
                ("t_1", 5, 6, "reclaimed", None, MANUAL_RECLAIM), ("t_2", 1, 2, "completed", None, None)]
        conn.executemany("INSERT INTO task_runs (task_id, started_at, ended_at, outcome, metadata, error) "
                         "VALUES (?, ?, ?, ?, ?, ?)", rows)
        got, seq = load_runs(conn, ["ws-a"])
        self.assertEqual((list(got), seq), (["t_1"], {"t_1": 1}))
        self.assertEqual([(r["outcome"], r["id"]) for r in got["t_1"]],
                         [("crashed", 1), ("completed", 2), ("reclaimed", 3)])
        for row in got["t_1"]:
            self.assertNotIn("error", row)
            self.assertNotIn("metadata", row)

    def test_receipt_history_needs_a_lent_connection_and_tolerates_a_store_without_decisions(self):
        keep = lambda *_: True  # noqa: E731
        self.assertEqual(receipt_history_from_trail(["ws-a"], conn=None, keep=keep), {})
        self.assertEqual(receipt_history_from_trail(["ws-a"], conn=sqlite3.connect(":memory:"), keep=keep), {})


class TestStoreBackedRoutes(unittest.TestCase):
    def test_list_and_detail_serve_the_same_history_from_kanban_runs_and_trail_receipts(self):
        from factonio import trail
        from hermes_cli.kanban_db_connect import connect_closing
        from tests._mechanical_verify import _receipt as _evidence, _register
        from tests.test_mechanical_verify_dashboard import _log_receipt

        with _home() as home:
            _register(home)
            now = time.time()
            body = ("- Repository: `acme/sample`\n- Unit: `u-1`\n## Unit\nSee https://github.com/acme/sample/pull/7 "
                    "and acme/sample#7.\n")
            with connect_closing(db_path=home / "kanban.db") as conn:
                for tid, ws_name in (("t_b", "ws-r"), ("t_s", "ws-s")):
                    conn.execute("INSERT INTO tasks (id, title, assignee, status, tenant, skills, created_at, body) "
                                 "VALUES (?, '[build] u-1', 'factonio', 'done', ?, ?, ?, ?)",
                                 (tid, ws_name, json.dumps(["factonio:build"]), int(now - 900), body))
                meta = json.dumps({"repo": "acme/sample", "pr_number": 7, "head_sha": SHA})
                for start, outcome in ((now - 800, "crashed"), (now - 600, "completed")):
                    conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, "
                                 "metadata) VALUES ('t_b', 'factonio', ?, ?, ?, ?, ?)",
                                 (outcome, int(start), int(start + 60), outcome, meta))
            failing = {"status": "fail", "ok": False, "failed_sub_checks": ["hooks"]}
            for evidence in (_evidence(mechanical_checks={**_evidence()["mechanical_checks"], **failing}),
                             _evidence()):
                _log_receipt(trail, evidence, workstream="ws-r")
            _, client = _client()
            memo.clear()
            with mock.patch.object(ws, "_runs", wraps=ws._runs) as runs, \
                    mock.patch.object(ws, "receipt_history_from_trail", wraps=receipt_history_from_trail) as history:
                self.assertEqual(client.get(f"{API}/v2/workstreams").status_code, 200)
            # One batched read each for every Workstream of the cold projection: never per Unit or per Workstream.
            self.assertEqual((runs.call_count, history.call_count), (1, 1))
            self.assertEqual(sorted(history.call_args.args[0]), ["ws-r", "ws-s"])
            for _ in range(2):  # repeated reads are stable
                listing = client.get(f"{API}/v2/workstreams").json()
                detail = client.get(f"{API}/v2/workstreams/ws-r").json()
                [row] = [w for w in listing["workstreams"] if w["workstream"] == "ws-r"]
                [unit] = detail["units"]
                self.assertEqual(row["units"][0]["retry_summary"], unit["retry_summary"])
                self.assertEqual((unit["retry_summary"]["used"], unit["retry_summary"]["reruns"]), (0, 2))
                mech = unit["rounds"][0]["mechanical"]
                self.assertEqual((mech["state"], [r["state"] for r in mech["earlier_runs"]]), ("pass", ["fail"]))
                self.assertEqual(unit["rounds"][0]["cards"][0]["earlier_runs"][0]["label"], "Crashed")
            self.assertEqual(client.get(f"{API}/v2/workstreams/ws-none").status_code, 404)
            bad = client.get(f"{API}/v2/workstreams", params={"limit": "0"})
            self.assertEqual((bad.status_code, bad.json()["detail"]["code"]), (422, "invalid_request"))


def _counts(restarts: int, crashed: int = 0, waits: int = 0) -> dict[str, int]:
    return {"restarts": restarts, "crashed": crashed, "waits": waits}


class TestQuietRunHistory(unittest.TestCase):
    """Per stage row the served `run_counts` of its current Card, and the dispatcher's crash stop."""

    def _card(self, unit: dict[str, Any], cid: str) -> dict[str, Any]:
        return next(c for r in unit["rounds"] for c in r["cards"] if c["id"] == cid)

    def test_quiet_run_history_twelve_runs_are_eleven_restarts_and_every_run_stays_in_detail(self):
        ends = ["review_requested", "blocked", "crashed", "changes_requested", "blocked", "crashed", "review_requested",
                "timed_out", "blocked", "blocked", "crashed"]
        kinds = iter(["needs_input", "capability", "needs_input", "transient"])
        runs = [_run(T0 + 10 * i, T0 + 10 * i + 5, end, block_kind=next(kinds) if end == "blocked" else None)
                for i, end in enumerate(ends)]
        build = _card("t_b1", "build", "running", T0, pr=_pr(), completed_at=None)
        unit = _unit([build], {"t_b1": [*runs, _run(T0 + 500, None, None)]})
        card = self._card(unit, "t_b1")
        self.assertEqual((card["run_counts"], len(card["earlier_runs"]), card["crash_stop"]), (_counts(11, 4, 3), 11, None))
        self.assertEqual(unit["retry_summary"]["used"], 0)
        # Queued again: its last run is history too.
        queued = _unit([{**build, "status": "ready"}], {"t_b1": runs})
        self.assertEqual(self._card(queued, "t_b1")["run_counts"], _counts(11, 4, 3))

    def test_quiet_run_history_a_clean_build_and_unevidenced_blocks_count_nothing_extra(self):
        cards = [_card("t_b1", "build", "done", T0, pr=_pr())]
        self.assertEqual(self._card(_unit(cards), "t_b1")["run_counts"], _counts(0))
        runs = [_run(T0 + 1, T0 + 2, "blocked"), _run(T0 + 3, T0 + 4, "mystery"), _run(T0 + 5, T0 + 6)]
        self.assertEqual(self._card(_unit(cards, {"t_b1": runs}), "t_b1")["run_counts"], _counts(2))

    def test_quiet_run_history_a_check_rerun_counts_on_its_own_lane_whether_restarted_or_replaced(self):
        build, code, behavior = (_card("t_b1", "build", "done", T0, pr=_pr()),
                                 _card("t_vc", "verify-code", "done", T0 + 100, pr=_pr(), parents=["t_b1"], verdict="pass"),
                                 _card("t_vb", "verify-behavior", "done", T0 + 101, pr=_pr(), parents=["t_b1"], verdict="pass"))
        three = [_run(T0 + 110 + i, T0 + 111 + i) for i in range(3)]
        restarted = _unit([build, code, behavior], {**_done_runs([build, behavior]), "t_vc": three})
        old = [_card(f"t_o{i}", "verify-code", "done", T0 + 50 + i, pr=_pr(), parents=["t_b1"], verdict="inconclusive",
                     review_seq=i + 1, review_latest=False) for i in range(2)]
        replaced = _unit([build, *old, dict(code, review_seq=3), dict(behavior, review_seq=3)])
        for unit in (restarted, replaced):
            self.assertEqual([self._card(unit, c)["run_counts"] for c in ("t_b1", "t_vc", "t_vb")],
                             [_counts(0), _counts(2), _counts(0)])
        self.assertIsNone(self._card(replaced, "t_o0")["run_counts"])

    def test_quiet_run_history_peer_lanes_rounds_and_receipts_keep_their_own_counts(self):
        build = _card("t_b1", "build", "done", T0, pr=_pr())
        lanes = [_card(f"t_l{i}", "verify-code", "done", T0 + 10 + i, pr=_pr(), parents=["t_b1"], verdict="pass",
                       panel_id="vp_1", vendor=v, panel_vendor=v) for i, v in enumerate(("openai", "anthropic"))]
        runs = {**_done_runs([build, *lanes]), "t_l1": [_run(T0 + 12, T0 + 13, "crashed"), _run(T0 + 14, T0 + 15)]}
        unit = _unit([build, *lanes], runs, receipts=[_receipt(T0 + 5, "fail", decision="d1"), _receipt(T0 + 6, decision="d2")])
        self.assertEqual([self._card(unit, c)["run_counts"] for c in ("t_l0", "t_l1")], [_counts(0), _counts(1, 1)])
        self.assertEqual(unit["rounds"][0]["mechanical"]["run_counts"], _counts(1))
        cards = _two_rounds()
        retried = _unit(cards, {**_done_runs(cards), "t_b1": [_run(T0 + 1, T0 + 2, "crashed"), _run(T0 + 3, T0 + 4)]})
        self.assertEqual([self._card(retried, c)["run_counts"] for c in ("t_b1", "t_b2")], [_counts(1, 1), _counts(0)])

    def test_quiet_run_history_replaced_checks_count_only_on_their_own_lane_round_and_unit(self):
        def check(cid: str, phase: str, at: float, build: str, verdict: str, number: int = 7, head: str = SHA) -> dict[str, Any]:
            return _card(cid, phase, "done", at, pr=_pr(number, head), parents=[build], verdict=verdict)
        cards = [_card("t_b1", "build", "done", T0, pr=_pr()),
                 dict(check("t_old", "verify-code", T0 + 100, "t_b1", "inconclusive"), review_seq=0, review_latest=False),
                 check("t_vc", "verify-code", T0 + 200, "t_b1", "reject"),
                 check("t_vb", "verify-behavior", T0 + 201, "t_b1", "pass"),
                 _card("t_b2", "build", "done", T0 + 1000, pr=_pr(head=OTHER_SHA)),
                 check("t_vc2", "verify-code", T0 + 1100, "t_b2", "pass", head=OTHER_SHA),
                 _card("t_x1", "build", "done", T0 + 50, pr=_pr(8)),
                 check("t_xc", "verify-code", T0 + 300, "t_x1", "pass", 8)]
        runs = {**_done_runs(cards),
                "t_b1": [_run(T0 + 1, T0 + 2, "timed_out"), _run(T0 + 3, T0 + 4)],
                "t_old": [_run(T0 + 101, T0 + 102, "crashed"), _run(T0 + 103, T0 + 104, "blocked", block_kind="needs_input"),
                          _run(T0 + 105, T0 + 106)],
                "t_vc": [_run(T0 + 201, T0 + 202, "crashed"), _run(T0 + 203, T0 + 204)]}
        units = _detail(cards, runs)["units"]
        self.assertEqual([[[c["id"] for c in r["cards"]] for r in u["rounds"]] for u in units],
                         [[["t_x1", "t_xc"]], [["t_b1", "t_old", "t_vc", "t_vb"], ["t_b2", "t_vc2"]]])
        served = {c["id"]: c["run_counts"] for u in units for r in u["rounds"] for c in r["cards"]}
        self.assertEqual(served, {
            "t_b1": _counts(1, 1), "t_old": None, "t_vc": _counts(4, 2, 1), "t_vb": _counts(0),
            "t_b2": _counts(0), "t_vc2": _counts(0), "t_x1": _counts(0), "t_xc": _counts(0)})

    def test_quiet_run_history_only_a_standing_give_up_after_crashes_is_a_crash_stop(self):
        crash, trip = ("crashed", {}), ("gave_up", {"failures": 2, "trigger_outcome": "crashed"})
        slow = ("gave_up", {"failures": 2, "trigger_outcome": "timed_out"})
        ask, clear, run = ("blocked", {"kind": "needs_input"}), ("unblocked", {}), ("claimed", {"run_id": 1})
        exits = ("gave_up", {"failures": 1, "protocol_violations": 3, "trigger_outcome": "crashed"})
        for events, crashes in (
                ([crash, crash, trip], 2), ([crash, ("timed_out", {}), slow], 2),
                ([crash, crash, trip, clear, crash, crash, trip], 2), ([("protocol_violation", {})] * 3 + [exits], 3),
                ([crash, crash, trip, ("blocked", {"kind": "needs_input", "classified_in_place": True})], 2),
                ([crash, ("completed", {}), crash, trip], 1),
                ([crash, crash], None), ([crash, crash, trip, clear], None), ([crash, crash, trip, clear, ask], None),
                ([crash, crash, ask], None), ([ask], None), ([crash, crash, trip, ask], None),
                ([crash, crash, trip, ("block_loop_detected", {"kind": "capability"})], None),
                ([("gave_up", {"failures": 2, "trigger_outcome": "spawn_failed"})], None),
                ([crash, ("gave_up", {"trigger_outcome": "crashed"})], None), ([trip], None), ([], None),
                # A new run is neither a crash nor a fresh streak.
                ([run, ask, run, crash, run, crash, trip], 2), ([run, crash, trip, run, crash, trip], 2),
                ([run, crash, run, trip], 1), ([run, run, trip], None)):
            with self.subTest(events=events):
                self.assertEqual(uh.crash_stop("blocked", events), crashes and {"crashes": crashes})
                self.assertIsNone(uh.crash_stop("ready", events))

    def test_quiet_run_history_schemas_reject_impossible_counts_and_accept_older_payloads(self):
        from pydantic import ValidationError

        s = _schemas()
        for bad in (_counts(1, 1, 1), _counts(-1), {"restarts": 1, "crashed": 0}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                s.RunCountsV2.model_validate(bad)
        with self.assertRaises(ValidationError):
            s.CrashStopV2.model_validate({"crashes": 0})
        card = dict(self._card(_unit([_card("t_b1", "build", "done", T0, pr=_pr())]), "t_b1"))
        del card["run_counts"], card["crash_stop"]
        old = s.CardV2.model_validate(card)
        self.assertEqual((old.run_counts, old.crash_stop), (None, None))

    def test_quiet_run_history_stop_events_tolerate_a_board_without_events_and_malformed_payloads(self):
        conn = sqlite3.connect(":memory:")
        blocked = [{"id": "t_1", "status": "blocked"}, {"id": "t_2", "status": "done"}]
        self.assertEqual(load_stop_events(conn, blocked), {})
        conn.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT)")
        conn.executemany("INSERT INTO task_events (task_id, kind, payload) VALUES (?, ?, ?)",
                         [("t_1", "crashed", "{oops"), ("t_1", "heartbeat", None), ("t_1", "gave_up", "[1]"),
                          ("t_2", "gave_up", "{}")])
        self.assertEqual(load_stop_events(conn, blocked), {"t_1": [("crashed", {}), ("gave_up", {})]})


class TestQuietRunHistoryOnARealBoard(unittest.TestCase):
    def test_quiet_run_history_a_real_give_up_after_two_crashes_is_a_crash_stop_until_unblocked(self):
        from hermes_cli import kanban_db as kb, kanban_db_dispatch as dispatch
        from hermes_cli.kanban_db_connect import connect_closing

        def served(client: Any) -> tuple[str, dict[str, Any]]:
            unit = client.get(f"{API}/v2/workstreams/ws-q").json()["units"][0]
            return unit["badge"], unit["rounds"][-1]["cards"][0]

        def build(client: Any) -> tuple[Any, ...]:
            unit = client.get(f"{API}/v2/workstreams/ws-q").json()["units"][0]
            card = unit["rounds"][-1]["cards"][0]
            return unit["spine"][0], unit["stage_hints"].get("build"), card["display_status"], [r["label"] for r in card["earlier_runs"]]

        with _home() as home, mock.patch.dict("os.environ", {"HERMES_KANBAN_CRASH_GRACE_SECONDS": "0"}), \
                connect_closing(db_path=home / "kanban.db") as conn:
            tid = kb.create_task(conn, title="[build] u-1", assignee="factonio", tenant="ws-q", skills=["factonio:build"],
                                 body="- Repository: `acme/sample`\n- Unit: `u-1`\n")
            _, client = _client()

            def crash() -> None:
                self.assertIsNotNone(kb.claim_task(conn, tid))
                with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as worker:
                    dispatch._set_worker_pid(conn, tid, worker.pid)
                    worker.kill()
                self.assertEqual(dispatch.detect_crashed_workers(conn), [tid])

            def ask(kind: str) -> None:
                self.assertIsNotNone(kb.claim_task(conn, tid))
                self.assertTrue(kb.block_task(conn, tid, reason="Which port?", kind=kind))

            ask("needs_input")
            badge, card = served(client)
            self.assertEqual((badge, card["status"], card["crash_stop"]), ("Needs reply", "blocked", None))
            self.assertEqual(build(client), ("needs_input", None, "needs_input", []))
            kb.unblock_task(conn, tid)
            crash()
            self.assertEqual((served(client)[1]["crash_stop"], served(client)[1]["run_counts"]), (None, _counts(2, 1, 1)))
            crash()
            badge, card = served(client)
            # The question answered before the crashes no longer reads as what blocks the Card.
            self.assertEqual((badge, card["status"], card["crash_stop"]), ("Blocked", "blocked", {"crashes": 2}))
            self.assertEqual(build(client), ("fail", "blocked", "blocked", ["Needs input", "Crashed"]))
            self.assertEqual(client.get(f"{API}/v2/inbox").json()["items"], [])
            self.assertEqual(card["run_counts"], _counts(2, 1, 1))  # the last crash is the current run
            kb.unblock_task(conn, tid)
            card = served(client)[1]
            self.assertEqual((card["status"], card["crash_stop"], card["run_counts"]), ("ready", None, _counts(3, 2, 1)))
            ask("capability")
            card = served(client)[1]
            self.assertEqual((card["status"], card["crash_stop"]), ("blocked", None))
            kb.unblock_task(conn, tid)
            self.assertEqual(served(client)[1]["run_counts"], _counts(4, 2, 2))


class TestRetryStatus(unittest.TestCase):
    def test_status_ignores_a_stored_ledger_example_on_a_running_retry(self):
        import json

        from tests import test_non_code_findings as review

        case = review.FindingRetryCase()
        case.setUp()
        with case.factory():
            cards = case.verify(case.build())
            case.reviewed(cards, code=[review.CODE])
            finding = cards["code"] + "#1"
            retry = case.retry(finding)
            body = case.assert_built(retry, finding)
            self.assertIn("## Findings Ledger", body)
            # Model a historical Card as stored, independent of today's evidence renderer.
            case.edit("UPDATE tasks SET status='running', body=body||? WHERE id=?",
                      "\n- Fixture: https://github.com/demo/app/pull/42 in report.\n", retry["task_id"])
            rc, text = review._run_cli("status", "--workstream", review.WS, "--json")
            self.assertEqual(rc, 0, text)
            result = json.loads(text)
            active = next(c for c in result["cards"] if c["id"] == retry["task_id"])
            self.assertEqual(active["status"], "running")
            self.assertEqual(result["workstreams"][review.WS]["repo"], review.REPO)
            if active["pr"] is not None:
                self.assertEqual((active["pr"]["repo"], active["pr"]["number"]), (review.REPO, 7))


REF, URL = "demo/app#42", "https://github.com/demo/app/pull/42"
COPIED = ("\n## Factonio Code Check Card\n- Repository: `demo/app` (`/demo`)\n- Pull Request: `demo/app#42`\n"
          "- Change: `demo/app#42`\n- GitHub Issue: demo/app#42\n")


class TestRetryHistoryOnARealBoard(unittest.TestCase):
    """A Card's Change comes from trusted records only, and a proven Retry stays in its Unit's history: the CLI, the
    list, the detail and the Inbox of one board (`tests.retry_history_probe`)."""

    def setUp(self) -> None:
        from tests.retry_history_probe import RetryBoard

        self.board = RetryBoard()
        self.board.setUp()
        self.addCleanup(memo.clear)

    def test_text_never_moves_a_running_retry_and_its_history_survives_the_handoff(self):
        from tests import test_non_code_findings as review

        with self.board.factory():
            retry = self.board.running_retry()
            with mock.patch("subprocess.Popen", wraps=subprocess.Popen) as started:
                before = self.board.surfaces()
            asked = [" ".join(map(str, call.args[0])) for call in started.call_args_list]
            self.assertEqual([a for a in asked if not a.startswith("git ") or "fetch" in a or "ls-remote" in a], [])
            self.board.assert_one_unit(retry, before)
            self.assertEqual((before["repo"], before["targets"][retry]), (("acme/svc", "acme/svc"), None))
            for column in ("title", "body", "result"):
                for text in (REF, URL, COPIED):
                    with self.subTest(column=column, text=text):
                        [stored] = self._cells(retry, column)
                        # A quoted record goes below the generated header, where requests and findings are rendered.
                        self.board.edit(f"UPDATE tasks SET {column} = ? WHERE id = ?", f"{stored or ''} {text}", retry)
                        self.assertEqual(self.board.surfaces(), before)
                        self.assertIn(text, self._cells(retry, column)[0])  # evidence is read, never rewritten
                        self.board.edit(f"UPDATE tasks SET {column} = ? WHERE id = ?", stored, retry)
            self.board.edit("UPDATE tasks SET status = 'ready' WHERE id = ?", retry)
            self.board.delivered({"ok": True, "task_id": retry}, head=review.OTHER_HEAD)
            after = self.board.surfaces()
            self.board.assert_one_unit(retry, after)
            self.assertEqual((after["units"], after["targets"][retry]), (before["units"], "acme/svc#7"))
            self.assertEqual(self.board.surfaces(), after)

    def _cells(self, card_id: str, column: str) -> list[Any]:
        from tests import test_non_code_findings as review

        with contextlib.closing(review._db()) as conn:
            return [row[0] for row in conn.execute(f"SELECT {column} FROM tasks WHERE id = ?", (card_id,))]

    def test_only_a_link_or_a_binding_proves_a_continuation(self):
        with self.board.factory():
            retry = self.board.running_retry()
            build = min(self.board.surfaces()["targets"], key=lambda c: self._cells(c, "rowid"))
            self.board.unbind(retry)
            alone = self.board.surfaces()
            self.assertEqual(alone["units"], {"pr:acme/svc#7": alone["units"]["pr:acme/svc#7"], f"card:{retry}": [[retry]]})
            self.board.edit("UPDATE tasks SET body = body || ? WHERE id = ?", "\nContinue acme/svc#7 for Unit u1.\n", retry)
            self.assertEqual(self.board.surfaces(), alone)  # saying so is no proof
            self.board.edit("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", build, retry)
            self.board.assert_one_unit(retry, self.board.surfaces())

    def test_a_later_retry_joins_the_current_round_while_it_owes_an_earlier_rounds_finding(self):
        for kw in ({"published": p, "carried": c, "review_linked": r}
                   for p in (False, True) for c in (True, False) for r in (True, False)):
            with self.subTest(**kw), self.board.factory(publish_policy="ask") as home:
                retry, current = self.board.later_retry(home, **kw)
                seen = self.board.surfaces()
                self.assertEqual([k for k, rounds in seen["units"].items() if retry in sum(rounds, [])], [current],
                                 "the Retry left the round it repairs")
                self.assertEqual((seen["states"][current], seen["targets"][retry]), (("running", "Building"), None))

    def test_a_retry_that_owes_only_an_old_rounds_finding_and_links_nothing_stands_alone(self):
        with self.board.factory(publish_policy="ask") as home:
            retry, current = self.board.later_retry(home, published=True, linked=False)
            units = self.board.surfaces()["units"]
            self.assertEqual((units[f"card:{retry}"], current in units), ([[retry]], True))

    def test_a_contradictory_handoff_names_no_change_and_the_repository_stays(self):
        from tests import test_non_code_findings as review

        with self.board.factory():
            retry = self.board.running_retry()
            for meta in ({"published_pr": "https://github.com/acme/svc/pull/7", "pr_number": 8, "repo": "acme/svc"},
                         {"published_pr": URL, "pr_number": 42, "repo": "demo/app"}, {"pr_number": 7}):
                with self.subTest(meta=meta):
                    self.board.edit("UPDATE tasks SET status = 'ready' WHERE id = ?", retry)
                    with self.assertRaisesRegex(ValueError, "pull request|Repository|head_sha"):
                        review._complete(retry, dict(meta, head_sha=SHA) if "published_pr" in meta else meta)
                    seen = self.board.surfaces()
                    self.assertEqual((seen["targets"][retry], seen["repo"]), (None, ("acme/svc", "acme/svc")))


class TestRetryGrouping(unittest.TestCase):
    """Which history a Retry without a reported Change joins (`card_unit_key`), and the header facts that decide it."""

    def test_a_retry_joins_the_one_compatible_history_and_never_the_first_of_several(self):
        from factonio.metrics.workstream_summary.core import card_unit_key

        def key(retry: dict[str, Any], *others: dict[str, Any], merged: Any = ()) -> str:
            cards = {c["id"]: c for c in (retry, *others)}
            found = {card_unit_key(retry, dict(order), merged_prs=merged)
                     for order in (cards.items(), reversed(list(cards.items())))}
            self.assertEqual(len(found), 1)
            return found.pop()

        def change(number: int, repo: str) -> dict[str, Any]:
            return {"repo": repo, "number": number}

        def card(cid: str, phase: str = "verify-code", **kw: Any) -> dict[str, Any]:
            return {"id": cid, "phase": phase, "unit": "u1", "repo_stamp": "acme/svc", "parents": [], **kw}

        seven, eight = card("t_7", pr=change(7, "acme/svc")), card("t_8", pr=change(8, "acme/svc"))
        local = card("t_l", local_target={"repo": "acme/svc", "branch": "feat", "head_sha": SHA})
        bound = card("t_r", "build", retry_sources=["t_7"])
        self.assertEqual(key(bound, seven, eight), "pr:acme/svc#7")
        self.assertEqual(key({**bound, "retry_sources": ["t_l"]}, local), "local:feat")
        self.assertEqual(key({**bound, "retry_sources": ["t_s"]}, {**seven, "id": "t_s", "phase": "verify-specialist"}),
                         "pr:acme/svc#7")
        self.assertEqual(key(card("t_r", "build", parents=["t_b"]), card("t_b", "build", parents=["t_7"]), seven),
                         "pr:acme/svc#7")
        self.assertEqual(key({**bound, "pr": change(8, "acme/svc")}, seven), "pr:acme/svc#8")
        alone = {
            "several reviewed": ({**bound, "retry_sources": ["t_7", "t_8"]}, seven, eight),
            "several linked": (card("t_r", "build", parents=["t_7", "t_8"]), seven, eight),
            "link against binding": ({**bound, "parents": ["t_8"]}, seven, eight),
            "same number elsewhere": ({**bound, "retry_sources": ["t_7", "t_o"]}, seven,
                                      {**seven, "id": "t_o", "pr": change(7, "demo/app")}),
            "missing source": ({**bound, "retry_sources": ["t_7", "t_gone"]}, seven),
            "another Unit": (bound, {**seven, "unit": "u2"}),
            "another repository": (bound, {**seven, "pr": change(7, "demo/app"), "repo_stamp": "demo/app"}),
            "a linked other repository": (card("t_r", "build", parents=["t_7"]), {**seven, "pr": change(7, "demo/app")}),
            "not a review": (bound, {**seven, "phase": "build"}),
            "a source without a target": (bound, card("t_7")),
            "only the Unit": (card("t_r", "build"), seven),
        }
        for name, cards in alone.items():
            with self.subTest(name):
                self.assertEqual(key(*cards), "card:t_r")
        self.assertEqual(key(bound, seven, merged=[{"repo": "acme/svc", "number": 7}]), "card:t_r")

    def test_the_strongest_evidence_decides_and_an_earlier_branch_of_the_unit_is_no_rival(self):
        from factonio.metrics.workstream_summary.core import card_unit_key

        def rounds(*steps: tuple[str, Any, dict[str, Any]]) -> dict[str, dict[str, Any]]:
            """``b_<name>`` delivered on a branch and its review ``v_<name>`` of that branch or of a Change number."""
            out: dict[str, dict[str, Any]] = {}
            for at, (name, reviewed, build) in enumerate(steps):
                local = {"local_target": {"repo": "acme/svc", "branch": name.rstrip("_"), "head_sha": SHA}}
                target = {"pr": {"repo": "acme/svc", "number": reviewed}} if reviewed else local
                for cid, phase, kw in ((f"b_{name}", "build", {**local, **build}),
                                       (f"v_{name}", "verify-code", {"parents": [f"b_{name}"], **target})):
                    out[cid] = {"id": cid, "phase": phase, "unit": "u1", "repo_stamp": "acme/svc", "parents": [],
                                "created_at": at, **kw}
            return out

        def key(cards: dict[str, dict[str, Any]], merged: Any = (), **kw: Any) -> str:
            retry = {"id": "r", "phase": "build", "unit": "u1", "repo_stamp": "acme/svc", "parents": [], "created_at": 9, **kw}
            found = {card_unit_key(retry, dict(order), merged_prs=merged)
                     for order in ([*cards.items(), ("r", retry)], [("r", retry), *reversed(cards.items())])}
            self.assertEqual(len(found), 1)  # no order decides
            return found.pop()

        one, two = ("one", None, {}), ("two", None, {})  # nothing connects them
        both: dict[str, Any] = {"retry_sources": ["v_one", "v_two"]}
        cards = rounds(one, two)
        for want, kw in (
            ("local:two", {"parents": ["v_two"], "retry_sources": ["v_one"]}),
            ("local:one", {"parents": ["v_one"], "seed_branch": "two", "retry_sources": ["v_two"]}),  # a link says which
            ("local:one", {"parents": ["b_one", "v_one"], **both}),
            ("local:one", {"seed_branch": "one", "retry_sources": ["v_two"]}),
            ("local:two", both), ("local:two", {"retry_sources": ["v_two"]}),
            ("local:two", {"seed_branch": "gone", **both}),
            ("local:one", {"retry_sources": ["v_one"], "created_at": 0.5}),  # the newest when it was created
        ):
            with self.subTest(want=want, **kw):
                self.assertEqual(key(cards, **kw), want)
        published = rounds(one, ("two", 7, {}))
        for kw in (both, {"parents": ["v_two"], "retry_sources": ["v_one"]}, {"parents": ["b_two", "v_two"]},
                   {"parents": ["v_one", "v_two"]}):
            with self.subTest("published", **kw):
                self.assertEqual(key(published, **kw), "pr:acme/svc#7")
        # A linked Card without a target leads to its own row.
        crashed = {**cards, "b_x": {"id": "b_x", "phase": "build", "unit": "u1", "repo_stamp": "acme/svc", "parents": [],
                                    "created_at": 5, "retry_sources": ["v_two"]}}
        self.assertEqual(key(crashed, parents=["b_x"]), "local:two")
        merged = [{"repo": "acme/svc", "number": 7}]
        self.assertEqual(key(published, merged=merged, **both, parents=["v_two"]), "card:r")

        changes = rounds(("one", 7, {}), ("two", 8, {}))
        alone = {
            "a finding of an older round": (cards, {"retry_sources": ["v_one"]}),
            "two linked branches": (cards, {"parents": ["v_one", "v_two"]}),
            "a branch after the linked Change": (rounds(("one", 7, {}), two), {"parents": ["v_one", "v_two"]}),
            "two Changes": (changes, both),
            "a link and a finding of two Changes": (changes, {"parents": ["v_two"], "retry_sources": ["v_one"]}),
            "a link and a partly missing source of two Changes": (
                changes, {"parents": ["v_two"], "retry_sources": ["v_one", "v_gone"]}),
            "a review of another Unit": ({**cards, "v_two": {**cards["v_two"], "unit": "u2"}}, both),
            "a review of another repository": ({**cards, "v_two": {**cards["v_two"], "repo_stamp": "demo/app", "local_target": {
                "repo": "demo/app", "branch": "two", "head_sha": SHA}}}, both),
            "a seed branch nobody delivered": (cards, {"seed_branch": "gone"}),
        }
        for name, (cards, kw) in alone.items():
            with self.subTest(name):
                self.assertEqual(key(cards, **kw), "card:r")

    def test_keying_a_snapshot_reads_each_card_a_fixed_number_of_times(self):
        """Work is counted in reads of Cards and merged entries, not in time: independent Units, each with one review
        and one Retry that only its findings or its seed branch place."""
        from factonio.metrics.workstream_summary import units

        reads = 0

        class Counted(dict[str, Any]):
            def get(self, *args: Any) -> Any:
                nonlocal reads
                reads += 1
                return super().get(*args)

        def snapshot(mode: str, size: int) -> list[Counted]:
            cards = []
            for i in range(size):
                both = {"unit": f"u{i}", "repo_stamp": "acme/svc", "parents": [], "status": "done"}
                target, evidence = {
                    "findings": ({"pr": {"repo": "acme/svc", "number": i + 1}}, {"retry_sources": [f"v{i}"]}),
                    "seed": ({"local_target": {"repo": "acme/svc", "branch": f"feat/{i}"}}, {"seed_branch": f"feat/{i}"}),
                }[mode]
                cards += [Counted(both, id=f"v{i}", phase="verify-code", created_at=1, **target),
                          Counted(both, id=f"b{i}", phase="build", created_at=2, **evidence)]
            return cards

        def scope(cards: list[Counted], merge_aware: bool) -> None:
            landed = [Counted(repo="acme/svc", number=i + 1 + len(cards)) for i in range(len(cards))]
            keyed = units.Scope(cards, landed)
            self.assertTrue(all(len(keyed.unit_cards(c, merge_aware)) == 2 for c in cards))  # every Retry joined

        callers: dict[str, Any] = {
            "Scope": lambda cards: scope(cards, False), "Scope, merge-aware": lambda cards: scope(cards, True),
            "unresolved_count": lambda cards: units.unresolved_count(cards, (), ()),
            "countersigned_card_ids": lambda cards: units.countersigned_card_ids(
                cards, [{"decision": "review_rejected"}], {}),
        }
        for mode in ("findings", "seed"):
            for name, call in callers.items():
                with self.subTest(mode=mode, caller=name):
                    seen = []
                    for size in (32, 64, 128):
                        cards = snapshot(mode, size)
                        reads = 0
                        call(cards)
                        seen.append(reads / size)
                    self.assertGreater(seen[0], 0)
                    self.assertLess(seen[-1], seen[0] * 1.1, f"reads per Unit grow with the snapshot: {seen}")

    def test_only_the_same_full_repository_path_is_the_same_repository(self):
        from factonio.metrics.workstream_summary.core import card_unit_key

        def key(mine: Any, theirs: Any, **evidence: Any) -> str:
            other = {"id": "v", "phase": "verify-code", "unit": "u1", "repo_stamp": theirs, "created_at": 1, "parents": [],
                     "local_target": {"repo": theirs, "branch": "feat", "head_sha": SHA}}
            retry = {"id": "r", "phase": "build", "unit": "u1", "repo_stamp": mine, "created_at": 2, "parents": [], **evidence}
            return card_unit_key(retry, {"v": other, "r": retry})

        for evidence in ({"parents": ["v"]}, {"seed_branch": "feat"}, {"retry_sources": ["v"]}):
            for mine, theirs, want in (
                ("acme/svc-one", "acme/svc_one", "card:r"), ("acme/svc_one", "acme/svc-one", "card:r"),
                ("acme-svc/one", "acme/svc-one", "card:r"), ("Acme/Svc-One", "acme/svc-one", "local:feat"),
                (None, "acme/svc-one", "local:feat"), ("acme/svc-one", None, "local:feat"),
            ):
                with self.subTest(mine=mine, theirs=theirs, **evidence):
                    self.assertEqual(key(mine, theirs, **evidence), want)

    def test_a_review_counts_as_the_newest_only_when_it_is_no_later_than_the_retry(self):
        from factonio.metrics.workstream_summary.core import card_unit_key

        def key(repo: Any, sources: list[str], *reviews: tuple[str, Any, Any]) -> str:
            cards = {branch: {"id": branch, "phase": "verify-code", "unit": "u1", "repo_stamp": theirs, "parents": [],
                              "local_target": {"repo": theirs, "branch": branch, "head_sha": SHA}, "created_at": at}
                     for branch, theirs, at in reviews}
            return card_unit_key({"id": "r", "phase": "build", "unit": "u1", "repo_stamp": repo, "parents": [],
                                  "created_at": 5, "retry_sources": sources}, cards)

        svc = "acme/svc"
        for want, args in (
            ("local:a", (svc, ["a"], ("a", svc, 4), ("b", svc, 6))),  # reviewed after the Retry
            ("card:r", (svc, ["a"], ("a", svc, 4), ("b", svc, 5))),  # at the same time as the Retry
            ("card:r", (svc, ["a", "b"], ("a", svc, 4), ("b", svc, 4))),  # two at once
            ("card:r", (svc, ["a"], ("a", svc, 3), ("b", None, 4))),  # an unknown repository may be this one
            ("local:a", (svc, ["a"], ("a", svc, 3), ("b", "demo/app", 4))),
            ("card:r", (None, ["a"], ("a", svc, 3), ("b", "demo/app", 4))),
            ("card:r", (svc, ["a"], ("a", svc, 6))),
        ):
            with self.subTest(want=want, args=args):
                self.assertEqual(key(*args), want)

    def test_a_retrys_sources_come_from_one_well_formed_header_stamp(self):
        from factonio.metrics.card_memo import header_stamps

        for want, header in (
            (["t_a"], "- Mandatory findings: `t_b#1`\n- Selected findings: `t_a#1` `t_a#2`\n"),
            (["t_a", "t_b"], "- Mandatory findings: `t_b#1` `t_a#2` `d_c#1`\n"),
            (None, "- Mandatory findings: none\n"), (None, "- Mandatory findings: `t_b#1` see also\n"),
            (None, "- Unit: `u1`\n"),
        ):
            with self.subTest(header=header):
                self.assertEqual(header_stamps(header).get("retry_sources"), want)
        self.assertEqual(header_stamps("- Seed branch: `feat/x`\n")["seed_branch"], "feat/x")
        self.assertNotIn("seed_branch", header_stamps("- Seed branch: `feat/x`\n- Seed branch: `feat/y`\n"))

    def test_a_workstream_repository_comes_from_headers_only(self):
        from factonio.metrics.card_repos import observation_workstream_repos, resolve_workstream_repo

        repos = {"acme-svc": {"repo": "acme/svc"}, "demo-app": {"repo": "demo/app"}}
        body = f"## Card\n- Repository: `acme/svc`\n{COPIED}"
        card = {"id": "t_1", "workstream": "w", "body": body}
        self.assertEqual(resolve_workstream_repo("w", [card], None, repos), "acme/svc")
        self.assertEqual(observation_workstream_repos([card], {}, repos), {"w": "acme-svc"})
        split = {**card, "body": "- Repository: `acme/svc`\n- Repository: `demo/app`\n"}
        self.assertIsNone(resolve_workstream_repo("w", [split], None, repos))
        tainted = {**card, "body": "- Repository: `acme/svc`\n- Repository: `acme/holdout`\n"}
        self.assertIsNone(resolve_workstream_repo("w", [tainted], "acme-svc", repos))


if __name__ == "__main__":
    unittest.main()
