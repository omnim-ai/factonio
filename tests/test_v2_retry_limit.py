"""Unit `retry-limit-contract`: the served Retry-limit step of a Unit (`UnitSummaryV2.retry_limit` /
`UnitDetailV2.retry_limit`), its running header, its inbox item and the owner's `POST /retry-decision`, read through
the isolated `/api/plugins/factonio` router over real stores (never a live profile)."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.projections import memo  # noqa: E402
from factonio.orchestrator import retry_limit  # noqa: E402
from factonio.projections import retry_limit as rl  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, WS, _register, _seed, card, run  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _tools  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    REVIEW, _cards, _complete, _db, _full_fix, _mode, _rows, amendment_card, at_limit, item,
)
from tests.test_v2_workstreams import API, _client  # noqa: E402

RECORDED_NO_WAKE = ("Decision recorded, but Factonio could not wake the Workstream's session: tell the Workstream's "
                    "session to continue.")

SLUG = REPO.replace("/", "-")
CHOICES = ("Choose one more Build", "Choose a different approach", "Choose a Specification change",
           "Choose a verification fix")


@contextlib.contextmanager
def _home() -> Iterator[Any]:
    memo.clear()
    with isolated_hermes_home() as home:
        _register(home, max_retries=1)
        yield home
    memo.clear()


def _set(card_id: str, status: str, *, started: Optional[float] = None, kind: Optional[str] = None) -> None:
    with contextlib.closing(_db()) as conn, conn:
        conn.execute("UPDATE tasks SET status = ?, block_kind = ? WHERE id = ?", (status, kind, card_id))
        if started is not None:
            conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at) VALUES (?, 'factonio', "
                         "'running', ?)", (card_id, started))


class _Api:
    def __init__(self) -> None:
        self.plugin_api, self.client = _client()

    def detail(self) -> dict[str, Any]:
        memo.clear()
        res = self.client.get(f"{API}/v2/workstreams/{WS}")
        assert res.status_code == 200, res.text
        return res.json()

    def unit(self) -> dict[str, Any]:
        units = self.detail()["units"]
        stepped = [u for u in units if u["retry_limit"] is not None]
        assert len(stepped) <= 1, stepped
        return stepped[0] if stepped else units[0]

    def summary_unit(self) -> dict[str, Any]:
        memo.clear()
        res = self.client.get(f"{API}/v2/workstreams")
        assert res.status_code == 200, res.text
        return next(w for w in res.json()["workstreams"] if w["workstream"] == WS)["units"][0]

    def inbox(self) -> list[dict[str, Any]]:
        memo.clear()
        res = self.client.get(f"{API}/v2/inbox")
        assert res.status_code == 200, res.text
        return [i for i in res.json()["items"] if i["kind"] == "retry_limit_decision"]

    def post(self, body: Any, **kw: Any) -> Any:
        return self.client.post(f"{API}/retry-decision", json=body, **kw)


def _assessed(tools: dict[str, Any], **kw: Any) -> str:
    at_limit(**kw)
    out = _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Again", body="Fix",
                     unit=kw.get("unit", "u1"))
    return str(out["retry_limit"]["assessment_task_id"])


def _pins(action: dict[str, Any]) -> dict[str, Any]:
    return {**action["pins"], "confirmed": True}


def _run_id(card_id: str) -> int:
    """The newest run id of ``card_id`` (1 when it has none: the pin of a Card not yet run)."""
    with contextlib.closing(_db()) as conn:
        row = conn.execute("SELECT MAX(id) FROM task_runs WHERE task_id = ?", (card_id,)).fetchone()
    return int(row[0] or 1)


class TestRetryLimitStates(unittest.TestCase):
    def test_verify_then_not_started_serve_quiet_words_and_reads_create_no_card(self):
        api = _Api()
        with _home():
            at_limit(newest_status="running")
            unit = api.unit()
            self.assertEqual(unit["retry_limit"], {
                "state": "verify", "status": "pending", "label": "If this round is rejected",
                "sentence": "The last Retry the limit allows. If it is rejected, the assessment runs, then you decide.",
                "featured": False, "assessment": None, "decision": None, "amendment": None})
        with _home():
            at_limit()
            before = set(_cards())
            for _ in range(3):
                unit = api.unit()
            summary = api.summary_unit()
            self.assertEqual(set(_cards()), before)
            self.assertEqual(_rows("spawn_assessment"), [])
            self.assertEqual(summary["retry_limit"], {
                "state": "not_started", "status": "pending", "label": "Not started",
                "sentence": "It starts when the orchestrator next asks for a Build. No Build starts until it finishes "
                            "and you decide.", "featured": True})
            self.assertEqual({k: unit["retry_limit"][k] for k in rl.SUMMARY_KEYS}, summary["retry_limit"])
            self.assertEqual((unit["retry_limit"]["assessment"], unit["need"]), (None, None))
            self.assertNotIn("record_retry_decision", {a["kind"] for a in unit["actions"]})
            self.assertEqual(api.inbox(), [])

    def test_assessment_queued_running_and_blocked_are_handled_and_only_running_is_live(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            unit = api.unit()
            self.assertEqual((unit["retry_limit"]["state"], unit["retry_limit"]["status"], unit["retry_limit"]["label"]),
                             ("assessment", "pending", "Queued"))
            self.assertEqual(unit["retry_limit"]["assessment"]["card"]["id"], card_id)
            self.assertIsNone(unit["retry_limit"]["assessment"]["outcome"])
            self.assertNotEqual(unit["badge"], "Assessing")
            [item_] = api.inbox()
            self.assertEqual((item_["needs_you"], item_["lane"], item_["actions"], item_["card_id"]),
                             (False, "handled", [], card_id))
            self.assertEqual(item_["lane_reason"], rl.LANE_REASONS["pending"])
            _set(card_id, "running", started=1_790_000_000.0)
            unit = api.unit()
            self.assertEqual((unit["state"], unit["activity"], unit["badge"], unit["tone"]),
                             ("running", "running", "Assessing", None))
            self.assertEqual(unit["live_anchors_ms"], [1_790_000_000_000])
            self.assertEqual(unit["active_seconds"], 0)
            self.assertEqual(unit["retry_limit"]["label"], "Running")
            self.assertIn("reviews why 1 Retries did not pass", unit["retry_limit"]["sentence"])
            self.assertEqual(api.inbox()[0]["lane_reason"], rl.LANE_REASONS["running"])
            _set(card_id, "blocked")
            unit = api.unit()
            self.assertEqual((unit["retry_limit"]["status"], unit["retry_limit"]["label"]), ("fail", "Blocked"))
            self.assertNotEqual(unit["badge"], "Assessing")
            self.assertEqual(api.inbox()[0]["lane_reason"],
                             "The Retry assessment is blocked. You decide what happens next when it finishes.")
            _set(card_id, "blocked", kind="needs_input")
            limit = api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["status"], limit["label"], limit["assessment"]["card"]["display_status"]),
                             ("assessment", "needs_input", "Needs input", "needs_input"))
            [item_] = api.inbox()
            self.assertEqual((item_["lane"], item_["actions"], item_["lane_reason"]), ("handled", [],
                             "The Retry assessment is waiting for your input. You decide what happens next when it finishes."))
            _set(card_id, "triage", kind="needs_input")
            self.assertEqual(api.unit()["retry_limit"]["status"], "fail")

    def test_a_queued_last_permitted_build_without_runs_or_receipts_serves_verify(self):
        api = _Api()
        for first in ("done", "archived"):
            with self.subTest(first_build=first), _home():
                b1, b2 = card("t_b1", "build", 0, status=first), card("t_b2", "build", 2, status="ready")
                c1 = {**card("t_c1", "code", 1), "parents": ("t_b1",)}
                _seed([b1, c1, b2], {"t_b1": [run(pr_number=7, repo=REPO, head_sha=SHA1)],
                                     "t_c1": [run("reject", REVIEW, head_sha=SHA1)]})
                self.assertEqual((_rows("mechanical_verify"), _rows("retry_limit_decision")), ([], []))
                self.assertEqual(api.unit()["retry_limit"]["state"], "verify")
                memo.clear()
                [summary] = api.client.get(f"{API}/v2/workstreams").json()["workstreams"]
                self.assertEqual([u["retry_limit"]["state"] for u in summary["units"] if u["retry_limit"]], ["verify"])


class TestBlockedReason(unittest.TestCase):
    """The ``blocked_reason`` of the Work detail, under the Unit's status line and away from the assessment's own panel."""

    def test_every_featured_state_serves_a_reason_that_reads_on_its_own_and_does_not_repeat_the_status(self):
        api, tools = _Api(), _tools()
        ends = "No Build starts until it finishes and you decide."
        until = "No Build starts until you decide."

        def expect(state: str, want: Optional[str]) -> None:
            detail = api.detail()
            view = detail["work_view"]
            [unit] = [u for u in detail["units"] if u["retry_limit"] is not None]
            [entry] = [e for e in (*view["open"], *view["done"]) if e["key"] == unit["key"]]
            seen.add(unit["retry_limit"]["state"])
            with self.subTest(state=state, want=want):
                self.assertEqual((unit["retry_limit"]["state"], entry["blocked_reason"]), (state, want))
                for said in (entry["status_label"], entry["status_label"].split(".")[0], "Retry limit reached"):
                    self.assertNotIn(said, want or "")

        seen: set[str] = set()
        with _home():
            at_limit()
            expect("not_started", f"The Retry assessment starts when the orchestrator next asks for a Build. {ends}")
        with _home():
            card_id = _assessed(tools)
            expect("assessment", f"The Retry assessment starts when a worker is free. {ends}")
            _set(card_id, "running", started=1_790_000_000.0)
            expect("assessment", f"The Retry assessment reviews why 1 Retry did not pass. {ends}")
            for kind in ("needs_input", "capability"):
                _set(card_id, "blocked", kind=kind)
                expect("assessment", "No Build starts until the Retry assessment finishes and you decide.")
            fix = _full_fix(card_id)
            _complete(card_id, {**fix, "inventory": [item(*fix["inventory"][0]["finding_ids"], location=f"a{n}.py:1") for n in range(13)]})
            expect("owner_decision", f"The Retry assessment lists 13 violations for one more Build to fix. {until}")
            acts = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
            decision_id = api.post(_pins(acts[2])).json()["decision_id"]
            chose = "You chose a Specification change."
            expect("amendment", f"{chose} No Build starts until its amendment is done. Then the Retry limit starts fresh.")
            _seed([amendment_card(decision_id, "spec_conflict")], {})
            for kind, held in (("needs_input", "needs your input"), ("capability", "is blocked")):
                _set("t_am", "blocked", kind=kind)
                expect("amendment", f"{chose} Its amendment {held}. No Build starts until it is done.")
            _complete("t_am", {})
            expect("build_allowed", None)
        for meta, want in (({"outcome": "different_approach"}, f"The Retry assessment recommends a different approach. {until}"),
                           ({"outcome": "complete_fix"}, "The Retry assessment finished without a usable result. No choice can be recorded from it."),
                           (None, f"The Retry assessment lists 1 violation for one more Build to fix. {until}")):
            with _home():
                card_id = _assessed(tools)
                _complete(card_id, _full_fix(card_id) if meta is None else {**meta, "why": "w", "recommendation": "r"})
                expect("owner_decision", want)
        with _home():
            _complete(_assessed(tools), {"outcome": "verification_problem", "why": "w", "recommendation": "r"})
            acts = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
            self.assertEqual(api.post(_pins(acts[3])).status_code, 201)
            expect("stopped", "No Build follows your decision. The problem to fix is in verification, not in this Change.")
        self.assertLessEqual(rl.FEATURED, seen)


class TestOwnerDecision(unittest.TestCase):
    def test_a_done_assessment_asks_the_owner_with_four_served_choices(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            _complete(card_id, _full_fix(card_id))
            unit = api.unit()
            limit = unit["retry_limit"]
            self.assertEqual((limit["state"], limit["status"], limit["label"], limit["featured"]),
                             ("owner_decision", "warn", "Recommends one more Build", True))
            self.assertEqual(limit["sentence"], "It lists 1 violations for that Build to fix. No Build starts until "
                                                "you decide.")
            self.assertEqual((limit["assessment"]["outcome"], limit["assessment"]["outcome_label"],
                              limit["assessment"]["after_round"]), ("complete_fix", "One more Build", 2))
            acts = [a for a in unit["actions"] if a["kind"] == "record_retry_decision"]
            self.assertEqual([a["label"] for a in acts], list(CHOICES))
            self.assertTrue(all(a["enabled"] and a["endpoint"] == "/retry-decision" and a["confirmation"] == "confirm"
                                and not a["accepts_idempotency_key"] for a in acts))
            self.assertEqual(acts[0]["pins"], {"repo": SLUG, "workstream": WS, "unit": "u1",
                                               "assessment_card_id": card_id, "expected_run_id": _run_id(card_id),
                                               "choice": "complete_fix"})
            self.assertEqual(acts[0]["inputs"], [])  # no typed reason: the recommendation is recorded as the why
            [item_] = api.inbox()
            self.assertEqual((item_["needs_you"], item_["lane"], item_["sentence"], item_["card_id"]),
                             (True, "needs_you", "Retry limit: choose what happens next", card_id))
            self.assertEqual(item_["actions"], acts)
            brief = item_["intervention"]
            self.assertEqual((brief["type"], brief["headline"], brief["options"], brief["recommendation"]),
                             ("decision", rl.HEADLINE, [], {"option_id": "complete_fix", "why": "do it"}))
            self.assertEqual(brief["why"], "Round 2 was rejected after 1 Retries; the Retry limit is 1 Retries.")
            self.assertEqual(unit["need"], {"item_id": item_["id"], "kind": "retry_limit_decision"})
            self.assertEqual(unit["activity"], "needs_you")
            memo.clear()
            tax = api.client.get(f"{API}/v2/meta/taxonomy").json()["inbox_kinds"]
            self.assertIn({"code": "retry_limit_decision", "label": "Retry-limit decision"}, tax)

    def test_post_records_one_human_decision_then_conflicts_and_reads_reflect_it(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            _complete(card_id, _full_fix(card_id))
            acts = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
            before = set(_cards())
            res = api.post(_pins(acts[0]))
            self.assertEqual(res.status_code, 201, res.text)
            body = res.json()
            self.assertEqual({k: body[k] for k in ("ok", "choice", "assessment_card_id", "workstream", "unit", "notified",
                                                   "message")},
                             {"ok": True, "choice": "complete_fix", "assessment_card_id": card_id, "workstream": WS,
                              "unit": "u1", "notified": False, "message": RECORDED_NO_WAKE})
            rows = _rows("retry_limit_decision")
            self.assertEqual([(r["id"], r["actor"], r["why"]) for r in rows], [(body["decision_id"], "human", "do it")])
            again = api.post(_pins(acts[3]))
            self.assertEqual((again.status_code, again.json()["detail"]["code"]), (409, "conflict"))
            self.assertEqual(len(_rows("retry_limit_decision")), 1)
            limit = api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["status"], limit["label"]),
                             ("build_allowed", "pass", "You chose: one more Build"))
            self.assertEqual(limit["sentence"], "This is the one Build your decision allows. It must fix all 1 listed "
                                                "violations.")
            self.assertEqual((limit["decision"]["id"], limit["decision"]["choice_label"], limit["decision"]["why"]),
                             (body["decision_id"], "One more Build", "do it"))
            self.assertIsInstance(limit["decision"]["decided_ms"], int)
            self.assertEqual(limit["assessment"]["card"]["id"], card_id)
            self.assertEqual(api.inbox(), [])
            self.assertEqual(set(_cards()), before)
            trail = api.client.get(f"{API}/v2/trail").json()
            self.assertEqual([(i["id"], i["actor_kind"]) for i in trail["items"] if i["code"] == "retry_limit_decision"],
                             [(body["decision_id"], "human")])

    def test_refusals_write_nothing(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            pins = {"repo": SLUG, "workstream": WS, "unit": "u1", "assessment_card_id": card_id,
                    "expected_run_id": _run_id(card_id), "choice": "complete_fix", "confirmed": True}
            self.assertEqual(api.post(pins).status_code, 422)  # not done yet: refused, not a conflict
            _complete(card_id, _full_fix(card_id))
            pins["expected_run_id"] = _run_id(card_id)
            bad = ({**pins, "confirmed": False}, {**pins, "why": "typed"}, {**pins, "choice": "retry"},
                   {k: v for k, v in pins.items() if k != "unit"}, {**pins, "actor": "human"},
                   {**pins, "idempotency_key": "k"}, {**pins, "unit": "u2"}, {**pins, "assessment_card_id": "t_b2"},
                   {**pins, "repo": "unregistered"}, {**pins, "workstream": "../x"}, {**pins, "unit": 7}, [pins],
                   {k: v for k, v in pins.items() if k != "expected_run_id"}, {**pins, "expected_run_id": 0},
                   {**pins, "expected_run_id": True}, {**pins, "expected_run_id": str(pins["expected_run_id"])},
                   {**pins, "expected_run_id": None}, {**pins, "expected_run_id": 1.0})
            for body in bad:
                with self.subTest(body=body):
                    res = api.post(body)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"))
            self.assertEqual(api.client.post(f"{API}/retry-decision", content=b"{").status_code, 422)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                res = api.post(pins)
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"))
            self.assertEqual(_rows("retry_limit_decision"), [])
            self.assertEqual(api.unit()["retry_limit"]["state"], "owner_decision")

    def test_simultaneous_confirmations_record_exactly_one_decision(self):
        from concurrent.futures import ThreadPoolExecutor

        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            _complete(card_id, {"outcome": "different_approach", "why": "w", "recommendation": "r"})
            acts = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
            with ThreadPoolExecutor(4) as pool:
                codes = sorted(pool.map(lambda a: api.post(_pins(a)).status_code, [acts[1], acts[2], acts[3]] * 2))
            self.assertEqual(codes, [201, 409, 409, 409, 409, 409])
            self.assertEqual(len(_rows("retry_limit_decision")), 1)

    def test_a_different_approach_without_inventory_disables_only_one_more_build(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            _complete(card_id, {"outcome": "different_approach", "why": "w", "recommendation": "r",
                                "inventory": [item("t_c1#1")]})
            unit = api.unit()
            acts = [a for a in unit["actions"] if a["kind"] == "record_retry_decision"]
            self.assertEqual([a["enabled"] for a in acts], [False, True, True, True])
            self.assertEqual(acts[0]["disabled_reason"], "One more Build cannot be chosen: the assessment lists no "
                                                         "complete fix inventory.")
            self.assertEqual((unit["retry_limit"]["label"], unit["retry_limit"]["sentence"]),
                             ("Recommends a different approach", "No Build starts until you decide."))
            self.assertEqual(unit["retry_limit"]["assessment"]["inventory"], [])
            self.assertTrue(api.inbox()[0]["needs_you"])
            self.assertEqual(api.post(_pins(acts[0])).status_code, 422)

    def test_a_malformed_optional_inventory_is_unusable_for_every_other_outcome(self):
        api, tools = _Api(), _tools()
        for outcome in ("different_approach", "spec_conflict", "verification_problem"):
            for inventory in ([{"fix": "only field"}], {"fix": "x"}, [item("t_c1#1"), "plain"]):
                with self.subTest(outcome=outcome, inventory=inventory), _home():
                    card_id = _assessed(tools)
                    _complete(card_id, {"outcome": outcome, "why": "w", "recommendation": "r", "inventory": inventory})
                    unit = api.unit()
                    limit = unit["retry_limit"]
                    self.assertEqual((limit["label"], limit["sentence"]),
                                     ("Finished without a usable result", "No choice can be recorded from it."))
                    self.assertEqual({k: limit["assessment"][k] for k in ("outcome", "recommendation", "inventory")},
                                     {"outcome": None, "recommendation": None, "inventory": []})
                    acts = [a for a in unit["actions"] if a["kind"] == "record_retry_decision"]
                    self.assertEqual([a["enabled"] for a in acts], [False] * 4)
                    self.assertEqual((api.inbox(), unit["need"]), ([], None))
                    pins = {"repo": SLUG, "workstream": WS, "unit": "u1", "assessment_card_id": card_id,
                            "expected_run_id": _run_id(card_id), "choice": outcome, "confirmed": True}
                    self.assertEqual(api.post(pins).status_code, 422)
                    self.assertEqual(_rows("retry_limit_decision"), [])

    def test_an_unusable_result_offers_no_choice_and_no_need(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            _complete(card_id, {"outcome": "complete_fix", "why": "w", "recommendation": "r <b>x</b>"})
            unit = api.unit()
            limit = unit["retry_limit"]
            self.assertEqual((limit["state"], limit["label"], limit["sentence"]),
                             ("owner_decision", "Finished without a usable result", "No choice can be recorded from it."))
            self.assertEqual({k: limit["assessment"][k] for k in ("outcome", "why", "recommendation", "inventory")},
                             {"outcome": None, "why": None, "recommendation": None, "inventory": []})
            acts = [a for a in unit["actions"] if a["kind"] == "record_retry_decision"]
            self.assertEqual(len(acts), 4)
            self.assertTrue(all(not a["enabled"] and "without a usable result" in a["disabled_reason"] for a in acts))
            self.assertEqual((api.inbox(), unit["need"]), ([], None))


class TestStoreUnavailable(unittest.TestCase):
    def test_an_unreadable_trail_serves_no_step_or_choice_and_the_inbox_and_post_fail_closed(self):
        from factonio import trail

        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            _complete(card_id, _full_fix(card_id))
            acts = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
            trail.trail_db_path().write_bytes(b"not a database" * 64)
            memo.clear()
            res = api.client.get(f"{API}/v2/inbox")
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
            # The Workstream reads take an unreadable trail as absent (`unreadable_trail_absent`): no stale permission.
            unit = api.unit()
            self.assertEqual((unit["retry_limit"], unit["need"], api.summary_unit()["retry_limit"]), (None, None, None))
            self.assertNotIn("record_retry_decision", {a["kind"] for a in unit["actions"]})
            res = api.post(_pins(acts[0]))
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
            self.assertNotIn(str(trail.trail_db_path().parent), res.text)


class TestDecidedStates(unittest.TestCase):
    def _decided(self, api: _Api, tools: dict[str, Any], choice: int, meta: dict[str, Any]) -> tuple[str, str]:
        card_id = _assessed(tools)
        _complete(card_id, meta)
        acts = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
        res = api.post(_pins(acts[choice]))
        self.assertEqual(res.status_code, 201, res.text)
        return card_id, res.json()["decision_id"]

    def test_verification_fix_stops_the_unit_waiting_without_a_need(self):
        api, tools = _Api(), _tools()
        with _home():
            self._decided(api, tools, 3, {"outcome": "verification_problem", "why": "w", "recommendation": "r"})
            unit = api.unit()
            self.assertEqual({k: unit["retry_limit"][k] for k in ("state", "status", "label", "featured")},
                             {"state": "stopped", "status": "skipped", "label": "You chose: a verification fix",
                              "featured": True})
            self.assertEqual((unit["activity"], unit["need"]), ("waiting", None))
            self.assertEqual(unit["retry_limit"]["decision"]["choice_label"], "A verification fix")

    def test_a_specification_change_waits_for_its_amendment_then_allows_a_fresh_limit(self):
        api, tools = _Api(), _tools()
        with _home():
            _, decision_id = self._decided(api, tools, 2, {"outcome": "spec_conflict", "why": "w",
                                                           "recommendation": "r"})
            limit = api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["label"], limit["amendment"]),
                             ("amendment", "You chose: a Specification change", None))
            _seed([amendment_card(decision_id, "spec_conflict")], {})
            _set("t_am", "running", started=1_790_000_100.0)
            unit = api.unit()
            self.assertEqual((unit["badge"], unit["state"], unit["tone"], unit["live_anchors_ms"]),
                             ("Amending", "running", None, [1_790_000_100_000]))
            self.assertEqual(unit["retry_limit"]["amendment"]["id"], "t_am")
            detail = api.detail()
            self.assertEqual(([c["id"] for c in detail["framing_cards"]], unit["status_line"]),
                             ([], "Amendment · Running"))
            self.assertEqual(api.summary_unit()["status_line"], "Amendment · Running")
            for kind, status, label in (("needs_input", "needs_input", "Amendment needs input"),
                                        ("capability", "fail", "Amendment is blocked")):
                _set("t_am", "blocked", kind=kind)
                limit = api.unit()["retry_limit"]
                self.assertEqual((limit["state"], limit["status"], limit["label"]), ("amendment", status, label))
                self.assertEqual(limit["decision"]["choice"], "spec_conflict")
            _complete("t_am", {})
            unit = api.unit()
            self.assertEqual((unit["retry_limit"]["state"], unit["retry_limit"]["label"], unit["retry_limit"]["sentence"]),
                             ("build_allowed", "You chose: a Specification change",
                              "The amendment is done. Builds run again with a fresh limit of 1 Retries."))
            self.assertNotEqual(unit["badge"], "Amending")

    def test_the_spent_complete_fix_build_reads_build_allowed_until_assessable_then_not_started(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            _complete(card_id, _full_fix(card_id))
            acts = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
            decision_id = api.post(_pins(acts[0])).json()["decision_id"]
            build = _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Fix", body="Fix",
                               unit="u1")
            self.assertIs(build["ok"], True, build)
            limit = api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["label"], limit["assessment"]["after_round"]),
                             ("build_allowed", "You chose: one more Build", 2))
            self.assertEqual(limit["decision"]["id"], decision_id)
            _complete(build["task_id"], {"pr_number": 7, "repo": REPO, "head_sha": "3" * 40})
            verify = card("t_c3", "code", 9)
            verify["parents"] = (build["task_id"],)
            _seed([verify], {"t_c3": [run("reject", ["again"], head_sha="3" * 40)]})
            limit = api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["assessment"], limit["decision"]), ("not_started", None, None))


class TestImplicitUnitAndScrub(unittest.TestCase):
    def test_the_implicit_unit_is_served_and_posts_a_null_unit(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools, unit=None)
            _complete(card_id, _full_fix(card_id))
            acts = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
            self.assertIsNone(acts[0]["pins"]["unit"])
            res = api.post(_pins(acts[1]))
            self.assertEqual(res.status_code, 201, res.text)
            self.assertNotIn("unit", res.json())
            self.assertEqual(api.unit()["retry_limit"]["state"], "amendment")

    def test_untrusted_text_is_folded_withheld_capped_and_never_silently_cut(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id = _assessed(tools)
            meta = _full_fix(card_id)
            rows = [item(*meta["inventory"][0]["finding_ids"], location=f"a{n}.py:1") for n in range(13)]
            rows[1]["violation"] = "see /x/plugin-data/factonio/runs/ws/holdout/u1/login.md"
            rows[2]["fix"] = "<script>alert(1)</script>"
            _complete(card_id, {**meta, "why": "line one\n\n   line two", "recommendation": "r" * 700,
                                "inventory": rows})
            assessment = api.unit()["retry_limit"]["assessment"]
            self.assertEqual(assessment["why"], "line one line two")
            self.assertEqual(len(assessment["recommendation"]), 600)
            self.assertEqual(len(assessment["inventory"]), 12)
            self.assertTrue(assessment["text_truncated"])
            self.assertNotIn("holdout", json.dumps(assessment))
            self.assertEqual(assessment["inventory"][2]["fix"], "<script>alert(1)</script>")
            self.assertIn("13 violations", api.unit()["retry_limit"]["sentence"])


class TestNoTypedReasonAndWake(unittest.TestCase):
    def _ready(self, api: _Api, tools: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        card_id = _assessed(tools)
        _complete(card_id, {"outcome": "different_approach", "why": "w", "recommendation": "Rethink the cache."})
        return card_id, [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]

    def test_an_accepted_wake_is_notified_and_any_refusal_wakes_nobody(self):
        from factonio.orchestrator import retry_wake

        api, tools = _Api(), _tools()
        with _home(), mock.patch.object(retry_wake, "wake_driving_session", return_value=True) as wake:
            _, acts = self._ready(api, tools)
            res = api.post(_pins(acts[1]))
            self.assertEqual(res.status_code, 201, res.text)
            self.assertEqual((res.json()["notified"], res.json()["message"]),
                             (True, "Decision recorded. The Workstream's session was asked to continue with it."))
            self.assertEqual(wake.call_args.args[0]["decision_id"], res.json()["decision_id"])
            self.assertEqual([r["why"] for r in _rows("retry_limit_decision")], ["Rethink the cache."])
            self.assertEqual(api.post(_pins(acts[2])).status_code, 409)
            self.assertEqual(wake.call_count, 1)

    def test_host_acceptance_alone_counts_as_notified(self):
        from factonio.orchestrator import retry_wake
        from factonio.verification import retry_wake_notice as wn

        row = {"decision_id": "d_" + "a" * 12, "choice": "complete_fix", "assessment_card_id": "t_as", "workstream": WS,
               "unit": "u1"}
        accept = mock.Mock(inject_message=mock.Mock(return_value=True))
        for host, key, expected in ((None, "sess", False), (object(), "sess", False), (accept, None, False),
                                    (accept, "sess", True),
                                    (mock.Mock(inject_message=mock.Mock(return_value=False)), "sess", False),
                                    (mock.Mock(inject_message=mock.Mock(return_value=1)), "sess", False),
                                    (mock.Mock(inject_message=mock.Mock(side_effect=RuntimeError)), "sess", False)):
            with self.subTest(host=host, key=key), \
                    mock.patch("factonio.summaries.worker.get_plugin_host", return_value=host), \
                    mock.patch.object(retry_wake, "_driver_key", return_value=key):
                self.assertIs(retry_wake.wake_driving_session(row), expected)
        inject = mock.Mock(return_value=True)
        with mock.patch("factonio.summaries.worker.get_plugin_host", return_value=mock.Mock(inject_message=inject)), \
                mock.patch.object(retry_wake, "_driver_key", return_value="sess"):
            retry_wake.wake_driving_session(row)
        inject.assert_called_once_with(wn.wake_notice(row), role="user", session_key="sess")

    def test_the_driving_session_key_is_read_from_the_assessment_cards_routing_facts(self):
        from hermes_cli import kanban_db_notify as kbn

        from factonio.orchestrator import retry_wake

        api, tools = _Api(), _tools()
        with _home():
            card_id, _ = self._ready(api, tools)
            with contextlib.closing(_db()) as conn, conn:
                conn.execute("UPDATE tasks SET session_id = 'sess-9' WHERE id = ?", (card_id,))
            with contextlib.closing(_db()) as conn:
                kbn.add_notify_sub(conn, task_id=card_id, platform="tui", chat_id="sess-9", notifier_profile="default")
            with mock.patch("hermes_cli.profiles.current_profile_name", return_value="default"):
                self.assertEqual(retry_wake._driver_key(card_id), "sess-9")
                self.assertIsNone(retry_wake._driver_key("t_missing"))

    def test_a_rerun_or_stale_run_pin_is_a_conflict_and_records_nothing(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id, acts = self._ready(api, tools)
            stale = {**_pins(acts[1]), "expected_run_id": _run_id(card_id) + 1}
            res = api.post(stale)
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
            _complete(card_id, {"outcome": "spec_conflict", "why": "w2", "recommendation": "Amend the spec."})
            res = api.post(_pins(acts[1]))  # the pin of the run the owner saw, now re-run
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
            self.assertEqual(_rows("retry_limit_decision"), [])
            fresh = [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]
            res = api.post(_pins(fresh[2]))
            self.assertEqual(res.status_code, 201, res.text)
            self.assertEqual([r["why"] for r in _rows("retry_limit_decision")], ["Amend the spec."])

    def test_a_rerun_between_validation_and_the_append_is_refused_with_the_append(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id, acts = self._ready(api, tools)
            pinned = _pins(acts[1])
            real = retry_limit.validate_retry_decision

            def validated_then_rerun(*args: Any, **kwargs: Any) -> Any:
                row = real(*args, **kwargs)
                _set(card_id, "running", started=3.0)  # the same Card starts a newer run before the append
                return row
            with mock.patch.object(retry_limit, "validate_retry_decision", side_effect=validated_then_rerun):
                res = api.post(pinned)
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
            self.assertEqual(_rows("retry_limit_decision"), [])

    def test_a_rerun_still_queued_or_running_is_a_conflict_not_a_not_done_refusal(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id, acts = self._ready(api, tools)
            pinned = _pins(acts[1])
            for status in ("running", "ready", "todo"):
                with self.subTest(status=status):
                    _set(card_id, status, started=3.0)  # the same Card starts a newer run
                    res = api.post(pinned)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
            self.assertEqual(_rows("retry_limit_decision"), [])
            with contextlib.closing(_db()) as conn, conn:  # not done, no re-run since the pin: an ordinary 422
                conn.execute("DELETE FROM task_runs WHERE task_id = ? AND id > ?", (card_id, pinned["expected_run_id"]))
                conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (card_id,))
            res = api.post(pinned)
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"), res.text)

    def test_a_read_torn_by_a_concurrent_decision_waits_on_the_trail_lock_and_is_409(self):
        import threading

        from factonio import trail
        from factonio.orchestrator import retry_limit, retry_wake

        api, tools = _Api(), _tools()
        with _home():
            card_id, acts = self._ready(api, tools)
            locked, release = threading.Event(), threading.Event()

            def hold(_conn: Any) -> None:  # the winner, inside its BEGIN IMMEDIATE append
                locked.set()
                release.wait(10)

            winner = threading.Thread(target=trail.log_decision_once, args=("retry_limit_decision",), kwargs=dict(
                existing=hold, workstream=WS, repo_slug=SLUG, phase="build", card_id=card_id, actor="human",
                why="winner", evidence={"assessment_card_id": card_id}, result="recorded"))
            winner.start()
            self.assertTrue(locked.wait(10))

            def torn(*_a: Any, **_kw: Any) -> Any:  # the loser's read fails; the winner commits once the loser waits
                threading.Timer(0.3, release.set).start()
                raise retry_limit.RetryStoreUnavailable("kanban.db is busy; the assessment Card cannot be read.")

            with mock.patch.object(retry_limit, "record_dashboard_decision", side_effect=torn), \
                    mock.patch.object(retry_wake, "wake_driving_session", return_value=True) as wake:
                res = api.post(_pins(acts[1]))
            winner.join(10)
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (409, "conflict"), res.text)
            wake.assert_not_called()
            self.assertEqual([r["why"] for r in _rows("retry_limit_decision")], ["winner"])

    def test_a_store_failure_with_no_decision_retries_then_is_503_and_writes_nothing(self):
        import sqlite3

        from factonio.orchestrator import retry_limit, retry_wake

        api, tools = _Api(), _tools()
        with _home():
            _, acts = self._ready(api, tools)
            for down in (retry_limit.RetryStoreUnavailable("kanban.db is locked"), sqlite3.OperationalError("busy")):
                with self.subTest(down=down), \
                        mock.patch.object(retry_limit, "record_dashboard_decision", side_effect=down) as rec, \
                        mock.patch.object(retry_wake, "wake_driving_session") as wake:
                    res = api.post(_pins(acts[1]))
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
                    self.assertEqual(rec.call_count, 3)
                    wake.assert_not_called()
            real, calls = retry_limit.record_dashboard_decision, []

            def once_then_real(*a: Any, **kw: Any) -> Any:  # one transient failure, then the real write
                calls.append(1)
                if len(calls) == 1:
                    raise sqlite3.OperationalError("database is locked")
                return real(*a, **kw)

            self.assertEqual(_rows("retry_limit_decision"), [])
            with mock.patch.object(retry_limit, "record_dashboard_decision", side_effect=once_then_real):
                res = api.post(_pins(acts[1]))
            self.assertEqual(res.status_code, 201, res.text)
            self.assertEqual(len(_rows("retry_limit_decision")), 1)


class TestQuickRetryDecisionApi(unittest.TestCase):
    """A quick Workstream: only `different_approach` / `spec_conflict` serve and need the owner's typed why."""

    WHY = {"name": "why", "label": "Why", "type": "multiline", "required": True, "max_length": 4000, "initial": None}

    def _ready(self, api: _Api, tools: dict[str, Any], unit: Optional[str] = "u1") -> tuple[str, list[dict[str, Any]]]:
        _mode("quick")
        card_id = _assessed(tools, unit=unit)
        _complete(card_id, {"outcome": "spec_conflict", "why": "w", "recommendation": "Use a buffer."})
        return card_id, [a for a in api.unit()["actions"] if a["kind"] == "record_retry_decision"]

    def test_quick_inbox_and_detail_serve_the_same_mixed_choices(self):
        api, tools = _Api(), _tools()
        with _home():
            card_id, acts = self._ready(api, tools)
            self.assertEqual([a["inputs"] for a in acts], [[], [self.WHY], [self.WHY], []])
            self.assertEqual([a["label"] for a in acts], ["Choose one more Build", "Choose a different approach",
                                                         "Choose a change to the request", "Choose a verification fix"])
            for act in acts[1:3]:
                self.assertIn("Your reason is required: it directs the next Build", act["consequence_label"])
                self.assertNotIn("amendment first", act["consequence_label"])
            limit = api.unit()["retry_limit"]
            self.assertEqual((limit["label"], limit["assessment"]["outcome_label"]),
                             ("Recommends a change to the request", "A change to the request"))
            [item_] = api.inbox()
            self.assertEqual((item_["actions"], item_["card_id"], item_["intervention"]["recommendation"]["option_id"]),
                             (acts, card_id, "spec_conflict"))

    def test_quick_post_needs_exactly_a_non_blank_why_and_refusals_save_and_wake_nothing(self):
        from factonio.orchestrator import retry_wake

        api, tools = _Api(), _tools()
        with _home(), mock.patch.object(retry_wake, "wake_driving_session", return_value=False) as wake:
            card_id, acts = self._ready(api, tools)
            pins = _pins(acts[2])
            for body in (pins, {**pins, "why": "  \n"}, {**pins, "why": "x" * 4001}, {**pins, "why": 5},
                         {**pins, "why": None}, {**pins, "why": "a\x00b"}, {**pins, "why": "ok", "note": "x"}):
                with self.subTest(body=body):
                    res = api.post(body)
                    self.assertEqual((res.status_code, res.json()["detail"]["code"]), (422, "invalid_request"))
            self.assertIn("why is required", api.post(pins).json()["detail"]["message"])
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                self.assertEqual(api.post(pins).status_code, 403)
            self.assertEqual((_rows("retry_limit_decision"), wake.call_count), ([], 0))
            res = api.post({**pins, "why": "Stream each row.\nKeep the last."})
            self.assertEqual(res.status_code, 201, res.text)
            self.assertEqual(set(res.json()), {"ok", "decision_id", "choice", "assessment_card_id", "workstream", "unit",
                                               "notified", "message"})
            self.assertEqual(wake.call_args.args[0]["effect"], "directed_build")
            self.assertEqual([r["why"] for r in _rows("retry_limit_decision")], ["Stream each row.\nKeep the last."])
            self.assertEqual(api.post({**pins, "why": "again"}).status_code, 409)
            self.assertEqual(wake.call_count, 1)
            unit = api.unit()
            limit = unit["retry_limit"]
            self.assertEqual((limit["state"], limit["amendment"], limit["label"], limit["decision"]["why"]),
                             ("build_allowed", None, "You chose: a change to the request", "Stream each row. Keep the last."))
            self.assertIn("with no amendment", limit["sentence"])
            self.assertEqual(([a for a in unit["actions"] if a["kind"] == "record_retry_decision"], api.inbox()), ([], []))
            self.assertEqual(_cards()[card_id]["status"], "done")

    def test_quick_implicit_unit_build_once_then_no_duplicate_permission(self):
        api, tools = _Api(), _tools()
        with _home():
            _, acts = self._ready(api, tools, unit=None)
            self.assertIsNone(acts[1]["pins"]["unit"])
            res = api.post({**_pins(acts[1]), "why": "Stream rows."})
            self.assertEqual(res.status_code, 201, res.text)
            self.assertEqual(api.unit()["retry_limit"]["state"], "build_allowed")
            build = _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Fix", body="Fix")
            self.assertIs(build["ok"], True, build)
            limit = api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["decision"], limit["featured"]), ("verify", None, False))
            self.assertIn("Only a new rejection lets another Build follow it.", limit["sentence"])

    def test_a_replaced_rejection_serves_the_same_step_as_the_tool(self):
        from tests import test_land_gate_wiring as lg, test_specialist_attempts as attempts

        for replaced, state in ((False, "build_allowed"), (True, "verify")):
            with self.subTest(replaced=replaced), _home():
                api, tools = _Api(), _tools()
                _, acts = self._ready(api, tools)
                self.assertEqual(api.post({**_pins(acts[1]), "why": "Stream rows."}).status_code, 201)
                request = {"repo": REPO, "workstream": WS, "title": "Fix", "body": "Fix", "unit": "u1"}
                build = _call_tool(tools, "factonio_spawn_build", **request)["task_id"]
                _complete(build, {"pr_number": 7, "repo": REPO, "head_sha": lg.SHA})
                _seed([{**card("t_c9", "code", 10), "parents": (build,)}], {"t_c9": [run("pass", [], head_sha=lg.SHA)]})
                lines = lg._pr_lines(7, repo=REPO) + "- Unit: `u1`\n"
                sdk = lg._specialist_card(attempts.TWO[0], lg._revision(attempts.TWO), lines, repo=REPO, workstream=WS)
                lg._round(attempts.TWO, pr=7, repo=REPO, slug=SLUG, workstream=WS, unit="u1",
                          ids={"sdk": sdk, "api": None, "maint": None})
                lg._finish(sdk, "reject", "sdk", findings=["removed Client.close"])
                if replaced:
                    attempts.set_card(attempts.rerun("sdk", repo=REPO, target=lines, change_id=7), "archived")
                self.assertEqual(api.unit()["retry_limit"]["state"], state)
                out = _call_tool(tools, "factonio_spawn_build", **request)
                self.assertEqual((out["ok"], (out.get("retry_limit") or {}).get("awaiting")),
                                 (not replaced, "verify" if replaced else None), out)

    def test_quick_inconclusive_rounds_serve_the_same_step_as_the_tool(self):
        for choice, index in (("different_approach", 1), ("spec_conflict", 2)):
            with self.subTest(choice=choice), _home():
                self.check_inconclusive_rounds(_Api(), _tools(), index)

    def check_inconclusive_rounds(self, api: _Api, tools: dict[str, Any], index: int) -> None:
        def spawn() -> dict[str, Any]:
            return _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Fix", body="Fix", unit="u1")

        def served(state: str) -> Optional[str]:
            """The assessment Card id of the one served step; list and detail agree on it and create nothing."""
            before = set(_cards())
            for _ in range(2):
                limit = api.unit()["retry_limit"]
                memo.clear()
                rows = api.client.get(f"{API}/v2/workstreams").json()["workstreams"]
                [listed] = [u["retry_limit"] for w in rows if w["workstream"] == WS for u in w["units"] if u["retry_limit"]]
                self.assertEqual((limit["state"], listed), (state, {k: limit[k] for k in rl.SUMMARY_KEYS}))
            self.assertEqual(set(_cards()), before)
            return limit["assessment"]["card"]["id"] if limit["assessment"] else None

        def refused(awaiting: str) -> Optional[str]:
            """The assessment Card id of a refused request that adds nothing, matching the Dashboard before and after."""
            before, card_id = set(_cards()), served(awaiting)
            out = spawn()
            self.assertEqual((out["ok"], out["retry_limit"]["awaiting"], out["retry_limit"]["assessment_task_id"]),
                             (False, awaiting, card_id), out)
            self.assertEqual((set(_cards()), served(awaiting)), (before, card_id))
            return card_id

        def lane(card_id: str, kind: str, n: int, build_id: str, verdict: Optional[str]) -> None:
            verify = {**card(card_id, kind, 10 + n, status="done" if verdict else "running"), "parents": (build_id,)}
            _seed([verify], {card_id: [run(verdict, [], head_sha=f"{n}" * 40)]} if verdict else {})

        def built(build_id: str, n: int) -> None:
            _complete(build_id, {"pr_number": 7, "repo": REPO, "head_sha": f"{n}" * 40})

        previous, acts = self._ready(api, tools)
        self.assertEqual(api.post({**_pins(acts[index]), "why": "Stream rows."}).status_code, 201)
        first = spawn()["task_id"]
        built(first, 3)
        lane("t_c3", "code", 3, first, "inconclusive")
        self.assertIsNone(refused("verify"))  # a Retry is left, but nothing was rejected
        with contextlib.closing(_db()) as conn, conn:
            conn.execute("UPDATE task_runs SET metadata = ? WHERE task_id = 't_c3'",
                         (json.dumps({"verdict": "reject", "findings": [], "head_sha": "3" * 40}),))
        final = spawn()
        self.assertIs(final["ok"], True, final)
        self.assertIsNone(refused("verify"))  # the last Retry runs
        built(final["task_id"], 4)
        self.assertIsNone(refused("verify"))  # done, no evidence of its round
        lane("t_c4", "code", 4, final["task_id"], "inconclusive")
        lane("t_h4", "behavior", 4, final["task_id"], None)
        self.assertIsNone(refused("verify"))  # one lane unfinished
        _complete("t_h4", {"verdict": "pass", "findings": [], "head_sha": "4" * 40})
        self.assertIsNone(served("not_started"))  # the previous decision's assessment does not stand in
        before = set(_cards())
        limit = spawn()["retry_limit"]
        current = limit["assessment_task_id"]
        self.assertEqual((limit["awaiting"], set(_cards()) - before), ("assessment", {current}))
        self.assertNotEqual(current, previous)
        self.assertEqual(refused("assessment"), current)
        _set(current, "running", started=1_790_000_000.0)
        self.assertEqual(refused("assessment"), current)
        _complete(current, {"outcome": "spec_conflict", "why": "w", "recommendation": "Narrow it."})
        self.assertEqual([refused("owner_decision") for _ in range(2)], [current, current])


