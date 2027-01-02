"""The SDK trial's three observers on the real Hermes Python SDK ``TestHost``, against the registered native callbacks on
the same events, board and clock; then what the SDK can say about reasoning levels.

Not named ``test_*.py``, like ``tests/sdk_status.py``: it needs a Hermes with ``hermes_sdk``. Run ``python3 -B -m unittest
-v tests.sdk_observers``; ``-k`` takes ``observer_identity``, ``observer_lineage``, ``observer_usage``,
``observer_failure`` and ``reasoning_discovery``. Matches and gaps are printed past ``--buffer``, without any session,
request or Card ID, so the advisory keeps them in ``offline-tests.stdout``.
"""

from __future__ import annotations

import contextlib
import functools
import io
import logging
import os
import sqlite3
import sys
import threading
import unittest
from collections.abc import Callable, Iterator
from typing import Any, Optional
from unittest import mock

from hermes_sdk import HookContext, SessionService
from hermes_sdk.hooks import model, session, turn
from hermes_sdk.testing import FakeServices, FakeSession, TestHost

from factonio.entrypoints import agent_tools_sdk_observers as sdk
from factonio.entrypoints.agent_tools_sdk import reads, trial
from factonio.foundation import store_kanban
from factonio.foundation.vocabulary import REASONING_EFFORT_LEVELS
from factonio.metrics import observation as obs
from factonio.metrics import observation_store as store
from factonio.metrics import worker_observation as wo
from tests import test_insights_observation as native
from tests.sdk_services import trial_services
from tests.test_insights_observation import CHILD, MAIN, ROTATED, SECRET, TASK, TURN, TURN2, _call, _compaction, _env, _turn

TURN_HOOK, COMPACTION_HOOK, CALL_HOOK = turn.before_start, session.compacted, model.request.finished
COUNTS = ("calls", "duration_calls", "duration_sum", "output_calls", "output_sum", "ambiguous_output", "lost", "unclassified")
NOTHING: dict[str, float] = {}
ONE = {"calls": 1, "duration_calls": 1, "duration_sum": 2.0, "output_calls": 1, "output_sum": 120}
LOST = {"lost": 1}
NO_CALLBACK = "no callback"
REFUSED = (sdk.DELEGATED, sdk.FORKED, sdk.NO_SDK_WORKER, sdk.CONFLICT, sdk.UNAVAILABLE)
CONTENT = ("PROMPT-TEXT-123", "RESPONSE-TEXT-456", "TOOL-ARGS-789", SECRET, "api.example.test")


def _payload(name: str, **changes: Any) -> dict[str, Any]:
    """The native characterization's completed request with an assistant message the SDK can represent too."""
    made = {key: changes.pop(key) for key in ("session", "turn", "ago", "dur", "out", "now") if key in changes}
    return {**_call(name, **made), "assistant_message": {"role": "assistant", "content": "PROMPT-TEXT-123"}, **changes}


def _kind(outcome: str, by_native: dict[str, float], by_sdk: dict[str, float]) -> str:
    if by_native == by_sdk:
        return "match" if by_native else "match, attributed by neither"
    return "refused on SDK evidence" if outcome in REFUSED else "gap"


