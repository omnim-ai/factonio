"""What Factonio's callers do through native Hermes, pinned before its internal host access moves (#770).

Every case drives a registered tool, the CLI, the Dashboard or a public resolver over real disposable stores and real
host calls. Faults and recorders sit on the host's own module attributes, the ledger itself or the human's answer,
never on the place Factonio imports Hermes from, so the same bytes hold wherever that is; only the forge, Mechanical
Verification and the `/proc` ancestry of this test run are stubbed inside Factonio. ``-k admission``, ``-k card_operation``,
``-k routing``, ``-k settings`` and ``-k authority`` select the five families."""

from __future__ import annotations

import contextlib
import contextvars
import fcntl
import json
import os
import shutil
import sqlite3
import sys
import threading
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests import test_arena as arena_suite
from tests import test_merge_method_and_ask_defaults as ask_suite
from tests import test_plan_review as plan_suite
from tests import test_specialist_rerun as rerun_suite
from tests import test_worker_answers as answer_suite
from tests import test_workstream_pause as pause_suite
from tests import test_workstream_pause_resume as resume_suite
from tests._env import BEHAVIOR_PLUGIN_CONFIG, PLUGIN_ROOT, isolated_hermes_home
from tests._mechanical_verify import change_base_stub, skipped_mechanical_verify
from tests._repo_fixtures import TWO_VENDORS, _register, _set_repo_field, _tools
from tests.test_orchestrator_facade import _outside
from tests.test_plugin_first_use import run_fresh
from tests.test_profile_and_models import _profile_env
from tests.test_verify_panel import SPECIALISTS

WS = "acme-svc-pin"
KEY = "tui-key"
SUB_COLUMNS = ("platform", "chat_id", "thread_id", "user_id", "user_id_alt", "chat_type", "notifier_profile",
               "delivery_mode", "delivery_metadata")


# --- shared observation -----------------------------------------------------------------------------------------------


def _db() -> Path:
    return Path(os.environ["HERMES_KANBAN_DB"])


def _query(sql: str, *params: Any, db: Optional[Path] = None) -> list[tuple[Any, ...]]:
    with contextlib.closing(sqlite3.connect(db or _db())) as conn, conn:
        return conn.execute(sql, params).fetchall()


def _cards(db: Optional[Path] = None) -> list[str]:
    return [row[0] for row in _query("SELECT id FROM tasks ORDER BY rowid", db=db)]


def _trail(*names: str) -> list[str]:
    """Receipts visible on another connection, in append order."""
    from factonio import ledger

    rows = ledger.histories(tuple(ledger.TYPES))
    events = sorted((e for group in rows.values() for e in group), key=lambda e: e.seq)
    return [name for e in events if (name := _receipt(e)) and (not names or name in names)]


def _receipt(event: Any) -> str | None:
    if event.type == "request.accepted":
        return None if event.data.get("first_card") else "start_workstream"
    if event.data.get("kind") in ("define_start", "start_cancelled"):
        return str(event.data["kind"])
    if event.type == "round.opened":
        return "spawn_verify"
    if event.type == "action.settled":
        return "action.settled"
    return {"arena_started": "spawn_arena", "arena_judge_started": "spawn_arena_judge",
            "arena_judge": "spawn_arena_judge", "design_started": "spawn_design", "build_card": "spawn_build",
            "specialist_card": "rerun_specialist",
            "intervention_request": "intervention_request"}.get(event.data.get("kind", "")) if event.type != "action.requested" else None


def _subs(card: str, db: Optional[Path] = None) -> list[dict[str, Any]]:
    rows = _query(f"SELECT {', '.join(SUB_COLUMNS)} FROM kanban_notify_subs WHERE task_id = ? ORDER BY platform, "
                  "chat_id, thread_id", card, db=db)
    found = [dict(zip(SUB_COLUMNS, row, strict=True)) for row in rows]
    return [{**sub, "delivery_metadata": json.loads(sub["delivery_metadata"] or "null")} for sub in found]


def _run_tree() -> dict[str, bytes]:
    root = Path(os.environ["HERMES_HOME"]) / "plugin-data" / "factonio" / "runs"
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else b"" for p in sorted(root.rglob("*"))}


def _call(name: str, *, session_id: Optional[str] = None, **args: Any) -> dict[str, Any]:
    kwargs = {} if session_id is None else {"session_id": session_id}
    return dict(json.loads(_tools()[name]["handler"](args, **kwargs)))


class _Board:
    """The host's write transaction and subscription calls, with what another connection could see at each one.
    ``before`` runs just before an outer transaction begins; ``fault`` fails it after its last statement."""

    def __init__(self, *, before: Callable[[], Any] = lambda: None, fault: bool = False) -> None:
        self.before, self.fault = before, fault
        self.events: list[dict[str, Any]] = []

    def _seen(self, at: str, conn: Any, **facts: Any) -> None:
        from factonio.foundation.store_kanban import board_file

        board = str(board_file(conn))
        committed, free = _outside(Path(board))
        self.events.append({"at": at, "conn": conn, "board": board, "committed": committed, "free": free,
                            "trail": _trail(), **facts})

    @contextlib.contextmanager
    def watch(self) -> Iterator[_Board]:
        from hermes_cli import kanban_db_connect, kanban_db_notify

        write, subscribe = kanban_db_connect.write_txn, kanban_db_notify.add_notify_sub

        @contextlib.contextmanager
        def write_txn(conn: Any, *, allow_nested: bool = False) -> Iterator[Any]:
            if allow_nested:
                with write(conn, allow_nested=True):
                    yield conn
                return
            self.before()
            with write(conn):
                yield conn
                self._seen("write", conn)
                if self.fault:
                    raise sqlite3.OperationalError("database or disk is full")

        def add_notify_sub(conn: Any, *, task_id: str, **kw: Any) -> None:
            self._seen("subscribe", conn, card=task_id)
            subscribe(conn, task_id=task_id, **kw)

        with mock.patch.object(kanban_db_connect, "write_txn", write_txn), \
                mock.patch.object(kanban_db_notify, "add_notify_sub", add_notify_sub), \
                mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": KEY}):
            yield self

    def at(self, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event["at"] == kind]


@contextlib.contextmanager
def _trail_refuses(decision: str) -> Iterator[None]:
    """Refuse the receipt in its own store."""
    from factonio import ledger
    append = ledger.append

    def reject(stream: str, build: Any, **kw: Any) -> Any:
        def checked(events: Any) -> Any:
            rows = build(events)
            if any(_receipt(e) == decision for e in rows):
                raise ledger.LedgerUnavailable("injected")
            return rows
        return append(stream, checked, **kw)

    with mock.patch.object(ledger, "append", reject), mock.patch("factonio.arena.arena.append", reject), \
            mock.patch("factonio.ledger.observations.append", reject):
        yield


@contextlib.contextmanager
def _already_writing() -> Iterator[None]:
    """Every board the host opens for writing already has a transaction open."""
    from hermes_cli import kanban_db_connect

    real = kanban_db_connect.connect_closing

    @contextlib.contextmanager
    def busy(*args: Any, **kw: Any) -> Iterator[Any]:
        with real(*args, **kw) as conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    with mock.patch.object(kanban_db_connect, "connect_closing", busy):
        yield


@contextlib.contextmanager
def _no_write_primitive() -> Iterator[None]:
    """A host whose public module lacks ``write_txn``."""
    from hermes_cli import kanban_db_connect

    real = kanban_db_connect.write_txn
    del kanban_db_connect.write_txn
    try:
        yield
    finally:
        kanban_db_connect.write_txn = real


# --- the admissions that write Cards ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Admission:
    """One public request that creates Cards. ``decision`` is its Trail entry, written before the Cards commit when
    ``joined``, else after the subscriptions. ``by_steps``: an
    action of the ledger creates the Card and subscribes in two steps, so that a crash between them can be made good."""

    act: Callable[[], dict[str, Any]]
    decision: str
    joined: bool = False
    by_steps: bool = False
    direct_start: bool = False

    def error(self) -> str:
        """The refusal of one attempt; the plan CLI lets a host programming error escape instead of answering."""
        try:
            result = self.act()
        except RuntimeError as exc:
            return str(exc)
        return "" if result["ok"] else str(result["error"])


@contextlib.contextmanager
def _tool_home(name: str, decision: str, *, known: bool = False, joined: bool = False, **args: Any
               ) -> Iterator[_Admission]:
    from factonio import trail

    with isolated_hermes_home(stores=True) as home:
        _register(home)
        if known:
            from tests._env import record_start
            record_start(WS)
            trail.log_decision("start_workstream", workstream=WS, evidence={"board": os.path.realpath(_db())})
        yield _Admission(lambda: _call(name, repo="acme/svc", **args), decision, joined,
                         direct_start=decision == "start_workstream" and args.get("mode") == "quick")


@contextlib.contextmanager
def _judge_home() -> Iterator[_Admission]:
    with isolated_hermes_home(stores=True) as home:
        _register(home)
        arena = arena_suite._spawn(auto_judge=False)
        arena_suite._finish_candidates(arena)
        yield _Admission(lambda: _call("factonio_evaluate_arena", arena_id=arena["arena_id"], spawn_judge=True),
                         "spawn_arena_judge", joined=True)


@contextlib.contextmanager
def _revision_home() -> Iterator[_Admission]:
    with plan_suite._owner() as fx:
        fx.policy("ask")
        from factonio import ledger
        from factonio.orchestrator import actions

        with mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": KEY}):
            starter = fx.defined()
        plan_suite._board("UPDATE tasks SET session_id=? WHERE id=?", KEY, starter)
        with mock.patch.object(actions, "run"):
            answer = fx.request()
        [request] = [e for e in ledger.read(plan_suite.WS) if e.cause == answer["decision_id"]]

        def deliver() -> dict[str, Any]:
            try:
                with actions.kanban_spawn_lock(actions.resolve_kanban_db_path(None)):
                    result = actions.claimed(request)
            except (ValueError, sqlite3.Error, OSError, ledger.LedgerUnavailable) as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": "card_id" in result, "error": "Delivery not confirmed", **result}
        yield _Admission(deliver, "action.settled", by_steps=True)


