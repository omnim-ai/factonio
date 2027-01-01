"""`build_history` charges Build Cards, never runs: the first Build of a Unit is free and a later one is free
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

from factonio.verification.panel import BuildCharge, check_unit_retry_budget  # noqa: E402
from tests._repo_fixtures import build_history  # noqa: E402
from factonio.verification.panel_parts.stamps import specialist_stamp_line  # noqa: E402
from factonio.verification.retry_charges import RetryRecords  # noqa: E402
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
    reviewer = ("security", "required" if "`required`" in stamp else "advisory")
    return {"id": cid, "title": f"[{phase}] {cid}", "status": status, "workstream": workstream,
            **({"reviewer": reviewer, "pending_pair": True} if phase == "verify-specialist" else {}),
            "skills": [f"factonio:{phase}"], "body": (f"- Unit: `{unit}`\n" if unit else "") + stamp}


def _said(verdict: str) -> list[dict[str, Any]]:
    meta = {"verdict": verdict, "findings": ["Review failed."]} if verdict == "reject" else {"verdict": verdict}
    return [{"outcome": "completed", "metadata": json.dumps(meta)}]


def _panel(vendor: str, panel: str = "vp_1") -> str:
    return f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`{vendor}/m`)\n"


def _retries(tasks: list[dict[str, Any]], runs: dict[str, Any], **kw: Any) -> int:
    unit = kw.pop("unit", "u")
    return build_history(tasks, runs, max_retries=5, **kw)["by_unit"][unit]["retries"]


class TestRoundCharge(unittest.TestCase):
    def _after(self, *checks: tuple[dict[str, Any], Any]) -> int:
        """Retries once a second Build Card follows a much-restarted one and ``checks`` (Verify Cards and their runs)."""
        tasks = [_card("b1"), *(card for card, _ in checks), _card("b2", status="ready")]
        return _retries(tasks, {"b1": TWELVE_RUNS, **{card["id"]: runs for card, runs in checks}})

    def test_round_charge_twelve_runs_of_one_build_spend_nothing(self):
        for limit in (1, 5):
            entry = build_history([_card("b1", status="running")], {"b1": TWELVE_RUNS},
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

    def test_a_failed_start_leaves_a_required_review_unanswered_even_without_a_card(self):
        for role, charge in (("required", 1), ("advisory", 0)):
            with self.subTest(role):
                reviewer = dict(id="security", role=role, name="Security", brief_sha256="a" * 64, model={},
                                model_selection="inherit", card_id=None, start_error="not started")
                roster = dict(schema_version=1, policy_revision="a" * 64, base_branch="main", reviewers=[reviewer])
                review = dict(cards=dict(code="c", behavior="v"), head="a" * 40, build="b1", unit="u", change=7,
                              verdicts=dict(code="pass", behavior="pass"), specialists=roster)
                self.assertEqual(_retries([_card("b1"), dict(_card("b2"), review_start=review)], {}), charge)

    def test_round_charge_rejection_charges_the_next_build_once(self):
        code, behavior = _card("c", "verify-code"), _card("v", "verify-behavior")
        self.assertEqual(self._after((code, _said("reject"))), 1)
        self.assertEqual(self._after((code, _said("reject")), (behavior, _said("reject"))), 1)
        self.assertEqual(self._after((code, _said("pass")), (behavior, _said("fail"))), 1)
        self.assertEqual(self._after((code, [{"outcome": "changes_requested"}])), 1)
        # Neither a later pass in the round nor a later crash of the rejecting Card hides the rejection.
        self.assertEqual(self._after((code, _said("reject")), (_card("c2", "verify-code"), _said("pass"))), 1)
        self.assertEqual(self._after((code, [*_said("reject"), CRASH]), (behavior, _said("pass"))), 1)
        # Later board runs cannot replace a handed-over verdict, in either direction.
        self.assertEqual(self._after((code, [*_said("reject"), *_said("pass")])), 1)
        self.assertEqual(self._after((code, [*_said("pass"), {"outcome": "changes_requested"}])), 0)
        self.assertEqual(self._after((code, [*_said("pass"), *_said("inconclusive")])), 0)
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
        reopened = dict(_card("c", "verify-code", status="running"), reported=True)
        self.assertEqual(self._after((reopened, [*_said("pass"), {"outcome": None}])), 0)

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
                    out = build_history(tasks, {"b1": [{}], **runs}, max_retries=1)
                    entry = out["by_unit"]["u"]
                    self.assertEqual((entry["retries"], entry["budget_exhausted"], out["by_card"]["b2"]), (1, True, 1))
                    self.assertFalse(check_unit_retry_budget(entry, 1)[0])
        # A pass handed over by the time the next Build starts keeps it free. A Card hands over once: a second run changes nothing.
        for ended in (3, 4):
            passed = {**_said("pass")[0], "ended_at": ended}
            self.assertEqual(_retries([build, check, queued], {"c": [passed]}), 0)
            self.assertEqual(_retries([build, check, queued], {"c": [{**_said("inconclusive")[0], "ended_at": 3}, passed]}), 1)

    def test_round_charge_survives_a_reopened_verify_card_on_a_real_board(self):
        import importlib.util
        from pathlib import Path

        import hermes_cli
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from tests.test_watchdog_metrics_api import _cards, _seed_unit_cards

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
                    body = _cards(workstream="ws-u")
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
        from tests.test_watchdog_metrics_api import _cards, _seed_unit_cards

        for verdict, charge in (("reject", 1), ("inconclusive", 1), ("pass", 0)):
            with self.subTest(verdict=verdict), isolated_hermes_home(stores=True) as home:
                _seed_unit_cards(home / "kanban.db", [
                    {"id": "t_b1", "unit": "u", "runs": [{}, {}, {}]},
                    {"id": "t_c1", "unit": "u", "skills": json.dumps(["factonio:verify-code"]),
                     "runs": [{"verdict": verdict}]},
                    {"id": "t_h1", "unit": "u", "skills": json.dumps(["factonio:verify-behavior"]),
                     "runs": [{"verdict": "pass"}]},
                    {"id": "t_b2", "unit": "u", "status": "running", "created": 1_700_000_000, "runs": [{}, {}]},
                ], 1_700_000_000)
                # A clipped page still charges from the complete Workstream.
                for limit, ids in ((None, {"t_b1", "t_c1", "t_h1", "t_b2"}), (1, {"t_b2"})):
                    body = _cards(workstream="ws-u", limit=limit)
                    self.assertEqual({c["id"]: c["retries"] for c in body["cards"]},
                                     {cid: charge if cid == "t_b2" else 0 for cid in ids})
                    self.assertEqual(body["workstreams"]["ws-u"]["units"]["u"]["retries"], charge)

    def test_round_charge_by_card_is_each_cards_own_charge(self):
        tasks = [_card("b1"), _card("c1", "verify-code"), _card("b2"), _card("c2", "verify-code"), _card("b3"),
                 _card("o1", unit="other"), _card("legacy", unit=None), _card("b4", status="ready")]
        out = build_history(tasks, {"b1": TWELVE_RUNS, "c1": _said("reject") * 2, "b2": TWELVE_RUNS,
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
                out = build_history(tasks, {"c": _said(verdict), "b2": TWELVE_RUNS}, max_retries=1)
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
        peer = _card("a2", "verify-code", stamp=_panel("openai", "vp_2"))
        earlier = ((second, _said("inconclusive")), (first, _said("pass")))
        self.assertEqual(self._after(*earlier, (again, _said("pass")), (peer, [])), 1)
        self.assertEqual(self._after(*earlier, (again, _said("pass")), (peer, _said("pass"))), 0)

    def test_round_charge_only_a_required_specialist_rejection_counts(self):
        code = (_card("c", "verify-code"), _said("pass"))
        for role, verdict, expected in (("required", "reject", 1), ("advisory", "reject", 0), ("required", "pass", 0)):
            with self.subTest(role=role, verdict=verdict):
                stamp = specialist_stamp_line("security", role, None, "a" * 64) + "\n"
                self.assertEqual(self._after(code, (_card("s", "verify-specialist", stamp=stamp), _said(verdict))),
                                 expected)
        required = _card("s", "verify-specialist", stamp=specialist_stamp_line("security", "required", None, "a" * 64))
        self.assertEqual(self._after((required, _said("pass"))), 1)  # a specialist pass alone is no Verify pass
        self.assertEqual(self._after((code[0], _said("reject")), (required, _said("reject"))), 1,
                         "Code and a required specialist rejected the same round: one Retry")


class TestRoundReason(unittest.TestCase):
    """The reason and the Verify Cards behind each charge, pinned apart from the charge itself."""

    def _decided(self, *checks: tuple[dict[str, Any], Any], stamp: str = "", at: Any = None) -> BuildCharge:
        """The decision on the second of two Build Cards, after ``checks``. Asking for it changes no total."""
        tasks = [_card("b1", stamp=stamp), *(card for card, _ in checks), {**_card("b2", stamp=stamp), "created_at": at}]
        runs = {"b1": TWELVE_RUNS, **{card["id"]: listed for card, listed in checks}}
        charges: dict[str, BuildCharge] = {}
        out = build_history(tasks, runs, max_retries=5, charges=charges)
        self.assertEqual(out, build_history(tasks, runs, max_retries=5))
        self.assertEqual(charges["b1"], ("first_build", ()), "the first Build wins over any stamp")
        self.assertEqual({cid: c.retries for cid, c in charges.items()}, {cid: out["by_card"][cid] for cid in ("b1", "b2")})
        return charges["b2"]

    def test_a_merge_only_build_in_between_does_not_hide_a_rejection_that_was_known(self):
        """R9: what was handed over before the repair started counts. What comes after it changes nothing."""
        for newer_pass in (False, True):
            for ended, want in ((4, "rejected"), (7, "rejected"), (12, "round_passed" if newer_pass else "no_pass")):
                with self.subTest(newer_pass=newer_pass, ended=ended):
                    tasks = [{**_card("b1"), "created_at": 1}, {**_card("c", "verify-code"), "created_at": 2}]
                    runs = {"b1": TWELVE_RUNS, "c": [{**_said("reject")[0], "ended_at": ended}]}
                    if newer_pass:
                        tasks.append({**_card("c2", "verify-code"), "created_at": 3})
                        runs["c2"] = [{**_said("pass")[0], "ended_at": 4}]
                    tasks += [{**_card("m"), "created_at": 5}, {**_card("b2"), "created_at": 9}]
                    charges: dict[str, BuildCharge] = {}
                    build_history(tasks, runs, max_retries=5, charges=charges, records=RetryRecords(merge_only=frozenset({"m"})))
                    self.assertEqual(charges["b2"].reason, want)

    def test_round_charge_names_the_reason_and_the_cards_that_decided_it(self):
        code, behavior, again = _card("c", "verify-code"), _card("v", "verify-behavior"), _card("c2", "verify-code")
        openai, google = (_card(v, "verify-code", stamp=_panel(v)) for v in ("openai", "google"))
        google2 = _card("google2", "verify-code", stamp=_panel("google", "vp_2"))
        required, advisory = (_card(role, "verify-specialist", stamp=specialist_stamp_line("security", role, None, "a" * 64))
                              for role in ("required", "advisory"))
        yes, no, unsure = _said("pass"), _said("reject"), _said("inconclusive")
        for name, checks, want in (
            ("no Verify Cards", (), ("no_pass", ())),
            ("a rejection beside passes", ((openai, yes), (google, no), (behavior, yes)), ("rejected", ("google",))),
            ("a rejection a newer Card of its lane passed", ((code, no), (again, yes)), ("rejected", ("c",))),
            ("a rejection its own Card passed", ((code, [*no, *yes]), (behavior, yes)), ("rejected", ("c",))),
            ("every lane passed", ((behavior, yes), (code, yes)), ("round_passed", ("c", "v"))),
            ("only the newest round controls", ((code, unsure), (again, yes), (behavior, yes)),
             ("round_passed", ("c2", "v"))),
            ("one lane did not pass", ((code, yes), (behavior, unsure)), ("no_pass", ("v",))),
            ("no lane passed", ((code, []), (behavior, unsure)), ("no_pass", ("c", "v"))),
            ("one vendor did not pass", ((google, unsure), (openai, yes)), ("no_pass", ("google",))),
            ("each vendor passed in the newest panel", ((google, unsure), (openai, yes), (google2, yes),
              (_card("openai2", "verify-code", stamp=_panel("openai", "vp_2")), yes)),
             ("round_passed", ("google2", "google2_behavior", "openai2"))),
            ("a cancelled Card is no lane", (({**code, "status": "cancelled"}, yes),), ("no_pass", ())),
            ("a required specialist rejected", ((code, yes), (required, no)), ("rejected", ("required",))),
            ("an advisory one does not count", ((code, yes), (behavior, yes), (advisory, no)), ("round_passed", ("c", "v"))),
            ("a specialist is no regular lane", ((required, yes),), ("no_pass", ("required_behavior", "required_code"))),
            ("required check unfinished", ((code, yes), (required, [])), ("no_pass", ("required",))),
            ("required check inconclusive", ((code, yes), (required, unsure)), ("no_pass", ("required",))),
        ):
            with self.subTest(name):
                self.assertEqual(self._decided(*checks), want)

    def test_round_charge_reason_goes_by_what_was_handed_over_before_the_build_started(self):
        """R9: a result that arrives late changes no charge, in either direction."""
        code = _card("c", "verify-code")
        for verdict, ended, want in (("pass", 4, "round_passed"), ("pass", 5, "no_pass"), ("reject", 4, "rejected"),
                                     ("reject", 5, "no_pass")):
            with self.subTest(verdict=verdict, ended=ended):
                reason, decided = self._decided((code, [{**_said(verdict)[0], "ended_at": ended}]), at=4)
                self.assertEqual((reason, decided[0]), (want, "c"))

    def test_round_charge_selected_findings_win_over_the_round_and_need_no_check(self):
        for verdict in ("pass", "reject"):
            for ids in (["t_c#1"], ["t_c#1", "t_c#2"]):
                with self.subTest(verdict=verdict, ids=ids):
                    self.assertEqual(self._decided((_card("c", "verify-code"), _said(verdict)),
                                                   stamp=selected_findings_stamp(ids)), ("selected_findings", ()))


class TestStatusExplanation(unittest.TestCase):
    """`factonio status --workstream W --json` over a real board and Trail."""

    CODE = {"skills": json.dumps(["factonio:verify-code"])}
    B1, C1, B2, B3 = "t_10000001", "t_10000002", "t_10000003", "t_10000004"

    def _seed(self, home: Any, *more: dict[str, Any]) -> None:
        from tests.test_watchdog_metrics_api import _seed_unit_cards

        _seed_unit_cards(home / "kanban.db", [
            {"id": self.B1, "unit": "demo", "status": "archived", "runs": [{"note": "PRIVATE"}, {}, {}]},
            {"id": self.C1, "unit": "demo", "runs": [{"verdict": "reject", "findings": ["PRIVATE"]}], **self.CODE},
            # _seed_unit_cards ends the check runs at now - 3900. Admit the retries after those reports.
            {"id": self.B2, "unit": "demo", "title": "[build] PRIVATE", "runs": [{}, {}], "created": 1_699_996_100},
            {"id": self.B3, "unit": "demo", "status": "ready", "created": 1_699_996_100},
            {"id": "t_1000000a", "unit": "demo", "status": "cancelled"},
            {"id": "t_1000000b", "body": "unstamped\n", "runs": [{}]},
            {"id": "t_1000000c", "unit": "demo", "workstream": "ws-other", "runs": [{}]}, *more], 1_700_000_000)

    def _status(self, *args: str) -> dict[str, Any]:
        from tests._repo_fixtures import _cli

        code, out, err = _cli()("status", *args, "--json")
        self.assertEqual(code, 0, err)
        return json.loads(out)["workstreams"]

    @staticmethod
    def _build(cid: Optional[str], reason: str, runs: int, *checks: str, state: str = "charged") -> dict[str, Any]:
        return {"state": state, "reason": reason, "card_id": cid, "decision_id": None, "run_count": runs,
                "check_ids": list(checks)}

    def test_round_charge_status_explains_only_the_selected_workstream(self):
        with isolated_hermes_home(stores=True) as home:
            self._seed(home)
            entry = self._status("--workstream", "ws-u")["ws-u"]
            told = entry.pop("retry_explanation")
            self.assertEqual(told, {"state": "known", "reason": None, "units": {"demo": [
                self._build(self.B1, "first_build", 3, state="exempt"), self._build(self.B2, "rejected", 2, self.C1),
                self._build(self.B3, "no_pass", 0)]}})
            self.assertNotIn("PRIVATE", json.dumps(told))
            unit, rows = entry["units"]["demo"], told["units"]["demo"]
            self.assertEqual((unit["retries"], unit["card_ids"], unit["run_count"], unit["executions"]),
                             (2, [r["card_id"] for r in rows], sum(r["run_count"] for r in rows), 3))
            bulk = self._status()
            self.assertEqual(set(bulk), {"ws-u", "ws-other"})
            self.assertFalse([w for w, e in bulk.items() if "retry_explanation" in e])
            self.assertEqual(bulk["ws-u"], entry, "the other fields are the unfiltered ones")
            self.assertEqual(self._status("--workstream", "ws-u")["ws-u"]["retry_explanation"], told)

    def test_round_charge_status_reads_the_trail_records_once_for_every_view(self):
        from unittest import mock

        from factonio.metrics import cards
        from factonio.orchestrator import workstream_status
        row = {"id": "d_0123456789ab", "workstream": "ws-u", "card_id": self.B1, "evidence": {"round": {"unit": "demo"}}}
        with isolated_hermes_home(stores=True) as home:
            self._seed(home)
            history = cards.read_retry_records()
            # A second read would see one more rerun than the first.
            with mock.patch.object(cards, "read_retry_records", side_effect=[
                    history._replace(reruns=[row]), history._replace(reruns=[row, row])]) as read:
                res = workstream_status(workstream="ws-u")
            entry = res["workstreams"]["ws-u"]
            charged = [r for r in entry["retry_explanation"]["units"]["demo"] if r["state"] == "charged"]
            self.assertEqual((read.call_count, entry["units"]["demo"]["retries"], len(charged)), (1, 3, 3))
            self.assertEqual({c["id"]: c["retries"] for c in res["cards"] if c["id"] in (self.B2, self.B3)},
                             {self.B2: 1, self.B3: 1})

    def test_round_charge_status_withholds_an_unsafe_id_but_not_its_charge(self):
        with isolated_hermes_home(stores=True) as home:
            self._seed(home, {"id": "../secret", "unit": "demo", "runs": [{"verdict": "reject"}], **self.CODE},
                       {"id": "t_UNSAFE", "unit": "demo", "runs": [{}], "created": 1_699_996_101})
            entry = self._status("--workstream", "ws-u")["ws-u"]
            rows = entry["retry_explanation"]["units"]["demo"]
            self.assertEqual(rows[-1], self._build(None, "rejected", 1))
            self.assertEqual(sum(r["state"] == "charged" for r in rows), entry["units"]["demo"]["retries"])

    def test_round_charge_status_tells_an_unreadable_history_from_an_empty_one(self):
        unknown = {"state": "unknown", "reason": "history_unavailable", "units": None}
        empty = {"state": "known", "reason": None, "units": {}}
        with isolated_hermes_home(stores=True) as home:
            data = home / "plugin-data" / "factonio"
            db, trail = home / "kanban.db", data / "archive" / "trail.db"
            self.assertEqual(self._status("--workstream", "ws-u")["ws-u"]["retry_explanation"], empty)
            self._seed(home)
            trail.unlink(missing_ok=True)
            known = self._status("--workstream", "ws-u")["ws-u"]
            self.assertEqual(known["retry_explanation"]["state"], "known")
            trail.parent.mkdir(parents=True, exist_ok=True)
            trail.write_bytes(b"not a database" * 100)
            entry = self._status("--workstream", "ws-u")["ws-u"]
            self.assertEqual(entry["retry_explanation"], known["retry_explanation"])
            self.assertEqual(entry["units"]["demo"]["retries"], 2)
            self.assertEqual(entry["units"]["demo"]["retries_remaining"], known["units"]["demo"]["retries_remaining"])
            trail.unlink()
            for store in (data / "ledger.db", db):
                saved = store.read_bytes()
                for damage in (lambda store=store: store.write_bytes(b"not a database" * 100), store.unlink):
                    damage()
                    entry = self._status("--workstream", "ws-u")["ws-u"]
                    self.assertEqual((entry["retry_explanation"], entry["units"]), (unknown, {}))
                store.write_bytes(saved)
                store.chmod(0o600)

    def test_round_charge_only_a_named_workstream_is_explained(self):
        from factonio import metrics
        from factonio.orchestrator import workstream_status
        from tests.test_watchdog_metrics_api import _api

        with isolated_hermes_home(stores=True) as home:
            self._seed(home)
            dashboard = _api().get("/api/plugins/factonio/v2/workstreams/ws-u")
            self.assertEqual(dashboard.status_code, 200, dashboard.text)
            self.assertEqual(dashboard.json()["workstream"], "ws-u")
            for name, workstreams in (
                ("blank", workstream_status(workstream=" ")["workstreams"]),
                ("session", workstream_status(session_id="sess_u")["workstreams"]),
                ("reader default", metrics.thread_cards(home / "kanban.db", workstream="ws-u")["workstreams"]),
                ("Dashboard", {"ws-u": dashboard.json()}),
            ):
                with self.subTest(name):
                    self.assertTrue(workstreams)
                    self.assertFalse([w for w, e in workstreams.items() if "retry_explanation" in e])
            both = workstream_status(workstream="ws-u", session_id="sess_u")["workstreams"]
            self.assertEqual([w for w, e in both.items() if "retry_explanation" in e], ["ws-u"])


if __name__ == "__main__":
    unittest.main()
