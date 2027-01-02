"""The guarded release of one saved answer's exact worker wait, on disposable boards through the real Hermes.

`-k control|identity|race|correction|landing|guard_fault|trail_locked|recovery|isolation` selects one
contract. The verbose log names each board transition with its status and its event, comment and run deltas.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, fields, replace
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from tests._env import BEHAVIOR_PLUGIN_CONFIG, PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.orchestrator import guarded_resume as shell
from factonio.projections import guarded_resume as core
from factonio.projections import interventions as iv

REQUEST = {"kind": "decision", "headline": "Which cases must stay fast?", "why": "The contract gates them.",
           "options": [{"id": "one", "label": "1x only", "consequence": "One contract."},
                       {"id": "two", "label": "1x and 2x", "consequence": "Three contracts."}],
           "recommendation": {"option_id": "two", "why": "Covers a loaded host."}}


# --- the pure decision -----------------------------------------------------------------------------------------------


def _request_row(rid: str, *, run: Any = 7, after: str | None = None, by: tuple[str, ...] = (), **kw: Any) -> dict[str, Any]:
    evidence = {**REQUEST, "attempts": [], "evidence": [], "schema": 1, "run_id": run}
    return {"id": rid, "decision": "intervention_request", "workstream": "ws", "actor": "worker", "result": "recorded",
            "supersedes_id": after, "superseded_by": list(by), "evidence": evidence, **kw}


def _event(eid: int, kind: str, run: Any = None, payload: Any = None) -> dict[str, Any]:
    return {"id": eid, "kind": kind, "run_id": run, "payload": payload}


BLOCK = {"reason": "r", "kind": "needs_input", "recurrences": 1, "source_status": "ready"}


class TestDecision(unittest.TestCase):
    """Every fact the proof needs, one wrong value at a time."""

    def setUp(self) -> None:
        self.trail: dict[str, Any] = {
            "boards": [{"decision": "request.accepted", "evidence": {"board": "/b/kanban.db"}}],
            "requests": [_request_row("d_old", run=5), _request_row("d_1", by=("d_2",)), _request_row("d_2", after="d_1")]}
        from factonio.config.config.settings import private_digest
        self.trail["terms"] = private_digest(self.trail["requests"][-1]["evidence"])
        request, _ = iv.validate_request(self.trail["requests"][-1]["evidence"])
        assert request is not None
        self.wait = core.SavedWait(board="/b/kanban.db", generation="g", device=3, workstream="ws", card_id="t_a",
                                   block_event_id=20, run_id=7, request_id="d_2", terms_digest=self.trail["terms"],
                                   comment_id=4)
        self.board: dict[str, Any] = {
            "task": {"id": "t_a", "workstream": "ws", "assignee": "factonio", "status": "blocked",
                     "block_kind": "needs_input", "block_recurrences": 1, "scheduled_until": None, "claim_lock": None,
                     "claim_expires": None, "worker_pid": None, "current_run_id": None},
            "skills": ["factonio:build"],
            "events": [_event(9, "blocked", 5, BLOCK), _event(10, "claimed", 7, {"run_id": 7}),
                       _event(20, "blocked", 7, dict(BLOCK)), _event(21, "commented", None, {"len": 3})],
            "runs": [{"id": 5, "profile": "factonio", "status": "blocked", "outcome": "blocked", "ended_at": 90},
                     {"id": 7, "profile": "factonio", "status": "blocked", "outcome": "blocked", "ended_at": 100}],
            "comment": {"id": 4, "task_id": "t_a"}}

    def _refused(self, want: str, **board: Any) -> None:
        with self.subTest(want, **{k: str(v)[:80] for k, v in board.items()}):
            self.assertEqual(core.board_refusal(self.wait, {**self.board, **board}), want)

    def test_identity_the_exact_wait_is_accepted(self):
        self.assertIsNone(core.board_refusal(self.wait, self.board))
        self.assertIsNone(core.trail_refusal(self.wait, self.trail))

    def test_identity_malformed_evidence_is_never_constructed_and_never_echoed(self):
        for field in fields(core.SavedWait):
            text = field.type == "str"
            for bad in ((None, "", "  ", "a\0b", 7, b"x", True) if text else (None, 0, -1, True, 1.0, "7", float("nan"))):
                with self.subTest(field=field.name, bad=repr(bad)), self.assertRaises(ValueError) as caught:
                    replace(self.wait, **{field.name: bad})
                self.assertEqual(str(caught.exception), f"{field.name}: malformed saved wait evidence")
        self.assertEqual(replace(self.wait, device=1).device, 1)

    def test_identity_evidence_and_outcomes_cannot_be_retargeted(self):
        for value, name in ((self.wait, "card_id"), (core.ResumeOutcome("unknown", "x"), "state"), (core.Grant("ready", 1), "landing")):
            with self.assertRaises(FrozenInstanceError):
                setattr(value, name, "other")

    def test_identity_card_facts(self):
        self._refused("card_mismatch", task=None)
        wrong = {"card_mismatch": {"id": "t_b", "workstream": "other"}, "not_a_worker_card": {"assignee": "nora"},
                 "not_waiting": {"status": "scheduled", "block_kind": "capability"},
                 "card_active": {"scheduled_until": 1, "claim_lock": "l", "claim_expires": 1, "worker_pid": 1,
                                 "current_run_id": 7},
                 "block_mismatch": {"block_recurrences": 2}}
        for want, columns in wrong.items():
            for column, value in columns.items():
                self._refused(want, task={**self.board["task"], column: value})
        self._refused("not_a_worker_card", skills=["other:build"])

    def test_identity_run_facts(self):
        earlier, run = self.board["runs"]
        for runs in ([], [earlier], [earlier, run, {**run, "id": 8}], [{**earlier, "ended_at": None}, run],
                     *([earlier, {**run, k: v}] for k, v in {"ended_at": None, "status": "done", "outcome": "reclaimed",
                                                             "profile": "nora"}.items())):
            self._refused("run_mismatch", runs=runs)

    def test_identity_block_event_facts(self):
        old, claim, block, comment = self.board["events"]
        payloads = [None, "unreadable", {}, {**BLOCK, "kind": "capability"}, {**BLOCK, "recurrences": True},
                    {**BLOCK, "recurrences": 0}, {**BLOCK, "source_status": "review"}, {**BLOCK, "classified_in_place": True},
                    {k: v for k, v in BLOCK.items() if k != "reason"}]
        variants = [[old, claim, {**block, "payload": p}, comment] for p in payloads]
        variants += [[old, block, comment], [old, claim, comment], [old, claim, claim, block], [old, claim, block, {**block, "id": 22}],
                     [old, {**claim, "id": 20}, block], [old, {**claim, "id": 30}, block], [old, claim, {**block, "id": 19}],
                     [old, claim, {**block, "run_id": 5}], [old, {**claim, "payload": {"run_id": 6}}, block],
                     [old, {**claim, "payload": None}, block],
                     [old, {**claim, "payload": {"run_id": 7, "source_status": "x"}},
                      {**block, "payload": {**BLOCK, "source_status": "x"}}]]
        for events in variants:
            self._refused("block_mismatch", events=events)

    def test_identity_only_plain_evidence_may_follow_the_block(self):
        link = {"parent": "t_p", "child": "t_a"}
        for kind, run, payload in (("commented", None, None), ("attached", None, {}), ("terminal_worker_reaped", 7, {}),
                                   ("linked", None, link)):
            events = [*self.board["events"], _event(30, kind, run, payload)]
            self.assertIsNone(core.board_refusal(self.wait, {**self.board, "events": events}), kind)
        for run in (None, 5, 8):
            self._refused("wait_changed", events=[*self.board["events"], _event(30, "terminal_worker_reaped", run, {})])
        for kind, payload in (("unblocked", None), ("scheduled", {}), ("assigned", {}), ("brand_new_kind", {}),
                              ("linked", None), ("linked", {**link, "child": "t_b"}), ("linked", {**link, "gated": True})):
            self._refused("wait_changed", events=[*self.board["events"], _event(30, kind, None, payload)])

    def test_identity_only_the_asking_workers_own_result_may_follow_the_block(self):
        old, claim, block, comment = self.board["events"]
        claim = {**claim, "payload": {"run_id": 7, "lock": "h:1"}}
        own = {"pid": 42, "claim_lock": "h:1"}
        stale, bound = _event(11, "worker_bound", 7, {**own, "pid": 41}), _event(12, "worker_bound", 7, own)
        result = _event(30, "worker_result", 7, {**own, "exit_code": 0, "last_output": "asked"})
        asked = [old, claim, stale, bound, block, comment]
        for events in ([*asked, result], [*asked, result, _event(31, "commented")],
                       [old, claim, bound, {**result, "id": 13}, block, comment, result]):
            self.assertIsNone(core.board_refusal(self.wait, {**self.board, "events": events}))
        payloads = [None, "unreadable", {}, {**own, "pid": 41}, {**own, "claim_lock": "h:2"},
                    {"pid": 42}, {"claim_lock": "h:1"}]
        results = [*({**result, "payload": p} for p in payloads), *({**result, "run_id": r} for r in (None, 5, 8))]
        variants = [[*asked, r] for r in results]
        variants += [[*asked, result, {**result, "id": 31}], [*asked, result, _event(31, "brand_new_kind", 7, own)],
                     [*asked, result, _event(31, "unblocked")], [old, claim, block, comment, result],
                     [old, claim, {**bound, "run_id": 5}, block, result], [old, claim, {**bound, "payload": None}, block, result],
                     [old, claim, bound, stale, block, result],
                     [old, {**claim, "payload": {"run_id": 7, "lock": "h:2"}}, bound, block, result],
                     [old, {**claim, "payload": {"run_id": 7}}, bound, block, result]]
        for pid, lock in ((True, "h:1"), (0, "h:1"), ("42", "h:1"), (42, None), (42, 7)):  # equal on every side, never valid
            same = {"pid": pid, "claim_lock": lock}
            variants.append([old, {**claim, "payload": {"run_id": 7, "lock": lock}}, {**bound, "payload": same}, block,
                             {**result, "payload": same}])
        for events in variants:
            self._refused("wait_changed", events=events)
        released = [*asked, result, _event(40, "unblocked")]
        self.assertTrue(core.released_event(self.wait, {**self.board, "events": released}, core.Grant("ready", 40)))

    def test_identity_answer_comment(self):
        for comment in (None, {"id": 5, "task_id": "t_a"}, {"id": 4, "task_id": "t_b"}):
            self._refused("answer_missing", comment=comment)

    def test_identity_board_history(self):
        start = self.trail["boards"][0]
        pause = {"decision": "pause_workstream", "evidence": {"board": "/b/kanban.db"}}
        self.assertIsNone(core.trail_refusal(self.wait, {**self.trail, "boards": [start, pause]}))
        for boards in ([], [pause], [{**start, "evidence": {}}], [start, {**pause, "evidence": {"board": "/other.db"}}],
                       [start, {**pause, "evidence": {"value": 1}}], [{**start, "evidence": {"board": "/other.db"}}, start]):
            with self.subTest(boards=boards):
                self.assertEqual(core.trail_refusal(self.wait, {**self.trail, "boards": boards}), "board_unproven")

    def test_identity_request_revision(self):
        old, first, last = self.trail["requests"]
        evidence = last["evidence"]
        unproven = {
            "none": [old], "legacy": [], "duplicate": [old, {**first, "superseded_by": []}, {**last, "supersedes_id": None}],
            "superseded": [old, first, {**last, "superseded_by": ["d_3"]}], "forked": [first, {**last, "supersedes_id": "d_0"}],
            "lost first": [old, last], "role drift": [first, last, _request_row("d_r", decision="role_drift")],
            "later run": [first, last, _request_row("d_3", run=8)], "unreadable": [first, last, _request_row("d_3", evidence={})],
            "string run": [first, last, _request_row("d_3", run="7")], "bool run": [_request_row("d_3", run=True), first, last],
            "other workstream": [first, {**last, "workstream": "other"}], "other actor": [first, {**last, "actor": "human"}],
            "other result": [first, {**last, "result": "x"}],
            "schema": [first, {**last, "evidence": {**evidence, "schema": 2}}],
            "invalid first": [{**first, "evidence": {**evidence, "options": []}}, last]}
        for name, rows in unproven.items():
            with self.subTest(name):
                self.assertEqual(core.trail_refusal(self.wait, {**self.trail, "requests": rows}), "request_unproven")
        changed = {"terms": [first, {**last, "evidence": {**evidence, "why": "Another reason."}}],
                   "revision": [first, {**last, "superseded_by": ["d_3"]}, _request_row("d_3", after="d_2")]}
        for name, rows in changed.items():
            with self.subTest(name):
                from factonio.config.config.settings import private_digest
                trail = dict(self.trail, requests=rows, terms=private_digest(rows[-1]["evidence"]))
                self.assertEqual(core.trail_refusal(self.wait, trail), "request_changed")

    def test_only_a_proven_loop_can_be_specified_and_promoted(self):
        old, claim, block, comment = self.board["events"]
        for count in (2, 3):
            wait = replace(self.wait, recurrences=count)
            payload = dict(BLOCK, recurrences=count, limit=2)
            loop = dict(block, kind="block_loop_detected", payload=payload)
            task = dict(self.board["task"], status="triage", block_recurrences=count)
            events = [old, claim, loop, comment]
            board = dict(self.board, task=task, events=events)
            self.assertIsNone(core.board_refusal(wait, board))
            self.assertEqual(core.board_refusal(self.wait, board), "block_mismatch")
            self.assertTrue(core.landing_allowed(wait, board, "todo"))
            self.assertFalse(core.landing_allowed(wait, board, "ready"))
            for bad in (dict(payload, limit=1), dict(payload, limit=2.0), dict(payload, kind="capability"),
                        dict(payload, requested_kind="dependency"), BLOCK):
                changed = dict(board, events=[old, claim, dict(loop, payload=bad), comment])
                self.assertEqual(core.board_refusal(wait, changed), "block_mismatch")
            grant = core.Grant("todo", 40)
            specified = _event(40, "specified")
            queued = dict(board, task=dict(task, status="todo"), events=[*events, specified])
            self.assertTrue(core.released_event(wait, queued, grant))
            self.assertTrue(core.promotion_allowed(wait, queued, grant, "ready"))
            self.assertFalse(core.promotion_allowed(wait, queued, grant, "review"))
            for wrong in (dict(specified, kind="unblocked"), dict(specified, payload={"changed_fields": ["title"]}),
                          dict(specified, run_id=7), dict(specified, id=41)):
                changed = dict(queued, events=[*events, wrong])
                self.assertFalse(core.released_event(wait, changed, grant))
                self.assertFalse(core.promotion_allowed(wait, changed, grant, "ready"))

            recovery = _event(39, "triage_escalation_recovered")
            reset = dict(queued["task"], block_kind=None, block_recurrences=0)
            recovered = dict(board, task=reset, events=[*events, recovery, specified])
            pair = core.Grant("todo", 40, recovered=True)
            self.assertTrue(core.released_event(wait, recovered, pair))
            self.assertFalse(core.released_event(wait, recovered, grant))
            self.assertFalse(core.released_event(wait, queued, pair))
            self.assertTrue(core.promotion_allowed(wait, recovered, pair, "ready"))
            for wrong_task in (dict(reset, block_kind="needs_input"), dict(reset, block_recurrences=count),
                               dict(reset, worker_pid=7), dict(reset, status="triage")):
                self.assertFalse(core.promotion_allowed(wait, dict(recovered, task=wrong_task), pair, "ready"))
            for wrong_moves in ([recovery], [dict(recovery, run_id=7), specified], [dict(recovery, payload={}), specified],
                                [recovery, dict(specified, id=41)], [recovery, dict(specified, run_id=7)],
                                [recovery, dict(specified, payload={})], [recovery, dict(specified, kind="unblocked")]):
                self.assertIsNone(core.first_release(wait, dict(recovered, events=[*events, *wrong_moves])))

    def test_landing_and_receipt_rules(self):
        old, claim, block, comment = self.board["events"]
        review = {**self.board, "events": [old, {**claim, "payload": {"run_id": 7, "source_status": "review"}},
                                           {**block, "payload": {**BLOCK, "source_status": "review"}}, comment]}
        for board, allowed in ((self.board, {"ready", "todo"}), (review, {"review", "todo"})):
            for landing in ("ready", "todo", "review", "running", "done", None):
                self.assertEqual(core.landing_allowed(self.wait, board, landing), landing in allowed, landing)
        self.assertFalse(core.landing_allowed(self.wait, {**self.board, "events": []}, "todo"))
        later = _event(41, "claimed", 9, {})
        cases = [(self.board, "ready", None), (self.board, "todo", {"status": "todo", "resume_status": "ready"}),
                 (review, "review", {"status": "review", "resume_status": "review"}),
                 (review, "todo", {"status": "todo", "resume_status": "review"})]
        for board, landing, payload in cases:
            def held(event: dict[str, Any], *more: Any, board: Any = board, landing: str = landing) -> bool:
                return core.released_event(self.wait, {**board, "events": [*board["events"], event, *more]},
                                           core.Grant(landing, 40))
            exact = _event(40, "unblocked", None, payload)
            self.assertTrue(held(exact))
            self.assertTrue(held(exact, later))
            self.assertFalse(held(_event(39, "scheduled"), exact))
            for wrong in ({"id": 39}, {"kind": "promoted"}, {"run_id": 7}, {"payload": {"status": "x"}}):
                self.assertFalse(held({**exact, **wrong}), wrong)
        self.assertFalse(core.released_event(self.wait, self.board, core.Grant("ready", 40)))
        self.assertFalse(core.released_event(self.wait, {**self.board, "events": [_event(40, "unblocked")]},
                                             core.Grant("ready", 40)))


# --- real boards -----------------------------------------------------------------------------------------------------


def _digest(path: Path) -> list[Any]:
    """Every row and permanent schema object of a store, read by an independent connection."""
    with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        return list(conn.iterdump())


def _schema(path: Path) -> list[Any]:
    with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY 1, 2").fetchall()


def _locked(path: Path) -> bool:
    """Whether another connection holds the store's writer right now."""
    with contextlib.closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            return "locked" in str(exc)
        conn.execute("ROLLBACK")
        return False


