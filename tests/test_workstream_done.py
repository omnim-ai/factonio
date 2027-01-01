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
    done_in_force,
    manual_done_decision,
    manual_done_refusal,
    planned_unit_count,
    workstream_closure,
)
from tests._repo_fixtures import definition, delivery_history, seed_plan  # noqa: E402
from tests.test_orchestrator_unit_guards import REPO, WS, _board, _merged, _register, _seed  # noqa: E402
from tests._recorded import spawned_builds  # noqa: E402
from factonio import ledger  # noqa: E402


def _request(mode: str) -> None:
    from factonio.orchestrator.run_documents import record_request
    record_request(WS, None, repo=REPO, repository=REPO, mode=mode, card_id="t_define", title=WS, request="fixture")


def _done(ws: Optional[str] = None) -> list[ledger.Event]:
    return ledger.commands(["done"], [ws] if ws else None)

API = "/api/plugins/factonio"


def _card(cid: str, status: str = "done", *, phase: str = "build", pr: Optional[int] = None,
          created: Any = 100.0) -> dict[str, Any]:
    return {"id": cid, "phase": phase, "status": status, "workstream": WS, "created_at": created, "body": "",
            "pr": {"repo": REPO, "number": pr} if pr else None}


def _prs(*numbers: int) -> list[dict[str, Any]]:
    return [{"repo": REPO, "number": n} for n in numbers]


