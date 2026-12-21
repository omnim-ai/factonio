"""Unit `round-budget` (`round_charge`): a Unit spends one Retry per repair round, a distinct follow-up Build created
after the preceding round's governing rejection, never per run (`verification.rounds.unit_charges` /
`summarize_unit_retries`), and every budget reader applies that one rule."""

from __future__ import annotations

import json
import random
import sys
import time
import unittest
from typing import Any, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.metrics.kpi import unit_executions  # noqa: E402
from factonio.verification import retry_assessment as ra  # noqa: E402
from factonio.verification.panel import check_unit_retry_budget, summarize_unit_retries  # noqa: E402

WS = "acme-svc-rounds"
SHA1, SHA2, SHA3 = "1" * 40, "2" * 40, "3" * 40
DECISION = "d_0123456789ab"
SKILLS = {"build": "factonio:build", "code": "factonio:verify-code", "behavior": "factonio:verify-behavior",
          "specialist": "factonio:verify-specialist"}
SPECIALIST = "- Specialist reviewer: `sec` (role=`{role}`, policy=`none`, brief=`" + "a" * 64 + "`)\n"


def card(cid: str, kind: str, at: float, *, unit: str = "u1", status: str = "done", header: str = "",
         parents: Optional[list[str]] = None) -> dict[str, Any]:
    return {"id": cid, "title": f"[{kind}] {cid}", "status": status, "workstream": WS, "created_at": at,
            "skills": json.dumps([SKILLS[kind]]), "parents": parents or [],
            "body": f"## Factonio Card\n- Unit: `{unit}`\n{header}\n## Unit\nwork\n"}


def run(start: float, end: Optional[float], outcome: Optional[str] = "completed", verdict: Optional[str] = None,
        **meta: Any) -> dict[str, Any]:
    data = {**({"verdict": verdict} if verdict else {}), **meta}
    return {"started_at": start, "ended_at": end, "outcome": outcome, "metadata": json.dumps(data) if data else None}


def specialist(start: float, end: float, verdict: str, head: str = SHA1) -> dict[str, Any]:
    """A required specialist `sec`'s well-formed completed result at ``head`` (`land_gate` validity)."""
    return run(start, end, verdict=verdict, reviewer_id="sec", head_sha=head, reason="checked", findings=[])


def receipt(rid: str, at: float, status: str, head: str = SHA1, unit: Optional[str] = "u1") -> dict[str, Any]:
    return {"id": rid, "decision": "mechanical_verify", "workstream": WS, "card_id": "", "ts": at,
            "evidence": {"status": status, "head_sha": head, "unit": unit}}


# The supplied history: one Build, four review handoffs, three owner waits, four worker crashes and its current run.
TWELVE = ([run(10 + i, 11 + i, "review_requested") for i in range(4)]
          + [run(20 + i, 21 + i, "blocked") for i in range(3)]
          + [run(30 + i, 31 + i, "crashed") for i in range(4)] + [run(40, None, None)])


def seeded_reject(card_id: str, created: float, **kw: Any) -> dict[str, Any]:
    """A `test_watchdog_metrics_api._seed_unit_cards` Code Check (``kw``: its Unit, Workstream) whose run, over at
    ``now - 3900``, rejected: a Build of its Unit created after that spends a Retry."""
    return {"id": card_id, "title": f"[verify:code] {card_id}", "skills": '["factonio:verify-code"]',
            "runs": [{"verdict": "reject"}], "created": created, **kw}


def rejected_round(build: str = "b1", at: float = 0, head: str = SHA1) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """A Build at ``head`` and a Code Check rejecting it."""
    cards = [card(build, "build", at), card(f"{build}-code", "code", at + 10, parents=[build])]
    return cards, {build: [run(at + 1, at + 5, head_sha=head)], f"{build}-code": [run(at + 11, at + 15, verdict="reject")]}


def entry(cards: list[dict[str, Any]], runs: dict[str, Any], limit: int = 5, **kw: Any) -> dict[str, Any]:
    return summarize_unit_retries(cards, runs, max_retries=limit, implicit_unit=True, **kw)["by_unit"]["u1"]


