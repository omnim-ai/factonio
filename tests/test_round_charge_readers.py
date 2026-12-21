"""Unit `round-budget` regression selection `round_charge_readers`: every stored reader serves the one indexed Unit
history (`summarize_unit_retries` over batched, consistent reads): Cards, v2 list/detail and status lines, metrics,
Insights, the watchdog and admission agree; unreadable evidence stays unknown and never frees or exhausts a Retry."""

from __future__ import annotations

import json
import sqlite3
import sys
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections.workstream_actions import retry_reason  # noqa: E402
from factonio.verification.panel import next_retry_number, summarize_unit_retries  # noqa: E402
from tests.test_findings_ledger import REPO, WS, _board, _register, _seed, card  # noqa: E402

SHA1 = "1" * 40


def run(verdict: Optional[str] = None, *, at: Optional[float] = None, **meta: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"outcome": "completed",
                           "metadata": json.dumps({**({"verdict": verdict} if verdict else {}), **meta})}
    return {**out, "ended_at": at} if at is not None else out


def built(**meta: Any) -> dict[str, Any]:
    return run(repo=REPO, pr_number=1, head_sha=SHA1, **meta)


def linked(cid: str, kind: str, n: int, parents: list[str], **kw: Any) -> dict[str, Any]:
    return {**card(cid, kind, n, **kw), "parents": parents}


def _units(only: str = WS) -> list[dict[str, Any]]:
    from factonio.projections.workstreams import load_scope

    return [u for detail, _ in load_scope(only=only).views for u in detail["units"]]


def _card_units() -> dict[str, Any]:
    from factonio import metrics

    return metrics.thread_cards(_board(), workstream=WS)["workstreams"][WS]["units"]