class TestClosureRule(unittest.TestCase):
    def _close(self, cards: list[dict[str, Any]], merged: list[int], **kw: Any) -> tuple[Any, Any, Any]:
        delivery = delivery_history(cards, _prs(*merged), kw.pop("planned_units", None))
        res = workstream_closure(kw.pop("mode", "feature"), cards, delivery, **kw)
        return res["closed"], res["reason"], res["waiting_reason"]

    def test_planned_count_decides_done_and_between_units_waits(self):
        one_of_four = [dict(_card("a", pr=1), unit="u1")]
        self.assertEqual(self._close(one_of_four, [1], planned_units=4), (False, None, "between_units"))
        both = [*one_of_four, dict(_card("b", pr=2), unit="u2")]
        self.assertEqual(self._close(both, [1, 2]), (False, None, "between_units"))  # unknown planned count
        self.assertEqual(self._close(both, [1, 2], planned_units=2), (True, "planned_units_merged", None))
        self.assertEqual(self._close(both, [1], planned_units=2), (False, None, None))  # a unit still unmerged
        live = [*both, _card("v", "running", phase="verify-code")]
        self.assertEqual(self._close(live, [1, 2], planned_units=2), (False, None, None))
        self.assertEqual(self._close([], [], planned_units=1), (False, None, None))

    def test_a_branch_leads_to_its_card_whatever_the_project_is_called(self):
        """Hermes names a worktree's branch after its project, and that need not be the Repository's slug."""
        from factonio.ledger.changes import claimants, landed_units
        from tests._repo_fixtures import seed_build

        events: list[ledger.Event] = []
        seed_build(WS, "t_a", None, repository=REPO, created=1, seq=1, events=events)
        for branch, own in (("another-project/t_a-build-it", True), ("another-project/t_b-build-it", False), ("t_a", False)):
            with self.subTest(branch=branch):
                self.assertEqual(claimants({WS: events}, {REPO.lower()}, branch), {WS} if own else set())
                self.assertEqual(claimants({WS: events}, {"acme/else"}, branch), set(), "the same name in another Repository")
                row = dict(repo_slug=REPO, workstream=WS, card_id="", seq=5, evidence=dict(
                    change_id=7, repo=REPO, is_cross_repository=False, head_repository=REPO, head_branch=branch))
                self.assertEqual(landed_units(events, [row], []).units[None] is row, own)

    def test_everybody_who_claims_a_change_has_a_say(self):
        from factonio.ledger.changes import claimants
        from tests._repo_fixtures import seed_build

        histories: dict[str, list[ledger.Event]] = {"ws-a": [], "ws-b": [], "ws-c": []}
        for (stream, events), number in zip(histories.items(), (7, 7, 8), strict=True):
            seed_build(stream, f"t_{stream}", None, repository=REPO, created=1, seq=1, events=events, handoff=dict(pr_number=number))
        self.assertEqual(claimants(histories, {REPO.lower()}, 7), {"ws-a", "ws-b"})

    def test_receipt_identity_and_a_question_that_is_left_open(self):
        from factonio.ledger.changes import landed_units
        from tests._repo_fixtures import seed_build

        events: list[ledger.Event] = []
        seed_build(WS, "t_a", None, repository=REPO, created=1, seq=1, events=events)
        hosted = dict(repo_slug=REPO, workstream=WS, card_id="t_a", seq=5, evidence=dict(change_id=7))
        self.assertIs(landed_units(events, [hosted], []).units[None], hosted)
        self.assertIsNone(landed_units(events, [dict(hosted, card_id="t_b")], []).units[None])
        self.assertIsNone(landed_units(events, [dict(hosted, evidence=dict(change_id=7, repo="acme/else"))], []).units[None],
                          "the same number in another Repository")
        local = dict(hosted, evidence=dict(change_id="topic", head_sha="a" * 40))
        seed_build(WS, "t_a", None, repository=REPO, created=1, seq=1, events=events,
                   handoff=dict(branch="topic", head_sha="a" * 40))
        self.assertIsNone(landed_units(events, [hosted], []).units[None])
        self.assertIsNone(landed_units(events, [dict(local, evidence=dict(change_id="topic", head_sha="b" * 40))], []).units[None])
        publication = dict(hosted, evidence=dict(repo=REPO, branch="topic", head_sha="a" * 40, change_id=7))
        self.assertIs(landed_units(events, [hosted], [publication]).units[None], hosted)
        self.assertTrue(workstream_closure("quick", [], landed_units(events, [local], []))["closed"])
        events.append(ledger.Event(5, "e_000000000005", WS, 5, "decision.asked", 1, "2026-01-01T00:00:00Z",
                                   "system", None, None, dict(kind="land", repo=REPO, session=None, digest="test",
                                   question="Land?", why="Reviewed", options=[], recommended=None, blocks=[])))
        self.assertTrue(workstream_closure("quick", [], landed_units(events, [local], []))["closed"], "finished work asks nothing")
        seed_build(WS, "t_b", None, repository=REPO, created=2, seq=2, events=events, handoff=dict(pr_number=8))
        self.assertFalse(workstream_closure("quick", [], landed_units(events, [local], []))["closed"])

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
        seen = {"marked_done_at": 200.7, "card_ids": ["a"]}  # the cards the Done row observed decide, not time
        self.assertEqual(self._close([_card("a", pr=1, created=900.0)], [1], marks=seen), (True, "marked_done", None))
        for cards in ([*merged, _card("b", created=200.0)], [{**_card("x", created=1.0), "id": None}]):
            self.assertEqual(self._close(cards, [1], marks=seen)[0], False)  # a card the row never saw reopens
        for bad in ("a", ["a", 1], {"a": 1}):
            self.assertEqual(self._close(merged, [1], marks={**seen, "card_ids": bad})[0], False, bad)
        legacy = {"marked_done_at": 200.7}  # a row without card_ids: only a strictly later card reopens
        self.assertEqual(self._close([_card("a", pr=1, created=200.0)], [1], marks=legacy)[0], True)
        self.assertEqual(self._close([_card("a", pr=1, created=201.0)], [1], marks=legacy)[0], False)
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

    def test_the_done_row_in_force_is_named_until_a_card_it_did_not_see_exists(self):
        marks = {"marked_done_at": 100.0, "marked_done_id": "d_1", "card_ids": ["t1"]}
        for want, inputs in (("d_1", {"cards": [{"id": "t1"}, None], "marks": marks}), (None, {"cards": [{"id": "t1"}, {"id": "t2"}], "marks": marks}),
                             (None, {"cards": [{"id": "t1"}], "marks": None}), (None, {})):
            with self.subTest(inputs=inputs):
                self.assertEqual(done_in_force(inputs), want)

    def test_manual_done_decision_applies_the_closure_rule_as_is_and_with_the_candidate_row(self):
        def decide(cards: list[dict[str, Any]], merged: list[int], **kw: Any) -> tuple[Any, Any, Any]:
            delivery = delivery_history(cards, _prs(*merged), kw.pop("planned_units", None))
            inputs = {"mode": kw.pop("mode", "feature"), "cards": cards, "delivery": delivery,
                      "marks": kw.pop("marks", None),
                      "report_exists": kw.pop("report_exists", False)}
            res = manual_done_decision(inputs, kw.pop("units", []), 500.0)
            return res["action"], res["decision_id"], res["card_ids"] if res["action"] == "write" else res["error"]

        merged = [dict(_card("a", pr=1), unit="u1"), _card("x", "archived")]
        self.assertEqual(decide(merged, [1]), ("write", None, ["a", "x"]))
        self.assertEqual(decide(merged, [1], planned_units=1), ("write", None, ["a", "x"]))
        held = {"marked_done_at": 400.0, "marked_done_id": "d_1", "card_ids": ["a", "x"]}
        self.assertEqual(decide(merged, [1], marks=held), ("already_done", "d_1", None))
        self.assertEqual(decide([*merged, _card("n")], [1], marks=held), ("write", None, ["a", "n", "x"]))
        live = decide([*merged, _card("n", "running")], [1], marks=held)
        self.assertEqual(live[:2], ("refuse", None))
        self.assertIn("live card(s) n", live[2])
        self.assertIn("unit(s) u1", decide(merged, [1], units=[{"key": "u1", "state": "open"}])[2])
        define = [_card("d", phase="define")]
        refused = decide(define, [], mode="investigate", marks=held)
        self.assertEqual(refused[:2], ("refuse", None))
        self.assertIn("report exists", refused[2])
        self.assertEqual(decide(define, [], mode="investigate", report_exists=True), ("write", None, ["d"]))
        self.assertEqual(decide([{**_card("a", pr=1), "id": 7}], [1])[0], "refuse")  # an unrecordable card id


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
    """Hand over the spawned Build before Hermes closes its Card."""
    from tests._repo_fixtures import handoff_build
    handoff_build(card_id, {"pr_number": pr, "repo": REPO, "branch": f"change-{pr}", "head_sha": "a" * 40})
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
            _seed([("t_plan", "[define] Plan", WS, "done", {"planned_units": 1})])
            seed_plan(WS, definition("a", "b"), repository=REPO, card="t_plan")
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})], body="- Unit: `a`\n")
            _merged(5)
            client = _client()
            self.assertEqual(_status(client), ("waiting", "Between units"))
            self.assertFalse(workstream_closure_status(WS)["closed"])
            # A landed Unit outside this plan cannot take B's place, even at the exact planned count.
            _seed([("t_extra", "[implement] Extra", WS, "done", {"pr_number": 7, "repo": REPO})], body="- Unit: `extra`\n")
            _merged(7)
            self.assertEqual(_status(client), ("waiting", "Between units"))
            self.assertFalse(workstream_closure_status(WS)["closed"])
            res = spawn_build_card(REPO, WS, "B", "Unit B", unit="b")  # the next planned unit needs no override
            self.assertNotIn("closed_workstream_override", spawned_builds(WS)[0]["evidence"])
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
            seed_plan(WS, definition("a", "b"), repository=REPO, card="t_define")
            self.assertIn("workstream_done", client.get(f"{API}/status").json()["capabilities"])
            self.assertEqual(_status(client), ("waiting", "Between units"))
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True, "why": "Scope complete"})
            self.assertEqual(res.status_code, 200, res.text)
            body = res.json()
            self.assertEqual((body["ok"], body["done"], body["already_done"]), (True, True, False))
            (row,) = _done(WS)
            self.assertEqual((row.id, row.actor, row.type, row.data["kind"]),
                             (body["decision_id"], "owner", "decision.made", "done"))
            self.assertEqual(row.data["units"], [{"key": "pr:acme/svc#5", "change_id": 5, "state": "merged"}])
            self.assertEqual((row.actor, row.data["note"], row.data["card_ids"]),
                             ("owner", "Scope complete", ["t_a"]))
            self.assertEqual(_status(client), ("done", None))  # the memoized view re-keys on the new row
            again = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(again.json(), {"ok": True, "done": True, "already_done": True,
                                            "decision_id": body["decision_id"]})
            self.assertEqual(len(_done(WS)), 1)
            with self.assertRaisesRegex(ValueError, r"is closed \(marked_done\)"):
                spawn_build_card(REPO, WS, "Late", "Late unit")
            spawn_build_card(REPO, WS, "Late", "Late unit", unit="b", allow_closed_workstream=True)
            self.assertIs(spawned_builds(WS)[0]["evidence"]["closed_workstream_override"], True)
            self.assertNotEqual(_status(client)[0], "done")  # the new unit reopened it

    def test_an_unconfirmed_build_holds_only_its_own_done(self):
        from factonio.ledger.changes import deliveries
        from factonio.ledger.builds import admit

        with _home():
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
            _merged(5)
            ledger.append(WS, lambda events: admit(events, unit="b", board="test", automatic=False,
                facts=dict(kind="build", reason="first_build", charge=0, decision_id=None, repo=REPO, slug="acme-svc")))
            client = _client()
            self.assertEqual(client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True}).status_code, 409)
            self.assertFalse(_done(WS))
            self.assertFalse(deliveries({WS: ledger.read(WS)}, ["other"])["other"].changes)

    def test_manual_done_settles_a_closed_rejected_change_until_a_live_card_reopens(self):
        from factonio.trail.gate_snapshots import build_gate_snapshot, write_gate_snapshot

        with _home():
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO}),
                   ("t_rej", "[verify:code] A", WS, "done", {"pr_number": 5, "repo": REPO, "verdict": "reject"})])
            snap = build_gate_snapshot(
                {"ok": True, "repo": REPO, "state": "CLOSED"}, repo_slug=REPO, forge="github", change_id=5,
                url=f"https://github.com/{REPO}/pull/5", entry_has_required_checks=False, source="manual_refresh",
                checked_at="2026-12-15T12:00:00+00:00")
            assert snap is not None
            write_gate_snapshot(snap)
            client = _client()
            self.assertEqual(_status(client)[0], "attention")
            self.assertEqual(client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True}).status_code, 409)
            from factonio.ledger import closures
            action = closures.request(WS, "close_change", "owner", repo=REPO, change_id=5)
            closures.settle(action, dict(workstream=WS, repo_slug=REPO, card_id="t_a", result="abandoned",
                                         evidence=dict(change_id=5, change_closed=True, repo=REPO)))
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual((res.status_code, res.json()["done"]), (200, True), res.text)
            self.assertEqual(_status(client), ("done", None))  # the closure outranks the historical rejection
            from factonio.orchestrator import spawn_build_card

            spawn_build_card(REPO, WS, "Late", "Late unit", allow_closed_workstream=True)
            self.assertEqual(_status(client)[0], "attention")  # a new card reopens: today's precedence decides again

    def test_done_in_the_second_an_existing_card_was_created_holds_until_a_new_card(self):
        with _home(), mock.patch("factonio.ledger.store.now_iso", return_value="1970-01-01T00:03:20.700000Z"):
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
            _merged(5)
            with contextlib.closing(sqlite3.connect(_board())) as conn:
                conn.execute("UPDATE tasks SET created_at = 200")  # the Done row's own second (200.7)
                conn.commit()
            client = _client()
            first = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True}).json()
            self.assertEqual((first["done"], first["already_done"]), (True, False), first)
            self.assertEqual(_status(client), ("done", None))
            again = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True}).json()
            self.assertEqual((again["already_done"], again["decision_id"]), (True, first["decision_id"]))
            self.assertEqual(len(_done(WS)), 1)
            from factonio.orchestrator import spawn_build_card

            late = spawn_build_card(REPO, WS, "Late", "Late unit", allow_closed_workstream=True)["task_id"]
            with contextlib.closing(sqlite3.connect(_board())) as conn:
                conn.execute("UPDATE tasks SET created_at = 200 WHERE id = ?", (late,))  # same second, after Done
                conn.commit()
            self.assertNotEqual(_status(client)[0], "done")

    def test_a_card_started_before_the_one_snapshot_refuses_even_once_done(self):
        from factonio.orchestrator import workstream_done as wd

        original = wd._snapshot
        for done_first in (False, True):
            def racing(*args: Any) -> Any:
                _seed([("t_live", "[define] Next", WS, "running", None)])  # starts after any earlier read
                return original(*args)

            with self.subTest(done_first=done_first), _home():
                _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
                _merged(5)
                if done_first:
                    self.assertTrue(wd.mark_workstream_done(WS)["done"])
                rows = len(_done(WS))
                with mock.patch.object(wd, "_snapshot", side_effect=racing):
                    res = wd.mark_workstream_done(WS)
                self.assertEqual((res["ok"], res["refused"], res["live_card_ids"]), (False, True, ["t_live"]), res)
                self.assertEqual(len(_done(WS)), rows)
                self.assertEqual(_status(_client())[0], "in_progress")

    def test_a_card_created_after_the_snapshot_is_not_covered_by_the_row(self):
        from factonio.orchestrator import workstream_done as wd

        original = wd._snapshot

        def late_card(*args: Any) -> Any:
            read = original(*args)
            with contextlib.closing(sqlite3.connect(_board())) as db, db:
                db.execute("INSERT INTO tasks (id,title,body,assignee,status,tenant,skills,created_at) "
                           "VALUES ('t_late','[define] Next','','factonio','todo',?,'[\"factonio:define\"]',100)", (WS,))
            return read

        with _home():
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
            _merged(5)
            with mock.patch.object(wd, "_snapshot", side_effect=late_card):
                res = wd.mark_workstream_done(WS)
            (row,) = _done(WS)
            self.assertEqual((res["decision_id"], row.data["card_ids"]), (row.id, ["t_a"]))
            self.assertNotEqual(_status(_client())[0], "done")  # the unobserved card reopens the workstream

    def test_concurrent_done_requests_record_one_row_and_the_losers_are_already_done(self):
        import time
        from concurrent.futures import ThreadPoolExecutor

        from factonio.orchestrator import workstream_done as wd

        original = wd._snapshot

        def slow(*args: Any) -> Any:
            read = original(*args)
            time.sleep(0.05)  # widen the read-to-write window: the write transaction must serialize the requests
            return read

        with _home():
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})])
            _merged(5)
            with mock.patch.object(wd, "_snapshot", side_effect=slow), ThreadPoolExecutor(4) as pool:
                results = list(pool.map(lambda _: wd.mark_workstream_done(WS), range(4)))
            (row,) = _done(WS)
            self.assertTrue(all(r["ok"] and r["done"] and r["decision_id"] == row.id for r in results), results)
            self.assertEqual(sorted(r["already_done"] for r in results), [False, True, True, True])
            from factonio.orchestrator import spawn_build_card

            late = spawn_build_card(REPO, WS, "Late", "Late unit", allow_closed_workstream=True)["task_id"]
            _finish(late, 6)
            _merged(6)
            reopened = wd.mark_workstream_done(WS)  # the old row no longer holds: a new closure generation
            self.assertEqual((reopened["already_done"], len(_done(WS))), (False, 2), reopened)

    def test_an_investigation_without_its_report_refuses_and_stays_waiting(self):
        with _home():
            _seed([("t_define", "[define] Investigate", WS, "done", None)])
            _request("investigate")
            client = _client()
            self.assertEqual(_status(client)[0], "waiting")
            res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 409, res.text)
            self.assertIn("report exists", res.json()["detail"]["message"])
            self.assertEqual((_status(client)[0], _done(WS)), ("waiting", []))

    def test_every_done_success_is_served_done_and_every_refusal_writes_nothing(self):
        from factonio.ledger.observations import handoff

        build = ("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO})
        investigate = [("t_define", "[define] Investigate", WS, "done", None)]
        states: dict[str, tuple[list[Any], bool, bool]] = {  # cards, merged #5, investigate
            "between_units": ([build], True, False),
            "planned_reached": ([("t_plan", "[define] Plan", WS, "done", {"planned_units": 1}), build], True, False),
            "live_card": ([build, ("t_r", "[implement] B", WS, "running", None)], True, False),
            "open_change": ([build], False, False),
            "investigation_no_report": (investigate, False, True),
            "investigation_reported": (investigate, False, True),
        }
        for name, (cards, merged, investigation) in states.items():
            with self.subTest(state=name), _home():
                if name == "planned_reached":
                    seed_plan(WS, definition("a"), repository=REPO, card="t_plan")
                _seed(cards, body="- Unit: `a`\n" if name == "planned_reached" else "")
                if merged:
                    _merged(5)
                if investigation:
                    _request("investigate")
                if name == "investigation_reported":
                    ledger.append(WS, lambda events: handoff(events, dict(kind="report", card_id="t_define", root_cause="Found it.")))
                client = _client()
                for attempt in range(2):  # the second request sees the first one's outcome
                    rows = len(_done(WS))
                    res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
                    if res.status_code == 200:
                        self.assertEqual(_status(client)[0], "done", (name, attempt, res.json()))
                    else:
                        self.assertEqual(len(_done(WS)), rows, (name, attempt, res.text))
                outcomes = (res.status_code, res.json().get("already_done"))
                self.assertEqual(outcomes[0] == 200, name in {"between_units", "planned_reached",
                                                              "investigation_reported"}, (name, outcomes))

    def test_refusals_and_invalid_requests_write_nothing(self):
        with _home():
            _seed([("t_a", "[implement] A", WS, "done", {"pr_number": 5, "repo": REPO}),
                   ("t_c", "[implement] C", WS, "done", {"pr_number": 7, "repo": REPO})])
            _seed([("t_r", "[implement] B", WS, "running", None)], body="- Unit: `b`\n")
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
            self.assertEqual(_done(), [])
            with mock.patch("factonio.orchestrator.workstream_done.thread_cards", side_effect=sqlite3.OperationalError):
                res = client.post(f"{API}/workstreams/{WS}/done", json={"confirmed": True})
            self.assertEqual(res.status_code, 503)
            self.assertNotIn("/", json.dumps(res.json()["detail"]))
            self.assertEqual(_done(), [])


class TestMarkDoneFailClosed(unittest.TestCase):
    def test_invalid_input_an_unreadable_board_and_a_failed_write_record_nothing(self):
        from factonio.verification.decision_host import terms_digest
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
            key = "done:" + terms_digest({"key": "k-1"})
            ledger.append(WS, lambda _: [ledger.New("note.recorded", "system", {"text": "other request"}, key=key)])
            res = mark_workstream_done(WS, idempotency_key="k-1")
            self.assertEqual((res["ok"], res["refused"]), (False, True))
            with mock.patch("factonio.ledger.append",
                            side_effect=sqlite3.OperationalError("disk I/O error")):
                res = mark_workstream_done(WS)
            self.assertEqual((res["ok"], res["db_error"]), (False, True))
            self.assertNotIn("disk", res["error"])
            self.assertEqual(_done(), [])
            _board().write_bytes(b"not a sqlite database" * 64)
            res = mark_workstream_done(WS)
            self.assertEqual((res["ok"], res["db_error"], res["not_found"]), (False, True, False))
            self.assertEqual(_done(), [])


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
            self.assertIn("Workers cannot mark work Done", refused["error"])
            self.assertEqual(_done(), [])
            with mock.patch.object(agent_tools_workflow, "in_worker_context", return_value=False):
                done = json.loads(handler({"workstream": WS, "why": "No more units planned"}))
            self.assertEqual((done["done"], done["already_done"]), (True, False), done)
            self.assertEqual(_done(WS)[0].actor, "orchestrator")


if __name__ == "__main__":
    unittest.main()