class TestRoundChargeUseCases(unittest.TestCase):
    def test_twelve_runs_of_one_build_are_round_one_with_zero_retries(self):
        out = entry([card("b1", "build", 0, status="running")], {"b1": TWELVE})
        self.assertEqual((out["run_count"], out["executions"], out["retries"], out["retries_remaining"]), (12, 1, 0, 5))
        self.assertEqual(check_unit_retry_budget(out, 5), (True, ""))

    def test_the_first_repair_after_a_rejection_is_retry_one_before_its_worker_starts(self):
        cards, runs = rejected_round()
        cards.append(card("b2", "build", 100, status="ready"))
        out = entry(cards, runs)
        self.assertEqual((out["card_ids"], out["executions"], out["retries"]), (["b1", "b2"], 2, 1))
        self.assertEqual(check_unit_retry_budget(out, 5), (True, ""))
        self.assertEqual(entry([*cards, cards[-1]], runs)["retries"], 1)  # replaying the queued Build reserves no more

    def test_a_rejection_replaced_by_a_pass_before_the_next_build_spends_nothing_and_stays_history(self):
        cards, runs = rejected_round()
        cards += [card("b1-code2", "code", 20, parents=["b1"]), card("b2", "build", 100)]
        runs["b1-code2"] = [run(21, 25, verdict="pass")]
        self.assertEqual((entry(cards, runs)["retries"], entry(cards, runs)["charged_ids"]), (0, []))
        self.assertEqual(runs["b1-code"][0]["metadata"], json.dumps({"verdict": "reject"}))  # the rejection stays

    def test_at_the_limit_another_qualifying_retry_is_refused_once_rejected_again(self):
        cards, runs = rejected_round()
        more, extra = rejected_round("b2", 100, SHA2)
        out = entry([*cards, *more], {**runs, **extra}, limit=1)
        self.assertEqual((out["executions"], out["retries"], out["budget_exhausted"]), (2, 1, True))
        ok, why = check_unit_retry_budget(out, 1)
        self.assertFalse(ok)
        self.assertIn("1 of 1 retries used", why)

    def test_a_build_without_a_preceding_rejection_and_the_first_build_spend_nothing(self):
        cards = [card("b1", "build", 0), card("b2", "build", 50), card("b3", "build", 90)]
        runs = {"b1": [run(1, 2, "crashed")], "b2": [run(51, 52, "blocked")], "b3": [run(91, None, None)]}
        self.assertEqual(entry(cards, runs)["retries"], 0)
        cards.insert(1, card("b1-code", "code", 10, parents=["b1"]))
        runs["b1-code"] = [run(11, 15, verdict="reject")]
        self.assertEqual(entry(cards, runs)["retries"], 1)  # b2 follows the rejection; b3 follows nothing

    def test_every_rejecting_lane_of_one_round_charges_one_retry(self):
        cards, runs = rejected_round()
        cards += [card("b1-beh", "behavior", 12, parents=["b1"]), card("b1-sec", "specialist", 13, parents=["b1"],
                                                                          header=SPECIALIST.format(role="required"))]
        runs.update({"b1-beh": [run(13, 16, verdict="reject")], "b1-sec": [specialist(14, 17, "reject")]})
        receipts = [receipt("d1", 9, "fail")]
        cards.append(card("b2", "build", 100))
        self.assertEqual(entry(cards, runs, receipts=receipts)["retries"], 1)