@contextlib.contextmanager
def _verify_home(*, named: bool = False, **args: Any) -> Iterator[_Admission]:
    with mock.patch("factonio.orchestrator.run_mechanical_verify", side_effect=skipped_mechanical_verify), \
            change_base_stub(), isolated_hermes_home(stores=True) as home:
        _register(home, specs=() if named else (WS,))
        _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)
        yield _Admission(lambda: _call("factonio_spawn_verify", repo="acme/svc", workstream=WS, change_id=7,
                                       head_sha="a" * 40, **args), "spawn_verify", joined=True)


ADMISSIONS: dict[str, tuple[Callable[[], Any], int]] = {  # each with the number of Cards it creates
    "arena": (lambda: _tool_home("factonio_spawn_arena", "spawn_arena", workstream=WS, request="Pick a policy.",
                                 candidate_models=TWO_VENDORS, judge_model=arena_suite.GOOGLE_JUDGE, joined=True), 3),
    "deferred judge": (_judge_home, 1),
    "design": (lambda: _tool_home("factonio_spawn_design", "spawn_design", known=True, workstream=WS, title="Pin", joined=True), 1),
    "build": (lambda: _tool_home("factonio_spawn_build", "spawn_build", known=True, workstream=WS, title="Pin",
                                 body="Do it.", joined=True), 1),
    "plan revision": (_revision_home, 1),
    "define start": (lambda: _tool_home("factonio_start", "define_start", joined=True, request="Move it."), 1),
    "direct start": (lambda: _tool_home("factonio_start", "start_workstream", joined=True, request="Move it.",
                                        mode="quick"), 1),
    "verify": (_verify_home, 4),
    "verify panel": (lambda: _verify_home(rigor="high", panel_models=TWO_VENDORS), 5),
}


class TestAdmission(unittest.TestCase):
    def each(self) -> Iterator[tuple[_Admission, int]]:
        for fixture, count in ADMISSIONS.values():
            with fixture() as admission:
                yield admission, count

    def assert_admitted(self, admission: _Admission, count: int) -> None:
        """One request, one outer write on one connection, then one subscription per committed Card."""
        before, board, rows = _cards(), _Board(), len(_trail(admission.decision))
        with board.watch():
            result = admission.act()
        self.assertTrue(result["ok"], result)
        new = _cards()[len(before):]
        self.assertEqual(len(new), count)
        [write] = board.at("write")
        self.assertEqual((write["board"], write["committed"], write["free"]), (os.path.realpath(_db()), before, False),
                         "nothing is visible, and the board stays locked, up to the commit")
        self.assertEqual(write["trail"].count(admission.decision) - rows, int(admission.joined))
        subscribed = board.at("subscribe")
        self.assertEqual(board.events, [write, *subscribed])
        self.assertEqual(sorted(event["card"] for event in subscribed), sorted(new))
        for event in subscribed:
            self.assertEqual((event["board"], event["committed"], event["free"]), (write["board"], before + new, True))
            self.assertIs(event["conn"] is write["conn"], not admission.by_steps)
            settles = admission.decision in ("spawn_verify", "spawn_build") or admission.direct_start
            confirms = ["start_workstream"] if admission.decision == "define_start" else []
            self.assertEqual(event["trail"], write["trail"] + (["action.settled"] if settles else confirms))
        self.assertEqual(len(_trail(admission.decision)) - rows, 1)
        for card in new:
            self.assertEqual([(sub["platform"], sub["chat_id"]) for sub in _subs(card)], [("tui", KEY)])

    def assert_nothing_new(self, board: _Board, before: tuple[Any, ...]) -> None:
        self.assertEqual((_outside(_db()), _query("SELECT * FROM kanban_notify_subs")), ((before[0], True), before[1]))
        self.assertEqual(board.at("subscribe"), [])

    def state(self) -> tuple[Any, ...]:
        return _cards(), _query("SELECT * FROM kanban_notify_subs")

    def test_admission_commits_once_then_subscribes_each_card(self) -> None:
        for admission, count in self.each():
            self.assert_admitted(admission, count)

    def test_admission_by_steps_makes_a_lost_subscription_good_once(self) -> None:
        from hermes_cli import kanban_db_notify

        for admission, count in self.each():
            if not admission.by_steps:
                continue
            before = _cards()
            with mock.patch.object(kanban_db_notify, "add_notify_sub", side_effect=sqlite3.OperationalError("database or disk is full")):
                admission.error()
            new = _cards()[len(before):]
            self.assertEqual((len(new), [_subs(card) for card in new]), (count, [[]] * count))
            for turn, settled in (("the next turn", False), ("the one after it", True)):
                self.assertEqual(admission.error() == "", not settled, f"{turn}: what is settled is not done again")
                self.assertEqual(_cards(), before + new, "no second Card")
                self.assertEqual([[sub["chat_id"] for sub in _subs(card)] for card in new], [[KEY]] * count)

    def test_admission_lost_commit_leaves_no_card_file_or_subscription(self) -> None:
        for admission, count in self.each():
            before, files, rows = self.state(), _run_tree(), len(_trail(admission.decision))
            board = _Board(fault=True)
            with board.watch():
                self.assertNotEqual(admission.error(), "")
            self.assertEqual(len(board.at("write")), 1, "never retried silently")
            self.assert_nothing_new(board, before)
            left = len(_trail(admission.decision)) - rows
            self.assertEqual(left, int(admission.joined), "a committed Trail entry is a separate store's")
            if admission.decision == "define_start":
                self.assertEqual(_trail("define_start", "start_cancelled", "start_workstream"), ["define_start", "start_cancelled"])
            if admission.decision.startswith("spawn_arena"):
                arenas = {k: v for k, v in _run_tree().items() if "/arena/" in k}
                self.assertEqual(arenas, {k: v for k, v in files.items() if "/arena/" in k},
                                 "the new directory is gone and the former manifest is back")
            self.assert_admitted(admission, count)
            if admission.decision == "spawn_verify":
                from factonio import ledger
                from factonio.verification.review_record import reviews

                [review] = [r for rounds in reviews(ledger.read(WS)).values() for r in rounds]
                from tests._recorded import recorded
                self.assertEqual(review.opened.id, recorded("spawn_verify", WS)[0]["id"])

    def test_admission_refused_trail_entry_undoes_only_the_write_it_joins(self) -> None:
        for admission, count in self.each():
            before, board = self.state(), _Board()
            with _trail_refuses(admission.decision), board.watch():
                error = admission.error()
            self.assertEqual(_trail(admission.decision), [])
            if admission.joined:
                if admission.decision in ("spawn_design", "spawn_arena"):
                    self.assertEqual(error, "state_unknown: injected")
                self.assertNotEqual(error, "")
                self.assert_nothing_new(board, before)
                self.assert_admitted(admission, count)
            elif admission.by_steps:
                # A settlement follows the commit. It must be retried, without a second Card or subscription.
                self.assertIn("injected", error)
                cards = _cards()
                self.assertEqual((len(cards) - len(before[0]), len(board.at("subscribe"))), (count, count))
                self.assertEqual(admission.error(), "")
                self.assertEqual((_cards(), _trail(admission.decision)), (cards, [admission.decision]))
                for card in cards[len(before[0]):]:
                    self.assertEqual([sub["chat_id"] for sub in _subs(card)], [KEY])
            else:
                self.fail(f"Unclassified admission: {admission.decision}")

    def test_admission_inside_an_open_transaction_is_refused_not_nested(self) -> None:
        for admission, count in self.each():
            before, board = self.state(), _Board()
            with board.watch(), _already_writing():
                self.assertIn("already inside a transaction", admission.error())
            self.assert_nothing_new(board, before)
            if admission.direct_start:
                # The request precedes the board transaction. No Build was delivered.
                from factonio import ledger
                [events] = ledger.histories(("request.accepted",)).values()
                self.assertEqual([e.type for e in events], ["request.accepted", "attempt.started", "action.requested", "action.settled"])
                [(_, end)] = ledger.attempts(events, "build_card")
                assert end is not None
                self.assertEqual(end.data["outcome"], "refused")
            else:
                self.assertEqual(_trail(admission.decision), [])
            self.assert_admitted(admission, count)

    def test_admission_without_the_host_write_primitive_creates_nothing(self) -> None:
        for admission, count in self.each():
            before, board = self.state(), _Board()
            with board.watch(), _no_write_primitive():
                try:
                    error = admission.error()
                except ImportError as exc:
                    error = str(exc)
            self.assertIn("write_txn", error)
            self.assert_nothing_new(board, before)
            self.assertEqual(_trail(admission.decision), [])
            self.assert_admitted(admission, count)


