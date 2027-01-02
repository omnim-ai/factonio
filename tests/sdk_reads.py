"""`factonio_evaluate_panel` and `factonio_evaluate_arena` through the real Hermes Python SDK ``TestHost``, against the
registered native tools on the same disposable stores.

Not named ``test_*.py``, like ``tests/sdk_status.py``: it needs a Hermes with ``hermes_sdk``. Run ``python3 -B -m unittest
-v tests.sdk_reads``; ``-k`` takes ``panel_read``, ``arena_read``, ``read_refusal`` and ``read_worker``.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import sqlite3
import sys
import unittest
from collections.abc import Callable, Iterator
from typing import Any, Optional
from unittest import mock

from hermes_sdk import Services, ToolError
from hermes_sdk.testing import TestHost
from hermes_sdk.tools import ArgumentError

from factonio import ledger
from factonio.entrypoints.agent_tools_sdk import reads as plugin
from factonio.foundation.vocabulary import StateUnknown
from tests import test_sdk_native_reads as pins
from tests.host_witness import sql_read
from tests.sdk_services import trial_services

setUpModule, tearDownModule = pins.start_legacy_gate_stub, pins.stop_legacy_gate_stub

STATUS, PANEL, ARENA = "factonio_status", "factonio_evaluate_panel", "factonio_evaluate_arena"
DOMAIN = {STATUS: "factonio.orchestrator.workstream_status", PANEL: "factonio.orchestrator.evaluate_verification_panel",
          ARENA: "factonio.arena.arena.evaluate_arena"}
VALID: dict[str, dict[str, Any]] = {STATUS: {}, PANEL: {"panel_id": "vp_1", "record": False}, ARENA: {"arena_id": "ar_1"}}

FILE_CHANGES = ("os.", "shutil.", "tempfile.", "subprocess.", "socket.connect", "socket.sendto", "_thread.start", "pty.spawn")
FILE_READS = ("os.listdir", "os.scandir", "os.walk", "os.fwalk", "os.listxattr", "os.getxattr", "os.add_dll_directory")
WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
UNWATCHED, CONNECT = "a database opened past sqlite3.connect", sqlite3.connect
_recording: Optional[list[str]] = None


def _attempt(event: str, args: tuple[Any, ...]) -> Optional[str]:
    """What this audit event would change outside the process, if anything."""
    if event == "open":
        return f"open {args[0]}" if args[2] & WRITING else None
    return event if event.startswith(FILE_CHANGES) and event not in FILE_READS else None


def _audit(event: str, args: tuple[Any, ...]) -> None:
    seen = _recording
    if seen is None:
        return
    if event == "sqlite3.connect":
        seen.append(UNWATCHED)  # until `_connect` watches its statements
    elif attempt := _attempt(event, args):
        seen.append(attempt)


def _connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
    seen = _recording
    connection = CONNECT(*args, **kwargs)
    if seen is not None:
        connection.set_authorizer(lambda action, a, b, *_: _statement(seen, action, a, b))
        connection.set_trace_callback(lambda statement: _transaction(seen, statement))
        seen.remove(UNWATCHED)
    return connection


def _statement(seen: list[str], action: int, first: Any, second: Any) -> int:
    if not sql_read(action, first, second):
        seen.append(f"sql {action} {first} {second}")
    return sqlite3.SQLITE_OK


class TestReadAudit(unittest.TestCase):
    def test_panel_read_audit_still_detects_pragma_writes(self) -> None:
        with attempts() as seen, contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA user_version").fetchone()
            self.assertEqual(seen, [])
            db.execute("PRAGMA query_only=OFF")
            db.execute("PRAGMA user_version=1")
        self.assertEqual(seen, [f"sql {sqlite3.SQLITE_PRAGMA} query_only OFF", f"sql {sqlite3.SQLITE_PRAGMA} user_version 1"])


def _transaction(seen: list[str], statement: str) -> None:
    if statement.upper().startswith(("BEGIN IMMEDIATE", "BEGIN EXCLUSIVE", "COMMIT", "END")):
        seen.append(statement)


_audit.__cantrace__ = True  # type: ignore[attr-defined]  # or coverage sees none of it
sys.addaudithook(_audit)  # for good: Python cannot remove one, so it records only inside `attempts`


@contextlib.contextmanager
def attempts() -> Iterator[list[str]]:
    """Every write, statement, process, connection or thread attempted meanwhile, successful or not."""
    global _recording
    _recording = seen = []
    try:
        with mock.patch.object(sqlite3, "connect", _connect):
            yield seen
    finally:
        _recording = None


class _Reads(pins._Case):
    """The native characterization's stores and enabled summaries, read through both tools."""

    @contextlib.contextmanager
    def silent(self) -> Iterator[None]:
        """Nothing is attempted, notified, queued, approved or changed meanwhile."""
        def approvals() -> tuple[Any, ...]:
            return tuple(ledger.histories("decision.asked").items())

        before = self.stored(), approvals()
        self.drainer.reset_mock()
        self.events.clear()
        try:
            with attempts() as seen:
                yield
        finally:  # an expected refusal must not skip these
            self.assertEqual((seen, self.events, self.drainer.call_count), ([], [], 0))
            self.assertEqual((self.stored(), approvals()), before)

    def sdk(self, args: Any, tool: str = "", **services: Any) -> Any:
        with TestHost(plugin, services=trial_services(session_id="sess_a", **services)) as host, self.silent():
            return host.call_tool(tool or self.TOOL, args)

    def compared(self, args: dict[str, Any], expected: Any) -> dict[str, Any]:
        """Both tools answer ``expected``, the SDK one before and after native; what the native call added."""
        args = self.bound(args)
        first = self.sdk(args)
        native, added = self.call(args)
        self.same(first, expected)
        for reply in (native, self.sdk(args)):
            self.assertEqual(json.dumps(reply), json.dumps(first))  # types, nested order and key order too
        return added

    def compared_failures(self, **args: Any) -> None:
        """A domain exception, structured or not, reaches both callers in the same envelope."""
        for error, fields in ((StateUnknown("the board is unreadable", "ws-a"),
                               {"workstream": "ws-a", "blocked_by": "state_unknown"}),
                              (ValueError("bad value"), {}), (RuntimeError("boom"), {})):
            with self.subTest(error=error), mock.patch(DOMAIN[self.TOOL], side_effect=error):
                self.assertEqual(self.compared({"workstream": "ws-a", **args}, {"ok": False, **fields, "error": str(error)}), {})