class TestRoundChargeGoverningRejection(unittest.TestCase):
    def _charged(self, cards: list[dict[str, Any]], runs: dict[str, Any], receipts: Any = ()) -> int:
        return int(entry([*cards, card("b2", "build", 100)], runs, receipts=list(receipts))["retries"])

    def test_pass_pending_inconclusive_and_unrecorded_verdicts_never_charge(self):
        cards, runs = rejected_round()
        for latest in (run(11, 15, verdict="pass"), run(11, 15, verdict="inconclusive"), run(11, None, None),
                       run(11, 15, "blocked"), run(11, 15, "crashed")):
            with self.subTest(latest=latest):
                self.assertEqual(self._charged(cards, {**runs, "b1-code": [latest]}), 0)
        for verdict in ("reject", "fail", "block", "changes_requested"):
            with self.subTest(verdict=verdict):
                self.assertEqual(self._charged(cards, {**runs, "b1-code": [run(11, 15, verdict=verdict)]}), 1)

    def test_a_verdict_or_check_recorded_after_the_next_build_never_charges(self):
        cards, runs = rejected_round()
        self.assertEqual(self._charged(cards, {**runs, "b1-code": [run(110, 120, verdict="reject")]}), 0)
        late = [cards[0], card("b1-code", "code", 150, parents=["b1"])]
        self.assertEqual(self._charged(late, runs), 0)

    def test_an_earlier_panel_lane_or_replaced_check_never_governs(self):
        lane = "- Verification panel: `vp_{p}` (rigor=`high`, vendor=`{v}`, model=`m`)\n"
        cards = [card("b1", "build", 0), card("l1", "code", 10, header=lane.format(p="a", v="openai")),
                 card("l2", "code", 11, header=lane.format(p="a", v="anthropic")),
                 card("l3", "code", 20, header=lane.format(p="b", v="openai")),
                 card("l4", "code", 21, header=lane.format(p="b", v="anthropic"))]
        runs = {"b1": [run(1, 2)], "l1": [run(12, 13, verdict="reject")], "l2": [run(12, 13, verdict="pass")],
                "l3": [run(22, 23, verdict="pass")], "l4": [run(22, 23, verdict="pass")]}
        self.assertEqual(self._charged(cards, runs), 0)
        self.assertEqual(self._charged(cards, {**runs, "l4": [run(22, 23, verdict="reject")]}), 1)

    def test_only_a_required_specialists_newest_rejection_governs(self):
        base, built = [card("b1", "build", 0)], {"b1": [run(1, 2, head_sha=SHA1)]}
        for role, want in (("required", 1), ("advisory", 0)):
            with self.subTest(role=role):
                sec = card("s1", "specialist", 10, header=SPECIALIST.format(role=role))
                self.assertEqual(self._charged([*base, sec], {**built, "s1": [specialist(11, 12, "reject")]}), want)
        old, new = (card(i, "specialist", at, header=SPECIALIST.format(role="required")) for i, at in (("s1", 10),
                                                                                                         ("s2", 20)))
        runs = {**built, "s1": [specialist(11, 12, "reject")], "s2": [specialist(21, 22, "pass")]}
        self.assertEqual(self._charged([*base, old, new], runs), 0)

    def test_a_failed_governing_receipt_charges_only_inside_its_rounds_window(self):
        cards, runs = [card("b1", "build", 0)], {"b1": [run(1, 5, head_sha=SHA1)]}
        self.assertEqual(self._charged(cards, runs, [receipt("d1", 9, "fail")]), 1)
        self.assertEqual(self._charged(cards, runs, [receipt("d1", 9, "fail"), receipt("d2", 50, "pass")]), 0)
        for receipts in ([receipt("d1", 9, "pending")], [receipt("d1", 120, "fail")],
                         [receipt("d1", 9, "fail", head=SHA3)], [receipt("d1", 9, "fail", unit="u2")],
                         [{**receipt("d1", 9, "fail"), "workstream": "other"}],
                         [receipt("d1", 9, "fail"), {**receipt("d2", 50, "pending"), "supersedes_id": "d1"}],
                         [{**receipt("d1", 9, "fail"), "ts": None}]):
            with self.subTest(receipts=receipts):
                self.assertEqual(self._charged(cards, runs, receipts), 0)
        public = {"decision_id": "d1", "ts": "1970-01-01T00:00:09+00:00", "head_sha": SHA1, "status": "fail"}
        self.assertEqual(self._charged(cards, runs, [{**public, "unit": "u1"}]), 1)  # a public summary reads the same
        self.assertEqual(self._charged(cards, runs, [public]), 0)  # no Unit scope: only the implicit Unit's

    def test_each_round_charges_only_the_build_that_follows_it(self):
        cards, runs = rejected_round()
        cards += [card("b2", "build", 100), card("b3", "build", 200), card("b4", "build", 300)]
        self.assertEqual(entry(cards, runs)["retries"], 1)