class _Observed(native._HookCase):
    """The native hooks on a real `PluginManager`, and the trial with an observer and store of its own beside them."""

    GROUP = ""

    def setUp(self) -> None:
        super().setUp()
        self.db = self.home / "sdk" / "observations.db"
        self.db.parent.mkdir()
        self.sdk_observer = self._observer()
        self.addCleanup(lambda: self.sdk_observer.flush(5.0))  # runs before the home goes
        self.outcomes: list[tuple[str, str]] = []
        self.plugin = trial(self.sdk_observer, lambda hook, outcome: self.outcomes.append((hook, outcome)))

    def _observer(self, **changes: Any) -> wo.Observer:
        return wo.Observer(**{"idle_exit_s": 0.05, "attribution": native._boards({native.BOARD: self.home / "kanban.db"}),
                              "write": lambda *a, **k: store.record_calls(*a, db_path=self.db, **k), **changes})

    @staticmethod
    def services(session_id: str = MAIN, **changes: Any) -> FakeServices:
        """What Hermes tells a plugin in the worker's own turn."""
        host = {key: changes.pop(key) for key in ("profile", "process_role", "models", "redaction") if key in changes}
        own = {"source": "kanban", "kanban_task_id": TASK, **changes}
        return trial_services(**{"profile": "factonio", "process_role": "worker", **host},
                              session=FakeSession(session_id, **own))

    def deliver(self, hook: Any, payload: dict[str, Any], env: Optional[dict[str, str]] = None, **facts: Any) -> str:
        """How far one event got: the trial's outcome, Hermes's own refusal to build it, or no callback at all."""
        self.outcomes.clear()
        bound = {"session_id": payload.get("session_id") or "", **facts}  # as Hermes binds each callback
        with mock.patch.dict(os.environ, env or _env()), TestHost(self.plugin, services=self.services(**bound)) as host:
            try:
                results = host.fire_hook(hook, payload)
            except TypeError as error:
                self.assertEqual(self.outcomes, [], "the callback was not reached")
                return f"not projected ({error})"
            fake = host.services
            self.assertEqual((fake.session.posts, fake.session.injected, fake.llm.calls, fake.events.emitted), ({}, [], [], []))
        if not results:
            self.assertEqual(self.outcomes, [])
            return NO_CALLBACK
        self.assertEqual(results, [None], "a neutral return")
        (name, outcome), = self.outcomes
        self.assertEqual(name, hook.name)
        return outcome

    def both(self, hook: Any, payload: dict[str, Any], env: Optional[dict[str, str]] = None, **facts: Any) -> str:
        self.assertEqual(self.fire(payload, env, hook.name), [])
        return self.deliver(hook, payload, env, **facts)

    def begin(self, session_id: str = MAIN, /, turn_id: str = TURN, env: Optional[dict[str, str]] = None, **facts: Any) -> str:
        return self.both(TURN_HOOK, _turn(session_id, turn_id), env, **facts)

    def settle(self) -> None:
        super().settle()
        self.sdk_observer.flush(5.0)
        self.sdk_observer.stopping = False

    def runs(self) -> tuple[dict[int, obs.RunSummary], dict[int, obs.RunSummary]]:
        """What each side attributed, by run."""
        self.settle()
        found = []
        for path in (self.home / "plugin-data/factonio/observations.db", self.db):
            keys = [key for run_id in (1, 2) for key in self._keys(run_id)]
            status, summaries = store.read_run_summaries(keys, db_path=path)
            self.assertIn(status, ("ok", "missing"))
            found.append({s.run_id: s for s in summaries.values()})
        return found[0], found[1]

    def _keys(self, run_id: int) -> Iterator[str]:
        with contextlib.suppress(AssertionError):  # a board that proves nothing has no key
            yield native._context(obs.WorkerBinding(native.BOARD, TASK, run_id, native.WS), self.home / "kanban.db").key

    def gained(self, events: Callable[[], object]) -> tuple[dict[str, float], dict[str, float]]:
        """What these events added on each side, over every run."""
        def total() -> list[dict[str, float]]:
            return [{c: sum(getattr(s, c) for s in side.values()) for c in COUNTS} for side in self.runs()]

        before = total()
        events()
        added = [{c: new[c] - old[c] for c in COUNTS if new[c] != old[c]} for old, new in zip(before, total(), strict=True)]
        return added[0], added[1]

    def compare(self, case: str, events: Callable[[], str], outcome: str, by_native: dict[str, float],
                by_sdk: dict[str, float]) -> None:
        with self.subTest(case):
            seen: list[str] = []
            added = self.gained(lambda: seen.append(events()))
            self.show(f"{_kind(seen[0], *added)}: {case}: {seen[0]}; native {added[0]}, SDK {added[1]}")
            self.assertEqual((seen[0], *added), (outcome, by_native, by_sdk))

    def show(self, line: str) -> None:
        print(f"{self.GROUP} {line}", file=sys.__stdout__)

    def sql(self, statement: str, *args: Any) -> None:
        with contextlib.closing(sqlite3.connect(self.home / "kanban.db")) as conn, conn:
            conn.execute(statement, args)