class TestPanelRead(_Reads):
    TOOL = PANEL
    build, _panel = pins.TestPanel.build, pins.TestPanel._panel

    def test_panel_read_selections_answer_as_native(self) -> None:
        cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
            ({"panel_id": "<split>"}, pins.SPLIT), ({"panel_id": " <split> "}, pins.SPLIT),
            ({"panel_id": "<passed>"}, pins.PASSED), ({"panel_id": "<pending>"}, pins.PENDING),
            ({"panel_id": "<split>", "workstream": "ws-p", "change_id": 12}, pins.SPLIT),
            ({"workstream": "ws-p"}, {**pins.SPLIT, "other_panel_ids": ["<passed>"]}),
            ({"workstream": "ws-l"}, pins.PENDING), ({"workstream": "ws-p", "change_id": 12}, pins.SPLIT),
            ({"change_id": 11}, pins.PASSED), ({"branch": "feat"}, pins.PENDING),
            ({"branch": " feat ", "workstream": "ws-l"}, pins.PENDING)]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(self.compared({**args, "record": False}, expected), {})

    def test_panel_read_selector_errors_are_native_ones(self) -> None:
        nothing = "Pass panel_id, or workstream, pr_number and/or branch, to select a verification panel."
        both = "Pass either pr_number or branch to select a verification panel, not both."

        def absent(target: str, panel_id: Any = None) -> dict[str, Any]:
            return {"error": f"No verification panel found for {target}.", "panel_id": panel_id}

        cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
            ({}, {"error": nothing}), ({"panel_id": "vp_0000000000"}, absent("vp_0000000000", "vp_0000000000")),
            ({"workstream": "ws-x"}, absent("workstream=ws-x")), ({"workstream": " ws-p"}, absent("workstream= ws-p")),
            ({"change_id": 13}, absent("pr=13")), ({"change_id": 10**30}, absent(f"pr={10**30}")),
            ({"branch": "main"}, absent("branch=main")),
            ({"workstream": "ws-l", "change_id": 12}, absent("workstream=ws-l, pr=12")),
            ({"workstream": "ws-p", "branch": "feat"}, absent("workstream=ws-p, branch=feat")),
            *(({"panel_id": "<split>", **other}, absent("<split>", "<split>"))
              for other in ({"workstream": "ws-l"}, {"change_id": 11}, {"branch": "feat"})),
            ({"branch": "feat", "change_id": 12}, {"error": both}),
            ({"panel_id": "<split>", "branch": "feat", "change_id": 12}, {"error": both})]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(self.compared({**args, "record": False}, {"ok": False, **expected}), {})
        self.compared_failures(record=False)

    def test_panel_read_is_silent_where_native_only_queues_a_summary(self) -> None:
        before = ledger.read("ws-p")
        self.assertEqual(self.compared({"panel_id": "<split>", "record": False}, pins.SPLIT), {})
        with attempts() as seen:
            reply, added = self.call(self.bound({"panel_id": "<split>"}))
        self.same(reply, pins.SPLIT)
        self.assertNotIn("recorded", reply)
        self.assertEqual(ledger.read("ws-p"), before)
        self.assertEqual(set(added), {pins.SUMMARIES, pins.SUMMARIES_LOCK, pins.JOBS})
        self.assertIn("BEGIN IMMEDIATE", seen)
        self.assertIn(f"sql {sqlite3.SQLITE_INSERT} summaries None", seen)
        self.assertTrue([attempt for attempt in seen if attempt.endswith("summaries.db.lock")], seen)
        self.assertEqual(self.compared({"panel_id": "<split>", "record": False}, pins.SPLIT), {})