class TestRoundChargeEdges(unittest.TestCase):
    """Boundary evidence of the round charges: the served run and header shapes, live or undated rows."""

    def test_round_checks_keep_the_newest_plain_check_or_the_governing_panel_only(self):
        from factonio.verification import rounds

        lane = {"phase": "verify-code", "panel_id": "vp_a"}
        rnd = [{"id": "b", "phase": "build"}, {"id": "c1", "phase": "verify-code"}, {"id": "c2", "phase": "verify-code"},
               {"id": "x", "phase": "verify-specialist"}]
        self.assertEqual([c["id"] for c in rounds.active_checks(rnd)], ["c2", "x"])
        self.assertEqual(rounds.superseded_ids(rnd), frozenset({"c1"}))
        panel = [*rnd[:2], {"id": "l1", **lane}, {"id": "l2", **lane}]
        self.assertEqual([c["id"] for c in rounds.active_checks(panel)], ["l1", "l2"])
        self.assertEqual(rounds.superseded_ids(panel), frozenset())

    def test_served_heads_headers_and_unfinished_verdict_runs(self):
        cards, runs = [card("b1", "build", 0)], {"b1": [{"started_at": 1, "ended_at": 5, "head_sha": SHA1.upper()}]}
        self.assertEqual(entry([*cards, card("b2", "build", 100)], runs, receipts=[receipt("d1", 9, "fail")])["retries"], 1)
        live = {**receipt("d1", 9, "fail"), "live": True}
        self.assertEqual(entry([*cards, card("b2", "build", 100)], runs, receipts=[live])["retries"], 0)
        cards, runs = rejected_round()
        runs["b1-code"] = [{"started_at": 150, "ended_at": None, "metadata": json.dumps({"verdict": "reject"})}]
        self.assertEqual(entry([*cards, card("b2", "build", 100)], runs)["retries"], 0)  # started after b2: unseen
        runs["b1-code"][0]["started_at"] = 50  # still running when b2 was created: no settled rejection
        self.assertEqual(entry([*cards, card("b2", "build", 100)], runs)["retries"], 0)
        lanes = [card(f"l{n}", "code", 10 + n, header=f"- Verification panel: `vp_a` (rigor=`high`, vendor=`{v}`, model=`m`)")
                 for n, v in enumerate(("openai", "anthropic"))]
        headed = [{**c, "header": c["body"].split("## Unit")[0], "body": "", "unit": "u1"} for c in lanes]
        verdicts = {"l0": [run(11, 12, verdict="reject")], "l1": [run(12, 13, verdict="pass")]}
        for checks in (lanes, headed):  # a memoized header parses like the body it was cut from
            with self.subTest(header="header" in checks[0]):
                self.assertEqual(entry([card("b1", "build", 0), *checks, card("b2", "build", 100)], verdicts)["retries"], 1)
        self.assertEqual(entry([card("b1", "build", 0), {"id": None}, card("b2", "build", 100)], {})["retries"], 0)

    def test_the_next_build_number_follows_only_a_rejected_round(self):
        from factonio.verification.panel import next_retry_number

        cards, runs = rejected_round()
        self.assertEqual(next_retry_number([], {}, (), workstream=WS, unit="u1", at=50), 0)
        self.assertEqual(next_retry_number(cards[:1], runs, (), workstream=WS, unit="u1", at=50), 0)  # no check seen
        self.assertEqual(next_retry_number(cards, runs, (), workstream=WS, unit="u1", at=50), 1)
        self.assertEqual(next_retry_number(cards, runs, (), workstream=WS, unit="u2", at=50), 0)
        passed = {**runs, "b1-code": [run(11, 15, verdict="pass")]}
        self.assertEqual(next_retry_number(cards, passed, (), workstream=WS, unit="u1", at=50), 0)


class TestRoundChargeProperties(unittest.TestCase):
    def test_inserting_any_same_card_runs_never_changes_the_charges(self):
        noise = [run(1, 2, o) for o in ("crashed", "blocked", "review_requested", "changes_requested", "reclaimed",
                                         "rate_limited", "timed_out", "gave_up", None)]
        rng = random.Random(7)
        for seed in range(40):
            rejected = seed % 2 == 0
            cards, runs = rejected_round()
            runs["b1-code"] = [run(11, 15, verdict="reject" if rejected else "pass")]
            cards.append(card("b2", "build", 100, status="running"))
            base = entry(cards, runs)
            noisy = {k: list(v) for k, v in runs.items()}
            noisy["b2"] = []
            for cid in ("b1", "b2"):
                for _ in range(rng.randrange(0, 12)):
                    noisy[cid].insert(rng.randrange(0, len(noisy[cid]) + 1), rng.choice(noise))
            with self.subTest(seed=seed):
                got = entry(cards, noisy)
                self.assertEqual((got["executions"], got["retries"]), (base["executions"], base["retries"]))
                self.assertEqual(got["retries"], int(rejected))  # identical Build counts, the governing result decides

    def test_kpi_and_budget_agree_and_count_zero_retry_units(self):
        cards, runs = rejected_round()
        cards.append(card("b2", "build", 100))
        clean = [card("c1", "build", 5, unit="u2")]
        runs["c1"] = [run(6, 7, "crashed"), run(8, 9)]
        builds = [c for c in cards + clean if "build" in c["title"]]
        self.assertEqual(sorted(unit_executions(builds, runs, (cards + clean, runs, []))), [1, 2])