class TestAdmissionRaces(unittest.TestCase):
    def test_admission_replay_archived_before_the_write_rolls_back_its_replacement(self) -> None:
        for tool, extra in (("factonio_spawn_design", {}), ("factonio_spawn_build", {"body": "Do it."})):
            with self.subTest(tool=tool), _tool_home(tool, "", known=True, workstream=WS, title="Pin", **extra,
                                                     idempotency_key="k1") as admission, \
                    mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": KEY}):
                other = _call("factonio_spawn_build", repo="acme/svc", workstream=WS, title="Live", body="Do.")["task_id"]
                card = admission.act()["task_id"]
                self.assertEqual(admission.act()["task_id"], card, "a live Card is replayed")
                self.assertEqual((_cards(), len(_subs(card))), ([other, card], 1))
                board = _Board(before=lambda card=card: _query("UPDATE tasks SET status = 'archived' WHERE id = ?", card))
                with board.watch():
                    self.assertIn(f"Card {card} was archived meanwhile", admission.error())
                self.assertEqual((_cards(), board.at("subscribe")), ([other, card], []))
                self.assertNotIn(admission.act()["task_id"], (other, card))

    def test_admission_start_that_loses_its_claim_keeps_no_card_or_subscription(self) -> None:
        from hermes_cli.kanban_db_boards import create_board

        from factonio import ledger
        from factonio.foundation.validators import make_workstream
        from factonio.orchestrator.run_documents import board_id, record_request

        ws = make_workstream("acme-svc", label="Move it.")
        with _tool_home("factonio_start", "start_workstream", request="Move it.") as admission:
            create_board("other")
            rival = _Board(before=lambda: record_request(ws, "other", mode=None, first_card=True,
                                                        title=ws, repo="", request="", repository=""))
            with rival.watch():
                result = admission.act()
            self.assertEqual((result["ok"], result["blocked_by"]), (False, "other_board"), result)
            self.assertEqual((_cards(), rival.at("subscribe"), rival.at("write")), ([], [], []))
            [row] = ledger.read(ws)
            self.assertEqual(row.data["board"], board_id("other"))

    def test_admission_on_a_named_board_never_touches_the_current_one(self) -> None:
        from hermes_cli.kanban_db_boards import create_board

        from factonio import orchestrator
        from factonio.arena import arena
        from factonio.foundation.store_kanban import BoardUnavailable, resolve_kanban_db_path

        def requests(board: str) -> tuple[Callable[[], Any], ...]:
            return (
                lambda: arena.spawn_arena("acme/svc", "ws-arena", "Pick.", candidate_models=TWO_VENDORS,
                                          judge_model=arena_suite.GOOGLE_JUDGE, board=board),
                lambda: orchestrator.start_workstream("acme/svc", "Move it.", board=board),
                lambda: orchestrator.spawn_design_card("acme/svc", "ws-design", title="Pin", board=board),
                lambda: orchestrator.spawn_verification_pair("acme/svc", WS, 7, head_sha="a" * 40, board=board))

        from tests._env import record_start, write_spec
        with _verify_home(named=True):
            create_board("other")
            other = Path(os.path.realpath(resolve_kanban_db_path("other")))
            with mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(other), HERMES_KANBAN_BOARD="other"):
                record_start("ws-design")
                write_spec(WS)
            for act in requests("other"):
                before, board = _cards(other), _Board()
                with board.watch():
                    self.assertTrue(act()["ok"])
                new = _cards(other)[len(before):]
                self.assertTrue(new)
                self.assertEqual({event["board"] for event in board.events}, {str(other)})
                self.assertEqual([len(_subs(card, other)) for card in new], [1] * len(new))
            rows = _trail()
            for act in requests("missing"):
                with self.assertRaises(BoardUnavailable):
                    act()
            self.assertEqual((_cards(), _trail()), ([], rows))
            self.assertFalse(resolve_kanban_db_path("missing").exists())


class TestAdmissionHeldRound(unittest.TestCase):
    """The owner's resume builds its round under the hold Card, outside the ordinary round's one transaction."""

    @contextlib.contextmanager
    def no_behavior_card(self) -> Iterator[None]:
        from hermes_cli import kanban_db

        real = kanban_db.create_task

        def create(conn: Any, **kw: Any) -> str:
            if str(kw["title"]).startswith("[verify:behavior]"):
                raise sqlite3.OperationalError("disk I/O error")
            return str(real(conn, **kw))

        with mock.patch.object(kanban_db, "create_task", create):
            yield

    def test_admission_ordinary_round_interrupted_midway_leaves_nothing(self) -> None:
        with _verify_home() as admission:
            board = _Board()
            with board.watch(), self.no_behavior_card():
                self.assertNotEqual(admission.error(), "")
            self.assertEqual((_cards(), _trail("spawn_verify"), board.events), ([], [], []))

    def test_admission_held_round_interrupted_midway_stays_held_until_replaced(self) -> None:
        with resume_suite._paused() as ctx:
            board = _Board()
            with board.watch(), self.no_behavior_card():
                first = resume_suite._cli("resume", pause_suite.WS)
            self.assertEqual((first["ok"], first["paused"], first["resume_incomplete"]), (False, True, True), first)
            self.assertEqual(pause_suite._verify_cards(), [], "neither half of the failed pair escaped")
            [hold] = pause_suite._open_holds()
            self.assertEqual(pause_suite._status(hold), "blocked")
            self.assertEqual((board.at("write"), pause_suite._dispatch(2)), ([], []), "no outer write and nothing starts")
            self.assertEqual(pause_suite._status(ctx["queued"]), "todo")
            with board.watch():
                second = resume_suite._cli("resume", pause_suite.WS)
            self.assertEqual((second["ok"], second["paused"]), (True, False), second)
            self.assertEqual(len(pause_suite._verify_cards()), 2, "only the new pair is present")
            self.assertEqual(resume_suite._lanes(), [("[verify:behavior]", "ready"), ("[verify:code]", "ready")])
            [write] = board.at("write")
            self.assertEqual((write["board"], write["free"], pause_suite._open_holds()), (os.path.realpath(_db()), False, []))


class TestAdmissionIntervention(unittest.TestCase):
    """The worker's request writes only the Trail, while it holds the board's write lock."""

    REQUEST = {"kind": "blocker", "headline": "Which key signs it?", "why": "Only the owner can grant it."}

    @contextlib.contextmanager
    def worker(self) -> Iterator[tuple[str, int]]:
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        with isolated_hermes_home(stores=True) as home:
            _register(home)
            card = _call("factonio_start", repo="acme/svc", request="Move it.")["task_id"]
            with connect_closing() as conn:
                claimed = kanban_db.claim_task(conn, card)
            assert claimed is not None
            run = int(claimed.current_run_id)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card, "HERMES_KANBAN_RUN_ID": str(run)}):
                yield card, run

    def ask(self) -> dict[str, Any]:
        return _call("factonio_request_intervention", **self.REQUEST)

    def test_admission_intervention_holds_the_board_through_its_trail_append(self) -> None:
        with self.worker():
            before, board = _query("SELECT * FROM tasks"), _Board()
            with board.watch():
                self.assertTrue(self.ask()["ok"])
            [write] = board.events
            self.assertEqual((write["board"], write["free"], write["trail"].count("intervention_request")),
                             (os.path.realpath(_db()), False, 1), "appended while still locked; nobody is subscribed")
            self.assertEqual(_query("SELECT * FROM tasks"), before)

    def test_admission_intervention_of_a_card_that_moved_on_writes_nothing(self) -> None:
        with self.worker() as (card, _):
            moved = _Board(before=lambda: _query("UPDATE tasks SET status = 'done', current_run_id = NULL WHERE id = ?",
                                                 card))
            with moved.watch():
                out = self.ask()
            self.assertIn("is not running in run", out["error"])
            self.assertEqual((_trail("intervention_request"), moved.events), ([], []))

    def test_admission_intervention_refuses_a_nested_or_failed_store(self) -> None:
        with self.worker():
            with _Board().watch(), _already_writing():
                self.assertIn("already inside a transaction", self.ask()["error"])
            with _trail_refuses("intervention_request"), _Board().watch():
                self.assertIs(self.ask()["ok"], False)
            self.assertEqual((_trail("intervention_request"), _outside(_db())[1]), ([], True))
            self.assertTrue(self.ask()["ok"], "both locks were released")


# --- routing ----------------------------------------------------------------------------------------------------------


def _sub(**fields: Any) -> dict[str, Any]:
    """One stored subscription; what the caller did not supply reads as the host's own column default."""
    return {"thread_id": "", "user_id": None, "user_id_alt": None, "chat_type": "dm", "notifier_profile": "default",
            "delivery_mode": "notify+wake", "delivery_metadata": None, **fields}


LOCAL = _sub(platform="local", chat_id="sess-9")
LOCAL_KEY = _sub(platform="local", chat_id=KEY)  # the live session, named by the Card's creator, not by its route
TUI = _sub(platform="tui", chat_id=KEY, delivery_mode="notify")