class TestIdentity(_Observed):
    GROUP = "observer_identity"

    def test_observer_identity_of_a_primary_completion_matches_native(self) -> None:
        self.assertEqual(self.begin(), sdk.OFFERED)
        self.assertEqual(self.both(CALL_HOOK, _payload("a", ago=900, now=self.now)), sdk.OFFERED)
        by_native, by_sdk = self.runs()
        run = by_sdk[1]
        self.assertEqual(by_native, by_sdk)  # every field: identity, Phase, route, timing, usage and completeness
        self.assertEqual((run.calls, run.duration_sum, run.output_sum, run.route, run.model, run.phase, run.complete),
                         (1, 2.0, 120, "anthropic", "claude-opus-4", "build", True))
        self.assertEqual((run.task_id, run.board, run.workstream, run.run_id), (TASK, native.BOARD, native.WS, 1))
        rows = [store.read_run_calls(run.key, now=self.now, db_path=path)
                for path in (self.home / "plugin-data/factonio/observations.db", self.db)]
        self.assertEqual(rows[0], rows[1])
        self.assertEqual((rows[1][0], len(rows[1][2])), ("ok", 1))
        self.show(f"match: one primary completion attributed by both: calls {run.calls}, duration {run.duration_sum}, output "
                  f"{run.output_sum}, {run.route}/{run.model}, Phase {run.phase}, complete {run.complete}")

    def _step(self, name: str, env: Optional[dict[str, str]] = None, **facts: Any) -> str:
        """A turn start and its completion, both under the same evidence."""
        turn_id = f"turn-{name}"
        started = self.begin(turn_id=turn_id, env=env, **facts)
        finished = self.both(CALL_HOOK, _payload(name, turn=turn_id, ago=900, now=self.now), env, **facts)
        self.assertEqual(started, finished)
        return finished

    def test_observer_identity_needs_sdk_and_native_evidence_to_agree(self) -> None:
        for case, facts, outcome in (
                ("no SDK Card", {"kanban_task_id": None}, sdk.NO_SDK_WORKER),
                ("empty SDK Card", {"kanban_task_id": ""}, sdk.NO_SDK_WORKER),
                ("no SDK source", {"source": ""}, sdk.NO_SDK_WORKER),
                ("another SDK Card", {"kanban_task_id": "t_other"}, sdk.CONFLICT),
                ("another SDK source", {"source": "cli"}, sdk.CONFLICT),
                ("another SDK profile", {"profile": "default"}, sdk.CONFLICT),
                ("another SDK process role", {"process_role": "gateway"}, sdk.CONFLICT),
                ("another SDK session", {"session_id": CHILD}, sdk.CONFLICT),
                ("a delegated child, no Card", {"delegated_child": True, "kanban_task_id": None}, sdk.DELEGATED),
                ("a delegated child, inherited Card", {"delegated_child": True}, sdk.DELEGATED),
                ("a fork, inherited Card", {"fork_origin": "background_review"}, sdk.FORKED)):
            # Native's environment alone still matches: the event says it is the worker's own session and turn.
            self.compare(f"SDK: {case}", functools.partial(self._step, case, **facts), outcome, ONE, NOTHING)
        for case, env, outcome in (
                ("no Card", {"HERMES_KANBAN_TASK": ""}, sdk.NO_NATIVE_WORKER),
                ("an untrimmed Card", {"HERMES_KANBAN_TASK": f" {TASK} "}, sdk.NO_NATIVE_WORKER),
                ("another profile", {"HERMES_PROFILE": "default"}, sdk.NO_NATIVE_WORKER),
                ("another source", {"HERMES_SESSION_SOURCE": "cli"}, sdk.NO_NATIVE_WORKER),
                ("no run", {"HERMES_KANBAN_RUN_ID": ""}, sdk.NO_NATIVE_WORKER),
                ("no board", {"HERMES_KANBAN_BOARD": ""}, sdk.NO_NATIVE_WORKER),
                ("no Workstream", {"HERMES_TENANT": ""}, sdk.NO_NATIVE_WORKER),
                ("another Card", {"HERMES_KANBAN_TASK": "t_other"}, sdk.CONFLICT),
                # Agreeing on the Card is no proof of the run: only the board's own rows are.
                ("another board", {"HERMES_KANBAN_BOARD": "other"}, sdk.OFFERED),
                ("another Workstream", {"HERMES_TENANT": "other"}, sdk.OFFERED),
                ("an unknown run", {"HERMES_KANBAN_RUN_ID": "99"}, sdk.OFFERED),
                ("a run that admitted another session", {"HERMES_KANBAN_RUN_ID": "2"}, sdk.OFFERED)):
            self.compare(f"native: {case}", functools.partial(self._step, f"n-{case}", _env(**env)), outcome, NOTHING, NOTHING)
        self.compare("control: both agree", lambda: self._step("control"), sdk.OFFERED, ONE, ONE)

    def test_observer_identity_is_read_again_for_every_event(self) -> None:
        def call(name: str, **facts: Any) -> str:
            return self.both(CALL_HOOK, _payload(name, ago=900, now=self.now), **facts)

        self.compare("a completion before its turn started", lambda: call("early"), sdk.OFFERED, NOTHING, NOTHING)
        self.begin()
        self.compare("the Card is gone after the turn start", lambda: call("gone", kanban_task_id=None), sdk.NO_SDK_WORKER, ONE, NOTHING)
        self.compare("the Card changed after the turn start", lambda: call("changed", kanban_task_id="t_other"), sdk.CONFLICT, ONE, NOTHING)
        with mock.patch.object(SessionService, "kanban_task_id", new_callable=mock.PropertyMock, side_effect=RuntimeError(SECRET)):
            self.compare("the Card cannot be read", lambda: call("unreadable"), sdk.UNAVAILABLE, ONE, NOTHING)
        self.compare("the Card is back", lambda: call("back"), sdk.OFFERED, ONE, ONE)
        self.begin(turn_id=TURN2, kanban_task_id=None)
        self.compare("only the turn start was not proven", lambda: self.both(
            CALL_HOOK, _payload("unmarked", turn=TURN2, ago=900, now=self.now)), sdk.OFFERED, ONE, NOTHING)
        subscribed = next(s for s in self.plugin.subscriptions if s.hook is TURN_HOOK)
        self.outcomes.clear()
        self.assertIsNone(subscribed.callback(HookContext("unbound"), TURN_HOOK.snapshot(_turn())))
        self.assertEqual(self.outcomes, [(TURN_HOOK.name, sdk.UNAVAILABLE)])

    def test_observer_identity_needs_the_admission_the_board_has_now(self) -> None:
        def call(name: str) -> str:
            return self.both(CALL_HOOK, _payload(name, ago=900, now=self.now))

        self.begin()
        self.compare("the admitted session", lambda: call("first"), sdk.OFFERED, ONE, ONE)
        admitted = "UPDATE task_events SET payload = ? WHERE run_id = 1"
        self.sql(admitted, native._admitted(1, CHILD))
        self.assertEqual(call("stale"), sdk.OFFERED)
        self.settle()
        self.sql(admitted, native._admitted(1, MAIN))
        by_native, by_sdk = self.runs()
        self.assertEqual(by_native, by_sdk)
        self.assertEqual((by_sdk[1].calls, by_sdk[1].lost), (1, 0), "nothing under another admission")
        self.show("match: a completion while the board admits another session: attributed by neither")


