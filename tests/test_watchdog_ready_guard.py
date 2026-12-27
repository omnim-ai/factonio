"""Ready Cards held for ``active_pr``: the registered dispatch observer, the one keyed request and the status finding.

Every case runs offline on disposable on-disk boards: Hermes's own dispatcher refuses the Card (starting a worker fails the
test), its real hook delivery calls the callback `register()` installs, and requests leave through the real
``PluginContext.inject_message``. Only its transport is a recorder, or in one case Hermes's own TUI queue; neither shows
that anybody read a request. One clock drives Hermes and Factonio. Each group prints what it observed.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import unittest
from collections.abc import Callable
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.metrics import ready_guard as rules  # noqa: E402

WS, OTHER = "acme-api-i9", "acme-web-i4"
DRIVER = "ses_driver_a"
PR_COMMENT = "Opened https://github.com/acme/api/pull/7 from /home/worker/private-path"
CONFIG = "plugins:\n  entries:\n    factonio:\n      allow_gateway_injection: true\n"
START = 1_800_000_000
EVENT_SQL = "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, ?, ?, ?)"
ORDINARY = frozenset({"kind", "reason", "run_id", "key"})


def show(group: str, **seen: Any) -> None:
    print(f"\n[{group}] {json.dumps(seen, sort_keys=True)}", flush=True)


class Rig:
    """One isolated Hermes home with Factonio's watchdog registered on a real plugin manager."""

    def __init__(self, stack: contextlib.ExitStack) -> None:
        self.home = stack.enter_context(isolated_hermes_home(stores=True))
        (self.home / "config.yaml").write_text(CONFIG, encoding="utf-8")
        self.now = float(START)
        self.requests: list[dict[str, Any]] = []
        self.answer: Any = True
        stack.enter_context(mock.patch("time.time", lambda: self.now))
        stack.enter_context(mock.patch("hermes_cli.kanban_db_dispatch._profile_exists_fn", return_value=None))
        self.restart(stack)
        self.start(WS)

    def restart(self, stack: contextlib.ExitStack) -> None:
        """A new gateway process as far as Factonio can tell: another manager, context and empty in-memory state."""
        from hermes_cli.plugins import PluginContext, PluginManager, PluginManifest

        import factonio

        self.manager = PluginManager()
        self.ctx = PluginContext(PluginManifest(name="factonio", key="factonio"), self.manager)
        self.manager.set_gateway_message_injector(self, self._transport)
        factonio._register_watchdog(self.ctx)
        for name in ("has_hook", "invoke_hook"):
            stack.enter_context(mock.patch(f"hermes_cli.plugins.{name}", getattr(self.manager, name)))

    def _transport(self, **target: Any) -> Any:
        self.requests.append({"at": int(self.now), "key": target["session_key"], "text": target["content"]})
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer

    # -- the board, by public Hermes operations -------------------------------------------------------------------------

    def path(self, board: str = "default") -> Path:
        from hermes_cli.kanban_db import kanban_db_path

        return Path(kanban_db_path(board=board))

    def kb(self, name: str, *args: Any, board: str = "default", **kw: Any) -> Any:
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(board=board) as conn:
            return getattr(kanban_db, name)(conn, *args, **kw)

    def sql(self, statement: str, *values: Any, board: str = "default") -> None:
        with contextlib.closing(sqlite3.connect(self.path(board))) as conn, conn:
            conn.execute(statement, values)

    def start(self, workstream: str, board: str = "default") -> None:
        from factonio import trail

        trail.record_transition("start_workstream", workstream=workstream, phase="build", why="seed", result="spawned",
                                evidence={"board": os.path.realpath(self.path(board))})

    def card(self, route: str = "keyed", *, skill: str = "factonio:build", workstream: str = WS, board: str = "default",
             driver: str = DRIVER, pr: bool = True) -> str:
        """A Ready Card created from a chat session of the given kind through Factonio's own reporter."""
        from gateway.session_context import clear_session_vars, set_session_vars
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.orchestrator.common import card_reporter

        # What `tui_gateway.server._set_session_context` and the gateway's session authority bind for a turn.
        bound = {"keyed": {"session_key": driver, "session_id": driver},
                 "local": {"platform": "local", "chat_id": f"local-{driver}", "session_key": f"agent:main:local:dm:local-{driver}"},
                 "none": {}}[route]
        tokens = set_session_vars(**bound)
        try:
            with connect_closing(board=board) as conn:
                session, subscribe = card_reporter(conn, None, None)
                card = str(kanban_db.create_task(conn, title="[card] private title", assignee="factonio", tenant=workstream,
                                                 skills=[skill], session_id=session))
                subscribe(card)
        finally:
            clear_session_vars(tokens)
        if pr:
            self.kb("add_comment", card, "worker", PR_COMMENT, board=board)
        return card

    def build_that_lost_its_worker(self, route: str = "keyed") -> str:
        card = self.card(route, pr=False)
        assert self.kb("claim_task", card) is not None
        self.kb("add_comment", card, "worker", PR_COMMENT)
        self.reopen(card)
        return card

    def subscription(self, name: str, card: str, chat: str, **kw: Any) -> None:
        """What ``hermes kanban notify-subscribe`` and ``notify-unsubscribe`` do for a TUI session."""
        from hermes_cli import kanban_db_notify
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(board="default") as conn:
            getattr(kanban_db_notify, name)(conn, task_id=card, platform="tui", chat_id=chat, **kw)

    def reopen(self, card: str, kind: str = "needs_input") -> None:
        assert self.kb("block_task", card, reason="waiting", kind=kind)
        assert self.kb("unblock_task", card)

    def events(self, card: str, board: str = "default") -> list[str]:
        return [e.kind for e in self.kb("list_events", card, board=board)]

    def event(self, card: str, kind: str, payload: Optional[str], count: int = 1, at: Optional[float] = None) -> None:
        with contextlib.closing(sqlite3.connect(self.path())) as conn, conn:
            conn.executemany(EVENT_SQL, [(card, kind, payload, int(self.now if at is None else at))] * count)

    def comments(self, card: str, count: int = 513) -> None:
        for _ in range(count):
            self.kb("add_comment", card, "worker", "incidental")

    def drag(self, card: str, *statuses: str) -> None:
        """The dashboard's own moves, for which Hermes fires no hook."""
        from hermes_cli.kanban_db_connect import connect_closing
        from plugins.kanban.dashboard import plugin_api

        with connect_closing(board="default") as conn:
            for status in statuses:
                assert plugin_api._set_status_direct(conn, card, status)

    # -- ticks and the public status --------------------------------------------------------------------------------------

    def tick(self, seconds: float = 60, board: str = "default", **kw: Any) -> Any:
        """One real `dispatch_once`, ``seconds`` later."""
        from hermes_cli.kanban_db_connect import connect_closing
        from hermes_cli.kanban_db_dispatch import dispatch_once

        self.now += seconds
        with connect_closing(board=board) as conn:
            return dispatch_once(conn, board=board, spawn_fn=mock.Mock(side_effect=AssertionError("no worker may start")), **kw)

    def observe(self, *cards: str, board: Optional[str] = "default", reason: Any = "active_pr", dry_run: bool = False) -> None:
        """A tick's hook delivered (again, or late) without a dispatch."""
        result = SimpleNamespace(respawn_guarded=[(c, reason) for c in cards], skipped_locked=False)
        self.manager.invoke_hook("on_kanban_dispatch_tick", board=board, profile_name="default", dry_run=dry_run,
                                 outcome="ok", result=result)

    def status(self, card: str, workstream: Optional[str] = WS) -> Optional[dict[str, Any]]:
        """The Card's finding, the same from ``factonio status --json``, its text marker and ``factonio_status``; of every
        Workstream when ``workstream`` is ``None``."""
        from factonio.entrypoints.agent_tools_workflow import tool_status
        from factonio.entrypoints.commands_workstreams import handle_status

        out = {}
        for as_json in (True, False):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                handle_status(SimpleNamespace(workstream=workstream), as_json, PLUGIN_ROOT)
            out[as_json] = buf.getvalue()
        found = {c["id"]: c["watchdog_finding"] for c in json.loads(out[True])["cards"]}[card]
        line = next(ln for ln in out[False].splitlines() if ln.strip().startswith(card))
        assert ("[watchdog: ready_active_pr]" in line) == (found is not None and found["kind"] == rules.KIND), line
        assert found == {c["id"]: c["watchdog_finding"] for c in tool_status({"workstream": workstream} if workstream else {})["cards"]}[card]
        return found

    def seen(self, card: str, workstream: str = WS) -> list[Optional[str]]:
        """What status says of the Card's request with its Workstream named, then without."""
        return [found and found["notification"] for found in (self.status(card, workstream), self.status(card, None))]

    def notice(self, card: str, workstream: str = WS) -> Optional[str]:
        found = self.status(card, workstream)
        return None if found is None else found["notification"]


class Meter:
    """The SQLite work of every connection opened while it is on: steps, rows, characters returned and statements."""

    def __init__(self, stack: contextlib.ExitStack) -> None:
        self.on = False
        self.reset()
        meter, connect = self, sqlite3.connect

        class Cursor(sqlite3.Cursor):
            def _count(self, rows: list[Any]) -> list[Any]:
                meter.rows += len(rows)
                meter.chars += sum(len(v) for row in rows for v in tuple(row) if isinstance(v, (str, bytes)))
                return rows

            def fetchall(self) -> list[Any]:
                return self._count(super().fetchall())

            def fetchone(self) -> Any:
                row = super().fetchone()
                self._count([] if row is None else [row])
                return row

            def __next__(self) -> Any:
                return self._count([super().__next__()])[0]

        class Connection(sqlite3.Connection):
            def execute(self, *args: Any) -> Any:
                return self.cursor(Cursor).execute(*args)

        def counted(path: Any, *args: Any, **kw: Any) -> Any:
            if not self.on:
                return connect(path, *args, **kw)
            conn = connect(path, *args, factory=Connection, **kw)
            conn.set_progress_handler(self._step, 1)
            conn.set_trace_callback(lambda sql: self.statements.append((str(path), sql)))
            return conn

        stack.enter_context(mock.patch("sqlite3.connect", counted))

    def _step(self) -> None:
        self.steps += 1

    def reset(self) -> None:
        self.steps, self.rows, self.chars = 0, 0, 0
        self.statements: list[tuple[str, str]] = []

    def around(self, stack: contextlib.ExitStack, module: Any, name: str) -> None:
        """Count while ``module.name`` runs, whoever calls it."""
        real = getattr(module, name)

        def run(*args: Any, **kw: Any) -> Any:
            was, self.on = self.on, True
            try:
                return real(*args, **kw)
            finally:
                self.on = was
        stack.enter_context(mock.patch.object(module, name, run))

    def cost(self, run: Callable[[], Any]) -> dict[str, int]:
        self.reset()
        run()
        return {"steps": self.steps, "rows": self.rows, "chars": self.chars}

    def plans(self) -> dict[str, list[str]]:
        """The plan of each distinct read of the last `cost`, by the tables it names."""
        out = {}
        for path, sql in self.statements:
            if sql.startswith("SELECT") and "sqlite_master" not in sql:
                with contextlib.closing(sqlite3.connect(path, uri=path.startswith("file:"))) as conn:
                    out[re.sub(r"'(?:[^']|'')*'|\b\d{4,}\b", "?", sql)] = [r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}")]
        return out


def dump(path: Path) -> list[str]:
    with contextlib.closing(sqlite3.connect(path)) as conn:
        return list(conn.iterdump())


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.rig = Rig(self.stack)

    def none_held(self, card: str, why: str) -> None:
        self.assertIsNone(self.rig.status(card), why)