class TestOwnerSurfaces(unittest.TestCase):
    def test_every_owner_surface_refusal_names_the_dashboard(self):
        from factonio.entrypoints import agent_tools_retry
        from factonio.orchestrator import retry_limit

        self.assertIn("the dashboard", retry_limit.OWNER_SURFACES)
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}), \
                self.assertRaisesRegex(PermissionError, "the dashboard"):
            retry_limit.record_retry_decision(REPO, WS, "u1", "t_x", "complete_fix", "w", actor="cli")
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}), \
                self.assertRaisesRegex(PermissionError, "the dashboard"):
            agent_tools_retry.record_approved_decision({}, lambda _k: True)
        blocked = agent_tools_retry.retry_decision_gate(None, {}, approvals_off=True, yolo=False,
                                                        interactive_human=False, register=lambda *_: None)
        self.assertIn("the dashboard", blocked["message"])
        self.assertIn("the dashboard", retry_limit._refusal_message("u1", "r", {
            "awaiting": "owner_decision", "assessment_task_id": "t_as", "retries_used": 1, "max_retries": 1}))
        tools = _tools()
        with _home():
            before = set(_cards())
            out = _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="t", body="b",
                             allow_retry_overflow=True)
            self.assertFalse(out["ok"])
            self.assertIn(retry_limit.OWNER_SURFACES, out["error"])
            api = _Api()
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                answers = [api.post({"confirmed": True}), api.client.post(f"{API}/retry-decision", content=b"{")]
            for res in answers:
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (403, "forbidden"))
                self.assertIn(retry_limit.OWNER_SURFACES, res.json()["detail"]["message"])
            self.assertEqual((set(_cards()), _rows("retry_limit_decision")), (before, []))
        for doc in ("docs/cli-and-tools.md", "docs/pipeline.md", "docs/ARCHITECTURE.md",
                    "skills/orchestrator/references/workflow-reference.md"):
            with self.subTest(doc=doc):
                self.assertTrue("POST /retry-decision" in (PLUGIN_ROOT / doc).read_text(encoding="utf-8"))