class TestLineage(_Observed):
    GROUP = "observer_lineage"

    def call(self, name: str, env: Optional[dict[str, str]] = None, hook_facts: Optional[dict[str, Any]] = None,
             **event: Any) -> str:
        return self.both(CALL_HOOK, _payload(name, **{"ago": 900, "now": self.now, **event}), env, **(hook_facts or {}))

    def test_observer_lineage_follows_a_rotation_and_counts_a_replay_once(self) -> None:
        self.begin()
        self.compare("before the rotation", lambda: self.call("a"), sdk.OFFERED, ONE, ONE)
        self.compare("the same completion again", lambda: self.call("a"), sdk.OFFERED, NOTHING, NOTHING)
        self.assertEqual(self.both(COMPACTION_HOOK, _compaction(MAIN, ROTATED)), sdk.OFFERED)
        self.compare("rotated mid-turn", lambda: self.call("b", session=ROTATED), sdk.OFFERED, ONE, ONE)
        self.compare("rotated, delivered again", lambda: self.call("b", session=ROTATED), sdk.OFFERED, NOTHING, NOTHING)
        self.begin(ROTATED, TURN2)
        self.compare("the next turn in the new session", lambda: self.call("c", session=ROTATED, turn=TURN2), sdk.OFFERED, ONE, ONE)
        by_native, by_sdk = self.runs()
        self.assertEqual(by_native, by_sdk)
        self.assertEqual((sorted(by_sdk), by_sdk[1].calls, by_sdk[1].complete), ([1], 3, True))

    def test_observer_lineage_of_an_unproven_rotation_is_a_gap_on_that_side(self) -> None:
        self.begin()
        self.compare("before the rotation", lambda: self.call("a"), sdk.OFFERED, ONE, ONE)
        self.assertEqual(self.both(COMPACTION_HOOK, _compaction(MAIN, ROTATED), kanban_task_id=None), sdk.NO_SDK_WORKER)
        self.compare("rotated without SDK evidence", lambda: self.call("b", session=ROTATED), sdk.OFFERED, ONE, NOTHING)

    def test_observer_lineage_of_an_in_place_compaction_stays_in_the_session(self) -> None:
        self.begin()
        self.assertEqual(self.both(COMPACTION_HOOK, _compaction("", MAIN)), sdk.OFFERED)
        self.compare("after compacting in place", lambda: self.call("a"), sdk.OFFERED, ONE, ONE)
        self.assertEqual(self.both(COMPACTION_HOOK, _compaction("", ROTATED)), sdk.OFFERED)
        self.compare("an unexplained new session in the turn", lambda: self.call("b", session=ROTATED), sdk.OFFERED,
                     {"unclassified": 1}, {"unclassified": 1})

    def test_observer_lineage_leaves_out_children_forks_and_other_sessions(self) -> None:
        self.begin()
        child = {"delegated_child": True, "kanban_task_id": None}
        self.begin(CHILD, "child-turn", **child)
        self.compare("a child's completion", lambda: self.call("child", session=CHILD, turn="child-turn", hook_facts=child),
                     sdk.DELEGATED, NOTHING, NOTHING)
        self.begin(CHILD, "child-turn")
        self.compare("a child Hermes did not mark", lambda: self.call("inherited", session=CHILD, turn="child-turn"),
                     sdk.OFFERED, NOTHING, NOTHING)
        self.compare("a child under the parent's turn", lambda: self.call("borrowed", session=CHILD), sdk.OFFERED, NOTHING, NOTHING)
        self.assertEqual(self.both(COMPACTION_HOOK, _compaction(CHILD, "sess-child-rot")), sdk.OFFERED)
        self.compare("a rotated child", lambda: self.call("rot", session="sess-child-rot", turn="child-turn"),
                     sdk.OFFERED, NOTHING, NOTHING)
        fork = {"fork_origin": "background_review"}
        self.compare("a marked fork", lambda: self.call("fork", turn="fork-turn", hook_facts=fork), sdk.FORKED, NOTHING, NOTHING)
        self.compare("an unmarked fork", lambda: self.call("fork2", turn="fork-turn"), sdk.OFFERED, NOTHING, NOTHING)
        process = mock.patch.object(SessionService, "in_delegated_child", lambda _, *, include_subprocesses=False: include_subprocesses)
        with process:  # Hermes tells it from a child agent only when asked
            self.compare("a process a child started", lambda: self.call("process"), sdk.DELEGATED, ONE, NOTHING)
        derived = {**_turn(MAIN, "derived"), "parent_session_id": "sess-parent"}
        self.assertEqual(self.both(TURN_HOOK, derived), sdk.UNUSABLE)
        self.compare("a turn that names a parent session", lambda: self.call("derived", turn="derived"), sdk.OFFERED, NOTHING, NOTHING)
        self.compare("another session", lambda: self.call("other", session="sess-other", turn="other"), sdk.OFFERED, NOTHING, NOTHING)
        self.compare("no session or turn", lambda: self.call("none", session_id="", turn=None), sdk.UNUSABLE, NOTHING, NOTHING)
        self.compare("control: the worker's own", lambda: self.call("own"), sdk.OFFERED, ONE, ONE)

    def test_observer_lineage_keeps_to_the_run_window(self) -> None:
        self.begin()  # run 1 started 1000 s ago and ended 600 s ago
        for case, ago, counted in (("inside the run", 900, True), ("before it started", 1100, False),
                                   ("after it ended", 500, False), ("in the future", -60, False),
                                   ("past retention", obs.RETENTION_S + 60, False)):
            expected = ONE if counted else NOTHING
            self.compare(case, functools.partial(self.call, case, ago=ago), sdk.OFFERED, expected, expected)
        retry = _env(run_id=2)
        self.begin(MAIN + "b", TURN2, retry)
        self.compare("the retry's own run", lambda: self.call("r", retry, session=MAIN + "b", turn=TURN2, ago=50), sdk.OFFERED, ONE, ONE)
        by_native, by_sdk = self.runs()
        self.assertEqual(by_native, by_sdk)
        self.assertEqual({run_id: run.calls for run_id, run in by_sdk.items()}, {1: 1, 2: 1})


