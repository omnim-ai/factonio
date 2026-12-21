"""Unit `round-budget` regression selection `round_charge_allowance`: what admission allows and how the next Build is
numbered from the one charge decision (`summarize_unit_retries`, `next_retry_number`, `retry_assessment
.retry_allowance`, `orchestrator.guard_retry_limit`): ordered proposals, cancellation, an owner decision's fresh and
one-shot allowances, invalid configuration (refused, never an assessment) and the exact ledger inventory a Retry
Build Card carries."""

from __future__ import annotations

import json
import sys
import unittest
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import retry_assessment as ra  # noqa: E402
from factonio.verification.panel import next_retry_number, summarize_unit_retries  # noqa: E402
from tests.test_retry_limit import D1, build, decision  # noqa: E402
from tests.test_round_charge import AT, PINS, SHA1, SHA2, WS, card, rejected_round, run  # noqa: E402


def check(cid: str, at: float, build_id: str, verdict: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """A bound Code Check of ``build_id`` recording ``verdict``."""
    return card(cid, "code", at, parents=[build_id], header=PINS), [run(at + 1, at + 2, verdict=verdict, **AT)]


class TestRoundChargeAllowanceProposals(unittest.TestCase):
    """t_d1eef530#14, t_87f987d5#10: a proposed Build carries its own charge ordinal, never the cumulative total."""

    def test_only_a_proposal_after_a_rejected_round_is_numbered_as_a_retry(self):
        cards, runs = rejected_round()
        cards.append(card("b2", "build", 100))
        for verdict, want in (("pass", None), ("inconclusive", None), ("reject", 2)):
            with self.subTest(verdict=verdict):
                second, second_runs = check("b2-code", 101, "b2", verdict)
                listed, all_runs = [*cards, second], {**runs, "b2-code": second_runs}
                self.assertEqual(next_retry_number(listed, all_runs, (), workstream=WS, unit="u1", at=200), want)
                entry = summarize_unit_retries(listed, all_runs, implicit_unit=True)["by_unit"]["u1"]
                self.assertEqual(entry["charged_ids"], ["b2"])  # b2's one charge never moves to the proposal

    def test_a_proposal_reads_only_the_evidence_completed_by_its_own_creation(self):
        cards, runs = rejected_round()  # the rejection completes at 15
        for at, want in ((12, None), (15, 1), (5, None)):  # a clock behind the board never reads ahead of it
            with self.subTest(at=at):
                self.assertEqual(next_retry_number(cards, runs, (), workstream=WS, unit="u1", at=at), want)
        self.assertIsNone(next_retry_number(cards, runs, (), workstream=WS, unit="u2", at=200))

    def test_a_replayed_queued_build_reserves_no_second_place(self):
        cards, runs = rejected_round()
        repair = card("b2", "build", 100, status="ready")
        entry = summarize_unit_retries([*cards, repair, repair], runs, implicit_unit=True)["by_unit"]["u1"]
        self.assertEqual((entry["retries"], entry["charged_ids"]), (1, ["b2"]))


class TestRoundChargeAllowanceCancellation(unittest.TestCase):
    """t_9ef186e5#8: a cancelled Card that never ran counts nowhere: not as a Build, a round or a fresh slot."""

    def test_a_cancelled_never_run_build_is_no_round_but_one_that_ran_is(self):
        cards, runs = rejected_round()
        cancelled = card("bx", "build", 50, status="cancelled")
        later = card("b2", "build", 100)
        entry = summarize_unit_retries([*cards, cancelled, later], runs, implicit_unit=True)["by_unit"]["u1"]
        self.assertEqual((entry["card_ids"], entry["charged_ids"]), (["b1", "b2"], ["b2"]))
        ran = {**runs, "bx": [run(51, 52, "crashed")]}
        entry = summarize_unit_retries([*cards, cancelled, later], ran, implicit_unit=True)["by_unit"]["u1"]
        self.assertEqual((entry["card_ids"], entry["charged_ids"]), (["b1", "bx", "b2"], ["bx"]))

    def test_the_first_real_stamped_build_keeps_one_fresh_retry_with_or_without_a_cancelled_stamp(self):
        gov = ra.governing_decision([decision(D1, "different_approach")], "u1")
        old = {**build(None, "b0"), "created_at": 0, "status": "done"}
        reject = {"id": "v0", "phase": "verify-code", "status": "done", "parents": ["b0"], "created_at": 1}
        real = {**build(D1, "b2"), "created_at": 20, "status": "done"}
        runs = {"v0": [{"outcome": "completed", "metadata": json.dumps({"verdict": "reject"}), "ended_at": 2}]}
        for cancelled in ([], [{**build(D1, "c1"), "created_at": 10, "status": "cancelled"}]):
            with self.subTest(cancelled=bool(cancelled)):
                builds = [old, *cancelled, real]
                out = ra.retry_allowance(builds, 1, gov, True, budget=(False, "spent"), runs=runs,
                                         cards=[*builds, reject], receipts=[])
                self.assertEqual((out["allowed"], out["limit"]), (True, False))  # b2 is the fresh slot: 0 of 1


class TestRoundChargeAllowanceDecisions(unittest.TestCase):
    """An owner decision's fresh allowance budgets only its stamped Builds; ``complete_fix`` allows exactly one."""

    def test_a_fresh_allowance_budgets_only_its_stamped_builds_after_the_first(self):
        stamp = ra.retry_decision_stamp_line(D1)
        cards, runs = rejected_round()
        more, extra = rejected_round("b2", 100, SHA2)
        runs.update(extra)
        cards += [card("b2", "build", 100, header=stamp), more[1]]
        builds = [c for c in cards if "build" in c["title"]]
        self.assertEqual(ra._fresh_budget(builds, (cards, runs, []), 1, D1), (True, ""))  # b2: the fresh slot
        third = card("b3", "build", 200, header=stamp)
        ok, why = ra._fresh_budget([*builds, third], ([*cards, third], runs, []), 1, D1)
        self.assertEqual((ok, "1 of 1 retries used" in why), (False, True))  # b3 spent the one fresh Retry
        self.assertEqual(ra._fresh_budget([*builds, third], ([*cards, third], runs, []), 2, D1), (True, ""))
        uncharged = {**runs, "b2-code": [run(111, 115, verdict="pass", **{**AT, "head_sha": SHA2})]}
        self.assertEqual(ra._fresh_budget([*builds, third], ([*cards, third], uncharged, []), 1, D1)[0], True)

    def test_complete_fix_allows_exactly_one_stamped_build(self):
        gov = ra.governing_decision([decision(D1, "complete_fix")], "u1")
        for stamped, allowed in ((0, True), (1, False), (2, False)):
            with self.subTest(stamped=stamped):
                builds = [build(None, "b0"), *(build(D1, f"b{i + 1}") for i in range(stamped))]
                out = ra.retry_allowance(builds, 3, gov, True, budget=(True, ""), runs={}, cards=builds)
                self.assertEqual(out["allowed"], allowed)


class TestRoundChargeAllowanceInvalidLimit(unittest.TestCase):
    """t_d1eef530#9: an invalid or unknown limit refuses another Build but never starts an assessment."""

    def test_an_invalid_limit_refuses_without_the_assessment_flow(self):
        for limit in (None, 0, -1, True, 1.5):
            with self.subTest(limit=limit):
                out = ra.retry_allowance([build(None, "b0")], limit, None, False,  # type: ignore[arg-type]
                                         budget=(False, "Retry budget unknown"), runs={})
                self.assertEqual((out["allowed"], out["limit"], out["awaiting"]), (False, False, None))
        out = ra.retry_allowance([build(None, "b0")], 1, None, False, budget=(False, "exhausted"), runs={})
        self.assertEqual((out["allowed"], out["limit"]), (False, True))  # a proven exhaustion does

    def test_guarding_with_an_unknown_limit_spawns_no_assessment(self):
        from factonio.orchestrator import retry_limit as rl
        from factonio.repos import get_repo
        from tests.test_findings_ledger import REPO, WS as LEDGER_WS, _register, _seed, card as ledger_card, \
            run as ledger_run

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            tasks = [ledger_card("t_b", "build", 0), ledger_card("t_v", "code", 5)]
            runs = {"t_b": [ledger_run()], "t_v": [ledger_run("reject", ["broken"])]}
            _seed(tasks, runs)
            with mock.patch.object(rl, "_spawn_assessment", return_value="t_assess") as spawn:
                with self.assertRaises(rl.RetryLimitReached) as caught:
                    rl.guard_retry_limit(LEDGER_WS, None, dict(get_repo(REPO), max_retries=0), "u1", tasks, runs)
            self.assertEqual(spawn.call_count, 0)
            self.assertIn("unknown", str(caught.exception))
            self.assertIsNone(caught.exception.retry_limit["assessment_task_id"])


class TestRoundChargeAllowanceLedger(unittest.TestCase):
    """t_d1eef530#14: the generated ledger's counts line names this Build's own charge, exactly."""

    def _body(self, verdict: str) -> list[str]:
        import sqlite3

        from factonio.orchestrator import spawn_build_card
        from tests.test_findings_ledger import REPO, WS as LEDGER_WS, _board, _register, _seed, card as ledger_card, \
            run as ledger_run

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            target = {"repo": REPO, "pr_number": 1, "head_sha": SHA1}
            tasks = [ledger_card(k, ph, at) for k, ph, at in
                     (("t_a", "build", 0), ("t_v", "code", 1), ("t_b", "build", 10), ("t_w", "code", 11))]
            runs = {"t_a": [ledger_run(**target)], "t_v": [ledger_run("reject", ["broken"], **target)],
                    "t_b": [ledger_run(**target)],
                    "t_w": [ledger_run(verdict, ["defect"] if verdict == "reject" else [], **target)]}
            _seed(tasks, runs)
            cid = spawn_build_card(REPO, LEDGER_WS, "Again", "Fix", unit="u1")["task_id"]
            with sqlite3.connect(_board()) as conn:
                body = conn.execute("SELECT body FROM tasks WHERE id=?", (cid,)).fetchone()[0]
        return [line for line in body.splitlines() if line.startswith("Counts:")]

    def test_only_a_charged_build_says_it_is_a_retry(self):
        for verdict, phrase in (("reject", "this is Retry 2 of max_retries 3."),
                                ("pass", "this Build spends no Retry of max_retries 3."),
                                ("inconclusive", "this Build spends no Retry of max_retries 3.")):
            with self.subTest(verdict=verdict):
                [counts] = self._body(verdict)
                self.assertIn(phrase, counts)


if __name__ == "__main__":
    unittest.main()