class ReadyGuardHistory(_Case):
    def _long_refusal(self, card: str, ticks: int) -> dict[str, Any]:
        rig = self.rig
        first, keys = None, set()
        for n in range(ticks):
            result = rig.tick()
            self.assertEqual((result.respawn_guarded, result.spawned), ([(card, "active_pr")], []))
            first = first or int(rig.now)
            if n in (0, 1, ticks // 2, ticks - 1):
                keys.add(rig.status(card)["key"])
        self.assertEqual(rig.events(card).count("respawn_guarded"), ticks)
        self.assertEqual([r["at"] for r in rig.requests], [first], "asked on the first refusing tick, then never again")
        self.assertEqual(len(keys), 1)
        return {"refusals": ticks, "first_refusal": first, "requests": len(rig.requests), "asked_at": rig.requests[0]["at"],
                "text": rig.requests[0]["text"], "status": rig.status(card)}

    def test_403_refusals_of_a_build_that_was_blocked_and_unblocked(self):
        card = self.rig.build_that_lost_its_worker()
        show("history", case="build", **self._long_refusal(card, 403))

    def test_401_refusals_of_an_assessment(self):
        card = self.rig.card(skill="factonio:assess")
        show("history", case="assessment", **self._long_refusal(card, 401))

    def test_the_shared_scan_throttle_and_other_boards_do_not_delay_it(self):
        from hermes_cli.kanban_db import create_board

        rig = self.rig
        create_board("busy")
        rig.start(OTHER, "busy")
        noisy = [rig.card(workstream=OTHER, board="busy", driver="ses_busy") for _ in range(3)]
        rig.tick(board="busy")  # takes the watchdog's shared scan slot
        card = rig.card()
        rig.tick(1)
        asked = [r for r in rig.requests if r["key"] == DRIVER]
        self.assertEqual([r["at"] for r in asked], [int(rig.now)])
        self.assertEqual(len(rig.requests), len(noisy) + 1)
        self.assertEqual(rig.notice(card), "accepted")

    def test_a_missed_first_tick_is_caught_from_fresh_evidence(self):
        rig, card = self.rig, self.rig.card()
        with mock.patch.object(rig.manager, "_hooks", {}):  # the observer is away for one refusal
            rig.tick()
        first = rig.now
        self.assertEqual((rig.notice(card), rig.requests), ("not_attempted", []))
        rig.tick()
        self.assertLessEqual(rig.requests[0]["at"] - first, 300)
        self.assertEqual(len(rig.requests), 1)

    def test_ordinary_waits_links_and_predictions_are_no_refusal(self):
        rig, linked = self.rig, self.rig.card()
        self.none_held(linked, "a link alone")
        predicted = rig.tick(dry_run=True)
        self.assertEqual(predicted.respawn_guarded, [(linked, "active_pr")])
        self.none_held(linked, "a dry run")
        rig.observe(linked)
        self.none_held(linked, "a tick's report without the board's event")
        for reason in ("recent_success", "blocker_auth", "rate_limit_cooldown"):
            rig.now += 1
            rig.sql("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'respawn_guarded', ?, ?)",
                    linked, json.dumps({"reason": reason}), int(rig.now))
            rig.observe(linked)
            self.none_held(linked, reason)
        self.assertEqual(rig.requests, [])
        self.assertFalse((rig.home / "plugin-data/factonio/ready_notices.db").exists() and dump(
            rig.home / "plugin-data/factonio/ready_notices.db")[-1].startswith("INSERT"))

    def test_a_refusal_counts_for_300_seconds_and_nothing_older_is_revived(self):
        rig, card = self.rig, self.rig.card()
        rig.tick()
        seen = {}
        for age in (0, 300, 301):
            rig.now = START + 60 + age
            seen[age] = rig.notice(card)
        self.assertEqual(seen, {0: "accepted", 300: "accepted", 301: None})
        show("history", case="freshness", status_by_age=seen)
        rig.now = START + 59
        self.none_held(card, "a refusal from the future is not evidence")
        for payload in ("not json", '{"reason": ["active_pr"]}', None, '["active_pr"]', '{"reason": "recent_success"}'):
            rig.now = START + 100
            rig.sql("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'respawn_guarded', ?, ?)",
                    card, payload, START + 100)
            self.none_held(card, f"never behind the governing {payload!r}")
        self.assertEqual(len(rig.requests), 1)

    def test_neutral_traffic_keeps_a_current_refusal_its_key_and_its_one_request(self):
        rig, seen = self.rig, {}
        for route in ("keyed", "local"):
            with self.subTest(route):
                card, rig.requests = rig.card(route), []
                rig.tick()
                before, asked = rig.status(card), len(rig.requests)
                rig.comments(card)
                rig.kb("add_attachment", card, filename="log.txt", stored_path="/x/log.txt")
                for kind in sorted(rules.NEUTRAL):
                    rig.event(card, kind, "{}", 200)
                rig.observe(card)
                self.assertEqual(rig.status(card), before)
                rig.restart(self.stack)
                rig.observe(card)
                self.assertEqual((rig.status(card), len(rig.requests)), (before, asked))
                rig.now += 300
                self.assertEqual(rig.status(card), before)
                rig.now += 1
                self.none_held(card, "expired, whatever was said since")
                rig.event(card, "commented", "{}", rules.MAX_EVENTS + 1)
                rig.now += 301
                rig.tick()  # a new refusal, with more before its window than is read: the same episode, never asked again
                after = rig.status(card)
                self.assertEqual((after["key"], after["notification"], len(rig.requests)),
                                 (before["key"], "unknown" if asked else "unroutable", asked))
                self.assertEqual("duplicate" in after["reason"], bool(asked), "only where a request was made")
                self.assertFalse("PM review" in before["reason"])
                self.assertEqual("PM review" in after["reason"], bool(asked))
                seen[route] = {"before": before["notification"], "requests": asked}
                rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        self.assertEqual(seen, {"keyed": {"before": "accepted", "requests": 1}, "local": {"before": "unroutable", "requests": 0}})
        show("history", case="513 comments, an attachment and 1000 neutral events", **seen)

    def test_neutral_traffic_never_hides_what_superseded_the_refusal(self):
        rig, seen = self.rig, {}

        def reassigned(card: str) -> None:
            assert rig.kb("assign_task", card, "someone") and rig.kb("assign_task", card, "factonio")

        changes: dict[str, tuple[Callable[[str], Any], bool]] = {  # the change, and whether it leaves Ready provably
            "reassigned": (reassigned, False), "dragged": (lambda c: rig.drag(c, "triage", "ready"), True),
            "claimed": (lambda c: (rig.kb("claim_task", c), rig.reopen(c, "transient")), True),
            "another guard": (lambda c: rig.event(c, "respawn_guarded", '{"reason": "recent_success"}'), False),
            "malformed refusal": (lambda c: rig.event(c, "respawn_guarded", "not json"), False),
            "malformed status": (lambda c: rig.event(c, "status", '{"status": "todo"'), False)}
        for name, (change, leaves) in changes.items():
            for count in (20, 513):
                with self.subTest(name, comments=count):
                    card, other = rig.card(), rig.card(pr=False)
                    rig.sql("UPDATE tasks SET status = 'todo' WHERE id = ?", other)  # the tick starts no worker for it
                    rig.requests = []
                    rig.tick()
                    before = rig.status(card)
                    rig.sql("UPDATE tasks SET status = 'ready' WHERE id = ?", other)
                    rig.event(card, "commented", "{}", count)
                    change(other)
                    rig.event(card, "commented", "{}", count)
                    self.assertEqual(rig.status(card), before, "the same change of another Card")
                    change(card)
                    rig.event(card, "commented", "{}", count)
                    self.none_held(card, "superseded")
                    rig.observe(card)
                    self.assertEqual(len(rig.requests), 1)
                    rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", other)
                    rig.kb("add_comment", card, "worker", PR_COMMENT)  # Hermes forgets the old one after a reassignment
                    rig.tick()
                    after = rig.status(card)
                    self.assertEqual((after["key"] != before["key"], len(rig.requests)), (leaves, 1 + leaves))
                    seen[f"{name}, {count} comments"] = {"requests": len(rig.requests), "after": after["notification"]}
                    rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("history", case="superseded among neutral events", **seen)

    def test_the_search_behind_neutral_traffic_never_passes_unusable_evidence(self):
        rig, card = self.rig, self.rig.card()
        rig.tick()
        rig.event(card, "commented", "{}", 513)
        self.assertEqual(rig.notice(card), "accepted")
        rig.event(card, "assigned", None, at=rig.now - 1)  # written later, stamped earlier: the clock stepped back
        rig.event(card, "commented", "{}", 513)
        self.none_held(card, "the later event governs")
        rig.tick()
        self.assertIsNotNone(rig.status(card))
        rig.event(card, "commented", "{}", 513)
        rig.event(card, "assigned", None, at=rig.now + 50)
        rig.event(card, "commented", "{}", 513, at=rig.now + 60)
        self.none_held(card, "a deciding event may hide behind neutral ones from the future")

    def test_what_was_written_later_governs_whatever_time_it_carries(self):
        def seen(kind: str, at: Any, guard_at: Any = START) -> bool:
            events = [rules.Event(2, kind, None, at), rules.Event(1, "respawn_guarded", '{"reason": "active_pr"}', guard_at)]
            return rules.look(events, 0, None, START + 0.9) is not None

        for at in (START - 301, START - 1, START, START + 50, "x", None):
            self.assertEqual((seen("assigned", at), seen("commented", at)), (False, True), at)
        self.assertEqual([seen("commented", START, at) for at in (START + 1, START - 300, START - 301, "x", float(START))],
                         [False, True, False, False, False], "the clock decides only whether the refusal is recent")

        rig, results = self.rig, {}
        for observed in (True, False):
            for stamp in (-1, -301, 50):
                for comments in (0, 513):
                    with self.subTest(observed=observed, stamp=stamp, comments=comments):
                        card, rig.requests = rig.card(), []
                        with contextlib.nullcontext() if observed else mock.patch.object(rig.manager, "_hooks", {}):
                            rig.tick()
                        self.assertEqual(rig.notice(card), "accepted" if observed else "not_attempted")
                        rig.now += stamp
                        self.assertTrue(rig.kb("assign_task", card, "someone") and rig.kb("assign_task", card, "factonio"))
                        rig.now -= stamp
                        rig.comments(card, comments)
                        found = rig.status(card)
                        rig.observe(card)
                        results[f"{observed}, {stamp}s, {comments} comments"] = [found, len(rig.requests)]
                        self.assertEqual((found, len(rig.requests)), (None, int(observed)), "superseded")
                        rig.now += 100
                        rig.kb("add_comment", card, "worker", PR_COMMENT)  # Hermes forgets the one before a reassignment
                        rig.tick(0)
                        self.assertEqual(len(rig.requests), 1, "a new refusal is asked about unless its episode was")
                        self.assertIsNotNone(rig.status(card))
                        rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("history", case="reassigned away and back with the clock off", seen_by_observed_stamp_comments=results)

    def test_a_refusal_that_may_be_superseded_unread_is_not_shown_as_current(self):
        """The clock stepped back after the refusal, so what was written then lies outside the window and may be cut off."""
        rig, seen = self.rig, {}
        for observed in (False, True):
            for name, stamp, reassigned, comments, current in (
                    ("superseded, unread", -301, True, 513, False), ("nothing but comments, unread", -301, False, 513, False),
                    ("superseded, read", -301, True, 0, False), ("nothing but comments, read", -301, False, 100, True),
                    ("fresh, 513 comments", 0, False, 513, True)):
                with self.subTest(name, observed=observed):
                    card, rig.requests = rig.card(), []
                    with contextlib.nullcontext() if observed else mock.patch.object(rig.manager, "_hooks", {}):
                        rig.tick()
                    rig.now += stamp
                    if reassigned:
                        self.assertTrue(rig.kb("assign_task", card, "someone") and rig.kb("assign_task", card, "factonio"))
                    rig.kb("add_comment", card, "worker", PR_COMMENT)
                    rig.event(card, "commented", "{}", comments)
                    rig.now -= stamp
                    before = rig.notice(card)
                    self.assertEqual(before, ("accepted" if observed else "not_attempted") if current else None)
                    rig.observe(card)
                    sent = len(rig.requests)
                    self.assertEqual(sent, observed or current)
                    rig.kb("add_comment", card, "worker", PR_COMMENT)
                    rig.tick()
                    self.assertEqual(len(rig.requests), 1, "a new refusal is confirmed, and asked about unless one was")
                    seen[f"{name}, observed {observed}"] = [before, sent, rig.notice(card)]
                    rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("history", case="written after the refusal, stamped 301s before", notice_sent_notice_after_the_next=seen)

    def test_a_first_request_needs_no_history(self):
        """However much was said on the Card, nothing remembered of it means that nothing was asked."""
        rig, results = self.rig, {}

        def noisy_from_the_start(card: str, age: int = 0) -> None:
            rig.comments(card)
            rig.now += age
            rig.kb("add_comment", card, "worker", PR_COMMENT)
            rig.tick()

        def noisy_before_the_observation(card: str) -> None:
            rig.kb("add_comment", card, "worker", PR_COMMENT)
            with mock.patch.object(rig.manager, "_hooks", {}):
                rig.tick()
            rig.comments(card)
            self.assertEqual((rig.notice(card), rig.requests), ("not_attempted", []))
            rig.observe(card)

        def quiet(card: str) -> None:
            rig.kb("add_comment", card, "worker", PR_COMMENT)
            rig.tick()

        cases: dict[str, Callable[[str], None]] = {
            "quiet": quiet, "513 comments": noisy_from_the_start, "513 comments, 9000s old": lambda c: noisy_from_the_start(c, 9000),
            "513 comments before the observation": noisy_before_the_observation}
        for name, start in cases.items():
            for route, notice in (("keyed", "accepted"), ("local", "unroutable")):
                with self.subTest(name, route=route):
                    card, rig.requests = rig.card(route, pr=False), []
                    start(card)
                    first = rig.status(card)
                    self.assertEqual((first["notification"], len(rig.requests)), (notice, int(route == "keyed")))
                    rig.restart(self.stack)
                    for _ in range(5):
                        rig.tick()
                    after = rig.status(card)
                    results[f"{name}, {route}"] = [first["notification"], after["notification"], len(rig.requests)]
                    self.assertEqual(after["notification"], notice)
                    self.assertEqual((after["key"], len(rig.requests)), (first["key"], int(route == "keyed")))
                    rig.event(card, "commented", "{}", 513)  # a gap after it proves nothing, and neither does another subscriber
                    rig.now += 301
                    rig.sql("UPDATE kanban_notify_subs SET chat_id = 'ses_new' WHERE task_id = ?", card)
                    rig.sql("UPDATE tasks SET session_id = 'ses_new' WHERE id = ?", card)
                    rig.tick()
                    self.assertEqual((rig.notice(card), len(rig.requests)), ("unknown", 1) if route == "keyed" else ("unroutable", 0))
                    rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("history", case="first request, then restart and five ticks", seen=results)


class ReadyGuardRouting(_Case):
    def _subscribe(self, card: str, **sub: Any) -> None:
        from hermes_cli.kanban_db_connect import connect_closing
        from hermes_cli.kanban_db_notify import add_notify_sub

        with connect_closing(board="default") as conn:
            add_notify_sub(conn, task_id=card, **{"notifier_profile": "default", **sub})

    def test_which_subscription_shapes_get_a_request(self):
        """The five recorded Cards of #889 kept a ``local`` notify+wake subscription (four) or none (one)."""
        from hermes_cli.kanban_db_connect import connect_closing
        from hermes_cli.kanban_db_notify import list_notify_subs

        rig = self.rig
        cards = {"keyed": rig.card(), "none": rig.card("none"), "local": rig.card("local")}
        with connect_closing(board="default") as conn:
            kept = {name: [(s["platform"], s["delivery_mode"]) for s in list_notify_subs(conn, c)] for name, c in cards.items()}
        self.assertEqual(kept, {"keyed": [("tui", "notify")], "none": [], "local": [("local", "notify+wake")]})
        cards["keyed, and a viewer elsewhere"] = rig.card(driver="ses_b")
        self._subscribe(cards["keyed, and a viewer elsewhere"], platform="telegram", chat_id="555", chat_type="dm")
        cards["two TUI sessions"] = rig.card()
        self._subscribe(cards["two TUI sessions"], platform="tui", chat_id="ses_second")
        cards["local chat equal to the creator"] = rig.card("none")
        rig.sql("UPDATE tasks SET session_id = 'agent:main:local:dm:x' WHERE id = ?", cards["local chat equal to the creator"])
        self._subscribe(cards["local chat equal to the creator"], platform="local", chat_id="agent:main:local:dm:x")
        cards["another creator"] = rig.card()
        rig.sql("UPDATE tasks SET session_id = 'ses_else' WHERE id = ?", cards["another creator"])
        for name, change in {"another profile": "notifier_profile = 'other'", "threaded": "thread_id = '9'",
                             "messaging": "platform = 'telegram'"}.items():
            cards[name] = rig.card()
            rig.sql(f"UPDATE kanban_notify_subs SET {change} WHERE task_id = ?", cards[name])
        rig.tick()
        table = {name: {"recipients": [r["key"] for r in rig.requests if c in r["text"]], "status": rig.notice(c)}
                 for name, c in cards.items()}
        show("routing", shapes=table)
        sent = {"keyed": [DRIVER], "keyed, and a viewer elsewhere": ["ses_b"]}
        self.assertEqual(table, {name: {"recipients": sent.get(name, []), "status": "accepted" if name in sent else "unroutable"}
                                 for name in cards})
        self._subscribe(cards["none"], platform="tui", chat_id=DRIVER)
        rig.tick()
        self.assertEqual(len(rig.requests), len(sent), "a later subscriber starts no episode")

    def test_a_card_nobody_was_asked_about_is_asked_once_its_driver_is_unique(self):
        rig, seen = self.rig, {}

        def join(card: str, chat: str) -> None:
            rig.subscription("add_notify_sub", card, chat, notifier_profile="default")

        for name, before, after in (
                ("the viewer leaves", lambda c: join(c, "ses_viewer"), lambda c: rig.subscription("remove_notify_sub", c, "ses_viewer")),
                ("the driver subscribes again", lambda c: rig.subscription("remove_notify_sub", c, DRIVER), lambda c: join(c, DRIVER)),
                ("two sessions stay", lambda c: join(c, "ses_viewer"), lambda c: None)):
            with self.subTest(name):
                card, rig.requests = rig.card(), []
                before(card)
                rig.tick()
                old = rig.status(card)
                self.assertEqual((old["notification"], rig.requests), ("unroutable", []))
                after(card)
                self.assertEqual((rig.status(card), rig.requests), (old, []), "only a fresh refusal asks")
                sent = []
                for _ in range(3):
                    rig.tick()
                    sent.append([r["key"] for r in rig.requests])
                self.assertEqual(sent, [[] if name == "two sessions stay" else [DRIVER]] * 3)
                self.assertEqual(rig.status(card)["key"], old["key"], "a subscription starts no episode")
                seen[name] = [rig.notice(card), len(rig.requests)]
                rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("routing", case="unroutable, then", seen=seen)

    def test_the_supported_route_reaches_the_named_live_session_of_hermes(self):
        """The host's own TUI / Desktop prompt queue; an idle gateway slot beside it stays empty."""
        from tui_gateway import server

        rig = self.rig
        sessions = {f"ui-{key}": {"session_key": key, "history": [], "history_lock": threading.Lock(), "running": True,
                                  "agent": SimpleNamespace(), "transport": None, "last_active": 1.0}
                    for key in (DRIVER, "ses_sibling")}
        self.stack.enter_context(mock.patch.object(server, "_sessions", sessions))
        server.install_tui_message_injector(rig.manager)
        self.stack.callback(server.clear_tui_message_injector, rig.manager)
        self.stack.enter_context(mock.patch.object(server, "_current_profile_name", return_value="default"))
        card = rig.card()
        rig.tick()
        queued = {key: (sessions[f"ui-{key}"].get("queued_prompt") or {}).get("text") for key in (DRIVER, "ses_sibling")}
        self.assertIn(card, queued[DRIVER])
        self.assertEqual((queued["ses_sibling"], rig.requests), (None, []))
        self.assertEqual(rig.notice(card), "accepted")
        show("routing", case="live TUI queue", queued={"driver": queued[DRIVER], "sibling": queued["ses_sibling"]})

    def test_the_hosts_answer_is_reported_without_overclaiming_and_never_retried(self):
        rig, seen = self.rig, {}
        for name, answer in {"True": True, "False": False, "None": None, "1": 1, "error": RuntimeError("secret detail")}.items():
            rig.answer, rig.requests = answer, []
            card = rig.card()
            with mock.patch("hermes_cli.plugins_context.PluginContext.inject_message", autospec=True,
                            side_effect=lambda _ctx, text, role, session_key: rig._transport(content=text, session_key=session_key)):
                for _ in range(3):
                    rig.tick()
            found = rig.status(card)
            seen[name] = found["notification"]
            self.assertEqual(len([r for r in rig.requests if card in r["text"]]), 1, name)
            self.assertIn("PM: recheck", found["reason"])
            self.assertNotIn("secret", json.dumps(found))
        self.assertEqual(seen, {"True": "accepted", "False": "refused", "None": "unknown", "1": "unknown", "error": "unknown"})
        show("routing", answers=seen)

    def test_a_host_that_ignores_the_key_or_may_not_inject_gets_no_message(self):
        rig, repl = self.rig, SimpleNamespace(_agent_running=False, _pending_input=mock.Mock(), _interrupt_queue=mock.Mock())
        rig.manager._cli_ref = repl
        card = rig.card()
        rig.tick()
        self.assertEqual((rig.notice(card), repl._pending_input.mock_calls, rig.requests), ("unroutable", [], []))
        rig.manager._cli_ref = None
        (rig.home / "config.yaml").write_text("{}\n", encoding="utf-8")
        denied = rig.card()
        rig.tick()
        self.assertEqual((rig.notice(denied), rig.requests), ("refused", []))


class ReadyGuardLifecycle(_Case):
    def test_overlapping_observers_ask_once(self):
        rig, card = self.rig, self.rig.card()
        with mock.patch.object(rig.manager, "_hooks", {}):
            rig.tick()
        barrier = threading.Barrier(6)

        def run() -> None:
            from factonio.orchestrator.panel import governing_scope
            from factonio.orchestrator import ready_guard

            barrier.wait()
            ready_guard.observe(rig.ctx, SimpleNamespace(respawn_guarded=[(card, "active_pr")]), board="default",
                                dry_run=False, scope_of=lambda ws: governing_scope(ws, "default"))
        threads = [threading.Thread(target=run) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual((len(rig.requests), rig.notice(card)), (1, "accepted"))
        show("lifecycle", case="6 overlapping observers", requests=len(rig.requests))

    def test_a_crash_between_reservation_and_answer_reads_unknown_in_another_process(self):
        rig, card = self.rig, self.rig.card()
        with mock.patch("factonio.config.ready_notices.settle", side_effect=OSError("crash")):
            rig.tick()
        before = rig.status(card)
        self.assertEqual((len(rig.requests), before["notification"]), (1, "unknown"))
        rig.restart(self.stack)
        for _ in range(3):
            rig.tick()
        code = ("import json, sys, time\ntime.time = lambda: float(sys.argv[1])\n"
                "from factonio.orchestrator import workstream_status\n"
                "print(json.dumps([c['watchdog_finding'] for c in workstream_status(workstream=sys.argv[2])['cards']]))")
        done = subprocess.run([sys.executable, "-c", code, str(rig.now), WS], capture_output=True, text=True, timeout=120,
                              env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((json.loads(done.stdout), len(rig.requests)), ([before], 1))
        show("lifecycle", case="crash, restart, other process", requests=len(rig.requests), status=before)

    def test_every_proven_exit_starts_one_new_episode(self):
        rig, card = self.rig, self.rig.build_that_lost_its_worker()
        rig.tick()
        keys = [rig.status(card)["key"]]

        def claimed() -> None:
            self.assertIsNotNone(rig.kb("claim_task", card))
            rig.observe(card)
            self.none_held(card, "claimed")
            rig.reopen(card, "transient")

        # The second one comes and goes between two ticks of the same second, without a run.
        for leave, seconds in ((claimed, 60), (lambda: rig.reopen(card, "capability"), 0)):
            leave()
            rig.observe(card)
            self.none_held(card, "an earlier refusal never counts for the new episode")
            rig.tick(seconds)
            rig.tick()
            keys.append(rig.status(card)["key"])
            self.assertEqual((len(rig.requests), rig.notice(card)), (len(keys), "accepted"))
        self.assertEqual(len(set(keys)), 3)
        show("lifecycle", case="recurrence", keys=keys, requests=[r["at"] for r in rig.requests])

    def test_silence_comments_reassignment_and_another_guard_start_none(self):
        rig, card = self.rig, self.rig.card()
        rig.tick()
        key = rig.status(card)["key"]
        for _ in range(30):
            rig.kb("add_comment", card, "worker", "incidental")
        self.assertEqual(rig.status(card)["key"], key, "comments decide nothing")
        rig.now += 7200
        self.none_held(card, "stale")
        rig.tick()
        rig.sql("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'respawn_guarded', ?, ?)",
                card, '{"reason": "recent_success"}', int(rig.now))
        self.none_held(card, "another guard governs")
        rig.kb("assign_task", card, "factonio")
        rig.tick()
        self.assertEqual((rig.status(card)["key"], len(rig.requests)), (key, 1))

    def test_what_counts_as_an_exit_and_as_after_a_resume(self):
        def look(*kinds: tuple[str, Optional[str]], mark: Optional[rules.Mark] = None, unread: int = 0) -> rules.Look:
            events = [rules.Event(n, kind, payload, START) for n, (kind, payload) in enumerate(kinds, 1)]
            found = rules.look(events[::-1], unread, mark, START)
            assert found is not None
            return found

        guard = ("respawn_guarded", '{"reason": "active_pr"}')
        mark = rules.Mark(0, 1, "accepted")
        for payload, left in (('{"status": "todo"}', True), ('{"status": "ready"}', False), ("{}", False), (None, False),
                              ('{"status": "ready", "status": "todo"}', False), ('{"status": "todo"}'.ljust(257), False)):
            self.assertEqual(look(guard, ("status", payload), guard, mark=mark).due, left, payload)
        self.assertFalse(look(guard, ("a_future_kind", None), guard, mark=mark).due, "an unknown event proves no exit")
        for receipt, first in (("accepted", False), ("refused", False), ("reserved", False), ("review", False), ("withdrawn", True),
                               ("unroutable", True)):
            self.assertEqual(look(guard, guard, mark=mark._replace(receipt=receipt), unread=1)[3:], (True, first, False), receipt)
        self.assertTrue(look(guard, ("unblocked", None), guard, mark=mark, unread=1).first, "its start is among the events read")
        self.assertIsNone(rules.look([rules.Event(1, *guard, START)], 2, None, START), "what superseded it may be missing")
        # The refusal is event 1 at START. Only its place after the release counts, and never in the release's own second.
        for event, at, allowed in ((None, START - 1, False), (None, START, False), (0, START - 1, True), (0, START, False),
                                   (0, START + 1, True), (2, START - 1, False), (2, START, False), (2, START + 1, False)):
            self.assertEqual(rules.in_scope(look(guard), rules.Scope("open", (event, at))), allowed, (event, at))

    def test_only_a_status_event_naming_another_status_starts_one(self):
        from hermes_cli.kanban_constants import VALID_STATUSES

        rig, card = self.rig, self.rig.card()

        def note(payload: Any) -> None:
            rig.sql("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'status', ?, ?)",
                    card, payload, int(rig.now))

        rig.tick()
        key = rig.status(card)["key"]
        values = (False, True, 0, 1, None, "", " ", "bogus", "TODO", " todo", "ready", ["todo"], {"status": "todo"})
        for payload in (*(json.dumps({"status": v}) for v in values), "{}", None, "", "todo", '"todo"', '["todo"]',
                        '{"status": "todo"', b"\xff", json.dumps({"reason": "x" * 300, "status": "todo"})):
            with self.subTest(payload=payload):
                note(payload)
                rig.tick()
                self.assertEqual((rig.status(card)["key"], len(rig.requests)), (key, 1))
        unproven = len(rig.requests)
        keys = {key}
        for status in sorted(VALID_STATUSES - {"ready"}):  # controls: every other status of the host, and back
            for step in (status, "ready"):
                rig.sql("UPDATE tasks SET status = ? WHERE id = ?", step, card)
                note(json.dumps({"status": step, "requested_status": step}))
            rig.tick()
            rig.tick()
            keys.add(rig.status(card)["key"])
            self.assertEqual((len(keys), rig.notice(card)), (len(rig.requests), "accepted"), status)
        self.assertEqual(len(keys), len(VALID_STATUSES))
        show("lifecycle", case="status events", requests={"after unproven ones": unproven, "after every exit": len(rig.requests)})

    def test_a_late_answer_never_settles_a_newer_episode(self):
        from factonio.config import ready_notices as store

        rig, card, held = self.rig, self.rig.card(), []
        with mock.patch.object(store, "settle", side_effect=lambda *late: held.append(late)):
            rig.tick()
            rig.reopen(card)
            rig.tick()
        self.assertEqual(rig.notice(card), "unknown")
        store.settle(*held[0][:4], "refused")
        self.assertEqual(rig.notice(card), "unknown", "the first episode's answer")
        store.settle(*held[1])
        self.assertEqual(rig.notice(card), "accepted")

    def test_a_change_while_the_reservation_waits_stops_the_request_and_keeps_the_opportunity(self):
        """A reader of the store holds up the reservation's own COMMIT; the change lands in that wait."""
        from factonio.config import ready_notices as store
        from factonio.orchestrator import pause_actions

        rig, seen = self.rig, {}
        changes: dict[str, Callable[[str], Any]] = {
            "nothing": lambda c: None, "claimed": lambda c: rig.kb("claim_task", c), "completed": lambda c: rig.kb("complete_task", c, result="x"),
            "reassigned": lambda c: rig.kb("assign_task", c, "someone"), "expired": lambda c: setattr(rig, "now", rig.now + 301),
            "no route": lambda c: rig.sql("DELETE FROM kanban_notify_subs WHERE task_id = ?", c),
            "another route": lambda c: rig.sql("UPDATE kanban_notify_subs SET chat_id = 'ses_b' WHERE task_id = ?", c),
            "another episode": lambda c: (rig.reopen(c), rig.event(c, "respawn_guarded", '{"reason": "active_pr"}')),
            "paused": lambda c: pause_actions.pause_workstream(WS)}
        with store.writing():
            pass
        connect = sqlite3.connect
        for name, change in changes.items():
            with self.subTest(name), contextlib.closing(connect(store.notices_db_path())) as reader:
                card, rig.requests, waiting = rig.card(), [], threading.Event()
                with mock.patch.object(rig.manager, "_hooks", {}):
                    rig.tick()

                def traced(path: Any, *args: Any, waiting: threading.Event = waiting, reader: Any = reader, **kw: Any) -> Any:
                    def trace(sql: str) -> None:
                        if sql.startswith("INSERT OR REPLACE") and not waiting.is_set():
                            reader.execute("BEGIN")
                            reader.execute("SELECT * FROM notices").fetchall()
                        elif sql == "COMMIT" and reader.in_transaction:
                            waiting.set()
                    conn = connect(path, *args, **kw)
                    if "ready_notices.db" in str(path):
                        conn.set_trace_callback(trace)
                    return conn

                with contextlib.closing(connect(store.notices_db_path(), check_same_thread=False)) as reader, \
                        mock.patch("sqlite3.connect", partial(traced, reader=reader)):
                    tick = threading.Thread(target=rig.observe, args=(card,))
                    tick.start()
                    self.assertTrue(waiting.wait(10))
                    change(card)
                    self.assertEqual((tick.is_alive(), rig.requests), (True, []))
                    reader.execute("COMMIT")
                    tick.join(20)
                sent = len(rig.requests)
                self.assertEqual(sent, name == "nothing")
                if name in ("expired", "another episode"):  # never asked, so the next refusal still is
                    rig.tick()
                    rig.tick()
                    self.assertEqual((len(rig.requests), rig.notice(card)), (1, "accepted"))
                elif name in ("no route", "another route"):
                    rig.observe(card)
                    self.assertEqual((rig.requests, rig.notice(card)), ([], "unroutable"))
                seen[name] = {"sent": sent, "after the next refusal": len(rig.requests)}
                if name != "paused":
                    rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("lifecycle", case="changed while the reservation waited", requests=seen)

    def test_another_profile_or_host_does_not_use_up_the_drivers_request(self):
        rig, seen = self.rig, {}
        real = rig.ctx.session_surface
        self.assertEqual(real(), "", "outside a turn, as the supported gateway reports it")
        for name, patch in {
                "another profile": mock.patch("factonio.orchestrator.ready_guard.subscription_reads", side_effect=lambda: (
                    __import__("hermes_cli.kanban_db_notify", fromlist=["x"]).list_notify_subs, lambda: "second")),
                "classic CLI": mock.patch.object(rig.ctx, "session_surface", return_value="cli"),
                "unknown surface": mock.patch.object(rig.ctx, "session_surface", return_value=None)}.items():
            with self.subTest(name):
                card, rig.requests = rig.card(), []
                with patch:
                    rig.tick()
                    rig.tick()
                    seen[name] = [rig.notice(card), len(rig.requests)]
                rig.observe(card)
                with patch:
                    rig.observe(card)
                rig.tick()
                seen[name] += [rig.notice(card), len(rig.requests)]
                self.assertEqual(seen[name], ["unroutable", 0, "accepted", 1])
                rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("lifecycle", case="seen first where the driver cannot be addressed, then by its own profile", seen=seen)

    def test_an_unobserved_episode_keeps_its_key_through_comments_until_it_really_ends(self):
        rig, seen = self.rig, {}

        def away() -> Any:
            return mock.patch.object(rig.manager, "_hooks", {})

        for earlier in (False, True):
            for comments in (0, 513):
                with self.subTest(earlier=earlier, comments=comments):
                    card, rig.requests = rig.card(), []
                    if earlier:
                        rig.tick()
                    before = len(rig.requests)
                    rig.reopen(card)
                    keys = []
                    with away():
                        rig.tick()
                        keys.append(rig.status(card)["key"])
                        rig.event(card, "commented", "{}", comments)
                        rig.tick()
                        self.assertEqual(rig.notice(card), "not_attempted")
                        keys.append(rig.status(card)["key"])
                    if not comments:
                        with away():
                            rig.tick(301)  # the exit is older than the window now
                        keys.append(rig.status(card)["key"])
                    rig.observe(card)
                    rig.restart(self.stack)
                    rig.tick()
                    keys.append(rig.status(card)["key"])
                    self.assertEqual((len(set(keys)), len(rig.requests)), (1, before + 1))
                    rig.reopen(card, "transient")
                    rig.tick()
                    self.assertNotIn(rig.status(card)["key"], keys)
                    self.assertEqual(len(rig.requests), before + 2)
                    seen[f"earlier episode {earlier}, {comments} comments"] = [k[:8] for k in keys]
                    rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("lifecycle", case="key before and after the observer returns", keys=seen)

    def test_a_gap_after_a_request_is_a_pm_review_and_never_a_second_request(self):
        """The Card leaves Ready and returns while the observer is away; then the exit may no longer be among what is read."""
        rig, seen = self.rig, {}
        for name, asked, comments, wait, proven in (
                ("gap", True, 513, 301, False), ("within the window", True, 513, 299, True), ("no comments", True, 0, 301, True),
                ("gap, never asked", False, 513, 301, False)):
            with self.subTest(name):
                card, rig.requests = rig.card(), []
                if asked:
                    rig.tick()
                old = rig.status(card)
                with mock.patch.object(rig.manager, "_hooks", {}):
                    rig.reopen(card)
                    rig.tick(0)
                    new = rig.status(card)
                    rig.event(card, "commented", "{}", comments)
                    rig.tick(wait)
                found = rig.status(card)
                self.assertEqual((new["notification"], "PM review" in new["reason"]), ("not_attempted", False))
                self.assertEqual("PM review" in found["reason"], not proven)
                self.assertEqual(found["key"] == new["key"], proven, "only a gap changes the key without an exit")
                review = asked and not proven
                self.assertEqual((found["notification"], "duplicate" in found["reason"]),
                                 ("unknown", True) if review else ("not_attempted", False))
                rig.observe(card)
                rig.restart(self.stack)
                for _ in range(6):
                    rig.tick()
                after, sent = rig.status(card), len(rig.requests)
                self.assertEqual((after["key"], sent), (found["key"], 1 + (asked and proven)))
                self.assertEqual((after["notification"], "duplicate" in after["reason"], "PM review" in after["reason"]),
                                 ("unknown", True, True) if review else ("accepted", False, False))
                rig.reopen(card, "transient")
                rig.tick()
                again = rig.status(card)
                self.assertEqual((again["notification"], "PM review" in again["reason"], len(rig.requests)), ("accepted", False, sent + 1))
                self.assertNotIn(again["key"], [f["key"] for f in (old, new, after) if f])
                seen[name] = {"keys": [f and f["key"][:8] for f in (old, new, found, after, again)], "found": found["notification"],
                              "requests": [sent, len(rig.requests)], "reason": found["reason"]}
                rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("lifecycle", case="unobserved exit, then a gap or none; keys: before, new, after the wait, six ticks, next exit", seen=seen)

    def test_a_refusal_after_its_predecessor_was_pruned_is_never_the_old_one(self):
        """`hermes kanban gc` removes a finished Card's old events, its completion among them, before it is reopened."""
        rig, seen = self.rig, {}
        for name, route, days in (("pruned", "keyed", 31), ("pruned, never asked", "local", 31), ("kept", "keyed", 1), ("never left", "keyed", 0)):
            with self.subTest(name):
                card, rig.requests = rig.card(route), []
                rig.tick()
                old, asked = rig.status(card), len(rig.requests)
                if days:
                    self.assertTrue(rig.kb("complete_task", card, result="x"))
                    rig.now += days * 86400
                self.assertEqual(rig.kb("gc_events", older_than_seconds=30 * 86400) > 0, days == 31)
                if days:
                    rig.drag(card, "ready")
                    rig.kb("add_comment", card, "worker", PR_COMMENT)
                with mock.patch.object(rig.manager, "_hooks", {}):
                    rig.tick()
                found = [rig.status(card)]
                for _ in range(3):
                    rig.restart(self.stack)
                    rig.tick()
                    found.append(rig.status(card))
                review = name == "pruned"
                self.assertEqual({f["key"] == old["key"] for f in found}, {name != "kept"})
                self.assertEqual([f["notification"] for f in found], {
                    "pruned": ["unknown"] * 4, "pruned, never asked": ["unroutable"] * 4, "kept": ["not_attempted"] + ["accepted"] * 3,
                    "never left": ["accepted"] * 4}[name])
                self.assertEqual([("duplicate" in f["reason"], "PM review" in f["reason"]) for f in found[1:]], [(review, review)] * 3)
                self.assertEqual(("duplicate" in found[0]["reason"], "PM review" in found[0]["reason"]), (review, days == 31))
                self.assertEqual(len(rig.requests), asked + (name == "kept"))
                seen[name] = {"requests": len(rig.requests), "notification": [f["notification"] for f in found]}
                if review:  # an exit that is kept still starts an episode
                    rig.reopen(card)
                    rig.tick()
                    self.assertEqual((rig.notice(card), len(rig.requests)), ("accepted", asked + 1))
                    self.assertNotEqual(rig.status(card)["key"], old["key"])
                rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("lifecycle", case="completed, retained or pruned, reopened", seen=seen)

    def test_damaged_records_are_never_a_first_use_and_are_not_echoed(self):
        from factonio.config.ready_notices import notices_db_path

        rig, card = self.rig, self.rig.card()
        rig.start(OTHER)
        rig.tick()
        path, sound = notices_db_path(), notices_db_path().read_bytes()
        key, seen = rig.status(card)["key"], {}
        for change in ("guard_id = 0", "guard_id = 'abc'", "guard_id = 1000000", "episode = 'private-example'", "episode = -1",
                       "receipt = 'not_attempted'", "receipt = 'weird'", "no table", "empty file"):
            with self.subTest(change):
                path.write_bytes(b"" if change == "empty file" else sound)
                if change != "empty file":
                    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
                        conn.execute("ALTER TABLE notices RENAME TO gone" if change == "no table" else f"UPDATE notices SET {change} WHERE card != ''")
                rig.observe(card)
                rig.tick()
                found = rig.status(card)
                self.assertEqual((found["key"], found["notification"], len(rig.requests)), (key, "unknown", 1))
                seen[change] = found["notification"]
        path.write_bytes(sound)
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("UPDATE notices SET guard_id = 'abc' WHERE card != ''")
        healthy = rig.card(workstream=OTHER, driver="ses_b")
        rig.sql("UPDATE task_events SET payload = CAST(x'FF' AS TEXT) WHERE task_id = ? AND kind = 'respawn_guarded'", card)
        rig.observe(card, healthy)
        rig.tick()
        self.assertEqual(([r["key"] for r in rig.requests], rig.notice(healthy, OTHER)), ([DRIVER, "ses_b"], "accepted"))
        show("lifecycle", case="damaged records", status=seen, healthy_card_beside_it="accepted")

    def test_unusable_refusals_ask_nobody(self):
        rig = self.rig
        for payload in ('{"reason":"active_pr"}'.ljust(256) + "!", '{"reason":"recent_success","reason":"active_pr"}',
                        '{"reason":"active_pr"}\0!', '{"reason":"active_pr"', b"\xff"):
            with self.subTest(payload):
                card = rig.card()
                rig.event(card, "respawn_guarded", payload)
                rig.observe(card)
                self.assertEqual((rig.status(card), rig.requests), (None, []))
                rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        card = rig.card()
        rig.event(card, "respawn_guarded", '{"reason":"active_pr"}')
        rig.observe(card)
        self.assertEqual((rig.notice(card), len(rig.requests)), ("accepted", 1), "control")

    def test_pause_silences_and_resume_needs_a_new_refusal(self):
        rig, card = self.rig, self.rig.card()
        with mock.patch.object(rig.manager, "_hooks", {}):
            rig.tick()
        board = os.path.realpath(rig.path())
        states = {}
        for name, seconds, state in (("paused", 10, {"paused": True, "board": board}), ("resumed", 20, {"paused": False, "board": board}),
                                     ("elsewhere", 20, {"paused": False, "board": "/elsewhere/kanban.db"}),
                                     ("unowned", 20, {"paused": False, "board": None}),
                                     ("unproven release", None, {"paused": False, "board": board})):
            release = {"decision": {"id": "d_1", "ts": "2026-01-01T00:00:00Z"}, "release": None if seconds is None else (10_000, START + 60 + seconds)}
            with mock.patch("factonio.orchestrator.pause.read_state", return_value={**state, **release}):
                rig.observe(card)
                from factonio.orchestrator.panel import governing_scope

                scope = governing_scope(WS, "default")
                found = rules.look([rules.Event(9, "respawn_guarded", '{"reason": "active_pr"}', START + 60)], 0, None, rig.now)
                states[name] = [scope.state, rules.in_scope(found, scope)]
        self.assertEqual(states, {"paused": ["closed", False], "resumed": ["open", False], "elsewhere": ["closed", False],
                                  "unowned": ["unknown", False], "unproven release": ["unknown", False]})
        self.assertEqual(rig.requests, [])
        rig.tick()
        self.assertEqual(len(rig.requests), 1)

    def test_a_real_pause_hides_the_finding_and_a_real_resume_waits_for_the_dispatcher(self):
        from factonio.orchestrator import pause_actions, pause_resume

        rig, card = self.rig, self.rig.card()
        rig.tick()
        self.assertTrue(pause_actions.pause_workstream(WS)["paused"])
        rig.observe(card)
        self.none_held(card, "paused")
        rig.now += 5
        resumed = pause_resume.resume_workstream(WS)
        self.assertFalse(resumed["paused"], resumed)
        self.none_held(card, "nothing refused it since the resume")
        self.assertEqual(len(rig.requests), 1)
        rig.tick()
        self.assertEqual((len(rig.requests), rig.notice(card)), (2, "accepted"), "the hold took it out of Ready")

    def test_only_a_refusal_after_the_hold_was_released_counts(self):
        """The Card runs at the pause and comes back to Ready under it, so the dispatcher refuses it all along."""
        from hermes_cli import kanban_db

        from factonio.orchestrator import pause_actions, pause_resume

        from factonio.trail.store import iso

        rig, seen = self.rig, {}
        self.stack.enter_context(mock.patch(  # the Trail on the rig's clock too, so the resume row's own time is comparable
            "factonio.trail.decisions.now_iso", lambda: iso(datetime.fromtimestamp(rig.now, timezone.utc))))
        interrupted = mock.patch.object(pause_resume, "release_holds", side_effect=RuntimeError("board write failed"))
        parents = kanban_db._parents_satisfied

        def refuse(card: str) -> None:
            self.assertEqual(rig.tick(1).respawn_guarded, [(card, "active_pr")])

        steps = {"released with the clock 2s behind": -2, "released with the clock 1000s ahead": 1000,  # put right afterwards
                 "released with the clock 2s behind, its event pruned": -2}
        for name in ("before the resume", "during an interrupted resume", "while the release waits", "in the release's second",
                     "in its second, its event pruned", *steps):
            with self.subTest(name):
                card, rig.requests = rig.card(pr=False), []
                self.assertIsNotNone(rig.kb("claim_task", card))
                rig.kb("add_comment", card, "worker", PR_COMMENT)
                self.assertTrue(pause_actions.pause_workstream(WS)["paused"])
                self.assertTrue(rig.kb("reclaim_task", card, reason="worker lost"))
                if name == "before the resume":
                    refuse(card)
                with interrupted:
                    self.assertTrue(pause_resume.resume_workstream(WS)["resume_incomplete"])
                if name == "during an interrupted resume" or name in steps:
                    refuse(card)
                    self.none_held(card, "still paused")
                    rig.now += steps.get(name, 1)
                waited: list[str] = []

                def wait(conn: Any, task_id: str, card: str = card, waited: list[str] = waited) -> bool:
                    """The hold's completion took its time, and now waits for another writer: the dispatcher."""
                    if not waited:
                        waited.append(task_id)
                        rig.now += 5
                        refuse(card)
                    return parents(conn, task_id)

                with mock.patch.object(kanban_db, "_parents_satisfied", wait) if name == "while the release waits" \
                        else contextlib.nullcontext():
                    self.assertFalse(pause_resume.resume_workstream(WS)["paused"])
                self.assertEqual(len(waited), name == "while the release waits")
                rig.now -= steps.get(name, 0)
                if "pruned" in name:
                    rig.sql("DELETE FROM task_events WHERE kind = 'completed'")
                if "second" in name:
                    self.assertEqual(rig.tick(0).respawn_guarded, [(card, "active_pr")])
                rig.now += 1
                self.none_held(card, "nothing refused it since the release")
                rig.observe(card)
                before = len(rig.requests)
                refuse(card)
                rig.tick()
                seen[name] = {"before a new refusal": before, "after": len(rig.requests), "status": rig.notice(card)}
                self.assertEqual(seen[name], {"before a new refusal": 0, "after": 1, "status": "accepted"})
                rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        show("lifecycle", case="refused around the release of the hold", requests=seen)

    def test_without_a_usable_store_or_provable_history_the_pm_still_sees_it(self):
        from factonio.config.ready_notices import notices_db_path

        rig, card = self.rig, self.rig.card()
        notices_db_path().write_bytes(b"not a database, and longer than one SQLite header" * 40)
        rig.tick()
        self.assertEqual((rig.notice(card), rig.requests), ("unknown", []))
        notices_db_path().unlink()
        with mock.patch.object(rules, "MAX_EVENTS", 3):  # an episode longer than what is read
            for _ in range(12):
                with mock.patch.object(rig.manager, "_hooks", {}):
                    rig.tick()
            self.assertEqual(rig.notice(card), "not_attempted", "the empty store shows that nobody was asked")
            rig.tick()
            self.assertEqual((rig.notice(card), len(rig.requests)), ("accepted", 1))
            for _ in range(12):
                with mock.patch.object(rig.manager, "_hooks", {}):
                    rig.tick()
            self.assertEqual(rig.notice(card), "unknown")
            rig.tick()
            rig.tick()
            self.assertEqual((rig.notice(card), len(rig.requests)), ("unknown", 1), "never a second one on a guess")
        show("lifecycle", case="unprovable", requests=1, status=rig.status(card))

    def test_an_unreadable_pause_state_allows_no_request_but_keeps_the_finding(self):
        rig, card = self.rig, self.rig.card()
        trail_db = rig.home / "plugin-data/factonio/trail.db"
        trail_db.rename(trail_db.with_suffix(".away"))
        rig.tick()
        found = rig.status(card)
        self.assertEqual((found["notification"], rig.requests), ("not_attempted", []))
        self.assertIn("cannot be read", found["reason"])
        trail_db.with_suffix(".away").rename(trail_db)
        rig.tick()
        self.assertEqual((rig.notice(card), len(rig.requests)), ("accepted", 1))


class ReadyGuardScope(_Case):
    def test_boards_workstreams_and_cards_stay_apart_even_with_equal_ids(self):
        from hermes_cli.kanban_db import create_board

        rig = self.rig
        create_board("second")
        rig.start(OTHER, "second")
        card = rig.card()
        twin = rig.card(workstream=OTHER, board="second", driver="ses_other")
        for table, column in (("tasks", "id"), ("task_events", "task_id"), ("task_comments", "task_id"),
                              ("kanban_notify_subs", "task_id")):
            rig.sql(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", card, twin, board="second")
        rig.tick()
        self.assertEqual([r["key"] for r in rig.requests], [DRIVER], "the second board has not refused its Card")
        rig.observe(card, board="second")
        self.assertEqual(len(rig.requests), 1)
        rig.tick(1, board="second")
        self.assertEqual([r["key"] for r in rig.requests], [DRIVER, "ses_other"])
        self.assertIn(f"Board second, Workstream {OTHER}, Card {card}:", rig.requests[1]["text"])
        for board in ("no-such-board", "../default", 7):
            rig.observe(card, board=board)  # never read as the default board
        foreign = rig.card(workstream=OTHER)  # this Workstream lives on the other board
        rig.tick()
        self.assertEqual(len(rig.requests), 2)
        self.assertIsNone(rig.status(foreign, OTHER))
        show("scope", recipients=["driver" if r["key"] == DRIVER else "other driver" for r in rig.requests])

    def test_only_unclaimed_ready_factonio_cards_count(self):
        rig, card = self.rig, self.rig.card()
        rig.tick()
        for change in ("assignee = 'someone'", "claim_lock = 'host:1'", "worker_pid = 42", "status = 'done'",
                       "status = 'archived'", "status = 'todo'", "tenant = NULL"):
            with self.subTest(change):
                before = rig.kb("get_task", card)
                rig.sql(f"UPDATE tasks SET {change} WHERE id = ?", card)
                self.assertEqual(self._held(card), {})
                rig.sql("UPDATE tasks SET assignee = ?, claim_lock = NULL, worker_pid = NULL, status = 'ready', tenant = ? "
                        "WHERE id = ?", before.assignee, WS, card)
        self.assertEqual(self._held(card, OTHER), {}, "served under another Workstream")
        rig.sql("INSERT INTO task_runs (id, task_id, profile, status, started_at) VALUES (900, ?, 'factonio', 'running', 1)", card)
        rig.sql("UPDATE tasks SET current_run_id = 900 WHERE id = ?", card)
        self.assertEqual(self._held(card), {}, "a live run")
        rig.sql("UPDATE task_runs SET ended_at = 2, task_id = 't_else' WHERE id = 900")
        self.assertEqual(self._held(card), {}, "another Card's ended run proves nothing")
        rig.sql("UPDATE task_runs SET task_id = ? WHERE id = 900", card)
        self.assertEqual(list(self._held(card)), [card], "a retired run is no claim")

    def _held(self, card: str, workstream: str = WS) -> dict[str, Any]:
        from factonio.orchestrator.ready_guard import status_findings

        return status_findings(self.rig.path(), [{"id": card, "status": "ready", "workstream": workstream}],
                               scope_of=lambda _ws: rules.Scope("open"))

    def test_requests_findings_and_logs_carry_public_names_only(self):
        rig, card = self.rig, self.rig.build_that_lost_its_worker()
        with self.assertLogs("factonio.orchestrator", "DEBUG") as logs:
            rig.tick()
            with mock.patch("factonio.config.ready_notices.writing", side_effect=OSError("/home/secret/ses_driver_a")):
                rig.tick()
        found = rig.status(card)
        text = rig.requests[0]["text"]
        self.assertEqual(set(found), ORDINARY | {"notification"})
        self.assertEqual((found["kind"], found["run_id"]), ("ready_active_pr", None))
        self.assertRegex(found["key"], r"^[0-9a-f]{32}$")
        self.assertTrue(text.startswith(f"[Factonio] Board default, Workstream {WS}, Card {card}: "), text)
        for private in ("github.com", "/home", "private", DRIVER, "http", str(rig.home)):
            self.assertNotIn(private, json.dumps([found, text, logs.output]))
        for name in ("a b", "x\ny", "../x", "", "holdout"):
            self.assertIsNone(rules.request_text("default", name, card))
        show("scope", request=text, finding=found, logs=logs.output)

    def test_reads_do_not_grow_with_history(self):
        from factonio.orchestrator import ready_guard

        steps, opened = [0], ready_guard.open_kanban_ro

        def counted(*args: Any, **kw: Any) -> Any:
            conn = opened(*args, **kw)
            conn.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1), 1)
            return conn

        def cost(run: Callable[[], Any]) -> int:
            steps[0] = 0
            with mock.patch.object(ready_guard, "open_kanban_ro", counted):
                run()
            return steps[0]

        rig, card = self.rig, self.rig.card()
        rig.tick()
        served = [{"id": card, "status": "ready", "workstream": WS}]
        look = {"tick": lambda: rig.observe(card), "status": lambda: ready_guard.status_findings(
            rig.path(), served, scope_of=lambda _ws: rules.Scope("open"))}
        small = {name: cost(run) for name, run in look.items()}
        with contextlib.closing(sqlite3.connect(rig.path())) as conn, conn:
            conn.executemany("INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'respawn_guarded', ?, ?)",
                             [(owner, '{"reason": "active_pr"}', START - 90_000 + n)
                              for owner in (card, "t_elsewhere") for n in range(20_000)])
        rig.tick()
        large = {name: cost(run) for name, run in look.items()}
        show("scope", sqlite_steps={"short history": small, "40000 more events": large})
        for name, before in small.items():
            self.assertGreater(before, 0, "the counter works")
            self.assertLess(large[name], before + 400, name)
        with mock.patch.object(ready_guard, "_READS", [q.replace("created_at >=", "abs(created_at) >=") for q in ready_guard._READS]):
            self.assertGreater(cost(look["status"]), 100_000, "control: an unindexed read is noticed")
        with mock.patch.object(ready_guard, "open_kanban_ro", side_effect=AssertionError("no board read")):
            ready_guard.observe(rig.ctx, SimpleNamespace(respawn_guarded=[]), board="default", dry_run=False, scope_of=mock.Mock())
            self.assertEqual(ready_guard.status_findings(rig.path(), [{**served[0], "status": "running"}], scope_of=mock.Mock()), {})

    @staticmethod
    def _fill(rig: Rig, card: str, name: str, count: int) -> None:
        """``count`` rows of history the Card's finding does not depend on."""
        body, trail_db = "ordinary completed Card body" * 100, rig.home / "plugin-data/factonio/trail.db"
        cards = ("INSERT INTO tasks (id, title, status, assignee, tenant, created_at, completed_at, result, idempotency_key, body) "
                 "VALUES (?, 'history', 'done', ?, ?, 1, 2, 'resumed', ?, ?)")
        rows = "INSERT INTO decisions (id, ts, workstream, decision, why) VALUES (?, ?, ?, 'note', ?)"
        path, sql, values = {
            "completed Cards": (rig.path(), cards, lambda n: (f"t_h{n}", "factonio", WS, None, body)),
            "released holds of other pauses": (rig.path(), cards, lambda n: (f"t_h{n}", None, WS, f"factonio-pause:d_{n}", "")),
            "Trail rows of the Workstream": (trail_db, rows, lambda n: (f"d_h{n}", f"2099-01-01T00:00:00.{n:06d}Z", WS, body)),
            "Trail rows elsewhere": (trail_db, rows, lambda n: (f"d_h{n}", f"2099-01-01T00:00:00.{n:06d}Z", OTHER, body)),
            "older neutral events": (rig.path(), EVENT_SQL, lambda n: (card, "commented", "{}", START - 90_000)),
            "finished holds elsewhere": (rig.path(), cards, lambda n: (f"t_f{n}", None, OTHER, f"factonio-pause:d_{n}", "")),
            "unassigned open Cards elsewhere": (rig.path(), cards.replace("'done'", "'triage'"), lambda n: (f"t_o{n}", None, OTHER, None, "")),
            "comments since the refusal": (rig.path(), EVENT_SQL, lambda n: (card, "commented", "{}", int(rig.now))),
        }[name]
        with contextlib.closing(sqlite3.connect(path)) as conn, conn:
            conn.executemany(sql, map(values, range(count)))

    def _measure(self, name: str, count: int, plans: dict[str, list[str]], holds: int = 0) -> dict[str, Any]:
        """The work of the first refusal's tick (a repeated one, after it, for a burst) and of the status finding, each with
        its governing read."""
        from factonio.orchestrator import panel, pause_actions, pause_resume, ready_guard
        from factonio.orchestrator.panel import governing_scope

        with contextlib.ExitStack() as stack:
            rig = Rig(stack)
            meter = Meter(stack)
            for reader in ("observe", "status_findings"):
                meter.around(stack, ready_guard, reader)
            meter.around(stack, panel, "_governed")
            card, burst = rig.card(), name == "comments since the refusal"
            self.assertTrue(pause_actions.pause_workstream(WS)["paused"])
            self.assertFalse(pause_resume.resume_workstream(WS)["paused"])  # its released hold is read from now on
            if burst:
                rig.tick()
            self._fill(rig, card, "finished holds elsewhere", holds)
            self._fill(rig, card, name, count)
            served = [{"id": card, "status": "ready", "workstream": WS}]
            out: dict[str, Any] = {}
            for reader, run, again in (
                    ("tick", (lambda: rig.observe(card)) if burst else rig.tick, lambda: rig.observe(card)),
                    ("status", lambda: rig.notice(card), lambda: ready_guard.status_findings(
                        rig.path(), served, scope_of=lambda ws: governing_scope(ws, "default")))):
                out[reader] = meter.cost(run)
                plans.update(meter.plans())
                taken = []
                for _ in range(9):
                    began = time.perf_counter()
                    again()
                    taken.append(time.perf_counter() - began)
                out[reader]["warm_ms"] = round(statistics.median(taken) * 1000, 2)
            self.assertEqual((len(rig.requests), rig.notice(card)), (1, "accepted"), "control: the path did its work")
            return out

    def test_the_whole_added_path_does_not_grow_with_history(self):
        """Every connection counts: board, Trail, health checks and store."""
        plans: dict[str, list[str]] = {}
        base = self._measure("completed Cards", 0, plans)
        show("scope", case="no history", work=base)
        for name, count in (("completed Cards", 1000), ("completed Cards", 4000), ("released holds of other pauses", 1000),
                            ("older neutral events", 20_000), ("Trail rows of the Workstream", 4000), ("Trail rows elsewhere", 4000)):
            work = self._measure(name, count, plans)
            show("scope", case=name, count=count, work=work)
            # The capped event read runs in both snapshots of a first tick, whatever lies beyond it.
            capped = 2 * (rules.MAX_EVENTS + 1) if name == "older neutral events" else 0
            for reader, before in base.items():
                with self.subTest(name, count=count, reader=reader):
                    self.assertTrue(before["steps"] > 100 and before["rows"] > 5 and before["chars"] > 100, before)
                    self.assertLess(work[reader]["steps"], before["steps"] + 60 + 15 * capped)
                    self.assertLess(work[reader]["chars"], before["chars"] + 500 + 10 * capped)
        burst = {count: self._measure("comments since the refusal", count, plans) for count in (513, 5130)}
        show("scope", case="comments since the refusal", work=burst, query_plans=plans)
        for reader in ("tick", "status"):
            self.assertEqual(burst[513][reader]["rows"], burst[5130][reader]["rows"], "passed over in SQLite, never returned")
        self.assertTrue({"decisions", "tasks", "task_events"} <= {w for sql in plans for w in re.findall(r"\w+", sql)}, plans)
        by_id = [plan for sql, plan in plans.items() if "FROM task_events WHERE task_id" in sql and "ORDER BY id" in sql]
        self.assertTrue(by_id and all("idx_events_non_heartbeat (task_id=?" in " ".join(plan) for plan in by_id), by_id)
        self.assertEqual([(sql, p) for sql, plan in plans.items() for p in plan if re.match(r"SCAN (?!\(|CONSTANT)", p)], [])

    def test_the_search_for_an_open_hold_is_bounded_and_an_incomplete_one_is_unknown(self):
        from factonio.orchestrator import pause_actions
        from factonio.orchestrator.pause_owner import HOLD_READ_LIMIT

        work = {n: self._measure("unassigned open Cards elsewhere", n, {}, holds=HOLD_READ_LIMIT) for n in (HOLD_READ_LIMIT, 10_000)}
        show("scope", case="unassigned open Cards elsewhere beside 512 finished holds", work=work)
        for reader in ("tick", "status"):
            for unit in ("steps", "rows", "chars"):
                self.assertLess(work[10_000][reader][unit], work[HOLD_READ_LIMIT][reader][unit] + 60, (reader, unit))
        rig, card = self.rig, self.rig.card()
        for name in ("finished holds elsewhere", "unassigned open Cards elsewhere", "completed Cards"):
            self.assertEqual((rig.status(card), rig.requests), (None, []))
            self._fill(rig, card, name, HOLD_READ_LIMIT)
        rig.tick()
        found = rig.status(card)
        self.assertEqual((found["notification"], rig.requests), ("not_attempted", []), "an incomplete search is no open Workstream")
        self.assertIn("cannot be read", found["reason"])
        rig.sql("DELETE FROM tasks WHERE id LIKE 't_h%'")
        rig.observe(card)
        self.assertEqual((rig.notice(card), len(rig.requests)), ("accepted", 1), "control: one complete set is enough")
        self.assertTrue(pause_actions.pause_workstream(WS)["paused"])
        self.none_held(card, "paused, found in that set")

    def _refused_beside_a_full_board(self, rig: Rig, case: str, ws: str) -> str:
        """A Card the dispatcher refused as ``case`` says, with too many holds and open Cards elsewhere to search whole."""
        from hermes_cli.kanban_db import create_board

        from factonio.orchestrator import pause_actions, pause_resume
        from factonio.orchestrator.pause_owner import HOLD_READ_LIMIT

        def refuse() -> None:
            with mock.patch.object(rig.manager, "_hooks", {}):
                self.assertIn((card, "active_pr"), rig.tick(5).respawn_guarded)

        if ws == OTHER:
            create_board("other")
            rig.start(OTHER, "other")
        card = rig.card(pr=False, workstream=ws)
        self.assertIsNotNone(rig.kb("claim_task", card))
        rig.kb("add_comment", card, "worker", PR_COMMENT)
        if case == "paused" or "release" in case or "resume" in case:
            self.assertTrue(pause_actions.pause_workstream(WS)["paused"])
        self.assertTrue(rig.kb("reclaim_task", card, reason="worker lost"))
        for name in ("finished holds elsewhere", "unassigned open Cards elsewhere"):
            self._fill(rig, card, name, HOLD_READ_LIMIT)
        refuse()
        if "release" in case:
            rig.now += 5
            self.assertFalse(pause_resume.resume_workstream(WS)["paused"])
        if case == "refused after the release":
            refuse()
        if case == "refused while a resume is unfinished":
            with mock.patch.object(pause_resume, "release_holds", side_effect=RuntimeError("board write failed")):
                self.assertTrue(pause_resume.resume_workstream(WS)["resume_incomplete"])
            refuse()
        return card

    @staticmethod
    def _own_cards(rig: Rig, ws: str, total: int) -> None:
        """The Workstream has ``total`` Cards on this board, finished ones included."""
        rig.sql("DELETE FROM tasks WHERE id LIKE 'own-%'")
        rig.sql("WITH RECURSIVE n(i) AS (SELECT count(*) + 1 FROM tasks WHERE tenant = ?1 UNION ALL SELECT i + 1 FROM n WHERE i < ?2) "
                "INSERT INTO tasks (id, title, status, tenant, created_at) SELECT 'own-' || i, 'history', 'done', ?1, 1 FROM n", ws, total)

    def test_what_excludes_a_refusal_still_does_past_the_read_limit(self):
        """Status reads past the limit where the tick stops. What it finds there may hide a refusal but never open one."""
        from factonio.config.ready_notices import notices_db_path
        from factonio.entrypoints.agent_tools_workflow import tool_status
        from factonio.orchestrator.pause_owner import HOLD_READ_LIMIT as LIMIT

        seen: dict[str, dict[str, Any]] = {}
        for case, ws, shown in (("paused", WS, False), ("refused before the release", WS, False), ("on another board", OTHER, False),
                                ("refused while a resume is unfinished", WS, False), ("open", WS, True), ("refused after the release", WS, True)):
            with self.subTest(case), contextlib.ExitStack() as stack:
                rig, status = Rig(stack), seen.setdefault(case, {})
                card = self._refused_beside_a_full_board(rig, case, ws)
                for total in (LIMIT - 1, LIMIT, 2 * LIMIT):
                    self._own_cards(rig, ws, total)
                    self.assertIs(tool_status({"workstream": ws})["paused"], case == "paused" or "resume" in case)
                    self.assertEqual(rig.status(card, None), rig.status(card, ws), "the Workstream named or not")
                    found = rig.status(card, ws) or {"notification": None, "reason": ""}
                    status[str(total)] = found["notification"]
                    self.assertEqual((found["notification"], "cannot be read" in found["reason"]),
                                     ("not_attempted", total >= LIMIT) if shown else (None, False), total)
                rig.observe(card)
                self.assertEqual(rig.requests, [], "the tick stopped at the limit")
                self._own_cards(rig, ws, LIMIT - 1)
                rig.observe(card)
                self.assertEqual((rig.notice(card, ws), len(rig.requests)), ("accepted", 1) if shown else (None, 0), "it fits again")
                self._own_cards(rig, ws, LIMIT)
                notices_db_path().write_bytes(b"not a database, and longer than one SQLite header" * 40)
                status["damaged store"] = rig.notice(card, ws)
                self.assertEqual(rig.seen(card, ws), [status["damaged store"]] * 2)
                rig.sql("DELETE FROM task_events WHERE kind = 'completed'")
                status["and any release pruned"] = rig.notice(card, ws)
                self.assertEqual(rig.seen(card, ws), [status["and any release pruned"]] * 2)
                self.assertEqual([status["damaged store"], status["and any release pruned"]], ["unknown" if shown else None] * 2)
        show("scope", case="512 holds and 512 open Cards elsewhere, by the Workstream's own Cards", status=seen)

    def test_what_is_known_to_exclude_a_refusal_survives_what_cannot_be_read(self):
        from hermes_cli.kanban_db import create_board

        from factonio.entrypoints.agent_tools_workflow import tool_status
        from factonio.orchestrator import pause, pause_actions, pause_resume

        rig, seen = self.rig, {}
        create_board("other")
        rig.start(OTHER, "other")
        rig.card(workstream=OTHER, board="other", pr=False)
        there, own = rig.path("other"), rig.card()
        for state in ("open", "paused", "resumed"):
            rig.now += 2
            if state == "paused":
                self.assertTrue(pause_actions.pause_workstream(OTHER, board="other")["paused"])
            elif state == "resumed":
                self.assertFalse(pause_resume.resume_workstream(OTHER, board="other")["paused"])
            card, sound = rig.card(workstream=OTHER), there.read_bytes()
            with mock.patch.object(rig.manager, "_hooks", {}):
                rig.tick(5)
            for name in ("present", "missing", "unreadable"):
                with self.subTest(state, board=name):
                    if name == "missing":
                        there.unlink()
                    elif name == "unreadable":
                        there.write_bytes(b"not a database, and longer than one SQLite header" * 40)
                    seen[f"{state}, board {name}"] = rig.seen(card, OTHER)
                    self.assertEqual((rig.seen(card, OTHER), rig.seen(own)), ([None] * 2, ["not_attempted"] * 2))
                    rig.observe(card)
                    self.assertEqual(rig.requests, [])
            there.write_bytes(sound)
            rig.sql("UPDATE tasks SET status = 'done' WHERE id = ?", card)
        # The Workstream's own board and Trail are readable, but not all of the summary or not the Trail's lock.
        broken = {"the summary": mock.patch.object(pause, "forge_rows", side_effect=sqlite3.OperationalError("disk I/O error")),
                  "a write to the Trail": mock.patch.object(pause, "require_writable", side_effect=pause.CardStateUnknown("read-only", WS)),
                  "the Trail": mock.patch.object(pause, "pause_row", side_effect=pause.CardStateUnknown("corrupt", WS))}
        claimed = rig.card(pr=False)
        self.assertIsNotNone(rig.kb("claim_task", claimed))
        rig.kb("add_comment", claimed, "worker", PR_COMMENT)
        self.assertTrue(pause_actions.pause_workstream(WS)["paused"])
        self.assertTrue(rig.kb("reclaim_task", claimed, reason="worker lost"))
        for state, shown in (("paused", None), ("refused before the release", None), ("refused after the release", "not_attempted")):
            if state == "refused before the release":
                rig.now += 5
                self.assertFalse(pause_resume.resume_workstream(WS)["paused"])
            else:
                with mock.patch.object(rig.manager, "_hooks", {}):
                    self.assertIn((claimed, "active_pr"), rig.tick(5).respawn_guarded)
            for name, patch in broken.items():
                with self.subTest(state, fails=name), patch:
                    self.assertIs(tool_status({"workstream": WS})["paused"], False if name == "the summary" and state != "paused" else None)
                    seen[f"{state}, {name} fails"] = rig.seen(claimed)
                    self.assertEqual(rig.seen(claimed), [shown] * 2)
        rig.observe(claimed)
        self.assertEqual((rig.seen(claimed), len(rig.requests)), (["accepted"] * 2, 1), "control: everything is readable")
        show("scope", case="notification with the Workstream named, then without", seen=seen)

    def test_status_before_the_index_searches_no_trail_and_keeps_what_excludes(self):
        """A Trail as the released versions wrote it, read by status before any tick or writer adds the index."""
        from factonio.orchestrator import ready_guard

        trail_db, notices = "plugin-data/factonio/trail.db", "plugin-data/factonio/ready_notices.db"
        work: dict[str, list[int]] = {}
        for case, ws, shown in (("open", WS, True), ("refused after the release", WS, True), ("paused", WS, False),
                                ("refused before the release", WS, False), ("refused while a resume is unfinished", WS, False),
                                ("on another board", OTHER, False)):
            for count in (0, 1000, 4000):
                with self.subTest(case, count=count), contextlib.ExitStack() as stack, \
                        mock.patch("factonio.orchestrator.pause_owner.HOLD_READ_LIMIT", 8):
                    rig, meter = Rig(stack), Meter(stack)
                    meter.around(stack, ready_guard, "status_findings")
                    card = self._refused_beside_a_full_board(rig, case, ws)
                    rig.sql("DELETE FROM tasks WHERE title = 'history'")
                    with contextlib.closing(sqlite3.connect(rig.home / trail_db)) as conn, conn:
                        conn.executemany("INSERT INTO decisions (id, ts, workstream, decision, why) VALUES (?, ?, ?, 'note', 'x')",
                                         [(f"d_h{n}", f"2099-01-01T00:00:00.{n:06d}Z", ws) for n in range(count)])
                        conn.execute("DROP INDEX idx_decisions_governing")
                    before = dump(rig.path()), dump(rig.home / trail_db)
                    found: list[Any] = []
                    work.setdefault(case, []).append(meter.cost(lambda rig=rig, card=card, found=found: found.append(rig.status(card, None)))["steps"])
                    self.assertEqual(found[0] and (found[0]["notification"], "cannot be read" in found[0]["reason"]),
                                     ("not_attempted", True) if shown else None)
                    self.assertEqual((dump(rig.path()), dump(rig.home / trail_db)), before, "status writes nothing")
                    self.assertFalse((rig.home / notices).exists())
                    for _ in range(2):
                        rig.observe(card)
                    self.assertEqual((rig.seen(card, ws), len(rig.requests)), (["accepted" if shown else None] * 2, int(shown)))
                    if shown:
                        work.setdefault(f"{case}, index added", []).append(meter.cost(partial(rig.status, card, None))["steps"])
        show("scope", case="status without a named Workstream, by 0, 1000 and 4000 other Trail rows", sqlite_steps=work)
        for case, steps in work.items():
            self.assertGreater(steps[0], 100, case)
            self.assertLess(max(steps) - min(steps), 60, case)

    def test_an_upgraded_trail_costs_the_same_whatever_else_it_holds(self):
        """The index is built once, by the first tick with a request to decide; that is measured apart."""
        from factonio.orchestrator import panel, pause_actions, pause_resume, ready_guard

        work: dict[int, dict[str, int]] = {}
        for count in (0, 4000):
            with contextlib.ExitStack() as stack:
                rig, meter = Rig(stack), Meter(stack)
                for module, reader in ((ready_guard, "observe"), (ready_guard, "status_findings"), (panel, "_governed")):
                    meter.around(stack, module, reader)
                card = rig.card()
                self.assertTrue(pause_actions.pause_workstream(WS)["paused"])
                self.assertFalse(pause_resume.resume_workstream(WS)["paused"])
                self._fill(rig, card, "Trail rows of the Workstream", count)
                with contextlib.closing(sqlite3.connect(rig.home / "plugin-data/factonio/trail.db")) as conn:
                    conn.execute("DROP INDEX idx_decisions_governing")
                steps = work[count] = {"first tick, adds the index": meter.cost(rig.tick)["steps"]}
                rig.reopen(card)
                steps["next request"] = meter.cost(rig.tick)["steps"]
                steps["next tick"] = meter.cost(rig.tick)["steps"]
                steps["status"] = meter.cost(partial(rig.status, card))["steps"]
                self.assertEqual((rig.notice(card), len(rig.requests)), ("accepted", 2))
        show("scope", case="a Trail that got its index, by its other rows", sqlite_steps=work)
        for name in ("next request", "next tick", "status"):
            self.assertTrue(0 < work[4000][name] < work[0][name] + 60, (name, work))

    def test_status_agrees_with_its_pause_summary_on_a_trail_from_before_its_index_and_the_tick_adds_it(self):
        from factonio.entrypoints.agent_tools_workflow import tool_status
        from factonio.orchestrator import pause, pause_actions, pause_resume, ready_guard

        rig, meter, work = self.rig, Meter(self.stack), {}
        meter.around(self.stack, ready_guard, "observe")
        trail_db, card = rig.home / "plugin-data/factonio/trail.db", rig.card(pr=False)
        self.assertIsNotNone(rig.kb("claim_task", card))
        rig.kb("add_comment", card, "worker", PR_COMMENT)
        self.assertTrue(pause_actions.pause_workstream(WS)["paused"])
        self.assertTrue(rig.kb("reclaim_task", card, reason="worker lost"))

        def refused(paused: bool, notice: Optional[str]) -> None:
            full: list[str] = []
            with mock.patch.object(rig.manager, "_hooks", {}):
                rig.tick()
            for indexed in (True, False):
                if not indexed:
                    with contextlib.closing(sqlite3.connect(trail_db)) as conn:
                        conn.execute("DROP INDEX idx_decisions_governing")
                before = dump(trail_db)
                full = before if indexed else full
                with mock.patch.object(pause, "read_state", wraps=pause.read_state) as reads:
                    data = tool_status({"workstream": WS})
                self.assertEqual(reads.call_count, 2, "the summary's own read and the integration binding's")
                self.assertEqual((data["paused"], rig.notice(card), dump(trail_db)), (paused, notice, before))
            work[f"paused {paused}, adds the index"] = meter.cost(partial(rig.observe, card))["steps"]
            self.assertEqual((len(before), sorted(dump(trail_db))), (len(full) - 1, sorted(full)), "the index and no row")

        refused(True, None)
        self.assertEqual(rig.requests, [])
        rig.now += 5
        self.assertFalse(pause_resume.resume_workstream(WS)["paused"])
        self.none_held(card, "refused before the release")
        self._fill(rig, card, "Trail rows of the Workstream", 4000)
        refused(False, "not_attempted")
        self.assertEqual((rig.notice(card), len(rig.requests)), ("accepted", 1))
        show("scope", case="a Trail without the index, 4000 other rows after the resume", sqlite_steps=work)

    def test_it_writes_nothing_else_and_calls_no_model_or_forge(self):
        from factonio.summaries import set_plugin_llm
        from tests.test_watchdog_liveness import _add_task

        rig = self.rig
        (rig.home / "config.yaml").write_text(CONFIG + "auxiliary:\n" + "".join(
            f"  factonio_{slot}:\n    provider: openrouter\n    model: cheap-1\n" for slot in ("watchdog", "summary")), encoding="utf-8")
        llm = mock.Mock()
        set_plugin_llm(llm)
        self.addCleanup(set_plugin_llm, None)
        card = rig.card()
        with mock.patch.object(rig.manager, "_hooks", {}):
            rig.tick()
        trail_db = rig.home / "plugin-data/factonio/trail.db"
        before = dump(rig.path()), dump(trail_db)
        with mock.patch.object(rig.ctx, "emit") as emit, mock.patch("subprocess.Popen", side_effect=AssertionError("no process")):
            rig.observe(card)
            self.assertEqual(len(rig.requests), 1)
            notices = dump(rig.home / "plugin-data/factonio/ready_notices.db")
            for _ in range(3):
                self.assertEqual(rig.notice(card), "accepted")
        self.assertEqual((dump(rig.path()), dump(trail_db)), before, "neither the board nor the Trail changed")
        self.assertEqual(dump(rig.home / "plugin-data/factonio/ready_notices.db"), notices, "status wrote nothing")
        self.assertEqual((emit.mock_calls, llm.mock_calls, len(rig.requests)), ([], [], 1))
        # Control: the unrelated alert still goes through the scan, the model and the event, with its own shape.
        _add_task(rig.path(), "t_stale", now=rig.now, started_ago=3600, heartbeat_ago=3000, workstream=WS)
        rig.now += 400
        with mock.patch.object(rig.ctx, "emit") as emit:
            rig.observe()
        self.assertEqual([c.args[1]["task_id"] for c in emit.mock_calls], ["t_stale"])
        self.assertGreater(len(llm.mock_calls), 0)
        self.assertEqual(set(rig.status("t_stale")), ORDINARY)
        show("scope", side_effects={"board_rows": 0, "trail_rows": 0, "events": 0, "model_calls": 0, "processes": 0},
             control={"events": 1, "model_calls": len(llm.mock_calls)})

    def test_a_failing_guard_leaves_the_watchdog_scan_alone(self):
        from tests.test_watchdog_liveness import _add_task

        rig, card = self.rig, self.rig.card()
        _add_task(rig.path(), "t_stale", now=rig.now, started_ago=3600, heartbeat_ago=3000, workstream=WS)
        with mock.patch("factonio.orchestrator.ready_guard.board_generation", side_effect=RuntimeError("boom")), \
                mock.patch.object(rig.ctx, "emit") as emit:
            rig.observe(card)
        self.assertEqual([c.args[1]["task_id"] for c in emit.mock_calls], ["t_stale"])

    def test_control_the_same_board_without_the_observer_asks_nobody(self):
        rig, card = self.rig, self.rig.card()
        with mock.patch("factonio.orchestrator.ready_guard.observe"):
            for _ in range(6):
                rig.tick()
        self.assertEqual((rig.requests, rig.notice(card)), ([], "not_attempted"))
        rig.tick()
        self.assertEqual(len(rig.requests), 1)


if __name__ == "__main__":
    unittest.main()