def _without(payload: dict[str, Any], name: str) -> dict[str, Any]:
    return {key: value for key, value in payload.items() if key != name}


class TestUsage(_Observed):
    GROUP = "observer_usage"

    def test_observer_usage_keeps_unknown_zero_malformed_and_positive_apart(self) -> None:
        self.begin()
        timed = {"calls": 1, "duration_calls": 1, "duration_sum": 2.0}
        cases: list[tuple[str, Any, dict[str, float]]] = [
            ("null usage", None, timed), ("no output count", {"input_tokens": 9}, timed), ("null output", {"output_tokens": None}, timed),
            ("zero output, ambiguous", {"output_tokens": 0}, {**timed, "ambiguous_output": 1}),
            ("positive output", {"output_tokens": 7}, {**timed, "output_calls": 1, "output_sum": 7}),
            *((f"malformed output {label}", {"output_tokens": bad}, LOST) for label, bad in (
                ("-1", -1), ("1.5", 1.5), ("text", "12"), ("true", True), ("list", [1]), ("over the limit", obs.MAX_OUTPUT_TOKENS + 1),
                ("too large for a float", 10**400)))]
        for i, (case, usage, expected) in enumerate(cases):
            self.compare(case, functools.partial(
                self.both, CALL_HOOK, _payload(f"u{i}", ago=900, now=self.now, usage=usage)),
                         sdk.OFFERED, expected, expected)
        self.compare("no usage field", lambda: self.both(CALL_HOOK, _without(_payload("absent", ago=900, now=self.now), "usage")),
                     sdk.OFFERED, timed, timed)
        by_native, by_sdk = self.runs()
        self.assertEqual(by_native, by_sdk)

    def test_observer_usage_the_sdk_cannot_represent_never_arrives(self) -> None:
        self.begin()
        for case, usage, reason in (("not a mapping", "12", "ApiReceived: invalid usage"),
                                    ("not finite", {"output_tokens": float("nan")}, "not finite JSON data")):
            self.compare(case, functools.partial(
                self.both, CALL_HOOK, _payload(case, ago=900, now=self.now, usage=usage)),
                         f"not projected ({reason})", LOST, NOTHING)