class TestDecidedAssessment(unittest.TestCase):
    def test_decided_assessment_is_not_offered_for_approval(self):
        import json
        import sqlite3
        from contextlib import closing

        from tests import test_retry_limit as limit

        session = limit.TestApprovalGatedTool()
        self.addCleanup(session.doCleanups)
        session.setUp()
        args = session.args
        card = args["assessment_card_id"]
        # Prior owner decision in the disposable fixture, not an approval in the calling session.
        evidence = {"schema": 1, "workstream": args["workstream"], "unit": args["unit"], "assessment_card_id": card,
                    "choice": args["choice"], "retries_used": 1, "max_retries": 1}
        with closing(sqlite3.connect(session.home / "plugin-data" / "factonio" / "trail.db")) as conn, conn:
            conn.execute("INSERT INTO decisions (id, ts, workstream, repo_slug, phase, card_id, actor, decision, "
                         "why, evidence_json, result) VALUES ('d_123456789abc', '2026-01-01T00:00:00Z', ?, "
                         "'acme-svc', 'build', ?, 'human', 'retry_limit_decision', ?, ?, 'recorded')",
                         (args["workstream"], card, args["why"], json.dumps(evidence)))
        before = limit._rows("retry_limit_decision")
        self.assertEqual([row["card_id"] for row in before], [card])
        with session._session():
            directive = session.hook(tool_name="factonio_record_retry_decision", args=args)
        self.assertEqual(limit._rows("retry_limit_decision"), before)
        self.assertEqual(directive["action"], "block")
        self.assertNotIn("rule_key", directive)
        self.assertIn(f"the owner already decided on assessment Card {card} (d_123456789abc); it is decided once",
                      directive["message"])

    def _proposal(self) -> tuple[Any, Any]:
        """An eligible interactive session over a done, undecided assessment, and its `pre_tool_call` proposal."""
        from tests import test_retry_limit as limit

        session = limit.TestApprovalGatedTool()
        self.addCleanup(session.doCleanups)
        session.setUp()

        def propose(**changed: Any) -> dict[str, Any]:
            with session._session():
                return session.hook(tool_name="factonio_record_retry_decision", args={**session.args, **changed})
        return session, propose

    def _decide(self, session: Any) -> str:
        """The owner's decision on the session's assessment through another surface; its id."""
        a = session.args
        return retry_limit.record_retry_decision(a["repo"], a["workstream"], a["unit"], a["assessment_card_id"],
                                                 a["choice"], "decided elsewhere", actor="cli")["decision_id"]

    def assert_not_asked(self, session: Any, directive: dict[str, Any], reason: str) -> None:
        self.assertEqual((directive["action"], "rule_key" in directive), ("block", False), directive)
        self.assertIn(reason, directive["message"])
        self.assertEqual((session.gate._PENDING_ESCALATIONS, session.gate._AUTHORIZED_ESCALATIONS), ({}, []))

    def test_other_arguments_on_a_decided_assessment_are_not_offered_either(self):
        session, propose = self._proposal()
        card_id, before = session.assess_id, _rows("retry_limit_decision")
        self.assertEqual(before, [])
        decided = self._decide(session)
        once = f"the owner already decided on assessment Card {card_id} ({decided}); it is decided once"
        for changed in ({}, {"why": "another wording"}, {"choice": "different_approach"},
                        {"assessment_card_id": f" {card_id} "}):
            with self.subTest(changed=changed):
                self.assert_not_asked(session, propose(**changed), once)
        for changed, reason in (({"unit": "u2"}, "is not the newest assessment Card"),
                                ({"choice": "maybe"}, "choice must be exactly one of")):
            with self.subTest(changed=changed):  # a wrong binding or choice keeps its own refusal
                self.assert_not_asked(session, propose(**changed), reason)
        self.assertEqual([r["id"] for r in _rows("retry_limit_decision")], [decided])

    def test_the_units_next_assessment_is_still_offered(self):
        from tests import test_retry_limit as limit

        session, propose = self._proposal()
        self._decide(session)
        limit._reject(limit._spawn(session.tools)["task_id"], "t_c3", 3)
        following = limit._spawn(session.tools)["retry_limit"]["assessment_task_id"]
        self.assertNotEqual(following, session.assess_id)
        self.assert_not_asked(session, propose(assessment_card_id=following), "is not done")
        _complete(following, _full_fix(following))
        directive = propose(assessment_card_id=following)
        self.assertEqual(directive["action"], "approve", directive)
        self.assertEqual(list(session.gate._PENDING_ESCALATIONS), [f"plugin_rule:{directive['rule_key']}"])
        self.assertEqual(len(_rows("retry_limit_decision")), 1)

    def test_an_unusable_trail_is_a_store_refusal_without_a_prompt_or_a_write(self):
        def files(root: Any) -> dict[str, Optional[bytes]]:
            return {p.name: p.read_bytes() if p.is_file() else None for p in root.glob("trail.db*")}

        for mode in ("feature", "quick"):
            for state, problem in (("missing", "missing"), ("corrupt", "corrupt"), ("directory", "not a regular file")):
                with self.subTest(mode=mode, state=state):
                    session, propose = self._proposal()
                    _mode(mode)
                    root = session.home / "plugin-data" / "factonio"
                    for path in root.glob("trail.db*"):
                        path.unlink()
                    if state == "corrupt":
                        (root / "trail.db").write_bytes(b"not a database" * 512)
                    elif state == "directory":
                        (root / "trail.db").mkdir()
                    before = files(root)
                    directive = propose()
                    self.assert_not_asked(session, directive, "the Decision Trail trail.db is ")
                    self.assertIn(problem, directive["message"])
                    self.assertEqual(files(root), before)

    def test_a_decision_recorded_after_the_prompt_refuses_the_approved_one(self):
        session, propose = self._proposal()
        directive = propose()
        self.assertEqual(directive["action"], "approve", directive)
        decided = self._decide(session)
        session.gate.post_approval_response(pattern_key=f"plugin_rule:{directive['rule_key']}", choice="once")
        refused = session._record(session.args)
        self.assertIs(refused["ok"], False, refused)
        self.assertIn(f"the owner already decided on assessment Card {session.assess_id} ({decided}); it is decided once",
                      refused["error"])
        self.assertIn("no human approval was granted", session._record(session.args)["error"])  # the consent is spent
        self.assertEqual([(r["id"], r["why"]) for r in _rows("retry_limit_decision")], [(decided, "decided elsewhere")])


if __name__ == "__main__":
    unittest.main()