class TestArenaRead(_Reads):
    TOOL = ARENA
    build, _arena = pins.TestArena.build, pins.TestArena._arena
    _dir, _listen = pins.TestArena._dir, pins.TestArena._listen

    def test_arena_read_selections_answer_as_native_without_its_notification(self) -> None:
        added = self.compared({"workstream": "ws-a"}, pins.UNJUDGED)  # the first native read also queues a summary
        self.assertEqual(set(added), {pins.EVENTS, pins.SUMMARIES, pins.SUMMARIES_LOCK, pins.JOBS})
        for args in ({"workstream": "ws-a"}, {"arena_id": "<open>"}, {"arena_id": "<open>", "workstream": "ws-a"},
                     {"workstream": "ws-a", "spawn_judge": False}, {"arena_id": "<open>", "spawn_judge": False}):
            with self.subTest(args=args):
                self.same(self.compared(args, pins.UNJUDGED), {pins.EVENTS: [pins._event(pins.UNJUDGED, 200)], pins.JOBS: 1})
        self.same(self.compared({"arena_id": "<judged>"}, pins.JUDGING), {pins.EVENTS: [pins._event(pins.JUDGING, 100)]})

    def test_arena_read_selector_errors_are_native_ones(self) -> None:
        broken = self._dir("open").with_name("ar_00000000ff") / "manifest.json"
        broken.parent.mkdir()
        broken.write_text("{", encoding="utf-8")
        nothing = {"error": "Pass arena_id and/or workstream to select an arena.", "arena_id": None}
        slug = {"error": "workstream must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ (no '..')."}
        cases: list[tuple[dict[str, Any], dict[str, Any]]] = [
            ({}, nothing), ({"spawn_judge": False}, nothing),
            ({"arena_id": "ar_0000000000"}, {"error": "No arena found for ar_0000000000.", "arena_id": "ar_0000000000"}),
            ({"arena_id": "<open>", "workstream": "ws-p"}, {"error": "No arena found for <open>.", "arena_id": "<open>"}),
            ({"workstream": "ws-x"}, {"error": "No arena found for workstream=ws-x.", "arena_id": None}),
            ({"arena_id": "ar_00000000ff"}, {"error": f"Arena manifest unreadable: {broken}", "arena_id": "ar_00000000ff"}),
            ({"arena_id": "../x"}, {"error": "Invalid arena_id '../x' (expected ar_<hex>)."}),
            ({"arena_id": " <open>"}, {"error": "Invalid arena_id ' <open>' (expected ar_<hex>)."}),
            ({"workstream": " ws-a"}, slug), ({"workstream": "../x"}, slug)]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(self.compared(args, {"ok": False, **expected}), {})
        self.compared_failures()

    def test_arena_read_reports_an_unreadable_board_as_native(self) -> None:
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_DB": str(self.home / "gone.db")}):
            reply = self.sdk({"arena_id": self.names["judged"]})
            native, added = self.call({"arena_id": self.names["judged"]})
        self.assertEqual(json.dumps(reply), json.dumps(native))
        self.assertEqual((reply["ok"], reply["judge"], set(added)), (True, None, {pins.EVENTS}))
        self.assertIn("gone.db", reply["advisories"][0])


TEXT = (None, 7, 1.5, True, [], ["x"], {}, "", "  ", "\t\n")
NOT_FALSE = (None, True, 0, 1, 0.0, -0.0, "", "false", "False", [], {})
FOREIGN = ("session_id", "session", "tenant", "ctx", "plugin_ctx", "profile", "process_role", "board", "notify", "listener",
           "record_trail", "pr_number", "Record", "verify_run_id", "all")


