"""`summarize_unit_retries` charges Build Cards, never runs: the first Build of a Unit is free and a later one is free
only after a Verify pass of the Build Card before it, unless it was requested for selected findings. A charge is never
refunded."""

from __future__ import annotations

import json
import sys
import unittest
from typing import Any, Optional

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification.panel import check_unit_retry_budget, summarize_unit_retries  # noqa: E402
from factonio.verification.panel_parts.stamps import specialist_stamp_line  # noqa: E402
from factonio.verification.review_correction import selected_findings_stamp  # noqa: E402

CRASH = {"outcome": "crashed", "error": "pid 9 exited with code 1"}
# One Build Card: 4 review handoffs, 3 owner waits, 4 worker crashes, then the current run.
TWELVE_RUNS: list[dict[str, Any]] = [
    {"outcome": "review_requested"}, CRASH, {"outcome": "blocked"}, {"outcome": "changes_requested"}, CRASH,
    {"outcome": "review_requested"}, {"outcome": "blocked"}, CRASH, {"outcome": "changes_requested"},
    {"outcome": "blocked"}, CRASH, {"outcome": None},
]


def _card(cid: str, phase: str = "build", *, status: str = "done", unit: Optional[str] = "u", workstream: str = "ws",
          stamp: str = "") -> dict[str, Any]:
    return {"id": cid, "title": f"[{phase}] {cid}", "status": status, "workstream": workstream,
            "skills": [f"factonio:{phase}"], "body": (f"- Unit: `{unit}`\n" if unit else "") + stamp}


def _said(verdict: str) -> list[dict[str, Any]]:
    return [{"outcome": "completed", "metadata": json.dumps({"verdict": verdict})}]


def _panel(vendor: str, panel: str = "vp_1") -> str:
    return f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`{vendor}/m`)\n"


def _retries(tasks: list[dict[str, Any]], runs: dict[str, Any], **kw: Any) -> int:
    unit = kw.pop("unit", "u")
    return summarize_unit_retries(tasks, runs, max_retries=5, **kw)["by_unit"][unit]["retries"]