class TestGuardedResume(unittest.TestCase):
    def setUp(self) -> None:
        from hermes_cli.plugins import PluginManager

        from tests.test_workstream_modes import _register

        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home(stores=True))
        stack.enter_context(mock.patch.dict(os.environ, {"HERMES_PROFILE": ""}))
        for key in ("HERMES_TENANT", "HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID"):
            os.environ.pop(key, None)
        (self.home / "plugins").mkdir(parents=True, exist_ok=True)
        os.symlink(str(PLUGIN_ROOT), str(self.home / "plugins" / "factonio"))
        (self.home / "config.yaml").write_text(BEHAVIOR_PLUGIN_CONFIG, encoding="utf-8")
        self.mgr = PluginManager()
        self.mgr.discover_and_load(force=True)
        self.assertEqual(self.mgr.failed_loads(), [])
        _register(self.home)
        self.board = Path(os.path.realpath(self.home / "kanban.db"))
        self.trail = self.home / "plugin-data" / "factonio" / "ledger.db"
        self.cards = 0

    # -- fixtures: public Hermes and Factonio operations only --------------------------------------------------------

    def _kb(self, name: str, *args: Any, **kw: Any) -> Any:
        """One public Hermes board operation by another client, on its own connection."""
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(db_path=self.board) as conn:
            return getattr(kanban_db, name)(conn, *args, **kw)

    def _ask(self, card: str, run: int, **changes: Any) -> dict[str, Any]:
        """One registered `factonio_request_intervention` call of the worker run."""
        from tools.registry import registry

        # `mock.patch.dict` would restore by clearing os.environ for an instant, and a resume waiting on another thread
        # would then look for the Trail in another home (#790): touch only these two keys.
        worker = {"HERMES_KANBAN_TASK": card, "HERMES_KANBAN_RUN_ID": str(run)}
        saved = {key: os.environ.get(key) for key in worker}
        os.environ.update(worker)
        try:
            out = registry.dispatch("factonio_request_intervention", {**REQUEST, **changes}, scope=self.mgr.scope_key)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        return dict(json.loads(out))

    def _card(self) -> str:
        from factonio.orchestrator import start_workstream

        self.cards += 1
        return str(start_workstream("acme/sample", f"Ask {self.cards}", mode="feature",
                                    issue_number=300 + self.cards)["task_id"])

    def _wait(self, card: str | None = None, *, review: bool = False) -> core.SavedWait:
        """A worker's structured question, its ``needs_input`` block and the owner's saved answer comment."""
        card = card or self._card()
        if review:
            self.assertTrue(self._kb("request_review", card, summary="built"))
        claimed = self._kb("claim_review_task" if review else "claim_task", card)
        run = int(claimed.current_run_id)
        self.assertTrue(self._ask(card, run)["ok"])
        self.assertTrue(self._kb("block_task", card, reason="Which cases?", kind="needs_input", expected_run_id=run))
        comment = self._kb("add_comment", card, "owner", "Use both.")
        return self._saved(card, run, comment)

    def _managed_wait(self) -> tuple[core.SavedWait, Callable[..., None]]:
        """`_wait` asked by a worker Hermes bound to its run. Returns it and ``end``, after which Hermes has recorded the
        ``worker_result`` of that worker. It is recorded through the host's failed-worker entry: the normal one shares
        its writer, but importing it may relaunch this process to repair the Hermes install."""
        from gateway import session_kanban

        card = self._card()
        claimed = self._kb("claim_task", card)
        run = int(claimed.current_run_id)
        context = {"board": "default", "db": str(self.board), "task_id": card, "run_id": run, "claim_lock": claimed.claim_lock,
                   "workspace": str(self.home), "workspaces_root": str(self.home), "profile": "factonio", "branch": None,
                   "tenant": None, "goal_mode": False, "max_runtime_seconds": None}
        frame = {"policy": {"source": "kanban", "kanban_json": json.dumps(context)}}
        with contextlib.chdir(self.home), mock.patch.dict(os.environ):  # binding points the process at the run
            session_kanban.bind_worker_context(frame)
        ended: list[Any] = []

        def end(*_: Any) -> None:
            if not ended:
                ended.append(session_kanban.record_start_failure(frame, RuntimeError("ended")))

        self.addCleanup(end)  # also stops the host's watch thread of a worker that never ended
        self.assertTrue(self._ask(card, run)["ok"])
        self.assertTrue(self._kb("block_task", card, reason="Which cases?", kind="needs_input", expected_run_id=run))
        return self._saved(card, run, self._kb("add_comment", card, "owner", "Use both.")), end

    def _saved(self, card: str, run: int, comment: int) -> core.SavedWait:
        """The snapshot the answer owner saves with an answer."""
        from factonio import ledger
        from factonio.foundation.store_kanban import board_mark
        with contextlib.closing(sqlite3.connect(self.board)) as conn:
            generation = json.dumps(board_mark(conn))

        (row,) = [r for r in self._requests(card) if not r["is_superseded"] and r["evidence"]["run_id"] == run]
        request, _ = iv.validate_request(row["evidence"])
        assert request is not None
        blocks = [e["id"] for e in self._read("task_events", card) if e["kind"] == "blocked" and e["run_id"] == run]
        return core.SavedWait(
            board=str(self.board), generation=generation, device=os.stat(self.board).st_dev,
            workstream=row["workstream"], card_id=card, block_event_id=blocks[-1], run_id=run, request_id=row["id"],
            terms_digest=shell.terms_digest(ledger.read(row["workstream"]), row["id"]), comment_id=comment)

    def _requests(self, card: str) -> list[dict[str, Any]]:
        from factonio import trail

        return [r for r in trail.query_decisions(card_id=card) if r["decision"] == "intervention_request"]

    def _read(self, table: str, card: str) -> list[dict[str, Any]]:
        key = "id" if table == "tasks" else "task_id"
        with contextlib.closing(sqlite3.connect(f"{self.board.as_uri()}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(f"SELECT * FROM {table} WHERE {key} = ? ORDER BY rowid", (card,))]

    # -- observation --------------------------------------------------------------------------------------------------

    def _state(self, card: str) -> dict[str, Any]:
        (task,) = self._read("tasks", card)
        events = self._read("task_events", card)
        return {"task": task, "events": events, "comments": self._read("task_comments", card),
                "runs": self._read("task_runs", card), "requests": self._requests(card)}

    @contextlib.contextmanager
    def _delta(self, label: str, card: str, *, status: str, events: list[str]) -> Any:
        """Assert the independent before and after of one attempt: the status, exactly the new ``events``, and no
        comment, run or Trail change; log it."""
        before = self._state(card)
        yield before
        after = self._state(card)
        new = [e["kind"] for e in after["events"][len(before["events"]):]]
        counts = "; ".join(f"{k} {len(before[k])}->{len(after[k])}" for k in ("events", "comments", "runs"))
        print(f"\n  {label}: {before['task']['status']} -> {after['task']['status']}; {counts}; new events {new}",
              file=sys.stderr)
        self.assertEqual((after["task"]["status"], new), (status, events), label)
        self.assertEqual(after["events"][:len(before["events"])], before["events"])
        for key in ("comments", "runs", "requests"):
            self.assertEqual(after[key], before[key], key)
        if not events:
            self.assertEqual(after["task"], before["task"])

    @contextlib.contextmanager
    def _host(self, *, opened: Callable[[Any], None] | None = None, before: Callable[[Any], None] | None = None,
              after: Callable[[Any], None] | None = None, closed: Callable[[], None] | None = None) -> Any:
        """Observe or disturb one attempt at the real host's edges: on the fresh connection, just before and after the
        real ``unblock_task`` and once the connection is closed. Yields the list of calls made."""
        real, calls = shell._qualified_host, []

        def host() -> Any:
            qualified = real()
            connect, unblock = qualified.connect, qualified.unblock

            @contextlib.contextmanager
            def connecting(**kw: Any) -> Any:
                with connect(**kw) as conn:
                    if opened:
                        opened(conn)
                    yield conn
                if closed:
                    closed()

            def calling(conn: Any, card: str, **kwargs: Any) -> bool:
                if before:
                    before(conn)
                calls.append(card)
                answered = bool(unblock(conn, card, **kwargs))
                if after:
                    after(conn)
                return answered

            return qualified._replace(connect=connecting, unblock=calling)

        with mock.patch.object(shell, "_qualified_host", host):
            yield calls

    def _refuses(self, wait: Any, reason: str | None = None) -> str:
        outcome = shell.resume_saved_wait(wait)
        self.assertEqual((outcome.state, outcome.landing, outcome.event_id), ("refused", None, None), outcome.reason)
        if reason is not None:
            self.assertEqual(outcome.reason, reason)
        return outcome.reason

    def _releases(self, wait: core.SavedWait, landing: str = "ready") -> None:
        outcome = shell.resume_saved_wait(wait)
        self.assertEqual((outcome.state, outcome.reason), ("released", "released"))
        last = [e["id"] for e in self._read("task_events", wait.card_id) if e["kind"] == "unblocked"][-1]
        self.assertEqual(outcome, core.ResumeOutcome("released", "released", landing, last))

    # -- lifecycle changes another client can make --------------------------------------------------------------------

    def _replace(self, card: str) -> None:
        self.assertTrue(self._kb("unblock_task", card))
        self.assertTrue(self._kb("block_task", card, reason="Which cases?", kind="capability"))

    def _ask_again(self, card: str) -> None:
        """A newer ``needs_input`` wait with the same text; another kind between them keeps it out of triage."""
        self._replace(card)
        self.assertTrue(self._kb("unblock_task", card))
        self._wait(card)

    def _schedule(self, card: str) -> None:
        self.assertTrue(self._kb("schedule_task", card, reason="later", until="2099-01-01T00:00:00+00:00"))

    def _triage(self, card: str) -> None:
        self.assertTrue(self._kb("unblock_task", card))
        self.assertTrue(self._kb("block_task", card, reason="Which cases?", kind="needs_input"))

    # -- control ------------------------------------------------------------------------------------------------------

    def test_control_an_unguarded_unblock_releases_the_replacement_the_guard_protects(self):
        for name, change, status in (("replacement", self._replace, "blocked"), ("schedule", self._schedule, "scheduled")):
            with self.subTest(name):
                wait = self._wait()
                change(wait.card_id)
                with self._delta(f"guarded stale attempt, {name}", wait.card_id, status=status, events=[]):
                    self._refuses(wait, "not_waiting")
                with self._delta(f"UNGUARDED stale attempt, {name}", wait.card_id, status="ready", events=["unblocked"]):
                    self.assertTrue(self._kb("unblock_task", wait.card_id))

    def test_control_the_matching_wait_is_released_once(self):
        wait = self._wait()
        with self._delta("matching attempt", wait.card_id, status="ready", events=["unblocked"]), self._host() as calls:
            self._releases(wait)
        self.assertEqual(calls, [wait.card_id])
        with self._delta("repeated attempt", wait.card_id, status="ready", events=[]), self._host() as calls:
            self._refuses(wait, "not_waiting")
        self.assertEqual(calls, [])

    def test_control_a_worker_that_ended_its_turn_after_asking_is_released_once(self):
        for ends in (False, True):
            with self.subTest(ends=ends):
                wait, end = self._managed_wait()
                if ends:
                    end()
                last = self._read("task_events", wait.card_id)[-1]
                self.assertEqual((last["kind"], last["run_id"]) == ("worker_result", wait.run_id), ends)
                with self._delta(f"worker ended={ends}", wait.card_id, status="ready", events=["unblocked"]):
                    self._releases(wait)
                with self._delta(f"worker ended={ends}, repeated", wait.card_id, status="ready", events=[]):
                    self._refuses(wait, "not_waiting")
                second = self._ask_after_release(wait.card_id)
                with self._delta(f"worker ended={ends}, stale", wait.card_id, status="blocked", events=[]):
                    self._refuses(wait, "run_mismatch")
                self._releases(second)

    # -- identity -----------------------------------------------------------------------------------------------------

    def test_identity_one_wrong_field_refuses_before_hermes_opens_the_board(self):
        wait, other = self._wait(), self._wait()
        wrong = {f.name: getattr(other, f.name) for f in fields(wait) if f.name not in ("board", "generation", "device",
                                                                                        "terms_digest")}
        wrong |= {"generation": wait.generation + "0", "device": wait.device + 1, "terms_digest": "0" * 64,
                  "board": str(self.board.with_name("missing.db"))}
        before = _digest(self.board)
        with self._host(opened=lambda _: self.fail("Hermes opened the board")) as calls:
            for name, value in wrong.items():
                with self.subTest(name):
                    self._refuses(replace(wait, **{name: value}))
            self._refuses({"card_id": wait.card_id}, "evidence_malformed")
        self.assertEqual((calls, _digest(self.board)), ([], before))
        self.assertFalse(self.board.with_name("missing.db").exists())
        with self._delta("the original evidence", wait.card_id, status="ready", events=["unblocked"]):
            self._releases(wait)

    def test_identity_a_moved_aliased_or_other_board_refuses(self):
        wait = self._wait()
        copy, alias = self.board.with_name("copy.db"), self.board.with_name("alias.db")
        with contextlib.closing(sqlite3.connect(self.board)) as src, contextlib.closing(sqlite3.connect(copy)) as dst:
            src.backup(dst)
        self._refuses(replace(wait, board=str(copy)), "board_unproven")
        alias.symlink_to(self.board)
        self._refuses(replace(wait, board=str(alias)), "board_replaced")
        alias.unlink()
        os.link(self.board, alias)
        self._refuses(wait, "board_replaced")
        alias.unlink()
        kept = self.board.with_name("kept.db")
        os.replace(self.board, kept)
        os.replace(copy, self.board)  # an atomic restore: same path and rows, another file
        self._refuses(replace(wait, generation=json.dumps([999999, "gone", 0])), "board_replaced")
        self._releases(wait)

    def test_identity_conflicting_or_missing_board_history_refuses(self):
        from factonio import ledger

        for evidence in ({"board": "/elsewhere/kanban.db"}, {"board": ""}):
            with self.subTest(evidence):
                wait = self._wait()
                ledger.append(wait.workstream, lambda _, evidence=evidence: [ledger.New("request.accepted", "orchestrator", dict(
                    mode="feature", request="fixture", repository="", repo="", title="fixture", **evidence))])
                with self._delta("conflicting board history", wait.card_id, status="blocked", events=[]):
                    self._refuses(wait, "board_unproven")

    # -- races --------------------------------------------------------------------------------------------------------

    def test_race_a_change_after_validation_and_before_the_update_is_vetoed(self):
        changes = {"replacement": (self._replace, "not_waiting", "blocked"), "schedule": (self._schedule, "not_waiting", "scheduled"),
                   "newer question": (self._ask_again, "run_mismatch", "blocked")}
        for name, (change, reason, status) in changes.items():
            with self.subTest(name):
                wait, seen = self._wait(), []

                def interpose(_: Any, change: Any = change, wait: Any = wait, seen: Any = seen) -> None:
                    change(wait.card_id)
                    seen.append(self._state(wait.card_id))

                with self._host(before=interpose) as calls:
                    self._refuses(wait, reason)
                self.assertEqual(calls, [wait.card_id])  # preflight passed: only the trigger stood in the way
                self.assertEqual(self._state(wait.card_id), seen[0])
                self.assertEqual(seen[0]["task"]["status"], status)
                print(f"\n  raced {name}: stays {status}; the attempt adds 0 events, 0 comments, 0 runs", file=sys.stderr)

    def test_race_a_release_or_triage_leaves_hermes_nothing_to_update(self):
        for name, change, status in (("release", lambda c: self._kb("unblock_task", c), "ready"), ("triage", self._triage, "triage")):
            with self.subTest(name):
                wait, seen = self._wait(), []

                def interpose(_: Any, change: Any = change, wait: Any = wait, seen: Any = seen) -> None:
                    change(wait.card_id)
                    seen.append(self._state(wait.card_id))

                with self._host(before=interpose) as calls:
                    self._refuses(wait, "not_waiting")
                self.assertEqual((calls, seen[0]["task"]["status"]), ([wait.card_id], status))
                self.assertEqual(self._state(wait.card_id), seen[0])

    def test_race_simultaneous_attempts_release_once(self):
        wait, barrier = self._wait(), threading.Barrier(4)
        with self._delta("four simultaneous attempts", wait.card_id, status="ready", events=["unblocked"]), \
                self._host(before=lambda _: barrier.wait(30)) as calls, ThreadPoolExecutor(4) as pool:
            outcomes = list(pool.map(shell.resume_saved_wait, [wait] * 4))
        self.assertEqual(sorted(o.state for o in outcomes), ["refused"] * 3 + ["released"])
        self.assertEqual(len(calls), 4)  # every attempt passed validation before any of them released

    def test_race_a_worker_ending_its_turn_during_the_attempt_does_not_change_the_outcome(self):
        wait, end = self._managed_wait()
        with self._host(before=end), \
                self._delta("worker ends before the update", wait.card_id, status="ready", events=["worker_result", "unblocked"]):
            self._releases(wait)
        wait, end = self._managed_wait()
        with self._host(closed=end), \
                self._delta("worker ends before settlement", wait.card_id, status="ready", events=["unblocked", "worker_result"]):
            self._releases(wait)
        wait, end = self._managed_wait()
        settle = shell._settle
        with mock.patch.object(shell, "_settle", lambda *args: (end(), settle(*args))[1]), \
                self._host(before=self._deny(sqlite3.SQLITE_INSERT, "task_events")), \
                self._delta("worker ends after a rollback", wait.card_id, status="blocked", events=["worker_result"]):
            self._refuses(wait, "rolled_back")
        with self._delta("attempt after that rollback", wait.card_id, status="ready", events=["unblocked"]):
            self._releases(wait)

    def test_race_a_change_after_the_worker_ended_its_turn_still_refuses(self):
        for name, change, status in (("replacement", self._replace, "blocked"), ("schedule", self._schedule, "scheduled")):
            with self.subTest(name):
                wait, end = self._managed_wait()
                end()
                change(wait.card_id)
                with self._delta(f"stale attempt after the worker ended, {name}", wait.card_id, status=status, events=[]):
                    self._refuses(wait, "not_waiting")

    # -- corrections --------------------------------------------------------------------------------------------------

    def test_correction_first_invalidates_the_earlier_answer_and_a_new_answer_releases(self):
        for raced in (False, True):
            with self.subTest(raced=raced):
                wait, board = self._wait(), []

                def correct(_: Any = None, wait: Any = wait, board: Any = board) -> None:
                    board.append(_digest(self.board))
                    self.assertTrue(self._ask(wait.card_id, wait.run_id, why="A corrected reason.")["ok"])

                if not raced:
                    correct()
                with self._host(before=correct if raced else None) as calls:
                    self._refuses(wait, "request_changed")
                self.assertEqual(len(calls), int(raced))
                self.assertEqual(board, [_digest(self.board)])  # unchanged board evidence: only the revision differs
                fresh = self._saved(wait.card_id, wait.run_id, wait.comment_id)
                self.assertNotEqual((fresh.request_id, fresh.terms_digest), (wait.request_id, wait.terms_digest))
                with self._delta("answer to the correction", wait.card_id, status="ready", events=["unblocked"]):
                    self._releases(fresh)

    def _registered_tool(self) -> dict[str, Any]:
        """The globals of the `agent_tools_intervention` module the registered request tool runs."""
        from tools.registry import registry

        entry = registry.get_entry("factonio_request_intervention", scope=self.mgr.scope_key)
        assert entry is not None
        (spec,) = [c.cell_contents for c in entry.handler.__closure__ or () if hasattr(c.cell_contents, "handler")]
        return dict(spec.handler.__globals__)

    def test_correction_already_appending_holds_the_resume_until_it_is_visible(self):
        wait = self._wait()
        start, appending, resuming, contended = threading.Event(), threading.Event(), threading.Event(), []
        tool = self._registered_tool()["iv"]
        current = tool.current_request_id

        def held(*args: Any) -> Any:  # inside the correction's Trail transaction, under the board writer
            appending.set()
            self.assertTrue(resuming.wait(30))
            contended.append((_locked(self.board), _locked(self.trail)))
            return current(*args)

        def entering(_: Any) -> None:  # past validation; the real call next meets the correction's board writer
            resuming.set()

        real = shell._preflight

        def validated(saved: Any) -> Any:
            host = real(saved)  # the earlier revision is still the committed one here
            start.set()
            self.assertTrue(appending.wait(30))
            return host

        with self._delta("resume against a correction in flight", wait.card_id, status="blocked", events=[]) as before, \
                mock.patch.object(tool, "current_request_id", held), mock.patch.object(shell, "_preflight", validated), \
                self._host(before=entering) as calls, ThreadPoolExecutor(1) as pool:
            attempt = pool.submit(shell.resume_saved_wait, wait)
            self.assertTrue(start.wait(30))
            fixed = self._ask(wait.card_id, wait.run_id, why="A corrected reason.")
            outcome = attempt.result(60)
            before["requests"] = self._requests(wait.card_id)  # the correction is the one intended change
        self.assertTrue(fixed["ok"], fixed)
        self.assertEqual((contended, calls), ([(True, True)], [wait.card_id]))
        self.assertEqual((outcome.state, outcome.reason), ("refused", "request_changed"))

    def test_correction_after_the_decisive_check_waits_and_finds_the_window_closed(self):
        wait = self._wait()
        proven, correcting = threading.Event(), threading.Event()
        held: list[Any] = []
        prove = shell._Guard._prove

        def proving(guard: Any, *update: Any) -> None:
            prove(guard, *update)
            proven.set()  # the decisive check passed; Hermes has neither updated nor committed
            self.assertTrue(correcting.wait(30))
            held.append((_locked(self.board), _locked(self.trail), self._requests(wait.card_id)[0]["id"]))

        with self._delta("resume ahead of a correction", wait.card_id, status="ready", events=["unblocked"]), \
                mock.patch.object(shell._Guard, "_prove", proving), \
                self._host(after=lambda _: held.append(_locked(self.trail))), ThreadPoolExecutor(1) as pool:
            attempt = pool.submit(shell.resume_saved_wait, wait)
            self.assertTrue(proven.wait(30))
            validate, tool = iv.request_from_args, self._registered_tool()["iv"]

            def entering(*args: Any) -> Any:
                correcting.set()  # the correction is under way before the resume may continue
                return validate(*args)

            with mock.patch.object(tool, "request_from_args", entering):
                late = self._ask(wait.card_id, wait.run_id, why="Too late.")
            outcome = attempt.result(60)
        self.assertEqual(outcome.state, "released")
        self.assertEqual(held, [(True, True, wait.request_id), True])  # both writers held; the Trail through commit
        self.assertFalse(_locked(self.trail))
        self.assertFalse(late.get("ok"))
        self.assertIn("is not running in run", late["error"])

    # -- landings -----------------------------------------------------------------------------------------------------

    def _fail_once(self, card: str) -> None:
        """One counted failure: a claim that expires before any worker is spawned."""
        self.assertIsNotNone(self._kb("claim_task", card, ttl_seconds=1))
        deadline = time.monotonic() + 20
        while not self._kb("release_stale_claims") and time.monotonic() < deadline:
            time.sleep(0.2)

    def test_landing_ready_resets_failures_and_keeps_the_block_history(self):
        card = self._card()
        self._fail_once(card)
        wait = self._wait(card)
        self._kb("add_comment", card, "owner", "One more note.")
        (task,) = self._read("tasks", card)
        self.assertEqual((task["consecutive_failures"], task["block_recurrences"]), (1, 1))
        with self._delta("landing after a failure", card, status="ready", events=["unblocked"]):
            self._releases(wait)
        (task,) = self._read("tasks", card)
        self.assertEqual((task["consecutive_failures"], task["last_failure_error"], task["block_kind"],
                          task["block_recurrences"], task["current_run_id"]), (0, None, "needs_input", 1, None))
        self.assertIsNone(self._read("task_events", card)[-1]["payload"])

    def test_landing_review_and_parent_gating_follow_hermes(self):
        for review, parent, landing in ((True, False, "review"), (False, True, "todo"), (True, True, "todo")):
            with self.subTest(review=review, parent=parent):
                wait = self._wait(review=review)
                if parent:
                    self._kb("link_tasks", self._card(), wait.card_id)
                with self._delta(f"review={review} unfinished parent={parent}", wait.card_id, status=landing,
                                 events=["unblocked"]):
                    self._releases(wait, landing)
                self.assertEqual(json.loads(self._read("task_events", wait.card_id)[-1]["payload"]),
                                 {"status": landing, "resume_status": "review" if review else "ready"})

    # -- guard faults -------------------------------------------------------------------------------------------------

    def test_guard_fault_an_absent_or_ineffective_guard_makes_no_call(self):
        def authorize(verdict: int) -> Callable[[Any], None]:
            return lambda conn: conn.set_authorizer(
                lambda action, *_: verdict if action == sqlite3.SQLITE_CREATE_TEMP_TRIGGER else sqlite3.SQLITE_OK)

        faults: dict[str, Callable[[Any], Any]] = {
            "install denied": authorize(sqlite3.SQLITE_DENY),
            "install silently ignored": authorize(sqlite3.SQLITE_IGNORE),
            "triggers disabled": lambda c: c.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False),
            "shadowed table": lambda c: c.execute("CREATE TEMP TABLE tasks (id TEXT)"),
            "another trigger": lambda c: c.execute("CREATE TEMP TRIGGER other BEFORE UPDATE ON main.tasks BEGIN "
                                                   "SELECT RAISE(IGNORE); END"),
            "look-alike trigger": lambda c: c.execute(f"CREATE TEMP TRIGGER {shell._GUARD} BEFORE UPDATE ON main.tasks "
                                                      "WHEN 0 BEGIN SELECT 1; END"),
            "function overload": lambda c: c.create_function(shell._GUARD, 1, lambda _: 1),
            "attached database": lambda c: c.execute("ATTACH ':memory:' AS extra"),
            "open transaction": lambda c: c.execute("BEGIN IMMEDIATE"),
        }
        wait = self._wait()
        before = _digest(self.board)
        for name, fault in faults.items():
            with self.subTest(name), self._host(opened=fault) as calls:
                reason = self._refuses(wait)
                self.assertEqual((calls, _digest(self.board)), ([], before))
                print(f"\n  guard fault, {name}: refused ({reason}); 0 calls, 0 changes", file=sys.stderr)
        with self._delta("the same wait with a working guard", wait.card_id, status="ready", events=["unblocked"]):
            self._releases(wait)

    def test_guard_fault_a_proof_that_cannot_be_read_vetoes(self):
        wait = self._wait()
        moved = self.trail.with_name("moved.db")
        before = _digest(self.board)
        with self._host(before=lambda _: os.replace(self.trail, moved)) as calls:
            self._refuses(wait, "trail_unsupported")
        self.assertEqual((calls, _digest(self.board)), ([wait.card_id], before))
        self.assertFalse(self.trail.exists())
        os.replace(moved, self.trail)
        blocker = sqlite3.connect(self.trail, isolation_level=None)
        self.addCleanup(blocker.close)
        with mock.patch.object(shell, "_WAIT_MS", 50), self._host(before=lambda _: blocker.execute("BEGIN IMMEDIATE")):
            self._refuses(wait, "proof_unavailable")  # the Trail writer is bounded, never skipped
        blocker.execute("ROLLBACK")
        self.assertEqual(_digest(self.board), before)
        self._releases(wait)

    def test_trail_locked_before_or_during_the_attempt_is_named_and_a_fresh_attempt_releases(self):
        for during in (False, True):
            with self.subTest(during=during):
                wait, before = self._wait(), (_digest(self.board), _digest(self.trail))
                with contextlib.closing(sqlite3.connect(self.trail, isolation_level=None)) as blocker:
                    def lock(_: Any = None, blocker: Any = blocker) -> None:  # keeps every reader out, unlike a WAL writer
                        blocker.execute("PRAGMA locking_mode=EXCLUSIVE")
                        blocker.execute("BEGIN EXCLUSIVE")

                    if not during:
                        lock()
                    with mock.patch("factonio.ledger.store._WAIT", 0.05), self._host(before=lock if during else None) as calls:
                        self._refuses(wait, "trail_locked")
                self.assertEqual(calls, [wait.card_id] if during else [])  # one attempt, never retried
                self.assertEqual((_digest(self.board), _digest(self.trail)), before)
                with self._delta(f"fresh attempt after the lock, during={during}", wait.card_id, status="ready",
                                 events=["unblocked"]):
                    self._releases(wait)

    def test_trail_locked_is_never_read_from_a_corrupt_trail_that_mentions_a_lock(self):
        wait = self._wait()
        with contextlib.closing(sqlite3.connect(self.trail)) as conn, conn:
            conn.execute("PRAGMA writable_schema=ON")
            conn.execute("INSERT INTO sqlite_master VALUES ('table', 'database is locked', 'database is locked', 0, 'CREATE x')")
        with contextlib.closing(sqlite3.connect(self.trail)) as conn, self.assertRaisesRegex(
                sqlite3.DatabaseError, r"\(database is locked\)"):
            conn.execute("SELECT * FROM events")
        self._refuses(wait, "ledger_damaged")

    def test_guard_fault_unsupported_storage_is_refused_untouched(self):
        faults = {
            "missing index": "DROP INDEX idx_events_run", "extra column": "ALTER TABLE tasks ADD COLUMN extra TEXT",
            "missing column": "ALTER TABLE tasks DROP COLUMN goal_max_turns",
            "permanent trigger": "CREATE TRIGGER t AFTER UPDATE ON tasks BEGIN SELECT 1; END",
            "pending event rename": "INSERT INTO task_events (task_id, kind, created_at) VALUES ('t_x', 'ready', 1)"}
        wait = self._wait()
        with contextlib.closing(sqlite3.connect(self.board)) as conn:  # an idle file, so its bytes are its state
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        sound = self.board.read_bytes()
        try:
            for name, sql in faults.items():
                with contextlib.closing(sqlite3.connect(self.board)) as conn, conn:
                    conn.execute(sql)
                before = _digest(self.board)
                with self.subTest(name), self._host(opened=lambda _: self.fail("Hermes opened the board")):
                    self._refuses(wait, "storage_unsupported")
                    self.assertEqual(_digest(self.board), before)
                self.board.write_bytes(sound)
            for name, content in (("empty", b""), ("not a database", b"x" * 4096)):
                self.board.write_bytes(content)
                with self.subTest(name), self._host(opened=lambda _: self.fail("Hermes opened the board")):
                    self._refuses(wait)
                    self.assertEqual(self.board.read_bytes(), content)
        finally:
            self.board.write_bytes(sound)
        with contextlib.closing(sqlite3.connect(self.trail)) as conn, conn:
            version, = conn.execute("PRAGMA user_version").fetchone()
            conn.execute(f"PRAGMA user_version={version + 1}")
        self._refuses(wait, "trail_unsupported")
        with contextlib.closing(sqlite3.connect(self.trail)) as conn, conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone(), (version + 1,))
            conn.execute(f"PRAGMA user_version={version}")
        self._releases(wait)

    def test_guard_fault_another_hermes_source_is_refused(self):
        wait = self._wait()
        before = _digest(self.board)
        import hermes_cli

        mirror = self.home / "mirror" / "hermes_cli"  # this host with one comment appended to one source
        mirror.mkdir(parents=True)
        for entry in Path(str(hermes_cli.__file__)).parent.iterdir():
            if entry.name not in ("kanban_db.py", "__pycache__"):
                (mirror / entry.name).symlink_to(entry)
        source = Path(str(hermes_cli.__file__)).with_name("kanban_db.py")
        shutil.copy(source, mirror / "kanban_db.py")
        with open(mirror / "kanban_db.py", "a", encoding="utf-8") as fh:
            fh.write("# another version\n")
        code = ("import json, sys\nfrom factonio.orchestrator import guarded_resume as g\nimport hermes_cli.kanban_db as kb\n"
                "out = g.resume_saved_wait(g.SavedWait(**json.loads(sys.argv[1])))\nprint(kb.__file__, out.state, out.reason)")
        path = [str(mirror.parent), str(PLUGIN_ROOT / "src"), *(p for p in sys.path if p)]
        done = subprocess.run([sys.executable, "-B", "-c", code, json.dumps(vars(wait))], capture_output=True, text=True,
                              timeout=120, check=True, env={**os.environ, "PYTHONPATH": os.pathsep.join(path)})
        self.assertEqual(done.stdout.split(), [str(mirror / "kanban_db.py"), "refused", "host_unsupported"])
        self.assertEqual(_digest(self.board), before)

    def test_guard_fault_code_that_differs_from_its_source_file_is_refused(self):
        source = b"class C:\n    def f(self): return 1\n\ndef g(x: int) -> int:\n    return x + 1\n"
        module = types.ModuleType("sample")
        module.__file__ = "<sample>"  # in memory: a source path here would be measured by coverage
        exec(compile(source, module.__file__, "exec", dont_inherit=True), vars(module))
        self.assertTrue(shell._runs_source(module, source))
        self.assertFalse(shell._runs_source(module, source.replace(b"x + 1", b"x + 2")))
        with mock.patch.object(module, "g", mock.Mock()):
            self.assertFalse(shell._runs_source(module, source))

    # -- recovery -----------------------------------------------------------------------------------------------------

    @staticmethod
    def _deny(*wanted: Any) -> Callable[[Any], None]:
        """Make the attempt's own connection refuse one SQLite action (an audit insert, a commit)."""
        return lambda conn: conn.set_authorizer(
            lambda *seen: sqlite3.SQLITE_DENY if seen[:len(wanted)] == wanted else sqlite3.SQLITE_OK)

    def test_recovery_a_failure_after_the_update_rolls_back_and_a_new_attempt_releases(self):
        card = self._card()
        self._fail_once(card)
        wait = self._wait(card)
        faults = {"audit insert": self._deny(sqlite3.SQLITE_INSERT, "task_events"),
                  "commit": self._deny(sqlite3.SQLITE_TRANSACTION, "COMMIT")}
        for name, fault in faults.items():
            with self.subTest(name), self._delta(f"rollback at the {name}", card, status="blocked", events=[]) as before, \
                    self._host(before=fault) as calls:
                self._refuses(wait, "rolled_back")
                self.assertEqual((calls, before["task"]["consecutive_failures"]), ([card], 1))
        with self._delta("attempt after the rollbacks", card, status="ready", events=["unblocked"]):
            self._releases(wait)

    def test_recovery_a_lost_reply_is_unknown_and_its_retry_releases_nothing(self):
        def lose(_: Any = None) -> None:
            raise ConnectionError("reply lost")

        for where in ("after", "closed"):
            for later in (None, self._replace):
                with self.subTest(where=where, replaced=later is not None):
                    wait = self._wait()
                    with self._delta(f"commit with a lost reply ({where})", wait.card_id, status="ready", events=["unblocked"]), \
                            self._host(**{where: lose}):
                        self.assertEqual(shell.resume_saved_wait(wait).state, "unknown")
                    if later is not None:
                        self.assertTrue(self._kb("block_task", wait.card_id, reason="Which cases?", kind="capability"))
                    status = "ready" if later is None else "blocked"
                    with self._delta("retry of the original wait", wait.card_id, status=status, events=[]):
                        self._refuses(wait, "not_waiting")

    def test_recovery_a_discarded_result_never_releases_twice(self):
        wait = self._wait()
        with self._delta("result discarded by the caller", wait.card_id, status="ready", events=["unblocked"]):
            shell.resume_saved_wait(wait)
        second = self._ask_after_release(wait.card_id)
        with self._delta("retry after a different question", wait.card_id, status="blocked", events=[]):
            self._refuses(wait)
        self._releases(second)

    def _ask_after_release(self, card: str) -> core.SavedWait:
        """The released worker runs, hits another kind of block, is released again and asks a second question."""
        self.assertIsNotNone(self._kb("claim_task", card))
        self.assertTrue(self._kb("block_task", card, reason="no access", kind="capability"))
        self.assertTrue(self._kb("unblock_task", card))
        return self._wait(card)

    def test_recovery_another_clients_release_is_not_a_receipt(self):
        wait = self._wait()
        deny = self._deny(sqlite3.SQLITE_INSERT, "task_events")
        with self._delta("rollback, then another client", wait.card_id, status="ready", events=["unblocked"]), \
                self._host(before=deny) as calls:
            real = shell._settle

            def settle(*args: Any) -> Any:
                self.assertTrue(self._kb("unblock_task", wait.card_id))  # takes the very event id this attempt expected
                return real(*args)

            with mock.patch.object(shell, "_settle", settle):
                outcome = shell.resume_saved_wait(wait)
        self.assertEqual((calls, outcome.state, outcome.event_id), ([wait.card_id], "unknown", None))

    def test_recovery_an_unreadable_board_afterwards_is_unknown(self):
        wait, moved = self._wait(), self.board.with_name("moved.db")
        with self._host(closed=lambda: os.replace(self.board, moved)):
            outcome = shell.resume_saved_wait(wait)
        self.assertEqual((outcome.state, outcome.reason), ("unknown", "readback_unavailable"))
        os.replace(moved, self.board)
        self._refuses(wait, "not_waiting")

    def test_recovery_a_later_claim_is_still_this_release_and_never_reported_as_running(self):
        wait = self._wait()
        with self._host(closed=lambda: self._kb("claim_task", wait.card_id)):
            outcome = shell.resume_saved_wait(wait)
        self.assertEqual((outcome.state, outcome.landing), ("released", "ready"))
        self.assertEqual(self._read("tasks", wait.card_id)[0]["status"], "running")

    # -- isolation ----------------------------------------------------------------------------------------------------

    def _open_files(self) -> list[str]:
        links = []
        for fd in os.listdir("/proc/self/fd"):
            with contextlib.suppress(OSError):
                links.append(os.readlink(f"/proc/self/fd/{fd}"))
        return [p for p in links if p.startswith((str(self.board), str(self.trail)))]

    @unittest.skipUnless(sys.platform == "linux", "reads /proc/self/fd")
    def test_isolation_every_outcome_closes_its_handles_and_keeps_both_schemas(self):
        def lose(_: Any) -> None:
            raise ConnectionError("reply lost")

        outcomes: dict[str, dict[str, Any]] = {
            "released": {}, "unknown": {"after": lose},
            "refused": {"before": self._deny(sqlite3.SQLITE_INSERT, "task_events")}}
        for state, hooks in outcomes.items():
            with self.subTest(state):
                wait, handles = self._wait(), []
                schemas, files = (_schema(self.board), _schema(self.trail)), self._open_files()
                with self._host(opened=handles.append, **hooks):
                    self.assertEqual(shell.resume_saved_wait(wait).state, state)
                with self.assertRaises(sqlite3.ProgrammingError):
                    handles[0].execute("SELECT 1")
                self.assertEqual(self._open_files(), files)
                self.assertEqual((_schema(self.board), _schema(self.trail)), schemas)
                self.assertEqual((_locked(self.board), _locked(self.trail)), (False, False))

    def test_isolation_other_clients_are_unaffected_while_the_guard_is_armed(self):
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        wait, other = self._wait(), self._wait()
        with connect_closing(db_path=self.board) as client:
            def work(_: Any) -> None:  # the guard is armed on the attempt's own connection
                with self._delta("another client's release, guard armed", other.card_id, status="ready",
                                 events=["unblocked"]):
                    self.assertTrue(kanban_db.unblock_task(client, other.card_id))
                self.assertEqual(client.execute("SELECT name FROM temp.sqlite_master").fetchall(), [])

            with self._host(before=work):
                self._releases(wait)
            self.assertIsNotNone(kanban_db.claim_task(client, wait.card_id))