class TestFailure(_Observed):
    GROUP = "observer_failure"

    def call(self, name: str, **event: Any) -> str:
        return self.both(CALL_HOOK, _payload(name, **{"ago": 900, "now": self.now, **event}))

    def test_observer_failure_is_told_apart_from_no_callback_and_no_projection(self) -> None:
        self.begin()
        whole, self.plugin = self.plugin, reads  # the same tools without the hooks
        self.compare("no callback", lambda: self.call("unheard"), NO_CALLBACK, ONE, NOTHING)
        self.plugin = whole
        self.compare("the SDK cannot build the event", lambda: self.both(CALL_HOOK, _without(
            _payload("untimed", ago=900, now=self.now), "api_duration")), "not projected (ApiReceived: missing api_duration)",
            {"calls": 1, "output_calls": 1, "output_sum": 120}, NOTHING)
        with mock.patch.object(self.sdk_observer, "offer", side_effect=RuntimeError(SECRET)):
            self.compare("the observer fails", lambda: self.call("broken"), sdk.OBSERVER_FAILED, ONE, NOTHING)
        with mock.patch.object(self.sdk_observer, "write", side_effect=sqlite3.OperationalError(SECRET)):
            self.assertEqual(self.call("unwritten"), sdk.OFFERED)
            self.settle()
        by_native, by_sdk = self.runs()  # settles what the store owes once it works again
        self.assertEqual((by_native[1].calls, by_sdk[1].calls, by_sdk[1].lost), (4, 0, 1))
        self.show("gap: the store fails: offered; native 1 call, SDK 1 lost, never a sample")
        self.compare("delivered", lambda: self.call("fine"), sdk.OFFERED, ONE, ONE)
        self.assertEqual(self.runs()[1][1].lost, 1, "the SDK side never learns of what did not reach its observer")

    def test_observer_failure_to_represent_timing_is_never_filled_in(self) -> None:
        self.begin()
        untimed = {"calls": 1, "output_calls": 1, "output_sum": 120}
        self.compare("a timed call", lambda: self.call("timed"), sdk.OFFERED, ONE, ONE)
        self.assertEqual(self.both(CALL_HOOK, _without(_payload("untimed", ago=900, now=self.now), "api_duration")),
                         "not projected (ApiReceived: missing api_duration)")
        by_native, by_sdk = self.runs()
        self.assertEqual([(s[1].calls, s[1].duration_calls, s[1].complete) for s in (by_native, by_sdk)], [(2, 1, True), (1, 1, True)])
        self.show("gap: an untimed call: native 2 calls, 1 timed; SDK 1 call, and its summary still reads complete")
        for case, field, value, reason, by_native in (
                ("null duration", "api_duration", None, "ApiReceived: invalid api_duration", untimed),
                ("infinite duration", "api_duration", float("inf"), "not finite JSON data", LOST),
                ("boolean duration", "api_duration", True, "ApiReceived: invalid api_duration", LOST),
                ("text start", "started_at", "1800000000", "ApiReceived: invalid started_at", LOST),
                ("null end", "ended_at", None, "ApiReceived: invalid ended_at", LOST)):
            self.compare(case, functools.partial(self.call, case, **{field: value}), f"not projected ({reason})", by_native, NOTHING)
        for case, value in (("negative duration", -1), ("a duration the clocks contradict", 3.0), ("a huge duration", 10**400)):
            self.compare(case, functools.partial(self.call, case, api_duration=value), sdk.OFFERED, LOST, LOST)

    def test_observer_failure_never_reaches_the_turn(self) -> None:
        from hermes_sdk.testing import FakeRedaction
        from factonio.foundation import host_bindings, private_text

        previous = host_bindings.get_plugin_host()
        shown: list[str] = []

        def fail(*_: Any) -> None:
            shown.append(private_text.for_reader("hook marker", ()))
            raise RuntimeError(SECRET)

        broken = trial(self.sdk_observer, fail)
        services = self.services(redaction=FakeRedaction(secrets=["marker"]))
        with mock.patch.dict(os.environ, _env()), TestHost(broken, services=services) as host:
            for hook, payload in ((TURN_HOOK, _turn()), (COMPACTION_HOOK, _compaction("", MAIN)), (CALL_HOOK, _payload("a"))):
                self.assertEqual(host.fire_hook(hook, payload), [None])
                self.assertIs(host_bindings.get_plugin_host(), previous)
        self.assertEqual(shown, ["hook [REDACTED]"] * 3)
        gone: dict[str, Any] = {}
        self.sdk_observer = self._observer(attribution=native._boards(gone))
        self.plugin = trial(self.sdk_observer, lambda hook, outcome: self.outcomes.append((hook, outcome)))
        self.begin()
        self.compare("the board cannot be read", lambda: self.call("unproven"), sdk.OFFERED, ONE, NOTHING)
        gone[native.BOARD] = self.home / "kanban.db"
        self.assertEqual(self.call("proven"), sdk.OFFERED)
        by_native, by_sdk = self.runs()
        self.assertEqual((by_native[1].calls, by_native[1].lost, by_sdk[1].calls, by_sdk[1].lost), (2, 0, 1, 1))
        self.show("gap: the board is back: the unproven call is owed as 1 lost, never sampled")

    def test_observer_failure_and_success_keep_content_out(self) -> None:
        """On every path: nothing but fixed outcomes and allowlisted scalars leaves the callback."""
        offered: list[Any] = []
        offer, printed = self.sdk_observer.offer, io.StringIO()
        live = wo.OBSERVER.thread, wo.OBSERVER.queue.qsize(), dict(wo.OBSERVER.lineages)
        seen: list[tuple[str, str]] = []
        with (self.assertLogs(level="DEBUG") as logs, contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed)):
            logging.getLogger("factonio.probe").debug("probe")
            for fault in (None, RuntimeError(f"{SECRET} PROMPT-TEXT-123")):
                def record(item: Any, fault: Optional[Exception] = fault) -> None:
                    offered.append(item)
                    if fault:
                        raise fault
                    offer(item)

                with mock.patch.object(self.sdk_observer, "offer", record):
                    for hook, payload in (
                            (TURN_HOOK, _turn()), (COMPACTION_HOOK, _compaction("", MAIN)),
                            (CALL_HOOK, _payload("a", ago=900, now=self.now)),
                            (CALL_HOOK, _payload("b", ago=900, now=self.now, provider=f"https://{SECRET}", model=f"m/{SECRET}")),
                            (CALL_HOOK, _payload("c", ago=900, now=self.now, usage={"output_tokens": SECRET, "note": "PROMPT-TEXT-123"}))):
                        seen.append((hook.name, self.deliver(hook, payload)))
            self.settle()  # what was offered before the store fails
            with mock.patch.object(self.sdk_observer, "write", side_effect=RuntimeError(SECRET)):
                self.deliver(CALL_HOOK, _payload("d", ago=900, now=self.now))
                self.settle()
            self.settle()
            refused = self.deliver(CALL_HOOK, _without(_payload("e", ago=900, now=self.now), "api_duration"))
            refused += self.deliver(CALL_HOOK, _payload("f", usage=SECRET, now=self.now))
        self.assertEqual([outcome for _, outcome in seen], [sdk.OFFERED] * 5 + [sdk.OBSERVER_FAILED] * 5)
        run = self.runs()[1][1]
        self.assertEqual((run.calls, run.lost, run.route, run.model), (2, 2, "mixed", "mixed"))
        with contextlib.closing(sqlite3.connect(self.db)) as conn:
            stored = "\n".join(conn.iterdump())
        files = b"".join(path.read_bytes() for path in self.db.parent.iterdir())
        for needle in (*CONTENT, "/home/", "conversation_history", "assistant_message"):
            for place, text in (("offered", repr(offered)), ("stored", stored), ("logs", "\n".join(logs.output)),
                                ("output", printed.getvalue()), ("refusals", refused), ("outcomes", repr(seen))):
                self.assertNotIn(needle, text, place)
            self.assertNotIn(needle.encode(), files)
        for needle in (MAIN, TURN):  # compared in memory, never stored
            self.assertNotIn(needle, stored)
        self.assertEqual((wo.OBSERVER.thread, wo.OBSERVER.queue.qsize(), dict(wo.OBSERVER.lineages)), live, "the live observer")
        self.assertEqual([t.name for t in threading.enumerate() if t.name == "factonio-observation-writer"], [])
        self.show("match: no content, URL or secret in offers, store, logs, output or refusals, with and without faults")