class TestRoundCharge(unittest.TestCase):
    def _after(self, *checks: tuple[dict[str, Any], Any]) -> int:
        """Retries once a second Build Card follows a much-restarted one and ``checks`` (Verify Cards and their runs)."""
        tasks = [_card("b1"), *(card for card, _ in checks), _card("b2", status="ready")]
        return _retries(tasks, {"b1": TWELVE_RUNS, **{card["id"]: runs for card, runs in checks}})

    def test_round_charge_twelve_runs_of_one_build_spend_nothing(self):
        for limit in (1, 5):
            entry = summarize_unit_retries([_card("b1", status="running")], {"b1": TWELVE_RUNS},
                                           max_retries=limit)["by_unit"]["u"]
            self.assertEqual((entry["run_count"], entry["card_count"], entry["executions"], entry["retries"]),
                             (12, 1, 1, 0))
            self.assertEqual((entry["retries_remaining"], entry["budget_exhausted"]), (limit, False))
            self.assertEqual(check_unit_retry_budget(entry, limit), (True, ""))

    def test_round_charge_twelve_runs_admit_the_next_build_on_a_real_board(self):
        from factonio.orchestrator import spawn_build_card
        from tests.test_glossary_read_compat import insert_task_runs
        from tests.test_orchestrator_unit_guards import REPO, UNIT_STAMP, WS, _board, _register, _seed

        with isolated_hermes_home(stores=True) as home:
            _register(home, max_retries=1)
            _seed([("t_b1", "[build] A", WS, "blocked", None)], body=UNIT_STAMP)
            insert_task_runs(_board(), "t_b1", TWELVE_RUNS)
            self.assertTrue(spawn_build_card(REPO, WS, "A repair", "Fix A", unit="api-guards")["task_id"])
            with self.assertRaisesRegex(ValueError, "1 of 1 retries used"):
                spawn_build_card(REPO, WS, "A third", "Fix A", unit="api-guards")

    def test_round_charge_rejection_charges_the_next_build_once(self):
        code, behavior = _card("c", "verify-code"), _card("v", "verify-behavior")
        self.assertEqual(self._after((code, _said("reject"))), 1)
        self.assertEqual(self._after((code, _said("reject")), (behavior, _said("reject"))), 1)
        self.assertEqual(self._after((code, _said("pass")), (behavior, _said("fail"))), 1)
        self.assertEqual(self._after((code, [{"outcome": "changes_requested"}])), 1)
        # Neither a later pass in the round nor a later crash of the rejecting Card hides the rejection.
        self.assertEqual(self._after((code, _said("reject")), (_card("c2", "verify-code"), _said("pass"))), 1)
        self.assertEqual(self._after((code, [*_said("reject"), CRASH]), (behavior, _said("pass"))), 1)
        # Nor does a later pass of the same Card, and a rejection by outcome alone counts beside an explicit pass.
        self.assertEqual(self._after((code, [*_said("reject"), *_said("pass")])), 1)
        self.assertEqual(self._after((code, [*_said("pass"), {"outcome": "changes_requested"}])), 1)
        self.assertEqual(self._after((code, [*_said("pass"), *_said("inconclusive")])), 1)
        # The rejection alone, before any next Build Card, spends nothing.
        self.assertEqual(_retries([_card("b1"), code], {"b1": [{}], "c": _said("reject")}), 0)

    def test_round_charge_pass_makes_the_next_build_free(self):
        code, behavior = _card("c", "verify-code"), _card("v", "verify-behavior", status="archived")
        self.assertEqual(self._after((code, _said("pass"))), 0)
        self.assertEqual(self._after((code, _said("pass")), (behavior, _said("pass"))), 0)
        self.assertEqual(self._after((code, [{"metadata": {"verdict": "pass"}}, None, CRASH])), 0)
        self.assertEqual(self._after((code, _said("inconclusive")), (_card("c2", "verify-code"), _said("pass"))), 0)
        self.assertEqual(self._after((_card("x", "verify-code", status="cancelled"), []), (code, _said("pass"))), 0)
        # A Card that runs again keeps its last completed Verdict.
        self.assertEqual(self._after((_card("c", "verify-code", status="running"), [*_said("pass"), {"outcome": None}])), 0)

    def test_round_charge_no_visible_pass_charges_the_next_build(self):
        code, behavior = _card("c", "verify-code"), _card("v", "verify-behavior")
        self.assertEqual(self._after(), 1)  # failed Mechanical Verification: no Verify Cards
        self.assertEqual(self._after((code, _said("inconclusive"))), 1)
        self.assertEqual(self._after((code, _said("pass")), (behavior, _said("inconclusive"))), 1)
        self.assertEqual(self._after((code, [{"outcome": "completed"}])), 1)  # done without a Verdict
        self.assertEqual(self._after((code, "oops")), 1)
        self.assertEqual(self._after((_card("c", "verify-code", status="running"), [{"outcome": None}])), 1)
        self.assertEqual(self._after((_card("c", "verify-code", status="cancelled"), _said("pass"))), 1)
        self.assertEqual(self._after((_card("d", "define"), _said("pass"))), 1)

    def test_round_charge_is_never_refunded_by_a_later_pass(self):
        build, check = {**_card("b1"), "created_at": 1}, {**_card("c", "verify-code"), "created_at": 2}
        queued = {**_card("b2", status="ready"), "created_at": 4}
        late_pass = {**_said("pass")[0], "ended_at": 5}
        for first in ("reject", "inconclusive", None):
            earlier = [{**_said(first)[0], "ended_at": 3}] if first else []
            other = {**_card("c2", "verify-code"), "created_at": 5}
            for label, tasks, runs in (
                ("reserved", [build, check, queued], {"c": earlier}),
                ("same Card", [build, check, queued], {"c": [*earlier, late_pass]}),
                ("another Card", [build, check, queued, other], {"c": earlier, "c2": [late_pass]}),
            ):
                with self.subTest(first=first, later_pass=label):
                    out = summarize_unit_retries(tasks, {"b1": [{}], **runs}, max_retries=1)
                    entry = out["by_unit"]["u"]
                    self.assertEqual((entry["retries"], entry["budget_exhausted"], out["by_card"]["b2"]), (1, True, 1))
                    self.assertFalse(check_unit_retry_budget(entry, 1)[0])
        # A pass recorded by the time the next Build Card is created keeps it free, also after an inconclusive run.
        for ended in (3, 4):
            passed = [{**_said("inconclusive")[0], "ended_at": 3}, {**_said("pass")[0], "ended_at": ended}]
            self.assertEqual(_retries([build, check, queued], {"c": passed}), 0)

    def test_round_charge_survives_a_reopened_verify_card_on_a_real_board(self):
        import importlib.util
        from pathlib import Path

        import hermes_cli
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from tests.test_watchdog_metrics_api import _api, _seed_unit_cards

        source = Path(hermes_cli.__file__).parents[1] / "plugins" / "kanban" / "dashboard" / "plugin_api.py"
        spec = importlib.util.spec_from_file_location("round_charge_kanban_api", source)
        assert spec is not None and spec.loader is not None
        kanban = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = kanban  # its request models resolve by module name
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(kanban)
        app = FastAPI()
        app.include_router(kanban.router)

        for verdict, charge in (("pass", 0), ("reject", 1)):
            with self.subTest(verdict=verdict), isolated_hermes_home(stores=True) as home:
                db, now = home / "kanban.db", 1_700_000_000
                _seed_unit_cards(db, [
                    {"id": "t_b1", "unit": "u", "runs": [{}]},
                    {"id": "t_c1", "unit": "u", "skills": json.dumps(["factonio:verify-code"]),
                     "runs": [{"verdict": verdict}]},
                    {"id": "t_b2", "unit": "u", "status": "ready", "created": now},
                ], now)

                def charges() -> tuple[int, int]:
                    body = _api().get("/api/plugins/factonio/cards?workstream=ws-u").json()
                    return (next(c["retries"] for c in body["cards"] if c["id"] == "t_b2"),
                            body["workstreams"]["ws-u"]["units"]["u"]["retries"])

                self.assertEqual(charges(), (charge, charge), "queued")
                reopened = TestClient(app).patch("/tasks/t_c1", json={"status": "ready"})
                self.assertEqual((reopened.status_code, reopened.json()["task"]["status"]), (200, "ready"))
                self.assertEqual(charges(), (charge, charge), "reopened")
                with connect_closing(db_path=db) as conn:
                    self.assertIsNotNone(kb.claim_task(conn, "t_c1"))
                self.assertEqual(charges(), (charge, charge), "running again")
                with connect_closing(db_path=db) as conn:
                    self.assertTrue(kb.complete_task(conn, "t_c1", summary="ok", metadata={"verdict": "pass"}))
                self.assertEqual(charges(), (charge, charge), "passed again")

    def test_round_charge_cards_api_agrees_with_the_unit(self):
        from tests.test_watchdog_metrics_api import _api, _seed_unit_cards

        for verdict, charge in (("reject", 1), ("inconclusive", 1), ("pass", 0)):
            with self.subTest(verdict=verdict), isolated_hermes_home(stores=True) as home:
                _seed_unit_cards(home / "kanban.db", [
                    {"id": "t_b1", "unit": "u", "runs": [{}, {}, {}]},
                    {"id": "t_c1", "unit": "u", "skills": json.dumps(["factonio:verify-code"]),
                     "runs": [{"verdict": verdict}]},
                    {"id": "t_b2", "unit": "u", "status": "running", "created": 1_700_000_000, "runs": [{}, {}]},
                ], 1_700_000_000)
                client = _api()
                # A clipped page still charges from the complete Workstream.
                for query, ids in (("", {"t_b1", "t_c1", "t_b2"}), ("&limit=1", {"t_b2"})):
                    body = client.get(f"/api/plugins/factonio/cards?workstream=ws-u{query}").json()
                    self.assertEqual({c["id"]: c["retries"] for c in body["cards"]},
                                     {cid: charge if cid == "t_b2" else 0 for cid in ids})
                    self.assertEqual(body["workstreams"]["ws-u"]["units"]["u"]["retries"], charge)

    def test_round_charge_by_card_is_each_cards_own_charge(self):
        tasks = [_card("b1"), _card("c1", "verify-code"), _card("b2"), _card("c2", "verify-code"), _card("b3"),
                 _card("o1", unit="other"), _card("legacy", unit=None), _card("b4", status="ready")]
        out = summarize_unit_retries(tasks, {"b1": TWELVE_RUNS, "c1": _said("reject") * 2, "b2": TWELVE_RUNS,
                                             "c2": _said("pass"), "legacy": [CRASH, CRASH]}, max_retries=5)
        self.assertEqual(out["by_card"], {"b1": 0, "c1": 0, "b2": 1, "c2": 0, "b3": 0, "o1": 0, "legacy": 0, "b4": 1})
        for entry in out["by_unit"].values():
            self.assertEqual(sum(out["by_card"][cid] for cid in entry["card_ids"]), entry["retries"])

    def test_round_charge_never_run_cancelled_build_is_not_counted(self):
        cancelled = _card("x", status="cancelled")
        passed = {"b1": [{}], "c": _said("pass")}
        self.assertEqual(_retries([_card("b1"), cancelled], {"b1": [{}]}), 0)
        self.assertEqual(_retries([cancelled, _card("b1")], {"b1": [{}]}), 0)
        # It neither spends the round nor hides the Verify result of the Build Card before it.
        self.assertEqual(_retries([_card("b1"), cancelled, _card("c", "verify-code"), _card("b2")], passed), 0)
        self.assertEqual(_retries([_card("b1"), _card("c", "verify-code"), cancelled, _card("b2")], passed), 0)
        self.assertEqual(_retries([_card("b1"), cancelled], {"b1": [{}], "x": [CRASH]}), 1)  # it ran: counted

    def test_round_charge_a_selected_retry_is_charged_once_whatever_the_round_said(self):
        one, many = selected_findings_stamp(["t_c#1"]), selected_findings_stamp(["t_c#1", "t_c#2", "t_s#1"])
        for verdict, stamp, expected in (
            ("pass", one, 1), ("pass", many, 1), ("reject", many, 1), ("inconclusive", one, 1), ("pass", "", 0),
            ("pass", f"\n## Unit\n{one}", 0), ("pass", "- Selected findings: `nope`\n", 0), ("pass", one + many, 0),
        ):
            with self.subTest(verdict=verdict, stamp=stamp):
                tasks = [_card("b1", stamp=one), _card("c", "verify-code"), _card("b2", stamp=stamp)]
                out = summarize_unit_retries(tasks, {"c": _said(verdict), "b2": TWELVE_RUNS}, max_retries=1)
                self.assertEqual(out["by_card"], {"b1": 0, "c": 0, "b2": expected})
                self.assertEqual((out["by_unit"]["u"]["retries"], out["by_unit"]["u"]["budget_exhausted"]),
                                 (expected, expected == 1))
        never_ran = _card("b2", status="cancelled", stamp=one)
        self.assertEqual(_retries([_card("b1"), _card("c", "verify-code"), never_ran], {"c": _said("pass")}), 0)

    def test_round_charge_each_build_reads_only_the_build_before_it(self):
        tasks = [_card("b1"), _card("c1", "verify-code"), _card("b2"), _card("c2", "verify-code"), _card("b3"),
                 _card("b4")]
        for first, second, expected in (("reject", "pass", 2), ("pass", "reject", 2), ("pass", "pass", 1),
                                        ("reject", "reject", 3)):
            with self.subTest(first=first, second=second):
                self.assertEqual(_retries(tasks, {"c1": _said(first), "c2": _said(second)}), expected)

    def test_round_charge_verify_of_another_unit_or_workstream_is_not_this_units(self):
        others = [_card("c", "verify-code", unit="other"), _card("c", "verify-code", workstream="ws2"),
                  _card("c", "verify-code", unit=None)]
        for other in others:
            with self.subTest(other=other):
                self.assertEqual(self._after((other, _said("pass"))), 1)
                own = _card("own", "verify-code")
                self.assertEqual(self._after((own, _said("pass")), (other, _said("reject"))), 0)

    def test_round_charge_implicit_unit_reads_its_own_verify_cards(self):
        tasks = [_card("b1", unit=None), _card("c", "verify-code", unit=None), _card("b2", unit=None)]
        for verdict, expected in (("pass", 0), ("reject", 1)):
            self.assertEqual(_retries(tasks, {"c": _said(verdict)}, implicit_unit=True, unit=None), expected)

    def test_round_charge_panel_needs_every_vendor_lane(self):
        first = _card("a", "verify-code", stamp=_panel("openai"))
        second = _card("g", "verify-code", stamp=_panel("google"))
        again = _card("g2", "verify-code", stamp=_panel("google", "vp_2"))
        self.assertEqual(self._after((first, _said("pass")), (second, _said("pass"))), 0)
        self.assertEqual(self._after((first, _said("pass")), (second, _said("reject"))), 1)
        self.assertEqual(self._after((second, _said("inconclusive")), (first, _said("pass"))), 1)
        self.assertEqual(self._after((second, _said("inconclusive")), (first, _said("pass")), (again, _said("pass"))), 0)

    def test_round_charge_only_a_required_specialist_rejection_counts(self):
        code = (_card("c", "verify-code"), _said("pass"))
        for role, verdict, expected in (("required", "reject", 1), ("advisory", "reject", 0), ("required", "pass", 0)):
            with self.subTest(role=role, verdict=verdict):
                stamp = specialist_stamp_line("security", role, None, "a" * 64) + "\n"
                self.assertEqual(self._after(code, (_card("s", "verify-specialist", stamp=stamp), _said(verdict))),
                                 expected)
        required = _card("s", "verify-specialist", stamp=specialist_stamp_line("security", "required", None, "a" * 64))
        self.assertEqual(self._after((required, _said("pass"))), 1)  # a specialist pass alone is no Verify pass


if __name__ == "__main__":
    unittest.main()