def _refused_panel() -> Iterator[Any]:
    yield from ({}, {"panel_id": "vp_1"}, {"change_id": 1}, [], "{}", 7)
    yield from ({"panel_id": "vp_1", "record": bad} for bad in NOT_FALSE)
    yield from ({name: bad, "record": False} for name in ("panel_id", "workstream", "branch") for bad in TEXT)
    yield from ({"change_id": bad, "record": False} for bad in (None, True, False, 0, -1, 1.0, 1.5, "1", "", [], {}))
    yield from ({"panel_id": "vp_1", "record": False, name: value}
                for name in (*FOREIGN, "spawn_judge", "arena_id") for value in (False, "x"))


def _refused_arena() -> Iterator[Any]:
    yield from ([], "{}", 7)
    yield from ({"arena_id": "ar_1", "spawn_judge": bad} for bad in NOT_FALSE)
    yield from ({name: bad} for name in ("arena_id", "workstream") for bad in TEXT)
    yield from ({"arena_id": "ar_1", name: value}
                for name in (*FOREIGN, "judge_model", "strict_cross_vendor", "record", "panel_id") for value in (None, False, "x"))


class TestRefusal(_Reads):
    TOOL = ARENA
    _arena, _dir, _listen = pins.TestArena._arena, pins.TestArena._dir, pins.TestArena._listen
    _panel = pins.TestPanel._panel

    def build(self) -> None:
        pins.TestPanel.build(self)  # type: ignore[arg-type]
        pins.TestArena.build(self)  # type: ignore[arg-type]

    def test_reads_use_only_the_callers_filter(self) -> None:
        from hermes_sdk.testing import FakeRedaction
        from factonio.foundation.host_bindings import get_plugin_host

        previous = get_plugin_host()
        for tool, args in VALID.items():
            with self.subTest(tool=tool), mock.patch(DOMAIN[tool], return_value={"ok": True, "message": "one two"}):
                for secret, expected in (("one", "[REDACTED] two"), ("two", "one [REDACTED]")):
                    reply = self.sdk(args, tool, redaction=FakeRedaction(secrets=[secret]))
                    self.assertEqual(reply["message"], expected)
                    self.assertIs(get_plugin_host(), previous)

    def test_read_refusal_happens_before_any_evaluation(self) -> None:
        for tool, refused in ((PANEL, _refused_panel()), (ARENA, _refused_arena())):
            with mock.patch(DOMAIN[tool], return_value={"ok": True}) as domain:
                for args in refused:
                    with self.subTest(tool=tool, args=args), self.assertRaises(ArgumentError):
                        self.sdk(args, tool)
                self.assertEqual(domain.call_count, 0)
                self.assertEqual(self.sdk(VALID[tool], tool), {"ok": True})  # the control: a valid call does reach it
                self.assertEqual(domain.call_count, 1)

    def test_read_refusal_does_not_hide_an_effect(self) -> None:
        """Faults injected here, none seen in the adapter: each is caught although the expected error is raised too."""
        held = self.enterContext((self.home / "held").open("a", encoding="utf-8"))
        from factonio.orchestrator.common import pinned

        question = pinned({"kind": "question", "repo": "acme-svc", "session": "sess_a", "question": "Continue?",
                           "why": "Review finished.", "blocks": "Delivery", "recommended": "wait",
                           "options": [{"id": "wait", "label": "Wait", "consequence": "Delivery stays on hold."},
                                       {"id": "go", "label": "Continue", "consequence": "Delivery resumes."}]})
        effects: dict[str, Callable[[], object]] = {
            "file": (self.home / "scratch").touch, "listener": lambda: self.events.append("told"), "job": self.drainer,
            "approval": lambda: ledger.append("probe", lambda _: [ledger.New("decision.asked", "orchestrator", question)]),
            "stored": lambda: print("unaudited", file=held, flush=True)}  # opened before, so only the store shows it
        call_tool, raised = TestHost.call_tool, []

        def refuse(host: TestHost, name: str, args: Any, effect: Callable[[], object]) -> Any:
            try:
                return call_tool(host, name, args)
            except ArgumentError as error:
                raised.append(error)
                effect()
                raise

        for tool, args in ((PANEL, {"panel_id": "vp_1"}), (ARENA, {"arena_id": "ar_1", "spawn_judge": True})):
            for name, effect in {"none": lambda: None, **effects}.items():
                with (self.subTest(tool=tool, effect=name),
                      mock.patch.object(TestHost, "call_tool", functools.partialmethod(refuse, effect=effect))):
                    with self.assertRaises(self.failureException if name in effects else ArgumentError) as caught:
                        self.sdk(args, tool)
                    self.assertIs(caught.exception.__context__ if name in effects else caught.exception, raised[-1])

    def test_read_refusal_of_an_effect_native_has(self) -> None:
        split = self.bound({"panel_id": "<split>"})
        for args in (split, {**split, "record": True}):
            with self.subTest(args=args), self.assertRaises(ArgumentError):
                self.sdk(args, PANEL)
        self.sql("UPDATE tasks SET status = 'ready' WHERE id = ?", self.names["open-c1-anthropic"])
        judge = {"arena_id": self.names["open"], "spawn_judge": True, "judge_model": "google/gemini-2.5-pro"}
        for args in (judge, {**judge, "judge_model": None}, {key: judge[key] for key in ("arena_id", "spawn_judge")}):
            with self.subTest(args=args), self.assertRaises(ArgumentError):
                self.sdk(args)
        self.assertIsNone(self.sdk({"arena_id": self.names["open"]})["judge"])
        # Only the system records the round. Native can queue a summary, but neither read adds a verdict.
        before = ledger.read("ws-p")
        self.tool = pins._tools()[PANEL]
        reply, added = self.call(split)
        self.same(reply, pins.SPLIT)
        self.assertNotIn("recorded", reply)
        self.assertEqual(ledger.read("ws-p"), before)
        self.assertEqual(set(added), {pins.SUMMARIES, pins.SUMMARIES_LOCK, pins.JOBS})
        self.assertEqual((len(added[pins.SUMMARIES]), added[pins.JOBS]), (1, 1))
        self.assertIs(json.loads(pins._tools()[ARENA]["handler"](judge, session_id="sess_a"))["spawned_judge"], True)
        self.assertIsNotNone(self.sdk({"arena_id": self.names["open"]})["judge"])