class TestRoundChargeReadersAgree(unittest.TestCase):
    """t_9ef186e5#7, #11; t_fd46f876#2, #3: one Unit history on every stored surface."""

    def test_a_late_check_linked_to_build_one_stays_in_its_round_on_every_surface(self):
        from factonio.metrics.kpi import compute_metrics

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            _seed([card("t_b1", "build", 0), card("t_b2", "build", 10), linked("t_v1", "code", 15, ["t_b1"]),
                   card("t_b3", "build", 30)],
                  {"t_b1": [built()], "t_b2": [built()], "t_b3": [built()],
                   "t_v1": [run("reject", repo=REPO, pr_number=1, head_sha=SHA1)]})
            [unit] = _units()
            self.assertIsNone(unit["retry_summary"])  # zero used: no Retry is served
            self.assertEqual((_card_units()["u1"]["retries"], _card_units()["u1"]["card_count"]), (0, 3))
            self.assertEqual(compute_metrics(_board(), range_key="all", workstream=WS)["rework"]["total_retries"], 0)

    def test_unreadable_receipt_history_is_unknown_never_a_free_retry(self):
        from factonio import trail

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            _seed([card("t_b1", "build", 0), card("t_b2", "build", 10)], {"t_b1": [built()], "t_b2": [built()]})
            trail.trail_db_path().write_bytes(b"not a database" * 100)
            units = _card_units()
            self.assertNotIn("u1", units)  # unknown: no retries_remaining=1, no budget_exhausted=false

    def test_a_targetless_follow_up_with_the_same_stamp_reserves_that_units_one_retry(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            stamped = f"- Repository: `{REPO}`\n"  # a targetless, unlinked repair stamped for the Change's Repository
            _seed([card("t_b1", "build", 0), linked("t_v1", "code", 1, ["t_b1"]),
                   card("t_b2", "build", 10, status="ready", header=stamped)],
                  {"t_b1": [built()], "t_v1": [run("reject", **{"repo": REPO, "pr_number": 1, "head_sha": SHA1})]})
            repair = {u["title"]: u for u in _units()}["t_b2"]
            self.assertEqual((repair["retry_summary"]["used"], repair["retry_summary"]["limit"]), (1, 3))
            self.assertEqual((_card_units()["u1"]["retries"], _card_units()["u1"]["card_count"]), (1, 2))  # one reservation

    def test_two_unit_stamps_on_one_change_keep_independent_histories(self):
        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            cards, runs = [], {}
            for i in range(4):
                cards += [card(f"t_a{i}", "build", 10 * i), linked(f"t_av{i}", "code", 10 * i + 1, [f"t_a{i}"])]
                runs |= {f"t_a{i}": [built()], f"t_av{i}": [run("reject", repo=REPO, pr_number=1, head_sha=SHA1)]}
            cards.append(card("t_c0", "build", 50, unit="u2", status="ready"))
            runs["t_c0"] = []
            _seed(cards, runs)
            by_title = {u["title"]: u for u in _units()}
            self.assertEqual(set(by_title), {"t_a0", "t_c0"})  # two Units on one Change, each identifiable
            self.assertEqual(by_title["t_a0"]["retry_summary"]["used"], 3)
            self.assertIsNone(by_title["t_c0"]["retry_summary"])  # its first Build: no Retry,
            self.assertIsNone(by_title["t_c0"]["retry_limit"])  # and no Retry-limit step
            self.assertEqual(_card_units()["u2"]["card_ids"], ["t_c0"])


class TestRoundChargeStatusAndNumbering(unittest.TestCase):
    """t_fd46f876#1; t_9ef186e5#9: the status sentence and Retry number come from the charge, not the round."""

    def test_the_status_sentence_names_the_charge_and_whether_it_runs(self):
        self.assertEqual(retry_reason(1, 3, running=False), "Retry 1 of 3 is queued")
        self.assertEqual(retry_reason(1, 3), "Retry 1 of 3 is running")
        self.assertEqual(retry_reason(None, 3), "A follow-up Build is running")  # an uncharged repeat is no Retry
        self.assertEqual(retry_reason(2, None, running=False), "Retry 2 is queued")

    def test_a_pending_repair_reads_its_charge_never_its_round(self):
        from factonio.projections import workstream_units as wu
        from factonio.projections.workstream_actions import pending_reason

        for verdict, status, charged, want in (("reject", "ready", ["t_b2"], "Retry 1 of 3 is queued"),
                                               ("reject", "running", ["t_b2"], "Retry 1 of 3 is running"),
                                               ("inconclusive", "running", [], "A follow-up Build is running")):
            with self.subTest(verdict=verdict, status=status):
                cards = [{**card("t_b1", "build", 0), "phase": "build"}, linked("t_v1", "code", 1, ["t_b1"]),
                         linked("t_v2", "behavior", 2, ["t_b1"]),
                         {**card("t_b2", "build", 10, status=status), "phase": "build"}]
                runs = {"t_v1": [run(verdict)], "t_v2": [run(verdict)]}  # two rejecting lanes: still one charge
                entry = summarize_unit_retries(cards, runs, implicit_unit=True)["by_unit"]["u1"]
                self.assertEqual(entry["charged_ids"], charged)
                facts = wu.WorkstreamFacts.__new__(wu.WorkstreamFacts)
                object.__setattr__(facts, "meta", {"max_retries": 3})
                object.__setattr__(facts, "unit_budgets", {cid: entry for cid in entry["card_ids"]})
                self.assertEqual(pending_reason(cards, facts), want)

    def test_same_second_permutations_number_the_next_repair_alike(self):
        cards = [{**card(cid, kind, 0), "seq": i} for i, (cid, kind) in enumerate(
            (("b1", "build"), ("v1", "code"), ("b2", "build"), ("v2", "code")))]
        runs = {"v1": [run("reject")], "v2": [run("reject")]}
        for order in (cards, list(reversed(cards))):
            with self.subTest(newest_first=order is not cards):
                used = summarize_unit_retries(order, runs, implicit_unit=True)["by_unit"]["u1"]["retries"]
                self.assertEqual((used, next_retry_number(order, runs, [], workstream=WS, unit="u1", at=100)), (1, 2))


class TestRoundChargeFreshSlot(unittest.TestCase):
    """t_9ef186e5#8: a cancelled, never-run stamped Build never takes an owner decision's fresh initial slot."""

    def test_the_first_real_stamped_build_keeps_one_fresh_retry_with_or_without_a_cancelled_stamp(self):
        from factonio.verification import retry_assessment as ra
        from tests.test_retry_limit import D1, build, decision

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
                self.assertEqual((out["allowed"], out["limit"]), (True, False))  # b2 is the fresh slot: 0 of 1 used


class TestRoundChargeFailClosed(unittest.TestCase):
    """t_9ef186e5#10, #16: the watchdog reads one batch and never turns unknown evidence into exhaustion."""

    def _blocked(self, n: int) -> list[Any]:
        from hermes_cli.kanban_db_connect import connect_closing

        rows = []
        with connect_closing(db_path=_board()) as conn:
            for i in range(n):
                ws = f"{WS}-{i}"
                conn.execute("INSERT INTO tasks (id, title, body, assignee, status, tenant, skills, created_at, "
                             "consecutive_failures) VALUES (?, '[build] b', ?, 'factonio', 'blocked', ?, ?, ?, 9)",
                             (f"t_w{i}", card("x", "build", 0)["body"], ws, card("x", "build", 0)["skills"], 100))
                rows.append({"id": f"t_w{i}", "title": "[build] b", "body": card("x", "build", 0)["body"],
                             "status": "blocked", "skills": card("x", "build", 0)["skills"], "workstream": ws})
        return rows

    def test_eight_blocked_workstreams_read_one_batch_and_unknown_evidence_never_caps(self):
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio import trail
        from factonio.runtime import watchdog

        with isolated_hermes_home() as home:
            _register(home, max_retries=1)
            rows = self._blocked(8)
            with connect_closing(db_path=_board()) as conn, \
                    mock.patch.object(watchdog, "board_card_parents", wraps=watchdog.board_card_parents) as links, \
                    mock.patch.object(watchdog, "query_workstreams_cards",
                                      wraps=watchdog.query_workstreams_cards) as reads:
                budgets = watchdog._blocked_unit_retries(_board(), conn, rows, "factonio", 1)
                self.assertEqual((links.call_count, reads.call_count), (1, 1))
                self.assertEqual({b[0] for b in budgets.values()}, {0})
                self.assertEqual([r for r in rows if watchdog._retry_cap_reason(9, budgets[r["id"]], 1)], [])
                trail.trail_db_path().write_bytes(b"not a database" * 100)
                budgets = watchdog._blocked_unit_retries(_board(), conn, rows, "factonio", 1)
            self.assertEqual({b[0] for b in budgets.values()}, {None})
            self.assertEqual([r for r in rows if watchdog._retry_cap_reason(9, budgets[r["id"]], 1)], [])
            self.assertEqual(watchdog._retry_cap_reason(0, (1, 1), 1), "Blocked after 0 consecutive failures, "
                                                                         "1 Unit retries (cap 1)")  # real exhaustion


class TestRoundChargeScale(unittest.TestCase):
    """t_9ef186e5#12, #13, #14: one charge pass per scope over one consistent snapshot."""

    def test_insights_charges_the_whole_scope_once_however_many_units(self):
        from factonio.metrics import kpi
        from factonio.projections.insights import _unit_facts

        for n in (4, 8):
            builds = [card(f"t_{i}", "build", i, unit=f"u{i}") for i in range(n)]
            runs = {b["id"]: [run()] for b in builds}
            with self.subTest(units=n), mock.patch.object(kpi, "summarize_unit_retries",
                                                          wraps=kpi.summarize_unit_retries) as spy:
                self.assertEqual(len(_unit_facts(builds, runs, (builds, runs, []))), n)
                self.assertEqual(spy.call_count, 1)

    def test_a_served_budget_index_is_never_recounted_per_unit(self):
        from factonio.projections import workstream_units as wu

        facts = wu.WorkstreamFacts.__new__(wu.WorkstreamFacts)
        object.__setattr__(facts, "unit_budgets", {"t_b1": {"retries": 0, "card_ids": ["t_b1"]}})
        with mock.patch.object(wu, "summarize_unit_retries") as spy:
            self.assertEqual(facts.budgets["t_b1"]["retries"], 0)
        spy.assert_not_called()

    def test_metrics_read_the_cohort_and_its_history_in_one_snapshot(self):
        from factonio.metrics import kpi

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            _seed([card("t_b1", "build", 0)], {"t_b1": [built()]})
            real = kpi.metric_runs

            def commit_meanwhile(conn: sqlite3.Connection, ids: list[str]) -> Any:
                out = real(conn, ids)
                _seed([linked("t_v1", "code", 1, ["t_b1"]), card("t_b2", "build", 10)],
                      {"t_v1": [run("reject")], "t_b2": [built()]})
                return out

            with mock.patch.object(kpi, "metric_runs", side_effect=commit_meanwhile):
                during = kpi.compute_metrics(_board(), range_key="all", workstream=WS)["rework"]
            after = kpi.compute_metrics(_board(), range_key="all", workstream=WS)["rework"]
        self.assertEqual((during["avg_executions_per_unit"], during["total_retries"]), (1.0, 0))
        self.assertEqual((after["avg_executions_per_unit"], after["total_retries"]), (2.0, 1))


if __name__ == "__main__":
    unittest.main()