class TestAnswerRecovery(unittest.TestCase):
    def test_a_crash_after_the_comment_reuses_it_and_releases_the_same_wait(self) -> None:
        from tests._promise_world import world

        with world() as w:
            work = w.start()
            card = work.ready("build").id
            w.question(card)
            offer = w.offers(work.id, "question")["b"]
            with mock.patch.object(shell, "resume_saved_wait", side_effect=OSError("lost process")) as release:
                self.assertEqual(w.press(offer.action, note="Just this once.")[0], 201)
                release.assert_called_once()
                self.assertEqual(w.card(card).status, "blocked")
                self.assertEqual(w.said(card).count("Just this once."), 1)
            w.tick()
            w.tick()
            self.assertEqual(w.card(card).status, "ready")
            self.assertEqual(w.said(card).count("Just this once."), 1)


class TestCorrectionEnvironment(unittest.TestCase):
    def test_correction_slow_worker_environment_restore(self):
        target = ("tests.test_guarded_resume.TestGuardedResume."
                  "test_correction_already_appending_holds_the_resume_until_it_is_visible")
        suite = unittest.defaultTestLoader.loadTestsFromName(target)
        clear, home = os.environ.clear, Path.home

        with tempfile.TemporaryDirectory() as fallback:
            def safe_home():
                # Never consult the machine's real default home during a gap.
                if "HOME" not in os.environ:
                    return Path(fallback)
                return home()

            def slow_clear():
                worker = "HERMES_KANBAN_TASK" in os.environ and "HERMES_KANBAN_RUN_ID" in os.environ
                clear()  # only when the fixture itself clears the process environment
                if worker:
                    time.sleep(0.1)  # injected delay, not synchronization or an assertion

            result = unittest.TestResult()
            with mock.patch.object(Path, "home", safe_home), mock.patch.object(os.environ, "clear", slow_clear):
                suite.run(result)

        self.assertEqual(result.testsRun, 1)
        self.assertFalse(result.skipped)
        for _, trace in result.errors + result.failures:
            self.fail(trace)
        self.assertTrue(result.wasSuccessful())


if __name__ == "__main__":
    unittest.main()
