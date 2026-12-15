"""Unit `done-waiting-closure`: one Workstream closure rule (`metrics.workstream_closure`) behind the `/v2` status,
its ``status_reason`` and the spawn guard, plus manual Done (`orchestrator.workstream_done`) through
``POST /workstreams/{workstream}/done`` and ``factonio_mark_done`` (the CLI runs in tests/test_owner_cli_e2e.py)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import sys
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.metrics.workstream_closure import (  # noqa: E402
    manual_done_refusal,
    planned_unit_count,
    workstream_closure,
)
from tests.test_orchestrator_unit_guards import REPO, WS, _board, _merged, _register, _rows, _seed  # noqa: E402

API = "/api/plugins/factonio"


def _card(cid: str, status: str = "done", *, phase: str = "build", pr: Optional[int] = None,
          created: Any = 100.0) -> dict[str, Any]:
    return {"id": cid, "phase": phase, "status": status, "workstream": WS, "created_at": created, "body": "",
            "pr": {"repo": REPO, "number": pr} if pr else None}


def _prs(*numbers: int) -> list[dict[str, Any]]:
    return [{"repo": REPO, "number": n} for n in numbers]


class TestClosureRule(unittest.TestCase):
    def _close(self, cards: list[dict[str, Any]], merged: list[int], **kw: Any) -> tuple[Any, Any, Any]:
        res = workstream_closure(kw.pop("mode", "feature"), cards, _prs(*merged), **kw)
        return res["closed"], res["reason"], res["waiting_reason"]

    def test_planned_count_decides_done_and_between_units_waits(self):
        one_of_four = [_card("a", pr=1)]
        self.assertEqual(self._close(one_of_four, [1], planned_units=4), (False, None, "between_units"))
        both = [_card("a", pr=1), _card("b", pr=2)]
        self.assertEqual(self._close(both, [1, 2]), (False, None, "between_units"))  # unknown planned count
        self.assertEqual(self._close(both, [1, 2], planned_units=2), (True, "planned_units_merged", None))
        self.assertEqual(self._close(both, [1], planned_units=2), (False, None, None))  # a unit still unmerged
        live = [*both, _card("v", "running", phase="verify-code")]
        self.assertEqual(self._close(live, [1, 2], planned_units=2), (False, None, None))
        self.assertEqual(self._close([], [], planned_units=1), (False, None, None))

    def test_quick_counts_one_planned_unit(self):
        for quick in ({"marks": {"quick": True}}, {"mode": "quick"}):
            self.assertEqual(self._close([_card("a", pr=1)], [1], **quick), (True, "planned_units_merged", None))
        self.assertEqual(self._close([_card("a", pr=1)], [1], marks={"quick": 1}), (False, None, "between_units"))
        for bad in (None, 0, -1, True, "2", 2.0):
            self.assertIsNone(planned_unit_count(bad, False), bad)
        self.assertEqual((planned_unit_count(3, False), planned_unit_count(None, True)), (3, 1))

    def test_a_done_row_closes_until_a_newer_card_or_a_live_card(self):
        merged = [_card("a", pr=1)]
        self.assertEqual(self._close(merged, [1], marks={"marked_done_at": 200.7}), (True, "marked_done", None))
        self.assertEqual(self._close([_card("a", pr=1, created=200.0)], [1], marks={"marked_done_at": 200.7}),
                         (False, None, "between_units"))  # same second: reopened (fail closed)
        reopened = [*merged, _card("b", "running", pr=2, created=300.0)]
        self.assertEqual(self._close(reopened, [1], marks={"marked_done_at": 200.7}), (False, None, None))
        self.assertEqual(self._close([*merged, _card("c", "todo", created=50.0)], [1], marks={"marked_done_at": 200.7}),
                         (False, None, None))
        for bad in (float("nan"), float("inf"), "200", True, None):
            self.assertEqual(self._close(merged, [1], marks={"marked_done_at": bad}), (False, None, "between_units"), bad)
        self.assertEqual(self._close([_card("a", pr=1, created=None)], [1], marks={"marked_done_at": 200.7}),
                         (False, None, "between_units"))

    def test_investigation_closure_is_unchanged(self):
        define = [_card("d", phase="define")]
        self.assertEqual(self._close(define, [], mode="investigate", report_exists=True),
                         (True, "investigation_complete", None))
        self.assertEqual(self._close(define, [], mode="investigate", marks={"marked_done_at": 500.0}), (False, None, None))

    def test_manual_done_refusal_names_live_cards_and_open_units(self):
        self.assertIsNone(manual_done_refusal([_card("a"), _card("x", "archived"), _card("c", "cancelled")],
                                              [{"key": "u1", "state": "merged"}, {"key": "u2", "state": "closed"}]))
        res = manual_done_refusal([_card("b", "running"), _card("a", "blocked"), _card("c", "triage")],
                                  [{"key": "u1", "state": "open"}, {"key": "u2", "state": "unknown"},
                                   {"key": "u3", "state": None}, {"key": "u4", "state": "merged"}])
        assert res is not None
        self.assertEqual((res["live_card_ids"], res["open_unit_keys"]), (["a", "b", "c"], ["u1", "u2", "u3"]))
        self.assertIn("live card(s) a, b, c", res["error"])


@contextlib.contextmanager
def _home() -> Iterator[Any]:
    from factonio.projections import memo

    memo.clear()
    with isolated_hermes_home() as home:
        _register(home)
        yield home
    memo.clear()


def _client() -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from dashboard import plugin_api

    app = FastAPI()
    app.include_router(plugin_api.router, prefix=API)
    return TestClient(app)


def _status(client: Any) -> tuple[str, Optional[str]]:
    body = client.get(f"{API}/v2/workstreams/{WS}").json()
    listed = {w["workstream"]: w for w in client.get(f"{API}/v2/workstreams").json()["workstreams"]}[WS]
    assert (listed["status"], listed["status_reason"]) == (body["status"], body["status_reason"]), (listed, body)
    return body["status"], body["status_reason"]


def _finish(card_id: str, pr: int) -> None:
    """Mark a spawned card ``done`` with a run that published Change ``pr``."""
    with contextlib.closing(sqlite3.connect(_board())) as conn:
        conn.execute("UPDATE tasks SET status = 'done', created_at = 150 WHERE id = ?", (card_id,))
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                     "VALUES (?, 'factonio', 'completed', 150, 151, 'completed', ?)",
                     (card_id, json.dumps({"pr_number": pr, "repo": REPO})))
        conn.commit()


class TestOneRuleAcrossSurfaces(unittest.TestCase):
    def test_spawn_guard_and_v2_status_agree_between_units_and_once_done(self):
        from factonio.orchestrator import spawn_build_card, workstream_closure_status

        with _home():
            _seed([("t_plan", "[define] Plan", WS, "done", {"planned_units": 2}),
                   ("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
            _merged(5)
            client = _client()
            self.assertEqual(_status(client), ("waiting", "Between units"))
            self.assertFalse(workstream_closure_status(WS)["closed"])
            res = spawn_build_card(REPO, WS, "B", "Unit B")  # the next planned unit needs no override
            self.assertNotIn("closed_workstream_override", _rows("spawn_build", WS)[0]["evidence"])
            _finish(res["task_id"], 6)
            _merged(6)
            self.assertEqual(_status(client), ("done", None))
            self.assertEqual(workstream_closure_status(WS)["reason"], "planned_units_merged")
            with self.assertRaisesRegex(ValueError, r"is closed \(planned_units_merged\)"):
                spawn_build_card(REPO, WS, "C", "Unit C")

    def test_manual_done_over_http_is_recorded_once_served_at_once_and_reopened_by_a_spawn(self):
        from factonio.orchestrator import spawn_build_card

        with _home():
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
            _merged(5)
            client = _client()
            self.assertIn("workstream_done", client.get(f"{API}/status").json()["capabilities"])
            self.assertEqual(_status(client), ("waiting", "Between units"))
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True, "why": "Scope complete"})
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertEqual((body["ok"], body["done"], body["already_done"]), (True, True, False))
            (row,) = _rows("close_workstream", WS)
            self.assertEqual((row["id"], row["actor"], row["phase"], row["result"]),
                             (body["decision_id"], "human", "merge", "done"))
            self.assertEqual(row["evidence"]["units"], [{"key": "pr:acme/svc#5", "change_id": 5, "state": "merged"}])
            self.assertEqual((row["evidence"]["actor"], row["evidence"]["why"]), ("human", "Scope complete"))
            self.assertEqual(_status(client), ("done", None))  # the memoized view re-keys on the new row
            again = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(again.json(), {"ok": True, "done": True, "already_done": True,
                                            "decision_id": body["decision_id"]})
            self.assertEqual(len(_rows("close_workstream", WS)), 1)
            with self.assertRaisesRegex(ValueError, r"is closed \(marked_done\)"):
                spawn_build_card(REPO, WS, "Late", "Late unit")
            spawn_build_card(REPO, WS, "Late", "Late unit", allow_closed_workstream=True)
            self.assertIs(_rows("spawn_build", WS)[0]["evidence"]["closed_workstream_override"], True)
            self.assertNotEqual(_status(client)[0], "done")  # the new unit reopened it

    def test_refusals_and_invalid_requests_write_nothing(self):
        with _home():
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO}),
                   ("t_r", "[implement] B", WS, "running", None),
                   ("t_c", "[implement] C", WS, "done", {"pr_number": 7, "repo": REPO})])
            _merged(5)
            client = _client()
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 409, res.text)
            detail = res.json()["detail"]
            self.assertEqual((detail["code"], detail["refused"], detail["live_card_ids"]), ("conflict", True, ["t_r"]))
            self.assertEqual(len(detail["open_unit_keys"]), 2)  # B never published, C's Change #7 is not merged
            for bad in ({}, {"confirmed": False}, {"confirmed": True, "extra": 1}, {"confirmed": True, "why": " "},
                        {"confirmed": True, "why": "x" * 501}, {"confirmed": True, "why": "a\x00b"}, []):
                with self.subTest(body=bad):
                    self.assertEqual(client.post(f"{API}/workstreams/{WS}/done", json=bad).status_code, 422)
            self.assertEqual(client.post(f"{API}/workstreams/ws-none/done", json={"confirmed": True}).status_code, 404)
            self.assertEqual(client.post(f"{API}/workstreams/..%2Fx/done", json={"confirmed": True}).status_code // 100,
                             4)
            self.assertEqual(_rows("close_workstream"), [])
            with mock.patch("factonio.orchestrator.workstream_done.thread_cards", side_effect=sqlite3.OperationalError):
                res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 503)
            self.assertNotIn("/", json.dumps(res.json()["detail"]))
            self.assertEqual(_rows("close_workstream"), [])


class TestMarkDoneFailClosed(unittest.TestCase):
    def test_invalid_input_an_unreadable_board_and_a_failed_write_record_nothing(self):
        from factonio import trail
        from factonio.orchestrator.workstream_done import mark_workstream_done

        with _home():
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
            _merged(5)
            for kw in ({"workstream": "../x"}, {"workstream": 7}, {"workstream": WS, "actor": "worker"},
                       {"workstream": WS, "why": " "}, {"workstream": WS, "why": "a\x00b"}):
                with self.subTest(kw=kw):
                    res = mark_workstream_done(**kw)
                    self.assertEqual((res["ok"], res["done"], res["db_error"]), (False, False, False), res)
                    self.assertTrue(res["error"])
            res = mark_workstream_done(WS, idempotency_key="bad key")  # rejected by the Decision Trail
            self.assertEqual((res["ok"], res["refused"]), (False, False))
            self.assertIn("whitespace", res["error"])
            trail.log_decision_idempotent("note", workstream=WS, why="other request", idempotency_key="k-1")
            res = mark_workstream_done(WS, idempotency_key="k-1")
            self.assertEqual((res["ok"], res["refused"]), (False, True))
            with mock.patch("factonio.orchestrator.workstream_done.log_decision_idempotent",
                            side_effect=sqlite3.OperationalError("disk I/O error")):
                res = mark_workstream_done(WS)
            self.assertEqual((res["ok"], res["db_error"]), (False, True))
            self.assertNotIn("disk", res["error"])
            self.assertEqual(_rows("close_workstream"), [])
            _board().write_bytes(b"not a sqlite database" * 64)
            res = mark_workstream_done(WS)
            self.assertEqual((res["ok"], res["db_error"], res["not_found"]), (False, True, False))
            self.assertEqual(_rows("close_workstream"), [])


class TestMarkDoneTool(unittest.TestCase):
    def test_owner_tool_marks_done_as_agent_and_worker_sessions_never_get_it(self):
        from factonio.entrypoints import agent_tools, agent_tools_workflow

        class Ctx:
            def __init__(self, profile: str = "") -> None:
                self.profile_name, self.tools = profile, {}

            def register_tool(self, **kw: Any) -> None:
                self.tools[kw["name"]] = kw

        with _home():
            owner, worker = Ctx(), Ctx("factonio")
            agent_tools.register_tools(owner)
            agent_tools.register_tools(worker)
            self.assertIn("factonio_mark_done", owner.tools)
            self.assertNotIn("factonio_mark_done", worker.tools)
            self.assertNotIn("factonio_mark_done", agent_tools.WORKER_SAFE_TOOLS)
            handler = owner.tools["factonio_mark_done"]["handler"]
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
            _merged(5)
            with mock.patch.object(agent_tools_workflow, "in_worker_context", return_value=True):
                refused = json.loads(handler({"workstream": WS}))
            self.assertEqual(refused["ok"], False)
            self.assertIn("owner-only", refused["error"])
            self.assertEqual(_rows("close_workstream"), [])
            with mock.patch.object(agent_tools_workflow, "in_worker_context", return_value=False):
                done = json.loads(handler({"workstream": WS, "why": "No more units planned"}))
            self.assertEqual((done["done"], done["already_done"]), (True, False), done)
            self.assertEqual(_rows("close_workstream", WS)[0]["actor"], "agent")


if __name__ == "__main__":
    unittest.main()