class TestWorker(_Reads):
    def setUp(self) -> None:
        self.TOOL = STATUS
        super().setUp()
        self.domains = [self.enterContext(mock.patch(target, return_value={"ok": True})) for target in DOMAIN.values()]

    def build(self) -> None:
        """No Card is needed: a denied call must not get as far as a store."""

    def _calls(self) -> int:
        return sum(domain.call_count for domain in self.domains)

    def _denied(self, host: TestHost) -> None:
        calls = self._calls()
        for tool, args in VALID.items():
            self.assertFalse(host.is_tool_available(tool), tool)
            with self.silent():
                reply = host.call_tool(tool, args)
            self.assertEqual((type(reply), reply.message, dict(reply.details)), (
                ToolError, f"{tool} is not available in the factonio worker profile or a Kanban worker run.", {}))
        self.assertEqual(self._calls(), calls)

    def _answered(self, host: TestHost) -> None:
        for tool, args in VALID.items():
            calls = self._calls()
            self.assertTrue(host.is_tool_available(tool), tool)
            self.assertIs(host.call_tool(tool, args)["ok"], True)
            self.assertEqual(self._calls(), calls + 1)

    def _signals(self) -> Iterator[tuple[str, contextlib.AbstractContextManager[Any]]]:
        for env in ({"HERMES_KANBAN_TASK": "t_1"}, {"HERMES_PROFILE": "factonio"},
                    {"HERMES_HOME": str(self.home / "profiles" / "factonio")}):
            yield str(env), mock.patch.dict(os.environ, env)
        for fact, value in (("profile", "factonio"), ("process_role", "worker")):
            yield fact, mock.patch.object(Services, fact, new_callable=mock.PropertyMock, return_value=value)

    def test_read_worker_signals_each_hide_and_deny_every_tool(self) -> None:
        for services in ({"profile": "factonio"}, {"process_role": "worker"}):
            with self.subTest(services=services), TestHost(plugin, services=trial_services(**services)) as host:
                self._denied(host)
        for name, signal in self._signals():
            with self.subTest(signal=name), signal, TestHost(plugin, services=trial_services()) as host:
                self._denied(host)
        for role in ("cli", "gateway", "tui", "serve"):
            with self.subTest(role=role), TestHost(plugin, services=trial_services(process_role=role)) as host:
                self._answered(host)

    def test_read_worker_denial_starts_when_a_signal_appears_late(self) -> None:
        for name, signal in self._signals():
            with self.subTest(signal=name), TestHost(plugin, services=trial_services()) as host:
                self._answered(host)
                with signal:
                    self._denied(host)
                self._answered(host)


if __name__ == "__main__":
    unittest.main()