class _Models:
    """Fixed answers by exact route; any other question about models is an error."""

    def __init__(self, answers: dict[tuple[str, str], Any]) -> None:
        self.answers, self.asked = answers, []

    def efforts(self, provider: str, model_name: str) -> Any:
        self.asked.append((provider, model_name))
        answer = self.answers[provider, model_name]
        if isinstance(answer, Exception):
            raise answer
        return answer


class TestReasoning(unittest.TestCase):
    ROUTE = ("openrouter", "vendor/model-1")

    def ask(self, answer: Any, **others: Any) -> sdk.ReasoningAnswer:
        models = _Models({self.ROUTE: answer, **{("other", name): levels for name, levels in others.items()}})
        with FakeServices(models=models) as fake:  # type: ignore[arg-type]
            found = sdk.reasoning_answer(fake.to_services(), *self.ROUTE)
            self.assertEqual((fake.llm.calls, fake.session.injected, fake.events.emitted), ([], [], []))
        self.assertEqual(models.asked, [self.ROUTE], "this route, once, and no other")
        return found

    def show(self, line: str) -> None:
        print(f"reasoning_discovery {line}", file=sys.__stdout__)

    def test_reasoning_discovery_of_every_kind_of_answer(self) -> None:
        everything = tuple(level for level in REASONING_EFFORT_LEVELS if level != "none")
        for case, answer, state, levels in (
                ("supported", ("low", "high"), sdk.LISTED, ("low", "high")), ("empty", (), sdk.EMPTY, ()),
                ("unrecognized", ("low", SECRET), sdk.UNRECOGNIZED, ()), ("other spelling", ("Low",), sdk.UNRECOGNIZED, ()),
                ("blank level", ("",), sdk.UNRECOGNIZED, ()), ("null", None, sdk.MALFORMED, ()), ("text", "high", sdk.MALFORMED, ()),
                ("list", ["high"], sdk.MALFORMED, ()), ("not text", ("low", 3), sdk.MALFORMED, ()),
                ("nested", (("low",),), sdk.MALFORMED, ()), ("the global list", everything, sdk.GLOBAL_LIST, ()),
                ("the global list without persistent", everything[:-1], sdk.GLOBAL_LIST, ()),
                ("unavailable", RuntimeError(SECRET), sdk.NO_ANSWER, ())):
            with self.subTest(case):
                found = self.ask(answer)
                self.assertEqual(found, sdk.ReasoningAnswer(state, levels))
                self.assertEqual(found.about("high"), sdk.LISTED if levels else sdk.UNPROVED)
                self.assertNotIn(SECRET, repr(found))
                self.show(f"{case}: {found.state} {list(found.levels)}, high is {found.about('high')}")
        with FakeServices() as fake:  # the SDK's own service with nothing configured
            self.assertEqual(sdk.reasoning_answer(fake.to_services(), *self.ROUTE), sdk.ReasoningAnswer(sdk.NO_ANSWER))
        self.show("unconfigured service: unavailable")

    def test_reasoning_discovery_never_borrows_from_another_route(self) -> None:
        found = self.ask((), **{"vendor/model-1": ("low", "high"), "model-1": ("high",)})
        self.assertEqual((found.state, found.about("high")), (sdk.EMPTY, sdk.UNPROVED))
        self.show("an empty answer while the same model on another provider lists high: high is unproved")

    def test_reasoning_discovery_tells_none_from_unset(self) -> None:
        with_none, without = self.ask(("none", "low")), self.ask(("low",))
        self.assertEqual([answer.about(level) for answer in (with_none, without) for level in ("none", None, "high")],
                         [sdk.LISTED, sdk.UNSET, sdk.NOT_LISTED, sdk.UNPROVED, sdk.UNSET, sdk.NOT_LISTED])
        self.assertEqual([self.ask(()).about(level) for level in ("none", None)], [sdk.UNPROVED, sdk.UNSET])
        self.assertEqual([store_kanban.normalize_reasoning_effort(value) for value in ("none", None)], ["none", None])
        self.show("none is listed only when the answer names it, unproved otherwise; an unset level is unset")

    def test_reasoning_discovery_relaxes_no_native_restriction(self) -> None:
        from hermes_cli import kanban_db

        started: list[Any] = []

        def old_create_task(conn: Any, *, title: str) -> None:
            started.append(title)

        self.assertEqual(self.ask(("low", "high")).about("high"), sdk.LISTED)
        with mock.patch.object(kanban_db, "create_task", old_create_task), self.assertRaisesRegex(ValueError, "does not accept"):
            store_kanban.require_reasoning_effort_support(["high"])
        self.assertEqual(self.ask(("low", "turbo")).about("turbo"), sdk.UNPROVED)
        with self.assertRaisesRegex(ValueError, "not a known level"):
            store_kanban.normalize_reasoning_effort("turbo")
        self.assertEqual(started, [])
        self.show("a listed level on a host without effort support is still refused natively; nothing started")


if __name__ == "__main__":
    unittest.main()