class TestRouting(unittest.TestCase):
    """Who hears about the Card of a real `factonio_start` call."""

    @contextlib.contextmanager
    def home(self, config: str = "") -> Iterator[Path]:
        with isolated_hermes_home(stores=True) as home:
            _register(home)
            if config:
                (home / "config.yaml").write_text(config, encoding="utf-8")
            with mock.patch("hermes_cli.profiles.get_active_profile_name", return_value="default"):
                yield home

    def start(self, session_id: Optional[str] = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        out = _call("factonio_start", session_id=session_id, repo="acme/svc", request="Move it.")
        self.assertTrue(out["ok"], out)
        return out, _subs(out["task_id"])

    def bound(self, **session: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """`start` inside a turn the gateway bound with its own API."""
        from gateway.session_context import set_session_vars

        def turn() -> tuple[dict[str, Any], list[dict[str, Any]]]:
            set_session_vars(**session)
            return self.start()

        return contextvars.copy_context().run(turn)

    def test_completion_gateway_quotes_only_the_outside_title_and_handoff(self) -> None:
        from types import SimpleNamespace
        from gateway.kanban_watchers_notifier import _KanbanNotification, _fmt_completed

        with self.home():
            request = "Repair /home/ann/private.py then test /login"
            out = _call("factonio_start", session_id="sess-9", repo="acme/svc", request=request)
            self.assertTrue(out["subscribed"], out)
            card = out["task_id"]
            [(title, body, assignee)] = _query("SELECT title, body, assignee FROM tasks WHERE id=?", card)
            task = SimpleNamespace(title=title, body=body, assignee=assignee, result="Fallback")
            self.assertIn(request, task.body)
            self.assertIn("/login", task.title)
            self.assertNotIn("/home/ann", task.title)
            sub = dict(_subs(card)[0], task_id=card)
            gateway = mock.Mock()
            notice = _KanbanNotification(gateway, dict(task=task, sub=sub), platform_cls=object, sub_fail_counts={})
            self.assertTrue(notice.wake_agent)
            for payload, expected in (({"summary": "Done\nextra"}, "Done"), ({}, "Fallback")):
                notice.task = SimpleNamespace(result="Fallback", title=task.title, body=task.body)
                ping, wake, _ = _fmt_completed(SimpleNamespace(payload=payload), notice)
                gateway.send(sub["chat_id"], ping, wake)
                self.assertEqual(wake, expected)
                self.assertIn(task.title, ping)
                self.assertIn(expected, ping)
                self.assertNotIn("/home/ann", str(gateway.send.call_args))
                self.assertNotIn("extra", ping)

    def test_routing_gateway_turn_keeps_every_delivery_anchor(self) -> None:
        topic = {"platform": "telegram", "chat_id": "c1", "chat_type": "dm", "message_id": "m5"}
        reply = {"telegram_dm_topic_reply_fallback": True, "telegram_reply_to_message_id": "m5", "chat_type": "dm"}
        cases: dict[str, tuple[dict[str, str], dict[str, Any]]] = {
            "private topic": (
                {**topic, "thread_id": "7", "user_id": "u1", "user_id_alt": "alt", "profile": "owner"},
                {"thread_id": "7", "user_id": "u1", "user_id_alt": "alt", "notifier_profile": "owner",
                 "delivery_metadata": {**reply, "thread_id": "7", "direct_messages_topic_id": "7"}}),
            "general topic": ({**topic, "thread_id": "1"},
                              {"thread_id": "1", "delivery_metadata": {**reply, "thread_id": "1"}}),
            "group topic": ({**topic, "chat_type": "group", "thread_id": "7"},
                            {"thread_id": "7", "chat_type": "group",
                             "delivery_metadata": {"thread_id": "7", "chat_type": "group"}}),
            "scoped channel": (
                {"platform": "slack", "chat_id": "c1", "chat_type": "channel", "scope_id": "T1", "parent_chat_id": "p1",
                 "session_key": "ignored", "message_id": "m5"},
                {"platform": "slack", "chat_type": "channel",
                 "delivery_metadata": {"chat_type": "channel", "scope_id": "T1", "parent_chat_id": "p1"}}),
            "bare chat": ({"platform": "telegram", "chat_id": "c1"}, {}),
        }
        for name, (session, expected) in cases.items():
            with self.subTest(name), self.home():
                out, subs = self.bound(**session)
                self.assertIs(out["subscribed"], True)
                self.assertEqual(subs, [_sub(**{"platform": "telegram", "chat_id": "c1", **expected})])
                self.assertEqual(_query("SELECT session_id FROM tasks"), [("c1",)])

    def test_routing_tui_key_and_explicit_session_are_separate_targets(self) -> None:
        with self.home():
            with mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": KEY}):
                self.assertEqual(self.start("sess-9")[1], [TUI], "the live session wins over the explicit one")
            with mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": KEY, "HERMES_SESSION_PLATFORM": "telegram"}):
                self.assertEqual(self.start()[1], [TUI], "a platform without a chat is no gateway target")
            self.assertEqual(self.start(" sess-9 ")[1], [LOCAL])
            for session in (None, "  "):
                with mock.patch.dict(os.environ, {"HERMES_SESSION_ID": "cli-1"}):
                    out, subs = self.start(session)
                self.assertEqual((out["subscribed"], subs), (False, []), "a CLI session id is never a target")

    def test_routing_disabled_differs_from_unreadable_configuration(self) -> None:
        live = mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": KEY})
        with self.home("kanban:\n  auto_subscribe_on_create: false\n"), live:
            self.assertEqual((self.start()[1], self.start("sess-9")[1]), ([LOCAL_KEY], [LOCAL]))
        with self.home("kanban: later\n"), live:
            self.assertEqual(self.start()[1], [TUI])
        with self.home("kanban:\n  auto_subscribe_on_create: false\n"), live, \
                mock.patch("hermes_cli.config.load_config_readonly", side_effect=OSError("unreadable")):
            self.assertEqual(self.start()[1], [TUI], "the default stays on")

    def test_routing_host_failure_never_loses_the_card(self) -> None:
        broken = RuntimeError("host")
        faults = {  # with only a live session, then with an explicit one as well
            "hermes_cli.kanban_db_notify.list_notify_subs": ([], []),
            "hermes_cli.kanban_db_notify.add_notify_sub": ([], []),
            "hermes_cli.profiles.current_profile_name": ([LOCAL_KEY], [LOCAL]),
            "gateway.session_context.get_session_env": ([], [LOCAL]),
        }
        for target, (live, explicit) in faults.items():
            with self.subTest(target), self.home(), mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": KEY}), \
                    mock.patch(target, side_effect=broken):
                for session, expected in ((None, live), ("sess-9", explicit)):
                    out, subs = self.start(session)
                    self.assertEqual((out["subscribed"], subs), (bool(expected), expected))
                    creator = session or (None if target.endswith("get_session_env") else KEY)
                    self.assertEqual(_query("SELECT session_id FROM tasks WHERE id = ?", out["task_id"]), [(creator,)])

    def test_routing_a_reused_round_adds_only_the_new_caller(self) -> None:
        with _verify_home() as admission:
            for n, key in enumerate((KEY, KEY, "other")):
                with mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": key}):
                    self.assertIs(admission.act().get("round_reused", False), n > 0)
            cards = _cards()
            self.assertEqual(len(cards), 4)
            for card in cards:
                self.assertEqual([(s["platform"], s["chat_id"]) for s in _subs(card)], [("tui", "other"), ("tui", KEY)])

    def test_routing_caller_identity_missing_host_differs_from_failed_lookup(self) -> None:
        with _verify_home() as admission:
            with mock.patch("gateway.session_context.get_session_env", side_effect=RuntimeError("host")):
                self.assertEqual((admission.error(), _cards()), ("host", []), "an unknown caller joins no run")
            with mock.patch.dict(sys.modules, {"gateway.session_context": None}):
                self.assertEqual((admission.error(), len(_cards())), ("", 4))
            self.assertEqual(_query("SELECT * FROM kanban_notify_subs"), [])


class TestRoutingWake(unittest.TestCase):
    """The one existing wake after an owner's committed Dashboard decision, on real routing facts."""

    API = "/api/plugins/factonio"
    DRIVER = "driver-key"
    MATCH = {"platform": "tui", "chat_id": DRIVER, "notifier_profile": "default"}

    def setUp(self) -> None:
        from factonio import summaries

        self.host = mock.Mock()
        self.host.inject_message.return_value = True
        from tests._env import bind_filter
        bind_filter(self.host)
        self.addCleanup(summaries.set_plugin_host, summaries.get_plugin_host())
        summaries.set_plugin_host(self.host)
        patcher = mock.patch("hermes_cli.profiles.get_active_profile_name", return_value="default")
        patcher.start()
        self.addCleanup(patcher.stop)

    def card(self, phase: str, session: Optional[str], subs: tuple[dict[str, Any], ...], board: Optional[str] = None
             ) -> str:
        from hermes_cli import kanban_db, kanban_db_notify
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(board=board) as conn:
            card = kanban_db.create_task(conn, title=f"[{phase}] Pin", tenant=WS, assignee="factonio",
                                         created_by="factonio", session_id=session, skills=[f"factonio:{phase}"])
            for sub in subs:
                kanban_db_notify.add_notify_sub(conn, task_id=card, **sub)
            assert kanban_db.complete_task(conn, card, summary="Ready", force=True, fire_lifecycle_hook=False)
        return str(card)

    def started(self, card: str, board: Optional[str]) -> None:
        from factonio import trail
        from factonio.orchestrator.run_documents import record_request

        # Capture the creator at acceptance. Delivery still requires a proven subscription.
        path = Path(board or _db())
        if path.is_file():
            [(session,)] = _query("SELECT session_id FROM tasks WHERE id=?", card, db=path)
            record_request(WS, "other" if path.resolve() != _db().resolve() else None,
                           repo="acme-svc", repository="acme/svc", mode="feature", title="Pin", request="Pin it.",
                           card_id=card, skip_define=False, session=session)
        trail.log_decision("start_workstream", workstream=WS, card_id=card, phase="define",
                           evidence={} if board is None else {"board": board})

    def approve(self, design: str) -> list[Any]:
        """Approve ``design`` as a clicking session of its own; the session keys woken."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard.plugin_api import router

        app = FastAPI()
        app.include_router(router, prefix=self.API)
        self.host.inject_message.reset_mock()
        from factonio import ledger
        from factonio.orchestrator import decisions, driver

        facts = dict(stream=WS, repository="acme/svc", slug="acme-svc", unit=None, card_id=design,
                     key="abcdef123456", names=["DESIGN.md"], version="v", files="files", run_id=1)
        with mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": "clicker"}), \
                mock.patch("factonio.orchestrator.review_facts", return_value=facts), \
                mock.patch.object(decisions, "require_known_state", return_value=None):  # exercise routing, not admission
            session = (driver.starting_session(WS) or "").strip()
            decisions.ask(WS, "design", facts, session or None)
            [asked] = [e for e in ledger.read(WS) if e.type == "decision.asked"]
            res = TestClient(app).post(self.API + "/v2/decide", json={
                "stream": WS, "question": asked.id, "digest": asked.data["digest"], "option": "approve_design",
                "note": "Good.", "confirmed": True})
        made = [e.data["option"] for e in ledger.read(WS) if e.type == "decision.made"]
        self.assertEqual((res.status_code, made), (201, ["approve_design"]), res.text)
        woken = [call.kwargs["session_key"] for call in self.host.inject_message.call_args_list]
        self.assertIs("was notified" in res.json()["message"], bool(woken))
        return woken

    def test_routing_wakes_only_the_proven_original_driver(self) -> None:
        match = self.MATCH
        chat = {"platform": "telegram", "chat_id": "c1", "notifier_profile": "default"}
        cases: dict[str, tuple[Optional[str], tuple[dict[str, Any], ...], list[str]]] = {
            "exact": (self.DRIVER, (match,), [self.DRIVER]),
            "beside a chat": (self.DRIVER, (chat, match), [self.DRIVER]),
            "another profile": (self.DRIVER, ({**match, "notifier_profile": "other"},), []),
            "a thread": (self.DRIVER, ({**match, "thread_id": "7"},), []),
            "two sessions": (self.DRIVER, (match, {**match, "chat_id": "second"}), []),
            "another session": ("someone", (match,), []),
            "only a chat": ("c1", (chat,), []),
            "no subscription": (self.DRIVER, (), []),
            "blank creator": ("  ", (match,), []),
            "no creator": (None, (match,), []),
        }
        for name, (session, subs, woken) in cases.items():
            with self.subTest(name), isolated_hermes_home(stores=True):
                self.started(self.card("define", session, subs), os.path.realpath(_db()))
                self.assertEqual(self.approve(self.card("design", "clicker", ({**match, "chat_id": "clicker"},))), woken)

    def test_routing_wake_reads_the_recorded_board(self) -> None:
        from hermes_cli.kanban_db_boards import create_board

        from factonio.foundation.store_kanban import resolve_kanban_db_path

        decoy = {**self.MATCH, "chat_id": "decoy"}
        for recorded, woken in (("other", [self.DRIVER]), ("current", ["decoy"]), (None, ["decoy"]), ("gone", [])):
            with self.subTest(recorded=recorded), isolated_hermes_home(stores=True) as home:
                create_board("other")
                other = os.path.realpath(resolve_kanban_db_path("other"))
                starter = self.card("define", self.DRIVER, (self.MATCH,), "other")
                same_id = self.card("define", "decoy", (decoy,))
                _query("UPDATE tasks SET id = ? WHERE id = ?", starter, same_id)
                _query("UPDATE kanban_notify_subs SET task_id = ? WHERE task_id = ?", starter, same_id)
                paths = {"other": other, "current": os.path.realpath(_db()), "gone": str(home / "gone.db")}
                self.started(starter, paths.get(str(recorded)))
                told = self.approve(self.card("design", "clicker", ()))
                if recorded == "other":
                    from factonio.orchestrator import actions

                    self.assertEqual(told, [], "whether that board is paused cannot be read from here, so nothing is sent yet")
                    actions.retry_actions("other", lambda: None)  # the dispatcher's next turn on the Workstream's own board
                    for turn in [t for t in threading.enumerate() if t.name == "factonio-actions"]:
                        turn.join(30)
                    told = [call.kwargs["session_key"] for call in self.host.inject_message.call_args_list]
                self.assertEqual(told, woken)
                self.assertFalse((home / "gone.db").exists())

    def test_routing_unproven_or_unreadable_driver_keeps_the_decision(self) -> None:
        def second_start() -> Any:
            self.started(self.card("define", self.DRIVER, (self.MATCH,)), os.path.realpath(_db()))
            return contextlib.nullcontext()

        failed = {"side_effect": RuntimeError("host")}
        controls: dict[str, tuple[Callable[[], Any], list[str]]] = {
            "readable": (contextlib.nullcontext, [self.DRIVER]),
            "two starts": (second_start, []),
            "subscriptions": (lambda: mock.patch("hermes_cli.kanban_db_notify.list_notify_subs", **failed), []),
            "profile": (lambda: mock.patch("hermes_cli.profiles.current_profile_name", **failed), []),
            "no profile": (lambda: mock.patch("hermes_cli.profiles.current_profile_name", side_effect=lambda default:
                                              {"default": "elsewhere"}.get(default)), []),
            "no host module": (lambda: mock.patch.dict(sys.modules, {"hermes_cli.profiles": None}), []),
        }
        for name, (fault, woken) in controls.items():
            with self.subTest(name), isolated_hermes_home(stores=True):
                self.started(self.card("define", self.DRIVER, (self.MATCH,)), os.path.realpath(_db()))
                design = self.card("design", "clicker", ())
                with fault():
                    self.assertEqual(self.approve(design), woken)

    def test_routing_retry_decision_wakes_only_the_workstreams_driver(self) -> None:
        from factonio import ledger
        from factonio.orchestrator import actions
        from tests import test_retry_limit as limit

        for profile, thread in (("default", None), ("other", None), ("default", "7")):
            with self.subTest(profile=profile, thread=thread), isolated_hermes_home(stores=True) as home:
                self.host.inject_message.reset_mock()
                limit._register(home, max_retries=1)
                from factonio.orchestrator.run_documents import record_request
                record_request(limit.WS, None, repo=limit.REPO.replace("/", "-"), repository=limit.REPO, mode="feature", title="Pin",
                               request="Pin it.", card_id="t_def", skip_define=False, session=self.DRIVER)
                limit._seed([limit._define_card()], {})
                limit.at_limit()
                from tests._repo_fixtures import seed_review
                seed_review(limit.WS, {"code": "t_c2"}, repository=limit.REPO, change=7, head=limit.SHA2,
                            unit="u1", build="t_b2", verdicts={"code": "reject"}, findings={"code": [{"rule": "r2", "kind": "code", "issue": "still"}]},
                            mechanical_checks_receipt={"ran": True, "ok": True, "hooks_ok": True})
                with contextlib.closing(limit._db()) as conn, conn:
                    conn.execute("UPDATE tasks SET session_id=? WHERE id='t_def'", (self.DRIVER,))
                with mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": "another-session", "HERMES_SESSION_PROFILE": profile,
                                                  "HERMES_SESSION_THREAD_ID": thread or ""}):
                    card = limit._spawn(limit._tools())["retry_limit"]["assessment_task_id"]
                self.assertEqual([s["chat_id"] for s in _subs(card)], ["another-session"])
                limit._complete(card, {"outcome": "different_approach", "why": "w", "recommendation": "Rethink."})
                with mock.patch("factonio.orchestrator.driver._starter", return_value=("t_def", None)):
                    receipt = limit._answer(card, "different_approach")
                self.assertFalse(receipt["replayed"])
                for _ in range(2):
                    for request in ledger.outstanding(ledger.read(limit.WS)):
                        actions.run(request)
                self.assertEqual([c.kwargs["session_key"] for c in self.host.inject_message.call_args_list], [self.DRIVER])
                self.assertEqual([r["id"] for r in limit._answers()], [receipt["decision_id"]])


# --- one Card's release, archive and comment --------------------------------------------------------------------------


@contextlib.contextmanager
def _host_without(name: Optional[str] = None) -> Iterator[None]:
    """A host whose Kanban module lacks the public function ``name``, or that has no Kanban module at all."""
    import hermes_cli
    from hermes_cli import kanban_db

    owner, attr = (hermes_cli, "kanban_db") if name is None else (kanban_db, name)
    real = getattr(owner, attr)
    delattr(owner, attr)
    try:
        with mock.patch.dict(sys.modules, {"hermes_cli.kanban_db": None} if name is None else {}):
            yield
    finally:
        setattr(owner, attr, real)


def _spawn_locked() -> bool:
    with open(f"{_db()}.factonio-spawn.lock", "r+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


@contextlib.contextmanager
def _host_calls(name: str, act: Optional[Callable[..., Any]] = None) -> Iterator[list[dict[str, Any]]]:
    """Every call of the host's ``name``, with what held at that moment; ``act(real, *args)`` replaces it."""
    from hermes_cli import kanban_db

    from factonio.foundation.store_kanban import board_file

    real, calls = getattr(kanban_db, name), list[dict[str, Any]]()

    def called(conn: Any, *args: Any, **kw: Any) -> Any:
        calls.append({"conn": conn, "args": args, "kw": kw, "board": board_file(conn), "txn": conn.in_transaction,
                      "locked": _spawn_locked(), "reruns": len(_trail("rerun_specialist"))})
        return real(conn, *args, **kw) if act is None else act(real, conn, *args, **kw)

    with mock.patch.object(kanban_db, name, called):
        yield calls


def _raise(exc: BaseException) -> Callable[..., Any]:
    def act(*_args: Any, **_kw: Any) -> Any:
        raise exc
    return act


class TestCardOperationRerun(unittest.TestCase):
    """A specialist Card is staged in a transaction, then confirmed on the locked board."""

    @contextlib.contextmanager
    def round(self) -> Iterator[Any]:
        with rerun_suite.fixture() as fx:
            fx.settle()
            yield fx

    def rerun(self, fx: Any, **over: Any) -> dict[str, Any]:
        from factonio.orchestrator import specialist_rerun as shell

        return shell.rerun_specialist({**fx.request(), "idempotency_key": "k1", **over}, actor="orchestrator")

    def attempt(self, *, status: str, unblocked: int) -> str:
        """The one recorded attempt's Card, charged one Retry, with this status and this many releases."""
        [row] = rerun_suite._rows()
        self.assertEqual(row["evidence"]["budget"]["retries"], 1)
        [(found,)] = _query("SELECT status FROM tasks WHERE id = ?", row["card_id"])
        [(events,)] = _query("SELECT count(*) FROM task_events WHERE task_id = ? AND kind = 'unblocked'", row["card_id"])
        self.assertEqual((found, events), (status, unblocked))
        return str(row["card_id"])

    def test_card_operation_confirms_the_committed_card_on_the_locked_board(self) -> None:
        from factonio import ledger
        from factonio.orchestrator import review_delivery, specialist_rerun as shell

        opened, real, confirm = [], shell._admit, review_delivery.confirm_round

        def admit(conn: Any, *args: Any) -> Any:
            opened.append(conn)
            return real(conn, *args)

        def check(request: Any, board: Any) -> bool:
            self.assertTrue(_spawn_locked())
            self.assertFalse(opened[0].in_transaction)
            self.assertEqual(ledger.outstanding(ledger.read(rerun_suite.WS)), [request])
            [card] = request.data["cards"]
            self.assertEqual(_query("SELECT status FROM tasks WHERE id = ?", card), [("ready",)])
            return confirm(request, board)

        with self.round() as fx, mock.patch.object(shell, "_admit", admit), \
                mock.patch.object(review_delivery, "confirm_round", side_effect=check) as calls:
            receipt = self.rerun(fx)
            self.assertEqual(self.attempt(status="ready", unblocked=0), receipt["card_id"])
            self.assertEqual(self.rerun(fx), {**receipt, "replayed": True})
            self.assertEqual((len(opened), calls.call_count), (1, 1))

    def test_card_operation_uncertain_delivery_replays_the_same_card_and_one_charge(self) -> None:
        from factonio import ledger
        from factonio.foundation.store_kanban import CardStateUnknown

        for fault in (None, sqlite3.OperationalError("unreadable")):
            with self.subTest(fault=fault), self.round() as fx:
                before = set(_cards())
                with mock.patch("factonio.orchestrator.review_delivery.confirm_round", return_value=False, side_effect=fault), \
                        self.assertRaises(CardStateUnknown):
                    self.rerun(fx)
                [request] = ledger.outstanding(ledger.read(rerun_suite.WS))
                [card] = request.data["cards"]
                with self.assertRaises(ledger.LedgerUnavailable):
                    rerun_suite._rows()
                receipt = self.rerun(fx)
                self.assertEqual((receipt["card_id"], receipt["retries"], receipt["replayed"]), (card, 1, True))
                self.assertEqual(self.attempt(status="ready", unblocked=0), card)
                self.assertEqual(set(_cards()) - before, {card})

    def test_card_operation_pause_prevents_creation(self) -> None:
        from factonio.foundation.store_kanban import CardCreationRefused
        from factonio.orchestrator import pause_workstream, specialist_rerun as shell

        with self.round() as fx:
            pause_workstream(rerun_suite.WS, why="hold")
            with mock.patch.object(shell, "create_specialist_card") as create, self.assertRaises(CardCreationRefused):
                self.rerun(fx)
            create.assert_not_called()
            self.assertEqual(rerun_suite._rows(), [])

    def test_card_operation_does_not_need_release_or_archive(self) -> None:
        with self.round() as fx, _host_without("unblock_task"), _host_without("archive_task"):
            receipt = self.rerun(fx)
            self.assertEqual(self.rerun(fx), {**receipt, "replayed": True})
            self.assertEqual(self.attempt(status="ready", unblocked=0), receipt["card_id"])

    def test_card_operation_lost_append_reply_leaves_no_visible_card(self) -> None:
        from factonio import ledger
        from factonio.foundation.store_kanban import CardStateUnknown

        append = ledger.append

        def lost(*args: Any, **kw: Any) -> Any:
            append(*args, **kw)
            raise sqlite3.OperationalError("reply lost")

        with self.round() as fx:
            before = set(_cards())
            with mock.patch.object(ledger, "append", lost), self.assertRaises(CardStateUnknown):
                self.rerun(fx)
            [request] = ledger.outstanding(ledger.read(rerun_suite.WS))
            self.assertEqual(set(_cards()), before)
            receipt = self.rerun(fx)
            self.assertNotIn(receipt["card_id"], request.data["cards"])
            self.assertEqual(self.attempt(status="ready", unblocked=0), receipt["card_id"])
            self.assertEqual(set(_cards()) - before, {receipt["card_id"]})

    def test_card_operation_creation_and_record_failures_roll_back_together(self) -> None:
        from factonio.foundation.store_kanban import CardStateUnknown
        from factonio.orchestrator import specialist_rerun as shell

        for obj, name in ((shell, "create_specialist_card"), (shell.ledger, "append")):
            for fault, raised in ((sqlite3.OperationalError("locked"), CardStateUnknown), (RuntimeError("host"), RuntimeError)):
                with self.subTest(name=name, fault=fault), self.round() as fx:
                    before = set(_cards())
                    with mock.patch.object(obj, name, side_effect=fault), self.assertRaises(raised):
                        self.rerun(fx)
                    self.assertEqual((set(_cards()), rerun_suite._rows()), (before, []))
                    receipt = self.rerun(fx)
                    self.assertEqual(self.attempt(status="ready", unblocked=0), receipt["card_id"])


class TestCardOperationAnswer(answer_suite._Boards):
    """The one comment of a saved answer, below the route's caller check. A changed host is refused as unsupported before
    the board opens, so each fault begins only once the board's transaction is open."""

    @contextlib.contextmanager
    def once_open(self, fault: Callable[[], Any]) -> Iterator[list[Any]]:
        """``fault`` around each real write on the open board; yields the connections written on."""
        guard, conns = answer_suite.guard, list[Any]()
        board = guard.answer_board

        @contextlib.contextmanager
        def writing() -> Iterator[Any]:
            with board() as pair, fault():
                conns.append(pair[0])
                yield pair

        with mock.patch.object(guard, "answer_board", writing):
            yield conns

    def test_card_operation_comment_joins_the_open_transaction_and_its_id_is_the_saved_one(self) -> None:
        guard, ids, seen = answer_suite.guard, list[int](), list[dict[str, Any]]()
        card = self._question()

        def keep(real: Any, conn: Any, *args: Any) -> int:
            self.assertEqual(_query("SELECT count(*) FROM task_comments"), [(0,)])
            ids.append(real(conn, *args))
            self.assertEqual(_query("SELECT count(*) FROM task_comments"), [(0,)], "nobody else sees it yet")
            return int(ids[0])

        @contextlib.contextmanager
        def watched() -> Iterator[None]:
            with _host_calls("add_comment", keep) as calls:
                yield
            seen.extend(calls)

        with mock.patch.object(guard, "resume_saved_wait", wraps=guard.resume_saved_wait) as release, self.once_open(watched) as opened:
            self.assertEqual(self._post(self._actions(card)["one"])[0], 201)
        [call] = seen
        self.assertIs(call.pop("conn"), opened[0])
        self.assertEqual({k: call[k] for k in ("kw", "board", "txn", "locked")},
                         {"kw": {}, "board": os.path.realpath(_db()), "txn": True, "locked": True})
        status, comments, events, rows = self._effects(card)
        self.assertEqual(call["args"], (card, "owner", comments[0]))
        self.assertEqual((status, len(comments), events, rows), ("ready", 1, ["commented", "unblocked"], 1))
        self.assertEqual(_query("SELECT id FROM task_comments"), [(ids[0],)])
        self.assertEqual(release.call_args.args[0].comment_id, ids[0])

    def test_card_operation_comment_that_fails_or_is_not_its_own_saves_nothing(self) -> None:
        def after(real: Any, *args: Any) -> int:
            real(*args)
            raise sqlite3.OperationalError("disk I/O error")

        cases = {"before its write": _raise(sqlite3.OperationalError("locked")), "after its write": after,
                 "refused by the host": _raise(ValueError("no")), "another id": lambda real, *args: real(*args) + 1000}
        card = self._question()
        one = self._actions(card)["one"]
        for index, (name, act) in enumerate(cases.items()):
            with self.subTest(name), self.once_open(lambda act=act: _host_calls("add_comment", act)) as opened:
                if index:
                    answer_suite.actions.run(self._release(card))
                self.assertEqual(self._post(one)[1]["delivery"], "pending")
                self.assertEqual((len(opened), self._effects(card)), (1, ("blocked", [], [], 1)))
        answer_suite.actions.run(self._release(card))
        status, comments, events, rows = self._effects(card)
        self.assertEqual((status, len(comments), events, rows), ("ready", 1, ["commented", "unblocked"], 1))

    def test_card_operation_comment_is_looked_up_before_the_question_and_used_only_for_a_current_one(self) -> None:
        card = self._question()
        stale, run = self._actions(card)["one"], int(self._read("task_runs", card)[-1]["id"])
        with self.once_open(lambda: _host_without("add_comment")):
            self.assertEqual(self._post(stale)[1]["delivery"], "pending")
        self.assertEqual(self._effects(card), ("blocked", [], [], 1))
        self.assertTrue(self._ask(card, run, headline="Another question?")["ok"])
        with self.once_open(lambda: _host_calls("add_comment", _raise(AssertionError("commented")))):
            answer_suite.actions.run(self._release(card))
        self.assertEqual(self._effects(card), ("blocked", [], [], 1))
        answer_suite.handoff_question(task_id=card)
        self.assertEqual(self._post(self._actions(card)["one"])[0], 201)
        self.assertEqual(len(self._effects(card)[1]), 1)


# --- settings ---------------------------------------------------------------------------------------------------------


def _settings_yaml(**settings: Any) -> str:
    return json.dumps({"plugins": {"entries": {"factonio": {"settings": settings}}}})  # JSON is YAML


class TestSettings(unittest.TestCase):
    """Public resolvers in a named profile (the active configuration) below its Hermes root."""

    READER = "hermes_cli.config.load_config_readonly"

    @contextlib.contextmanager
    def homes(self, active: str = "", root: str = "") -> Iterator[tuple[Path, Path]]:
        with isolated_hermes_home(stores=True) as home:
            profile = home / "profiles" / "owner"
            profile.mkdir(parents=True)
            for directory, text in ((profile, active), (home, root)):
                (directory / "config.yaml").write_text(text, encoding="utf-8")
            with _profile_env(profile):
                yield profile, home

    def test_settings_active_configuration_precedes_root_and_defaults(self) -> None:
        from factonio.config.config import DEFAULT_SETTINGS, load_settings

        both = (_settings_yaml(default_rigor="high", default_merge_method=None), _settings_yaml(default_rigor="root"))
        with self.homes(*both):
            self.assertEqual(load_settings(), {**DEFAULT_SETTINGS, "default_rigor": "high"}, "null keeps the default")
            self.assertEqual(load_settings(use_root=True), {**DEFAULT_SETTINGS, "default_rigor": "root"})
            with mock.patch(self.READER, side_effect=OSError("unreadable")):
                self.assertEqual(load_settings()["default_rigor"], "root", "no value is borrowed from an earlier read")
            self.assertEqual(load_settings()["default_rigor"], "high")
        for active in ("", "plugins: 3\n", _settings_yaml(), json.dumps({"plugins": {"entries": {"factonio": 1}}})):
            with self.subTest(active=active), self.homes(active, both[1]):
                self.assertEqual(load_settings()["default_rigor"], "root")
        with self.homes("", "plugins: [\n"):
            self.assertEqual(load_settings(), DEFAULT_SETTINGS)

    def test_settings_missing_host_reader_is_an_error_not_a_default(self) -> None:
        from factonio.config.config import load_settings, resolve_phase_model, resolve_verify_panel

        root = json.dumps({"auxiliary": {"factonio_define": {"model": "root-model"},
                                         "factonio_verify_panel": TWO_VENDORS}})
        with self.homes("", root), mock.patch.dict(sys.modules, {"hermes_cli.config": None}):
            for use_root in (False, True):
                with self.assertRaises(ImportError):
                    load_settings(use_root=use_root)
            self.assertEqual(resolve_phase_model("define")["model"], "root-model")
            self.assertEqual(resolve_verify_panel()["source"], "auxiliary.factonio_verify_panel")

    def test_settings_results_are_private_copies_read_fresh_each_time(self) -> None:
        from factonio.config.config import load_settings

        with self.homes(_settings_yaml(repos={"a": {"tags": ["x"]}}, verify_panel=["m"])) as (profile, _):
            first = load_settings()
            first["repos"]["a"]["tags"].append("y")
            first["verify_panel"].append("n")
            again = load_settings()
            self.assertEqual((again["repos"], again["verify_panel"]), ({"a": {"tags": ["x"]}}, ["m"]))
            (profile / "config.yaml").write_text(_settings_yaml(default_rigor="high"), encoding="utf-8")
            self.assertEqual((load_settings()["default_rigor"], load_settings()["repos"]), ("high", {}))

    def test_settings_model_slots_fall_back_per_slot_and_read_once_per_request(self) -> None:
        import hermes_cli.config as host

        from factonio.config.config import resolve_all_phase_models, resolve_phase_model

        active = json.dumps({"auxiliary": {"factonio_define": {"provider": "auto", "model": "active-model"},
                                           "factonio_verify": {"reasoning_effort": "high"}}})
        root = json.dumps({"auxiliary": {"factonio_define": {"model": "root-model"},
                                         "factonio_verify": {"model": "root-verify"},
                                         "factonio_design": {"provider": "openai", "model": "root-design"}}})
        with self.homes(active, root) as (profile, _):
            with mock.patch(self.READER, wraps=host.load_config_readonly) as read:
                models = resolve_all_phase_models()
                self.assertEqual(read.call_count, 1)
            picked = {phase: (models[phase]["provider"], models[phase]["model"]) for phase in ("define", "design", "verify")}
            self.assertEqual(picked, {"define": (None, "active-model"), "design": ("openai", "root-design"),
                                      "verify": (None, None)}, "an effort-only slot still hides the root's")
            self.assertEqual(models["verify"]["reasoning_effort"], "high")
            with mock.patch(self.READER, side_effect=OSError("unreadable")):
                failed = resolve_all_phase_models()
            self.assertEqual((failed["define"]["model"], failed["verify"]["model"]), ("root-model", "root-verify"))
            (profile / "config.yaml").write_text(active.replace("active-model", "edited"), encoding="utf-8")
            self.assertEqual(resolve_phase_model("define")["model"], "edited", "a new request reads again")
        for slot in ("later", [], None, {"model": "  "}):
            with self.subTest(slot=slot), self.homes(json.dumps({"auxiliary": {"factonio_define": slot}}), root):
                self.assertEqual(resolve_phase_model("define")["model"], "root-model")

    def test_settings_panel_accepts_each_list_form_then_falls_back_to_root(self) -> None:
        from factonio.config.config import resolve_verify_panel

        def aux(panel: Any) -> str:
            return json.dumps({"auxiliary": {"factonio_verify_panel": panel}})

        def labels() -> list[str]:
            return [entry["label"] for entry in resolve_verify_panel()["entries"]]

        for panel in (TWO_VENDORS, {"models": TWO_VENDORS}, {"panel": TWO_VENDORS}, ", ".join(TWO_VENDORS)):
            with self.subTest(panel=panel), self.homes(aux(panel), aux(["root/model"])):
                self.assertEqual(labels(), TWO_VENDORS)
                with mock.patch(self.READER, side_effect=OSError("unreadable")):
                    self.assertEqual(labels(), ["root/model"])
        for panel in ([], {}, "", None, 7):
            with self.subTest(panel=panel), self.homes(aux(panel), aux(["root/model"])):
                self.assertEqual(labels(), ["root/model"])
        with self.homes(_settings_yaml(verify_panel=["active/x"]), _settings_yaml(verify_panel=["root/x"])):
            self.assertEqual((labels(), resolve_verify_panel()["source"]), (["root/x"], "settings.verify_panel"))
        with self.homes():
            self.assertEqual((labels(), resolve_verify_panel()["source"]), ([], "unset"))

    def test_settings_reads_write_nothing(self) -> None:
        from factonio.config.config import load_settings, resolve_all_phase_models, resolve_verify_panel

        with self.homes(_settings_yaml(default_rigor="high"), "plugins: [\n") as (_, home):
            load_settings()
            before = plan_suite._files(home)
            for read in (load_settings, lambda: load_settings(use_root=True), resolve_all_phase_models,
                         resolve_verify_panel):
                read()
            self.assertEqual(plan_suite._files(home), before)

    def test_settings_worker_identity_is_not_the_notifier_default(self) -> None:
        from factonio.config.config import is_worker_profile

        def absent(default: Any = None) -> Any:
            return default

        profile = "hermes_cli.profiles.current_profile_name"
        with self.homes() as (owner, home):
            self.assertIs(is_worker_profile(), False)
            with mock.patch(profile, absent), mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": KEY}):
                _register(home)
                self.assertIs(is_worker_profile(), False, "no name is no worker")
                card = _call("factonio_start", repo="acme/svc", request="Move it.")["task_id"]
                self.assertEqual(_subs(card), [TUI], "no name notifies the default profile")
            with mock.patch(profile, return_value=" factonio "):
                self.assertIs(is_worker_profile(), True)
            for fault in (mock.patch(profile, side_effect=RuntimeError("host")),
                          mock.patch.dict(sys.modules, {"hermes_cli.profiles": None})):
                with fault:
                    self.assertIs(is_worker_profile(), False)
                    with mock.patch.dict(os.environ, {"HERMES_HOME": str(owner.parent / "factonio")}):
                        self.assertIs(is_worker_profile(), True, "the home alone still marks the worker")
            with mock.patch(profile, side_effect=AssertionError("asked")), \
                    mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_1"}):
                self.assertIs(is_worker_profile(), True, "a worker run is known without the host")


# --- authority --------------------------------------------------------------------------------------------------------

# In a fresh process after `run_fresh`'s prelude: `m` is the manager of one real discovery under the behavior config.
_DISCOVER = '''
import importlib
from unittest import mock
from tools.registry import registry
def discover(force=False):
    plugins.discover_plugins(force=force)
    found = plugins.get_plugin_manager()
    assert not found.failed_loads(), [p.error for p in found.failed_loads()]
    return found
m = discover()
def dispatch(tool, args):
    return json.loads(registry.dispatch(tool, args, scope=m.scope_key, session_id="native-consent"))
def tools():
    return sorted(k[5:] for k in inventory(m) if k.startswith("tool:"))
'''
_SURFACE = '''
def surface():
    section = m._system_prompt_sections["factonio-routing"].content
    return {"inventory": inventory(m), "skills": sorted(k for k in m._plugin_skills if k.startswith("factonio:")),
            "aux": sorted(k for k in m._aux_tasks if k.startswith("factonio_")), "prompt": len(section({})),
            "cli": [k for k in m._cli_commands if k == "factonio"],
            "blueprints": sorted(k for k in m._automation_blueprints if k.startswith("factonio:")),
            "schemas": {t: registry.get_entry(t, scope=m.scope_key).schema for t in tools()},
            "offline_trial": sorted(k for k in mods() if "agent_tools_sdk" in k)}
out["first"] = surface()
for force in (False, True):
    m = discover(force)
out["again"] = surface()
out["store"] = str(importlib.import_module(NS + ".ledger").ledger_path())
'''
HOOK_ORDER = ["pre_tool_call", "transform_tool_result", "on_kanban_dispatch_tick", "kanban_task_blocked",
              "kanban_task_completed", "on_kanban_worker_exited", "on_kanban_dispatch_tick",
              "on_kanban_dispatch_tick", "kanban_task_completed", "on_kanban_worker_exited",
              "pre_llm_call", "post_compaction", "post_api_request",
              "kanban_task_blocked", "kanban_task_completed", "on_kanban_dispatch_tick"]
WORKER_TOOLS = ["factonio_change_gate", "factonio_log_decision", "factonio_request_intervention"]


def _install(home: Path, *, copy: bool = False, config: str = "") -> None:
    """Factonio in ``home``'s plugin directory: a link to this checkout, or an installed copy of its package."""
    target = home / "plugins" / "factonio"
    target.parent.mkdir(parents=True)
    if copy:
        target.mkdir()
        for name in ("src", "skills", "dashboard", "desktop"):
            shutil.copytree(PLUGIN_ROOT / name, target / name, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("__init__.py", "plugin.yaml"):
            shutil.copy2(PLUGIN_ROOT / name, target / name)
    else:
        target.symlink_to(PLUGIN_ROOT, target_is_directory=True)
    (home / "config.yaml").write_text(BEHAVIOR_PLUGIN_CONFIG + config, encoding="utf-8")


class TestAuthorityDiscovery(unittest.TestCase):
    def test_authority_installed_and_linked_copies_register_the_same_surface(self) -> None:
        seen = {}
        for copy in (False, True):
            with isolated_hermes_home(stores=True) as home:
                _install(home, copy=copy)
                out = run_fresh(_DISCOVER + _SURFACE, home=home.parent)
                self.assertEqual(Path(out.pop("store")), home / "plugin-data" / "factonio" / "ledger.db")
                self.assertEqual(out["first"], out["again"], "rediscovery replaces, never adds")
                seen[copy] = out["first"]
        self.assertEqual(seen[False], seen[True])
        linked = seen[False]
        self.assertEqual([k[5:] for k in linked["inventory"] if k.startswith("hook:")], HOOK_ORDER)
        self.assertEqual((len(linked["schemas"]), len(linked["skills"]), linked["cli"]), (23, 10, ["factonio"]))
        self.assertNotIn("factonio_record_retry_decision", linked["schemas"])
        self.assertGreater(linked["prompt"], 100)
        self.assertEqual(linked["offline_trial"], [], "the SDK trial stays out of a live load")

    def test_authority_each_worker_marker_alone_limits_tools_and_direct_dispatch(self) -> None:
        body = _DISCOVER + '''
out["tools"] = tools(); out["prompt"] = len(m._system_prompt_sections["factonio-routing"].content({}))
out["start"] = dispatch("factonio_start", {"repo": "acme/svc", "request": "Move it."})
out["land"] = dispatch("factonio_land_change", {"repo": "acme/svc", "change_id": 7, "expected_head_sha": "a" * 40})
out["gate"] = gate(m, "factonio_land_change", {"repo": "acme/svc", "change_id": 7, "expected_head_sha": "a" * 40})
'''
        for name, worker in (("owner", False), ("factonio", True), ("run", True)):
            with self.subTest(name), isolated_hermes_home(stores=True) as home:
                _register(home, merge_policy="auto")
                from factonio import ledger
                before = ledger.histories(tuple(ledger.TYPES))
                active = home if name == "run" else home / "profiles" / name
                active.mkdir(parents=True, exist_ok=True)
                _install(active)
                env = {"HERMES_KANBAN_TASK": "t_w"} if name == "run" else {"HERMES_HOME": str(active)}
                with mock.patch.dict(os.environ, {"GH_CONFIG_DIR": str(home), "PATH": str(home)}):  # no forge client
                    out = run_fresh(body, home=home.parent, **env)
                if worker:
                    self.assertEqual((out["tools"], out["prompt"], _cards()), (WORKER_TOOLS, 0, []))
                    self.assertEqual([out[k]["error"] for k in ("start", "land")],
                                     ["Unknown tool: factonio_start", "Unknown tool: factonio_land_change"])
                    self.assertIn("refused in the factonio worker profile", out["gate"][0])
                    self.assertEqual(ledger.histories(tuple(ledger.TYPES)), before)
                else:
                    self.assertNotIn("factonio_record_retry_decision", out["tools"])
                    self.assertEqual((len(out["tools"]), out["start"]["ok"], len(_cards())), (23, True, 1), out)
                    self.assertEqual(out["gate"], [], "an auto policy is not vetoed for the owner")

    def test_authority_completion_vetoes_apply_in_order(self) -> None:
        with isolated_hermes_home(stores=True) as home:
            _register(home)
            card = _call("factonio_start", repo="acme/svc", request="Move it.")["task_id"]
            _install(home)
            out = run_fresh(_DISCOVER + '''
out["leak"] = gate(m, "kanban_complete", {"summary": "see hold" + "out/s1.md"}, "c1")
out["clean"] = gate(m, "kanban_complete", {"summary": "done"}, "c2")
del os.environ["HERMES_KANBAN_TASK"]
out["owner"] = gate(m, "kanban_complete", {"summary": "done"}, "c3")
''', home=home.parent, HERMES_KANBAN_TASK=card)
        self.assertEqual([len(out[k]) for k in ("leak", "clean", "owner")], [1, 1, 0], out)
        self.assertIn("restricted verification-scenario terms", out["leak"][0])
        self.assertNotIn("spec.md", out["leak"][0])
        self.assertNotIn("definition.json", out["leak"][0])
        self.assertIn("definition.json", out["clean"][0], "the Define handoff is checked once the barrier passes")


# The approval of a landing in a fresh interactive process: the host's own dispatch, gate and hook order, with only the
# person's answer and the forge's replies supplied.
_CONSENT = '''
from approval import gate as approvals
from hermes_cli.plugins import resolve_pre_tool_block
import subprocess
replies, merges, answers, prompts, calls = json.loads(os.environ["PIN_REPLIES"]), [], [], [], iter(range(1000))
def gh(args, **kw):
    kind = " ".join(args[:2])
    merges.extend([args[2:]] if kind == "pr merge" else [])
    return subprocess.CompletedProcess(["gh"], 0, replies[kind], "")
def prompt(*a, **kw):
    prompts.append(1)
    return answers.pop(0)
importlib.import_module(NS + ".repos")._run_gh = gh
importlib.import_module(NS + ".config.config")._ancestor_environs = lambda *a, **kw: []  # whoever runs this suite
approvals.prompt_dangerous_approval = prompt
args = {"repo": "acme/sample", "change_id": 21, "expected_head_sha": "a" * 40}
def ask(answer=None, **change):
    """``[blocked, prompts shown]`` of the host's pre-tool decision."""
    answers[:], shown = [answer], len(prompts)
    blocked = resolve_pre_tool_block("factonio_land_change", {**args, **change}, tool_call_id=f"c{next(calls)}")
    return [blocked is not None, len(prompts) - shown]
def answer(option):
    decisions = importlib.import_module(NS + ".orchestrator.decisions")
    offer = dispatch("factonio_land_change", args)
    assert "question_id" in offer, offer
    q = decisions.read_question(offer["question_id"])
    result = decisions.decide(q["workstream"], q["id"], option, "", q["digest"], decisions.Caller("desktop", False, (), True))
    return [bool(result["decision_id"]), len(merges)]
def land(**change):
    """``[ok, merges run]`` of a direct dispatch."""
    before = len(merges)
    return [dispatch("factonio_land_change", {**args, **change})["ok"], len(merges) - before]
@contextlib.contextmanager
def env(**values):
    with mock.patch.dict(os.environ, values):
        yield
'''


class TestAuthorityConsent(unittest.TestCase):
    def consent(self, body: str, *, config: str = "approvals:\n  mode: manual\n", **env: str) -> dict[str, Any]:
        forge = ask_suite.FakeGh()
        replies = {" ".join(call): forge(call).stdout for call in (["api", "graphql"], ["pr", "merge"], ["pr", "view"])}
        with isolated_hermes_home(stores=True) as home:
            ask_suite._register(home, checkout=False)
            from tests._repo_fixtures import seed_review
            seed_review("t-consent", {"code": "t_c", "behavior": "t_v"}, repository=ask_suite.REPO, change=21,
                        head=ask_suite.SHA, verdicts={"code": "pass", "behavior": "pass"})
            _install(home, config=config)
            return run_fresh(_DISCOVER + _CONSENT + body, home=home.parent, PIN_REPLIES=json.dumps(replies),
                             **{"HERMES_INTERACTIVE": "1", **env})

    def test_authority_one_human_answer_lands_one_exact_target_once(self) -> None:
        out = self.consent('''
out["unasked"] = land()
out["retargeted"] = [land(change_id=22), land(expected_head_sha="b" * 40), land(method="rebase")]
out["always"] = [ask("always"), land()]
out["landed"] = answer("land")
out["replayed"] = land(); out["asked_again"] = ask("deny")
''')
        self.assertEqual(out, {
            "unasked": [False, 0], "retargeted": [[False, 0]] * 3,
            "landed": [True, 1], "replayed": [True, 0], "asked_again": [False, 0],
            "always": [[False, 0], [False, 0]]})
        denied = self.consent('out["denied"] = [answer("not_now"), land()]')
        self.assertEqual(denied, {"denied": [[True, 0], [False, 0]]})

    def test_authority_a_chat_destination_is_no_consent_without_readable_approvals(self) -> None:
        out = self.consent('''
import hermes_cli.config as host
with env(HERMES_SESSION_PLATFORM="telegram", HERMES_SESSION_CHAT_ID="c1", HERMES_SESSION_KEY="k"):
    out["chat"] = [ask("once"), land()]
    with mock.patch.object(host, "load_config_readonly", side_effect=OSError("unreadable")):
        out["unreadable"] = [ask("once"), land()]
    with mock.patch.dict(sys.modules, {"hermes_cli.config": None}):
        out["no_reader"] = [ask("once"), land()]
out["readable"] = [ask("once"), land()]
''')
        expected = dict.fromkeys(("chat", "unreadable", "readable"), [[False, 0], [False, 0]])
        self.assertEqual(out, {**expected, "no_reader": [[True, 0], [False, 0]]})

    def test_authority_only_an_attended_turn_may_be_asked(self) -> None:
        out = self.consent('''
def attempt(**values):
    with env(**values):
        return [ask("once"), land()]
out["attended"] = attempt()
out["refused"] = [attempt(HERMES_CRON_SESSION="1"), attempt(HERMES_SINGLE_QUERY_SESSION="1"),
                  attempt(HERMES_SESSION_PLATFORM="webhook"), attempt(HERMES_YOLO_MODE="1"),
                  attempt(HERMES_INTERACTIVE=""), attempt(HERMES_KANBAN_TASK="t_w"), attempt(HERMES_PROFILE="factonio")]
from gateway import session_context, session_finite
with mock.patch.object(session_context, "get_session_env", side_effect=RuntimeError("host")):
    out["unknown_session"] = attempt()
with mock.patch.object(session_finite, "finite_turn_required", return_value=True):
    out["finite"] = attempt()
from tools import approval_context
with env(HERMES_INTERACTIVE=""):
    for n, probe in enumerate(("is_local_interactive_session", "is_viewer_turn_with_approver")):
        for known in ({"return_value": True}, {"side_effect": RuntimeError("host")}):
            with mock.patch.object(approval_context, probe, **known):
                out.setdefault(probe, []).append(attempt())
''')
        pending, blocked = [[False, 0], [False, 0]], [[True, 0], [False, 0]]
        self.assertEqual(out, {"attended": pending, "refused": [pending] * 5 + [blocked] * 2,
                               "unknown_session": pending, "finite": pending,
                               "is_local_interactive_session": [pending, pending],
                               "is_viewer_turn_with_approver": [pending, pending]})

    def test_authority_approval_mode_defaults_to_asking_and_never_guesses(self) -> None:
        asked = refused = [[False, 0], [False, 0]]  # no host mode answers the ledger question
        cases = {"": asked, "approvals: {}\n": asked, "approvals:\n  mode: off\n": refused, "approvals:\n  mode: bogus\n": refused,
                 "approvals: later\n": refused, "approvals:\n  mode: manual\n": asked}
        out = self.consent(f'''
config = os.path.join(os.environ["HERMES_HOME"], "config.yaml")
for text in {list(cases)!r}:
    with open(config, "w", encoding="utf-8") as fh:
        fh.write({BEHAVIOR_PLUGIN_CONFIG!r} + text)
    out[text] = [ask("once"), land()]
''')
        self.assertEqual(out, cases)


if __name__ == "__main__":
    unittest.main()