class TestRoundChargeFreshAllowance(unittest.TestCase):
    def test_a_fresh_allowance_budgets_only_its_stamped_builds_after_the_first(self):
        stamp = ra.retry_decision_stamp_line(DECISION)
        cards, runs = rejected_round()
        more, extra = rejected_round("b2", 100, SHA2)
        runs.update(extra)
        cards += [card("b2", "build", 100, header=stamp), more[1]]
        builds = [c for c in cards if "build" in c["title"]]
        self.assertEqual(ra.parse_retry_decision_stamp(builds[1]["body"]), DECISION)
        self.assertEqual(ra._fresh_budget(builds, (cards, runs, []), 1, DECISION), (True, ""))  # b2: the fresh slot
        third = card("b3", "build", 200, header=stamp)
        ok, why = ra._fresh_budget([*builds, third], ([*cards, third], runs, []), 1, DECISION)
        self.assertEqual((ok, "1 of 1 retries used" in why), (False, True))  # b3 spent the one fresh Retry
        self.assertEqual(ra._fresh_budget([*builds, third], ([*cards, third], runs, []), 2, DECISION), (True, ""))


class TestRoundChargeStoredReaders(unittest.TestCase):
    """The supplied twelve-run history on an isolated board and Decision Trail, read by every stored budget reader:
    admission, the Unit head projection, the watchdog and metrics agree on Round 1 with zero Retries."""

    def test_the_supplied_history_reads_round_one_zero_retries_on_every_surface(self):
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.metrics.kpi import compute_metrics
        from factonio.orchestrator import spawn_build_card
        from factonio.projections.workstreams import load_scope
        from factonio.runtime import watchdog
        from tests._env import isolated_hermes_home
        from tests.test_findings_ledger import REPO, WS as LEDGER_WS, _board, _register, _seed, card as ledger_card

        history = [{"outcome": o, "metadata": None, "ended_at": 101 + i} for i, o in enumerate(
            ["review_requested"] * 4 + ["blocked"] * 3 + ["crashed"] * 4 + ["gave_up"])]
        with isolated_hermes_home() as home:
            _register(home, max_retries=5)
            _seed([ledger_card("t_b1", "build", 0, status="blocked")], {"t_b1": history})
            with connect_closing(db_path=_board()) as conn:
                rows = conn.execute("SELECT id, title, body, status, skills, tenant AS workstream FROM tasks").fetchall()
                self.assertEqual(watchdog._blocked_unit_retries(_board(), conn, list(rows), "factonio", 3), {"t_b1": (0, 5)})
            self.assertIsNone(watchdog._retry_cap_reason(12, (0, 5), 5))  # the failure counter alone never exhausts
            [(detail, _attention)] = load_scope(only=LEDGER_WS).views
            [unit] = detail["units"]
            self.assertEqual(((unit.get("retry_summary") or {}).get("used"), (unit.get("retry_summary") or {}).get(
                "limit")), (0, 5))
            rework = compute_metrics(_board(), range_key="30d", workstream=LEDGER_WS, now=200)["rework"]
            self.assertEqual(rework["avg_retries_per_unit"], 0)
            built = spawn_build_card(REPO, LEDGER_WS, "Again", "Fix", unit="u1")  # base refused: 11 of 5 retries
            self.assertTrue(built["task_id"])


    def test_a_rejected_round_charges_one_retry_on_the_card_page_metrics_and_insights(self):
        from factonio import metrics
        from tests._env import isolated_hermes_home
        from tests.test_watchdog_metrics_api import _seed_unit_cards

        now = time.time()
        with isolated_hermes_home(stores=True) as home:
            db = home / "kanban.db"
            _seed_unit_cards(db, [
                {"id": "t_a1", "unit": "auth", "runs": [{}, {}, {}], "created": now - 9000},
                seeded_reject("t_av", now - 8000, unit="auth"),
                {"id": "t_a2", "unit": "auth", "runs": [{}, {}], "created": now - 3000},
                {"id": "t_a3", "unit": "auth", "status": "ready", "created": now - 2000},  # no rejection since t_a2
            ], now)
            unit = metrics.thread_cards(db, workstream="ws-u")["workstreams"]["ws-u"]["units"]["auth"]
            self.assertEqual((unit["run_count"], unit["executions"], unit["retries"]), (5, 2, 1))
            rework = metrics.compute_metrics(db, range_key="all", now=now)["rework"]
            self.assertEqual((rework["total_retries"], rework["units_with_retries"], rework["avg_executions_per_unit"]),
                             (1, 1, 2.0))


if __name__ == "__main__":
    unittest.main()
