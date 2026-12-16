"""Worker model-call observation (`metrics/observation.py`, `metrics/observation_store.py`,
`metrics/worker_observation.py`): real public ``pre_llm_call`` / ``post_compaction`` / ``post_api_request`` dispatch
through Hermes's `PluginManager`, exact board/Card/run/primary-loop attribution (retries separate, replays once,
background-review forks, children and unrelated sessions excluded, compaction rotations followed without parsing
opaque ids), bounded non-blocking loss handling (including an unreadable board), board-generation isolation,
snapshot-consistent paired reads, privacy, 30-day call expiry with surviving run summaries, and the public reader
contract.
"""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_watchdog_metrics_api import _kanban_conn

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import store_kanban  # noqa: E402
from factonio.metrics import observation as obs  # noqa: E402
from factonio.metrics import observation_store as store  # noqa: E402
from factonio.metrics import worker_observation as wo  # noqa: E402

DAY = 86_400.0
_HOOKS = ("pre_llm_call", "post_compaction", "post_api_request")
MAIN, CHILD, ROTATED = "sess-main-1", "sess-child-9", "sess-rotated-2"
TURN, TURN2 = "opaque-turn-A", "opaque-turn-B"  # never Hermes's private turn-id shape
TASK, WS, BOARD = "t_obs1", "acme-api-i7", "default"
SECRET = "sk-" + "Z" * 40
SENSITIVE = ("PROMPT-TEXT-123", "RESPONSE-TEXT-456", "TOOL-ARGS-789", SECRET, "api.example.test", MAIN, CHILD,
             ROTATED, TURN, "/home/")


def _admitted(run_id: int, session: str, board: str = BOARD, task: str = TASK, pid: int = 1) -> str:
    request = "kanban:" + json.dumps([board, task, run_id], separators=(",", ":"))
    return json.dumps({"db": "/home/x/state.db", "session_id": session, "request_id": request, "pid": pid})


def _seed(db: Path, now: float, *, task: str = TASK, assignee: str = "factonio", title: str = "[build] Unit",
          runs: tuple[tuple[int, str, Optional[float]], ...] = ((1, MAIN, None),)) -> None:
    """One Card plus ``(run_id, admitted session, ended_ago)`` runs started 1000 s ago."""
    with _kanban_conn(db) as conn:
        conn.execute("INSERT INTO tasks (id, title, assignee, status, tenant, skills, created_at) VALUES "
                     "(?, ?, ?, 'running', ?, ?, ?)", (task, title, assignee, WS, '["factonio:build"]', int(now) - 2000))
        for run_id, session, ended_ago in runs:
            ended = None if ended_ago is None else int(now - ended_ago)
            conn.execute("INSERT INTO task_runs (id, task_id, profile, status, started_at, ended_at) VALUES "
                         "(?, ?, 'factonio', 'running', ?, ?)", (run_id, task, int(now) - 1000, ended))
            conn.execute("INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES "
                         "(?, ?, 'owner_admitted', ?, ?)", (task, run_id, _admitted(run_id, session), int(now) - 999))


def _env(run_id: int = 1, **over: str) -> dict[str, str]:
    env = {"HERMES_PROFILE": "factonio", "HERMES_SESSION_SOURCE": "kanban", "HERMES_KANBAN_BOARD": BOARD,
           "HERMES_KANBAN_TASK": TASK, "HERMES_KANBAN_RUN_ID": str(run_id), "HERMES_TENANT": WS}
    env.update(over)
    return env


def _turn(session: str = MAIN, turn: str = TURN) -> dict[str, Any]:
    """A realistic ``pre_llm_call`` payload (prompt and history included)."""
    return dict(session_id=session, task_id=TASK, turn_id=turn, user_message="PROMPT-TEXT-123",
                conversation_history=[{"role": "user", "content": "PROMPT-TEXT-123"}], is_first_turn=True,
                model="claude-opus-4", platform="cli", parent_session_id="", sender_id="")


def _compaction(old: str, new: str) -> dict[str, Any]:
    return dict(session_id=new, old_session_id=old, kind="summarize", reason="pre_api", before_tokens=9000,
                after_tokens=900, messages_removed=40)


def _call(rid: str, *, session: str = MAIN, turn: Optional[str] = TURN, ago: float = 100.0, dur: float = 2.0,
          out: Any = 120, now: Optional[float] = None) -> dict[str, Any]:
    """A realistic ``post_api_request`` payload, sensitive fields included."""
    start = (now or time.time()) - ago
    return dict(task_id=TASK, turn_id=turn, api_request_id=f"{session}-req-{rid}", session_id=session, platform="cli",
                model="claude-opus-4", provider="anthropic", base_url=f"https://api.example.test/v1?key={SECRET}",
                api_mode="anthropic_messages", api_call_count=1, api_duration=dur, started_at=start,
                ended_at=start + dur, first_chunk_at=None, finish_reason="tool_calls", message_count=3,
                response_model="claude-opus-4-x", response={"content": "RESPONSE-TEXT-456",
                                                            "tool_calls": [{"args": "TOOL-ARGS-789"}]},
                usage=None if out is None else {"input_tokens": 9, "output_tokens": out}, context_length=1,
                assistant_message=mock.Mock(content="PROMPT-TEXT-123"), assistant_content_chars=17,
                assistant_tool_call_count=1, moa_references=None)


def _summaries(home: Path) -> dict[str, obs.RunSummary]:
    status, found = store.read_run_summaries(_all_keys(home), db_path=home / "plugin-data/factonio/observations.db")
    assert status == "ok", status
    return found


def _all_keys(home: Path) -> list[str]:
    path = home / "plugin-data/factonio/observations.db"
    if not path.exists():
        return []
    with sqlite3.connect(path) as conn:
        return [r[0] for r in conn.execute("SELECT run_key FROM runs")]


def _by_run(home: Path) -> dict[int, obs.RunSummary]:
    return {s.run_id: s for s in _summaries(home).values()}


def _worker_profile(root: Path) -> Path:
    """``<root>/profiles/factonio`` with Factonio enabled: the dedicated worker profile's own Hermes home."""
    profile = root / "profiles" / "factonio"
    (profile / "plugins").mkdir(parents=True)
    os.symlink(str(PLUGIN_ROOT), str(profile / "plugins" / "factonio"))
    (profile / "config.yaml").write_text("plugins:\n  enabled:\n    - factonio\n", encoding="utf-8")
    return profile


def _context(binding: obs.WorkerBinding, db: Optional[Path] = None) -> obs.RunContext:
    task, run, event, generation = store_kanban.query_run_attribution(
        db or store_kanban.resolve_kanban_db_path(binding.board), binding.task_id, binding.run_id)
    ctx = obs.run_context(binding, task, run, obs.admission_record(binding.board, binding.task_id, binding.run_id,
                                                                   event), generation)
    assert ctx is not None
    return ctx


def _boards(paths: dict[str, Path]) -> Any:
    """Board attribution by slug without reading ``os.environ`` on the writer thread (tests swap the worker env
    per call on the main thread, which a real worker never does)."""
    def attribution(binding: obs.WorkerBinding) -> Any:
        if binding.board not in paths:
            raise FileNotFoundError(binding.board)
        return store_kanban.query_run_attribution(paths[binding.board], binding.task_id, binding.run_id)
    return attribution


def _fact(rid: str, now: float, **kw: Any) -> obs.CallFact:
    fact = obs.call_fact(_call(rid, now=now, **kw))
    assert fact is not None
    return fact


class _HookCase(unittest.TestCase):
    """A real Hermes `PluginManager` with Factonio loaded in an isolated home and a fresh `Observer` per test."""

    def setUp(self) -> None:
        from hermes_cli.plugins import PluginManager

        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        stack.enter_context(mock.patch.dict(os.environ, {"HERMES_HOME": str(_worker_profile(self.home))}))
        self.now = time.time()
        _seed(self.home / "kanban.db", self.now, runs=((1, MAIN, 600.0), (2, MAIN + "b", None)))
        self.mgr = PluginManager()
        self.mgr.discover_and_load(force=True)
        # The loader imports the plugin under its own package name: patch the observer of that very module.
        hooks = [cb for cb in self.mgr._hooks["post_api_request"] if "worker_observation" in cb.__module__]
        loaded = sys.modules[hooks[0].__module__]
        self.observer = loaded.Observer(idle_exit_s=0.05, attribution=_boards({BOARD: self.home / "kanban.db"}))
        stack.enter_context(mock.patch.object(loaded, "OBSERVER", self.observer))

    def fire(self, payload: dict[str, Any], env: Optional[dict[str, str]] = None,
             hook: str = "post_api_request") -> list[Any]:
        with mock.patch.dict(os.environ, env or _env()):
            return self.mgr.invoke_hook(hook, **payload)

    def turn(self, session: str = MAIN, turn: str = TURN, env: Optional[dict[str, str]] = None) -> list[Any]:
        return self.fire(_turn(session, turn), env, "pre_llm_call")

    def settle(self) -> None:
        self.observer.flush(5.0)
        self.observer.stopping = False


class TestObservationPublicHook(_HookCase):
    def test_observation_records_exact_runs_follows_compaction_and_counts_a_replay_once(self):
        self.assertEqual(self.turn(), [])  # no injected context
        first = _call("a", ago=900, now=self.now)
        self.assertEqual(self.fire(first), [])
        self.fire(first)  # replay
        self.fire(_call("b", ago=800, dur=4.0, out=300, now=self.now))
        # A mid-turn compaction rotated the session; the turn continues, and the next turn starts, in the new one.
        self.assertEqual(self.fire(_compaction(MAIN, ROTATED), hook="post_compaction"), [])
        self.fire(_call("d", session=ROTATED, ago=700, dur=1.0, out=30, now=self.now))
        self.turn(ROTATED, TURN2)
        self.fire(_call("e", session=ROTATED, turn=TURN2, ago=650, dur=1.0, out=50, now=self.now))
        self.turn(MAIN + "b", "turn-r2", _env(run_id=2))
        self.fire(_call("c", session=MAIN + "b", turn="turn-r2", ago=50, now=self.now), _env(run_id=2))  # retry
        self.settle()
        runs = _by_run(self.home)
        self.assertEqual(sorted(runs), [1, 2])
        one = runs[1]
        self.assertEqual((one.calls, one.duration_sum, one.output_sum, one.output_calls), (4, 8.0, 500, 4))
        self.assertEqual((one.task_id, one.workstream, one.phase, one.route, one.model),
                         (TASK, WS, "build", "anthropic", "claude-opus-4"))
        self.assertTrue(one.complete)
        self.assertEqual(runs[2].calls, 1)
        self.assertNotEqual(one.key, runs[2].key)

    def test_observation_excludes_forks_children_unrelated_profile_and_title_only_contexts(self):
        self.turn()
        # A background-review fork shares the admitted session but never fires pre_llm_call for its turn, even when
        # its turn id looks like Hermes's ``<session>:<task>:<hex>`` shape.
        self.fire(_call("fork", turn="fork-turn", ago=900, now=self.now))
        self.fire(_call("fork2", turn=f"{MAIN}:{TASK}:0a1b2c3d", ago=900, now=self.now))
        self.fire(_call("noturn", turn=None, ago=900, now=self.now))
        self.turn(CHILD, "child-turn")  # a delegated child: its own session
        self.fire(_call("child", session=CHILD, turn="child-turn", ago=900, now=self.now))
        self.fire(_call("child-main-turn", session=CHILD, turn=TURN, ago=900, now=self.now))
        self.fire(_compaction(CHILD, "sess-child-rot"), hook="post_compaction")
        self.fire(_call("child-rot", session="sess-child-rot", turn="child-turn", ago=900, now=self.now))
        self.fire(_compaction("", MAIN), hook="post_compaction")  # in place: no rotation
        self.fire(_call("p", now=self.now), _env(HERMES_PROFILE="default"))
        self.fire(_call("s", now=self.now), _env(HERMES_SESSION_SOURCE="cli"))
        self.fire(_call("x", now=self.now), _env(HERMES_TENANT="other-ws"))
        self.fire(_call("b", now=self.now), _env(HERMES_KANBAN_BOARD="other-board"))
        self.fire(_call("r", now=self.now), _env(run_id=2))  # run 2 admitted a different session
        self.fire(_call("late", ago=1, now=self.now))  # run 1 ended 600 s ago: outside its run
        self.mgr.invoke_hook("post_auxiliary_call", **_call("aux", now=self.now))
        self.mgr.invoke_hook("post_api_request", **_call("noenv", now=self.now))  # outside any worker binding
        _seed(self.home / "kanban.db", self.now, task="t_title", assignee="default", runs=((7, MAIN, None),))
        self.fire(_call("t", now=self.now), _env(run_id=7, HERMES_KANBAN_TASK="t_title"))
        self.settle()
        self.assertEqual(_all_keys(self.home), [])

    def test_observation_invalid_event_of_the_primary_loop_is_loss_not_a_sample(self):
        self.turn()
        self.fire(_call("ok", ago=900, now=self.now))
        for bad in ({"api_duration": float("nan")}, {"api_duration": True}, {"usage": {"output_tokens": -1}},
                    {"usage": {"output_tokens": 1.5}}, {"started_at": "1800000000"}, {"api_request_id": "x" * 513}):
            self.fire({**_call("bad", ago=900, now=self.now), **bad})
        self.fire({**_call("child-bad", session=CHILD, now=self.now), "api_duration": -1})
        self.fire({**_call("fork-bad", turn="fork-turn", now=self.now), "api_duration": -1})
        self.settle()
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost, run.complete), (1, 6, False))

    def test_observation_overflowing_or_hostile_numbers_of_the_primary_loop_are_loss_not_silence(self):
        """Code Check control: 10**400 timing (float() overflows) is loss, never a dropped event and a complete run."""
        self.turn()
        self.fire(_call("ok", ago=900, now=self.now))
        for key in ("api_duration", "started_at", "ended_at"):
            self.assertEqual(self.fire({**_call("big-" + key, ago=900, now=self.now), key: 10**400}), [])
        self.settle()
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost, run.complete), (1, 3, False))

        class Hostile(int):
            def __float__(self) -> float:
                raise ValueError("hostile")

        class Exploding(dict):
            def get(self, *args: Any) -> Any:
                raise RuntimeError("hostile usage")

        for bad in ({"started_at": -10**400}, {"api_duration": Hostile(2)}, {"usage": Exploding()},
                    {"usage": {"output_tokens": 10**400}}):
            self.fire({**_call("bad", ago=900, now=self.now), **bad})
        self.fire({**_call("child-big", session=CHILD, now=self.now), "api_duration": 10**400})  # not this loop
        self.fire({**_call("fork-big", turn="fork-turn", now=self.now), "started_at": 10**400})
        self.settle()
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost, run.complete), (1, 7, False))

    def test_observation_missing_usage_stays_missing_and_zero_is_ambiguous(self):
        self.turn()
        self.fire(_call("n", ago=900, out=None, now=self.now))
        self.fire(_call("z", ago=800, out=0, now=self.now))
        self.settle()
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.duration_calls, run.output_calls, run.output_sum, run.ambiguous_output),
                         (2, 2, 0, 0, 1))

    def test_observation_stores_no_private_payload_and_logs_nothing_sensitive(self):
        with self.assertLogs("factonio", level="DEBUG") as logs:
            logging_probe = __import__("logging").getLogger("factonio.probe")
            logging_probe.debug("probe")
            self.turn()
            self.fire(_call("a", ago=900, now=self.now))
            self.fire({**_call("b", ago=900, now=self.now), "provider": f"https://{SECRET}"})
            self.fire(_compaction(MAIN, ROTATED), hook="post_compaction")
            self.settle()
        dump = "\n".join(sqlite3.connect(self.home / "plugin-data/factonio/observations.db").iterdump())
        for needle in SENSITIVE:
            self.assertNotIn(needle, dump)
            self.assertNotIn(needle, "\n".join(logs.output))
        self.assertEqual(_by_run(self.home)[1].route, "mixed")
        mode = (self.home / "plugin-data/factonio/observations.db").stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)


class TestObservationBoundedFailure(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        self.now = time.time()
        _seed(self.home / "kanban.db", self.now)
        stack.enter_context(mock.patch.dict(os.environ, _env()))  # one stable worker env, as in a real worker
        self.db = self.home / "plugin-data/factonio/observations.db"
        self.binding = obs.WorkerBinding(BOARD, TASK, 1, WS)

    def _hooks(self, observer: wo.Observer) -> Any:
        import factonio

        ctx = mock.Mock(profile_name="factonio")
        factonio._register_worker_observation(ctx, observer)
        registered = {c.args[0]: c.args[1] for c in ctx.register_hook.call_args_list}
        self.assertEqual(sorted(registered), sorted(_HOOKS))

        def fire(payload: dict[str, Any], hook: str = "post_api_request") -> Any:
            return registered[hook](**payload)
        return fire

    def _writer(self) -> Any:
        return lambda *a, **k: store.record_calls(*a, db_path=self.db, **k)

    def test_observation_full_queue_never_waits_and_records_the_loss(self):
        gate = threading.Event()

        def slow_write(*args: Any, **kwargs: Any) -> Any:
            gate.wait(5)
            return store.record_calls(*args, db_path=self.db, **kwargs)

        observer = wo.Observer(write=slow_write, idle_exit_s=0.05)
        fire = self._hooks(observer)
        fire(_turn(), "pre_llm_call")
        fire(_turn(CHILD, "child-turn"), "pre_llm_call")
        started, flood = time.monotonic(), wo.QUEUE_MAX + wo.BATCH_MAX + 40  # more than the writer can hold
        for i in range(flood):
            self.assertIsNone(fire(_call(f"q{i}", ago=500 - i * 0.1, now=self.now)))
        for i in range(30):  # a child's dropped calls are not this run's loss
            fire(_call(f"c{i}", session=CHILD, turn="child-turn", ago=400, now=self.now))
        self.assertLess(time.monotonic() - started, 2.0)
        with observer.lock:
            self.assertGreater(sum(sum(p.counts.values()) for p in observer.pending.values()), 0)
        gate.set()
        observer.flush(10.0)
        run = next(iter(_by_run(self.home).values()))
        self.assertEqual(run.calls + run.lost, flood)
        self.assertGreater(run.lost, 0)
        self.assertFalse(run.complete)
        self.assertEqual([t.name for t in threading.enumerate() if t.name == "factonio-observation-writer"], [])

    def test_observation_board_read_failure_after_attribution_is_loss_and_never_complete(self):
        """Code Check control: a transient board failure between two attributed calls never reads as complete."""
        lookups = 0

        def flaky(binding: obs.WorkerBinding) -> Any:
            nonlocal lookups
            lookups += 1
            if lookups == 2:
                raise sqlite3.OperationalError("database is locked")
            return wo._board_attribution(binding)

        observer = wo.Observer(attribution=flaky, write=self._writer())
        observer.drain([(self.binding, obs.TurnMarker(MAIN, TURN)), (self.binding, _fact("first", self.now))])
        observer.drain([(self.binding, _fact("lost", self.now)),
                        (self.binding, _fact("child", self.now, session=CHILD, turn="child-turn"))])
        observer.drain([(self.binding, _fact("later", self.now))])
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost, run.complete), (2, 1, False))

    def test_observation_board_that_stops_proving_a_proven_run_records_loss_not_silence(self):
        rows = list(wo._board_attribution(self.binding))
        answers = [rows, [{**rows[0], "assignee": "default"}, *rows[1:]], rows]
        observer = wo.Observer(attribution=lambda b: answers.pop(0), write=self._writer())
        observer.drain([(self.binding, obs.TurnMarker(MAIN, TURN)), (self.binding, _fact("a", self.now))])
        observer.drain([(self.binding, _fact("b", self.now))])
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost, run.complete), (1, 1, False))
        fresh = wo.Observer(attribution=lambda b: ({**rows[0], "assignee": "default"}, *rows[1:]),
                            write=self._writer())
        fresh.drain([(self.binding, obs.TurnMarker(MAIN, TURN)), (self.binding, _fact("c", self.now))])
        self.assertEqual(_by_run(self.home)[1].calls, 1)  # never proven in that process: nothing attributed

    def test_observation_board_unreadable_before_attribution_keeps_pending_loss_until_proven(self):
        down = True

        def board(binding: obs.WorkerBinding) -> Any:
            if down:
                raise sqlite3.DatabaseError("file is not a database")
            return wo._board_attribution(binding)

        observer = wo.Observer(attribution=board, write=self._writer())
        observer.drain([(self.binding, obs.TurnMarker(MAIN, TURN)), (self.binding, obs.TurnMarker(CHILD, "ct")),
                        (self.binding, _fact("a", self.now)), (self.binding, _fact("b", self.now)),
                        (self.binding, _fact("child", self.now, session=CHILD, turn="ct"))])
        self.assertEqual(_all_keys(self.home), [])  # never attributed: nothing claims coverage
        self.assertEqual(sum(observer.pending[self.binding].counts.values()), 3)
        down = False
        observer.drain([(self.binding, _fact("c", self.now))])
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost, run.complete), (1, 2, False))
        self.assertEqual(observer.pending, {})

    def test_observation_carried_loss_settles_when_idle_without_later_traffic(self):
        """A failed write and its immediate loss-only retry leave carried loss; the idle writer records it before
        exiting (the call facts themselves are never retried)."""
        failures = [sqlite3.OperationalError("database is locked")] * 2

        def flaky(*args: Any, **kwargs: Any) -> Any:
            if failures:
                raise failures.pop()
            return store.record_calls(*args, db_path=self.db, **kwargs)

        observer = wo.Observer(write=flaky, idle_exit_s=0.05)
        fire = self._hooks(observer)
        fire(_turn(), "pre_llm_call")
        fire(_call("final", ago=900, now=self.now))
        writer = observer.thread
        if writer is not None:
            writer.join(5.0)  # exits on its own once idle: no flush, no later traffic
        run = _by_run(self.home)[1]
        self.assertEqual((failures, run.calls, run.lost, run.complete), ([], 0, 1, False))
        self.assertEqual(observer.carried, {})
        down = wo.Observer(write=mock.Mock(side_effect=sqlite3.OperationalError("locked")), idle_exit_s=0.05)
        self._hooks(down)(_call("never", ago=900, now=self.now))
        started = time.monotonic()
        down.flush(5.0)  # a store that never recovers still lets the writer exit within its deadline
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertIsNone(down.thread)

    def test_observation_pending_restore_after_a_failed_lookup_stays_within_pending_max(self):
        # Lost primary markers (loss once the run is proven) and child markers (never), each from distinct sessions
        # so that merging cannot keep them all: the excess is unclassifiable, hence carried as loss.
        primary = [(obs.LostEvent(MAIN, f"t{i}", marker=True), 1) for i in range(wo.PENDING_MAX)]
        children = [(obs.LostEvent(f"child-{i}", None, marker=True), 1) for i in range(wo.PENDING_MAX)]
        down = True

        def board(binding: obs.WorkerBinding) -> Any:
            if down:  # hooks defer a full bound of new evidence while the writer's lookup is in flight
                with observer.lock:
                    observer._defer_locked(binding, primary)
                raise sqlite3.OperationalError("database is locked")
            return wo._board_attribution(binding)

        observer = wo.Observer(attribution=board, write=self._writer())
        with observer.lock:
            observer._defer_locked(self.binding, children)
        for _ in range(3):
            observer._settle_pending()
            self.assertLessEqual(len(observer.pending[self.binding].counts), wo.PENDING_MAX)
        pending = observer.pending[self.binding].counts
        self.assertEqual(sum(pending.values()) + observer.carried[self.binding], 4 * wo.PENDING_MAX)
        # Older entries keep their place: primary evidence past PENDING_MAX distinct child sessions is unclassifiable.
        self.assertEqual(observer.carried[self.binding], 3 * wo.PENDING_MAX)
        down = False
        observer._settle_pending()
        self.assertEqual(_by_run(self.home)[1].lost, 3 * wo.PENDING_MAX)  # each primary event counted once

    def _saturated(self, flood: list[Any]) -> obs.RunSummary:
        """Hold the real writer in its store write on a second primary call, offer ``flood`` past the queue and the
        pending bound, release it and flush (Code Check saturation fixture)."""
        observer = wo.Observer(attribution=_boards({BOARD: self.home / "kanban.db"}), write=self._writer())
        observer.drain([(self.binding, obs.TurnMarker(MAIN, TURN)), (self.binding, _fact("main", self.now))])
        entered, release, write = threading.Event(), threading.Event(), observer.write

        def held(*args: Any, **kwargs: Any) -> Any:
            entered.set()
            release.wait(5)
            return write(*args, **kwargs)

        observer.write = held
        observer.offer((self.binding, _fact("main2", self.now)))
        self.assertTrue(entered.wait(5))
        try:
            for payload in flood:
                observer.offer((self.binding, payload))
        finally:
            release.set()
        observer.flush(5.0)
        return _by_run(self.home)[1]

    def test_observation_unrelated_overload_never_counts_as_primary_loss(self):
        n = wo.QUEUE_MAX + wo.PENDING_MAX + 300
        floods = {
            "child": [obs.TurnMarker(CHILD, "ct")] + [_fact(f"c{i}", self.now, session=CHILD, turn="ct",
                                                            ago=300 - i * 0.01) for i in range(n)],
            "fork": [_fact(f"f{i}", self.now, turn="fork-turn", ago=300 - i * 0.01) for i in range(n)],
            "many children": [p for i in range(n) for p in (
                obs.TurnMarker(f"child-{i % 40}", f"ct-{i}"),
                _fact(f"m{i}", self.now, session=f"child-{i % 40}", turn=f"ct-{i}", ago=300 - i * 0.01))],
        }
        for name, flood in floods.items():
            with self.subTest(name):
                run = self._saturated(flood)  # replays of "main"/"main2" count once across subtests
                self.assertEqual((run.calls, run.lost, run.complete), (2, 0, True))

    def test_observation_primary_loss_under_pressure_is_counted_beside_unrelated_overload(self):
        flood: list[Any] = [obs.TurnMarker(CHILD, "ct")]
        primary = 0
        for i in range(wo.QUEUE_MAX + wo.PENDING_MAX + 300):
            flood.append(_fact(f"c{i}", self.now, session=CHILD, turn="ct", ago=300 - i * 0.01))
            if i % 4 == 0:
                flood.append(_fact(f"p{i}", self.now, ago=300 - i * 0.01))
                primary += 1
        run = self._saturated(flood)
        self.assertGreater(run.lost, 0)
        self.assertEqual(run.calls + run.lost, 2 + primary)  # every primary call stored or lost, no child counted
        self.assertFalse(run.complete)

    def test_observation_unreadable_board_overflow_recovers_with_only_primary_loss(self):
        down = True

        def board(binding: obs.WorkerBinding) -> Any:
            if down:
                raise sqlite3.OperationalError("database is locked")
            return wo._board_attribution(binding)

        observer = wo.Observer(attribution=board, write=self._writer())
        batch: list[Any] = [obs.TurnMarker(MAIN, TURN), obs.TurnMarker(CHILD, "ct")]
        batch += [_fact(f"c{i}", self.now, session=CHILD, turn="ct", ago=300 - i * 0.01) for i in range(600)]
        batch += [_fact(f"f{i}", self.now, turn="fork-turn", ago=200 - i * 0.01) for i in range(300)]
        batch += [_fact(f"p{i}", self.now, ago=100 - i * 0.01) for i in range(20)]
        observer.drain([(self.binding, p) for p in batch])
        self.assertEqual((observer.carried.get(self.binding, 0), _all_keys(self.home)), (0, []))
        self.assertLessEqual(len(observer.pending[self.binding].counts), wo.PENDING_MAX)
        down = False
        observer.drain([(self.binding, _fact("after", self.now))])
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost, run.complete), (1, 20, False))

    def test_observation_lost_markers_mark_only_their_own_lineage_incomplete(self):
        observer = wo.Observer(write=self._writer())
        with observer.lock:
            observer._defer_locked(self.binding, [(obs.as_lost(obs.TurnMarker(CHILD, "ct")), 1),
                                                  (obs.as_lost(obs.Rotation(CHILD, "x")), 1)])
        observer.drain([(self.binding, obs.TurnMarker(MAIN, TURN)), (self.binding, _fact("a", self.now))])
        self.assertTrue(_by_run(self.home)[1].complete)
        with observer.lock:
            observer._defer_locked(self.binding, [(obs.as_lost(obs.Rotation(MAIN, ROTATED)), 1)])
        observer.drain([(self.binding, _fact("b", self.now))])
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost), (2, 1))

    def test_observation_locked_or_damaged_store_and_board_never_reach_the_hook(self):
        observer = wo.Observer(write=self._writer(), idle_exit_s=0.05)
        fire = self._hooks(observer)
        fire(_turn(), "pre_llm_call")
        store.record_calls(_context(self.binding), [], now=self.now, db_path=self.db)
        locker = sqlite3.connect(self.db, isolation_level=None)
        locker.execute("BEGIN EXCLUSIVE")
        fire(_call("locked", ago=900, now=self.now))
        observer.flush(5.0)
        locker.execute("ROLLBACK")
        locker.close()
        observer.stopping = False
        fire(_call("after", ago=800, now=self.now))
        observer.flush(5.0)
        run = next(iter(_by_run(self.home).values()))
        self.assertEqual((run.calls, run.lost), (1, 1))
        self.db.write_bytes(b"not a database" * 100)
        for suffix in ("-wal", "-shm"):
            Path(f"{self.db}{suffix}").unlink(missing_ok=True)
        observer.stopping = False
        self.assertIsNone(fire(_call("damaged", ago=700, now=self.now)))
        observer.flush(5.0)
        self.assertEqual(store.read_run_summaries(["x"], db_path=self.db)[0], "unavailable")
        broken = wo.Observer(attribution=mock.Mock(side_effect=sqlite3.OperationalError("locked")), idle_exit_s=0.05)
        self.assertIsNone(self._hooks(broken)(_call("board", now=self.now)))
        broken.flush(5.0)

    def test_observation_registration_is_all_or_nothing_and_survives_a_host_without_a_hook(self):
        import factonio

        ctx = mock.Mock(profile_name="factonio")
        ctx.register_hook.side_effect = [None, ValueError("unknown hook post_compaction")]
        self.assertIsNone(factonio._register_worker_observation(ctx))
        partial = ctx.register_hook.call_args_list[0].args[1]
        offered = mock.Mock()
        with mock.patch.object(wo, "OBSERVER", offered), mock.patch.dict(os.environ, _env()):
            self.assertIsNone(partial(**_turn()))
        offered.offer.assert_not_called()  # the observer stays off rather than miscounting
        hooks = wo.ObservationHooks(mock.Mock(profile_name="factonio"),
                                    mock.Mock(offer=mock.Mock(side_effect=RuntimeError("boom"))))
        hooks.activate()
        with mock.patch.dict(os.environ, _env()):
            for name in _HOOKS:
                self.assertIsNone(hooks.callback(name)(**_call("x", now=self.now)))
                self.assertIsNone(hooks.callback(name)())


class TestObservationBoardGeneration(unittest.TestCase):
    """Code Check control: colliding IDs and timestamps on independent or replaced boards never join."""

    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        self.now = time.time()
        self.binding = obs.WorkerBinding(BOARD, TASK, 1, WS)
        self.db = self.home / "lineage.db"

    def _board(self, name: str) -> Path:
        path = self.home / name
        _seed(path, self.now)  # identical rows, including the admission payload
        return path

    def _record(self, board: Path, rid: str) -> obs.RunContext:
        ctx = _context(self.binding, board)
        store.record_calls(ctx, [_fact(rid, self.now)], now=self.now, db_path=self.db)
        return ctx

    def test_observation_independent_boards_with_colliding_metadata_stay_separate(self):
        keys = [self._record(self._board(name), name).key for name in ("board-a.db", "board-b.db")]
        self.assertNotEqual(keys[0], keys[1])
        status, found = store.read_run_summaries(keys, db_path=self.db)
        self.assertEqual((status, sorted(s.calls for s in found.values())), ("ok", [1, 1]))

    def test_observation_same_path_replacement_is_a_new_generation(self):
        live = self._board("kanban-live.db")
        before = self._record(live, "old-generation")
        os.replace(self._board("kanban-restored.db"), live)  # identical rows restored over the same path
        after = self._record(live, "new-generation")
        self.assertNotEqual(before.key, after.key)
        found = store.read_run_summaries([before.key, after.key], db_path=self.db)[1]
        self.assertEqual(sorted(s.calls for s in found.values()), [1, 1])

    def test_observation_admission_identity_separates_otherwise_identical_runs(self):
        gen, row = store_kanban.board_generation(self._board("k.db")), {"id": 1, "created_at": self.now}
        first = obs.admission_record(BOARD, TASK, 1, {**row, "payload": _admitted(1, MAIN, pid=10)})
        second = obs.admission_record(BOARD, TASK, 1, {**row, "payload": _admitted(1, MAIN, pid=11)})
        assert first is not None and second is not None
        args = (gen, BOARD, TASK, self.now - 5, 1, self.now)
        self.assertNotEqual(obs.run_key(*args, first), obs.run_key(*args, second))
        self.assertNotEqual(obs.run_key(*args, first), obs.run_key(gen + "x", *args[1:], first))

    def test_observation_board_replaced_during_the_read_fails_closed(self):
        live = self._board("kanban-live.db")
        replacement = self._board("kanban-next.db")
        real = store_kanban.open_kanban_ro

        def swap(path: Any, **kw: Any) -> Any:
            conn = real(path, **kw)
            os.replace(replacement, live)
            return conn

        with mock.patch.object(store_kanban, "open_kanban_ro", swap):
            with self.assertRaises(sqlite3.OperationalError):
                store_kanban.query_run_attribution(live, TASK, 1)
        observer = wo.Observer(attribution=lambda b: store_kanban.query_run_attribution(self.home / "gone.db", TASK, 1))
        self.assertIs(observer._context(self.binding), wo._TRANSIENT)


class TestObservationRetention(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = stack.enter_context(isolated_hermes_home())
        self.now = time.time()
        _seed(self.home / "kanban.db", self.now)
        self.db = self.home / "plugin-data/factonio/observations.db"
        binding = obs.worker_binding(_env(), None, WS)
        assert binding is not None
        self.ctx = _context(binding)

    def _fact(self, rid: str, ended_ago: float) -> obs.CallFact:
        return _fact(rid, self.now, ago=ended_ago + 2.0)

    def _physical_calls(self) -> int:
        with sqlite3.connect(self.db) as conn:
            return conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0]

    def test_observation_calls_expire_after_30_days_and_summaries_survive(self):
        ctx = obs.RunContext(**{**self.ctx.__dict__, "started_at": self.now - 40 * DAY})
        store.record_calls(ctx, [self._fact("old", 29 * DAY), self._fact("new", 10 * DAY)], now=self.now,
                           db_path=self.db)
        later = self.now + 2 * DAY
        state, summary, calls = store.read_run_calls(ctx.key, now=later, db_path=self.db)
        self.assertEqual((state, len(calls), summary and summary.calls), ("partial", 1, 2))
        self.assertEqual(self._physical_calls(), 2)  # a read never prunes
        state, summary, calls = store.read_run_calls(ctx.key, now=self.now + 21 * DAY, db_path=self.db)
        self.assertEqual((state, calls, summary and summary.output_sum), ("expired", [], 240))
        store.record_calls(ctx, [self._fact("old", 29 * DAY)], now=self.now + 21 * DAY, db_path=self.db)  # replay
        self.assertEqual(self._physical_calls(), 0)  # pruned on the next write pass
        kept = store.read_run_summaries([ctx.key], db_path=self.db)[1][ctx.key]
        self.assertEqual((kept.calls, kept.duration_sum, kept.output_sum), (2, 4.0, 240))

    def test_observation_paired_detail_read_is_one_snapshot_under_a_concurrent_commit(self):
        """Code Check control: a real writer commit between the summary and call SELECTs never mixes revisions."""
        store.record_calls(self.ctx, [self._fact("first", 30)], now=self.now, db_path=self.db)
        real, case = store._open_ro, self

        class Interleave:
            def __init__(self, conn: Any) -> None:
                self.conn = conn

            def __getattr__(self, name: str) -> Any:
                return getattr(self.conn, name)

            def execute(self, sql: str, args: Any = ()) -> Any:
                result = self.conn.execute(sql, args)
                if sql.startswith("SELECT * FROM runs"):
                    row = result.fetchone()
                    store.record_calls(case.ctx, [case._fact("second", 20)], now=case.now, db_path=case.db)
                    return mock.Mock(fetchone=mock.Mock(return_value=row))
                return result

        with mock.patch.object(store, "_open_ro", lambda p: Interleave(real(p))):
            state, summary, calls = store.read_run_calls(self.ctx.key, now=self.now, db_path=self.db)
        self.assertEqual((state, summary and summary.calls, len(calls)), ("ok", 1, 1))
        state, summary, calls = store.read_run_calls(self.ctx.key, now=self.now, db_path=self.db)
        self.assertEqual((state, summary and summary.calls, len(calls)), ("ok", 2, 2))

    def test_observation_detail_states_and_hostile_rows(self):
        self.assertEqual(store.read_run_calls("k", now=self.now, db_path=self.db)[0], "unavailable")
        self.assertEqual(store.read_run_summaries(["k"], db_path=self.db), ("missing", {}))
        store.record_calls(self.ctx, [self._fact("a", 10)], now=self.now, db_path=self.db)
        self.assertEqual(store.read_run_calls(self.ctx.key, now=self.now, db_path=self.db)[0], "ok")
        with sqlite3.connect(self.db) as conn:
            conn.execute("UPDATE runs SET duration_sum = ?", (float("inf"),))  # REAL accepts inf; NaN reads as NULL
        self.assertEqual(store.read_run_summaries([self.ctx.key], db_path=self.db), ("ok", {}))
        self.assertEqual(store.read_run_calls(self.ctx.key, now=self.now, db_path=self.db)[0], "unavailable")
        self.db.unlink()
        self.db.symlink_to(self.home / "kanban.db")
        with self.assertRaises(OSError):
            store.record_calls(self.ctx, [], now=self.now, db_path=self.db)
        self.assertEqual(store.read_run_summaries(["k"], db_path=self.db)[0], "unavailable")

    def test_observation_existing_store_is_made_owner_private_before_use(self):
        store.record_calls(self.ctx, [self._fact("a", 10)], now=self.now, db_path=self.db)
        wal = Path(f"{self.db}-wal")
        wal.touch()
        for path in (self.db, wal):
            path.chmod(0o644)  # e.g. restored from a backup
        store._open_rw(self.db).close()  # SQLite removes the WAL when its last connection closes
        self.assertEqual([p.stat().st_mode & 0o777 for p in (self.db, wal)], [0o600, 0o600])
        store.record_calls(self.ctx, [self._fact("b", 10)], now=self.now, db_path=self.db)
        self.assertEqual(store.read_run_summaries([self.ctx.key], db_path=self.db)[1][self.ctx.key].calls, 2)
        self.db.chmod(0o644)
        with mock.patch.object(store.os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaises(OSError):  # another user's store is never written or re-permissioned
                store.record_calls(self.ctx, [self._fact("c", 10)], now=self.now, db_path=self.db)
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o644)

    def test_observation_reader_recomputes_the_run_key_from_board_rows(self):
        board = self.home / "kanban.db"
        with sqlite3.connect(board) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT t.created_at, r.started_at, e.id, e.created_at AS at, e.payload FROM tasks t "
                               "JOIN task_runs r ON r.task_id = t.id JOIN task_events e ON e.run_id = r.id "
                               "AND e.kind = 'owner_admitted' WHERE r.id = 1").fetchone()
        admission = obs.admission_record(BOARD, TASK, 1, {"id": row["id"], "created_at": row["at"],
                                                          "payload": row["payload"]})
        assert admission is not None
        generation = store_kanban.board_generation(board)
        args = (BOARD, TASK, row["created_at"], 1, row["started_at"], admission)
        self.assertEqual(obs.run_key(generation, *args), self.ctx.key)
        self.assertNotEqual(obs.run_key(generation, "other", *args[1:]), self.ctx.key)
        self.assertNotEqual(obs.run_key(generation, BOARD, TASK, row["created_at"] + 1, *args[3:]), self.ctx.key)


_POSITIVE_CONTROL = """
import json, sys, time
from hermes_cli.plugins import PluginManager
from factonio.metrics import observation as obs, observation_store as store, worker_observation as wo
from factonio.foundation import store_kanban as sk
stage, now = sys.argv[1], float(sys.argv[2])
binding = obs.WorkerBinding("default", "t_obs1", 1, "acme-api-i7")
if stage == "fire":
    m = PluginManager()
    m.discover_and_load(force=True)
    for hook, payload in json.loads(sys.argv[3]):
        m.invoke_hook(hook, **payload)
else:
    task, run, event, gen = sk.query_run_attribution(sk.resolve_kanban_db_path("default"), "t_obs1", 1)
    ctx = obs.run_context(binding, task, run, obs.admission_record("default", "t_obs1", 1, event), gen)
    status, found = store.read_run_summaries([ctx.key])
    state, summary, calls = store.read_run_calls(ctx.key, now=now)
    print(json.dumps({"status": status, "calls": found[ctx.key].calls, "lost": found[ctx.key].lost,
                      "complete": found[ctx.key].complete, "detail": state, "detail_calls": len(calls)}))
"""


class TestObservationShortLivedWorker(unittest.TestCase):
    def test_observation_public_positive_control_in_fresh_worker_processes(self):
        """Fresh processes, public hooks only: a primary turn across a compaction is observed and readable; a
        background-review fork (same session, no pre_llm_call) and a child contribute nothing."""
        with isolated_hermes_home() as home:
            profile = _worker_profile(home)
            now = time.time()
            _seed(home / "kanban.db", now)
            events = [("pre_llm_call", _turn()), ("post_api_request", _call("a", ago=60, now=now)),
                      ("post_api_request", _call("fork", turn="fork-turn", ago=55, now=now)),
                      ("pre_llm_call", _turn(CHILD, "child-turn")),
                      ("post_api_request", _call("child", session=CHILD, turn="child-turn", ago=55, now=now)),
                      ("post_compaction", _compaction(MAIN, ROTATED)),
                      ("post_api_request", _call("final", session=ROTATED, ago=50, now=now))]
            payload = json.dumps([(h, {k: v for k, v in p.items() if k != "assistant_message"}) for h, p in events])
            env = {**os.environ, **_env(), "HERMES_HOME": str(profile), "PYTHONPATH": os.pathsep.join(sys.path)}
            out = []
            for argv in (["fire", str(now), payload], ["read", str(now)]):
                done = subprocess.run([sys.executable, "-c", _POSITIVE_CONTROL, *argv], env=env, timeout=120,
                                      capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr[-2000:])
                out.append(done.stdout)
            self.assertEqual(json.loads(out[1]), {"status": "ok", "calls": 2, "lost": 0, "complete": True,
                                                  "detail": "ok", "detail_calls": 2})


class TestObservationPureRules(unittest.TestCase):
    def test_observation_rules_module_is_zero_io(self):
        tree = ast.parse(Path(obs.__file__).read_text(encoding="utf-8"))
        absolute = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        absolute |= {n.module.split(".")[0] for n in ast.walk(tree)
                     if isinstance(n, ast.ImportFrom) and not n.level and n.module}
        self.assertEqual(absolute, {"__future__", "dataclasses", "hashlib", "json", "math", "re", "typing"})
        self.assertNotIn("open", {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)})

    def test_observation_binding_requires_the_dedicated_kanban_worker(self):
        self.assertEqual(obs.worker_binding(_env(), "factonio", WS), obs.WorkerBinding(BOARD, TASK, 1, WS))
        for env, ctx_profile, ws in ((_env(), "default", WS), (_env(HERMES_PROFILE="factonio2"), None, WS),
                                     (_env(HERMES_SESSION_SOURCE=""), None, WS), (_env(run_id=0), None, WS),
                                     ({**_env(), "HERMES_KANBAN_RUN_ID": "01"}, None, WS),
                                     ({**_env(), "HERMES_KANBAN_RUN_ID": "1.0"}, None, WS),
                                     (_env(HERMES_KANBAN_TASK="../t"), None, WS), (_env(), None, "a b"),
                                     (_env(), None, None)):
            self.assertIsNone(obs.worker_binding(env, ctx_profile, ws), (env, ws))

    def test_observation_call_fact_rejects_coercions_and_scrubs_labels(self):
        now = 1_800_000_000.0
        self.assertEqual(obs.call_fact(_call("a", now=now)).output_tokens, 120)  # type: ignore[union-attr]
        for bad in ({"started_at": True}, {"ended_at": float("inf")}, {"api_duration": 1e9},
                    {"api_duration": 3.0}, {"ended_at": now - 500}, {"usage": [1]}, {"usage": {"output_tokens": True}},
                    {"usage": {"output_tokens": 10**12}}, {"session_id": "a\x00b"}, {"api_request_id": ""},
                    {"api_request_id": 7}, {"session_id": None}):
            self.assertIsNone(obs.call_fact({**_call("a", now=now), **bad}), bad)
        for bad in ({"api_duration": 10**400}, {"started_at": 10**400}, {"ended_at": -10**400},
                    {"usage": {"output_tokens": 10**400}}):
            self.assertIsNone(obs.call_fact({**_call("a", now=now), **bad}), bad)  # rejected, never raised
            self.assertIsInstance(obs.call_or_lost({**_call("a", now=now), **bad}), obs.LostEvent)
        self.assertIsNone(obs.call_or_lost({**_call("a", now=now), "session_id": 10**400}))  # nothing to attribute
        for label in ("https://x.test", "/usr/bin/model", "a/b/c", "~/m", "../m", "x" * 81, SECRET, "ghp_abc",
                      "my-token", "a\nb", "mo del", "holdout/s1"):
            self.assertIsNone(obs.safe_label(label), label)
            fact = obs.call_fact({**_call("a", now=now), "provider": label, "model": label})
            self.assertEqual((fact.provider, fact.model), ("unknown", "unknown"))  # type: ignore[union-attr]
        self.assertEqual(obs.safe_label("anthropic/claude-sonnet-4.5"), "anthropic/claude-sonnet-4.5")

    def test_observation_markers_reject_bad_ids_and_in_place_compaction(self):
        self.assertEqual(obs.turn_marker(_turn()), obs.TurnMarker(MAIN, TURN))
        self.assertEqual(obs.rotation(_compaction(MAIN, ROTATED)), obs.Rotation(MAIN, ROTATED))
        for bad in ({"turn_id": ""}, {"turn_id": 5}, {"session_id": "a\x00"}, {"session_id": "x" * 513}):
            self.assertIsNone(obs.turn_marker({**_turn(), **bad}), bad)
        for old, new in (("", ROTATED), (MAIN, MAIN), (None, ROTATED), (MAIN, "")):
            self.assertIsNone(obs.rotation({"old_session_id": old, "session_id": new}), (old, new))

    def test_observation_main_lineage_uses_public_markers_only_and_is_bounded(self):
        lineage = obs.MainLineage()
        lineage.note(obs.TurnMarker(MAIN, TURN))
        lineage.note(obs.Rotation(MAIN, ROTATED))
        lineage.note(obs.TurnMarker(ROTATED, TURN2))
        lineage.note(obs.TurnMarker(CHILD, "ct"))
        self.assertFalse(lineage.is_main(MAIN, TURN))  # no admitted root yet
        lineage.admit(MAIN)
        self.assertEqual(lineage.sessions(), {MAIN, ROTATED})
        for session, turn, main in ((MAIN, TURN, True), (ROTATED, TURN, True), (ROTATED, TURN2, True),
                                    (MAIN, "fork", False), (MAIN, None, False), (CHILD, "ct", False),
                                    (CHILD, TURN, False), (MAIN, "ct", False), (MAIN, f"{MAIN}:t:1", False)):
            self.assertEqual(lineage.is_main(session, turn), main, (session, turn))
        with mock.patch.object(obs, "MAX_TURNS", 3), mock.patch.object(obs, "MAX_ROTATIONS", 1):
            lineage.note(obs.TurnMarker(MAIN, "t5"))
            lineage.note(obs.TurnMarker(MAIN, TURN))  # already known: not an overflow
            lineage.note(obs.Rotation(ROTATED, "s3"))
            lineage.note(obs.TurnMarker(CHILD, "ct2"))  # outside the known lineage: unrelated, not loss
            lineage.note(obs.Rotation(CHILD, "c3"))
        self.assertEqual((lineage.take_overflow(), lineage.take_overflow()), (2, 0))
        early = obs.MainLineage()
        with mock.patch.object(obs, "MAX_TURNS", 0):
            early.note(obs.TurnMarker(CHILD, "ct"))  # no root yet: possibly primary, so loss
        self.assertEqual(early.take_overflow(), 1)
        self.assertFalse(lineage.is_main(MAIN, "t5"))

    def test_observation_loss_applies_only_to_the_runs_own_evidence(self):
        lineage, ctx = obs.MainLineage(), obs.RunContext("k", BOARD, TASK, 1, WS, "build", 1.8e9, 1.8e9 + 100)
        lineage.note(obs.TurnMarker(MAIN, TURN))
        lineage.admit(MAIN)
        for event, applies in ((obs.LostEvent(MAIN, TURN), True), (obs.LostEvent(MAIN, "fork"), False),
                               (obs.LostEvent(CHILD, TURN), False), (obs.LostEvent(MAIN, TURN, 1.8e9 + 1, 1.8e9 + 2), True),
                               (obs.LostEvent(MAIN, TURN, 1.8e9 + 200, 1.8e9 + 202), False),
                               (obs.LostEvent(MAIN, None, marker=True), True),
                               (obs.LostEvent(CHILD, "ct", marker=True), False)):
            self.assertEqual(obs.loss_applies(lineage, ctx, event), applies, event)

    def test_observation_pending_loss_merges_identity_before_discarding_it(self):
        lineage, ctx = obs.MainLineage(), obs.RunContext("k", BOARD, TASK, 1, WS, "build", 1.8e9, 1.8e9 + 100)
        lineage.note(obs.TurnMarker(MAIN, TURN))
        lineage.admit(MAIN)
        pending = obs.PendingLoss(3)
        for i in range(4):  # distinct timings of one primary turn merge into one entry
            self.assertEqual(pending.add(obs.LostEvent(MAIN, TURN, 1.8e9 + i, 1.8e9 + i + 1)), 0)
        self.assertEqual((pending.level, pending.counts), (1, {obs.LostEvent(MAIN, TURN): 4}))
        for turn in ("fork", "c1", "c2"):  # a fork turn of the primary session, then a child's turns
            self.assertEqual(pending.add(obs.LostEvent(MAIN if turn == "fork" else CHILD, turn), 2), 0)
        self.assertEqual(pending.level, 2)
        self.assertEqual(pending.counts, {obs.LostEvent(MAIN, None, marker=True): 6,
                                          obs.LostEvent(CHILD, None, marker=True): 4})
        self.assertEqual(pending.add(obs.LostEvent("other", "x")), 0)
        self.assertEqual(pending.add(obs.LostEvent("fourth", "y"), 5), 5)  # beyond 3 sessions: unclassifiable
        self.assertEqual(pending.lost(lineage, ctx), 6)  # the merged fork is overcounted, never a child
        late = obs.LostEvent(MAIN, TURN, 1.8e9 + 200, 1.8e9 + 202)
        for event in (late, obs.LostEvent(MAIN, TURN), obs.LostEvent(MAIN, "fork"), obs.LostEvent(CHILD, TURN),
                      obs.LostEvent(CHILD, "c", marker=True), obs.LostEvent(MAIN, None, marker=True)):
            for level in (0, 1, 2):
                coarse = obs.coarsen(event, level)
                self.assertLessEqual(obs.loss_applies(lineage, ctx, event), obs.loss_applies(lineage, ctx, coarse))
                if event.session_id == CHILD:
                    self.assertFalse(obs.loss_applies(lineage, ctx, coarse))

    def test_observation_phase_comes_from_skills_only(self):
        self.assertEqual(obs.observed_phase('["factonio:implement"]'), "build")
        self.assertEqual(obs.observed_phase(["factonio:verify-formal"]), "verify-formal")
        self.assertEqual(obs.observed_phase(["factonio:verify-specialist"]), "verify-specialist")
        self.assertEqual(obs.observed_phase(None), "other")

    def test_observation_run_context_rejects_mismatched_board_rows(self):
        binding = obs.WorkerBinding(BOARD, TASK, 3, WS)
        task = {"id": TASK, "assignee": "factonio", "workstream": WS, "skills": "[]", "created_at": 1.8e9}
        run = {"id": 3, "task_id": TASK, "profile": "factonio", "started_at": 1.8e9 + 5, "ended_at": None}
        row = {"id": 9, "created_at": 1.8e9 + 6, "payload": _admitted(3, MAIN)}
        admission = obs.admission_record(BOARD, TASK, 3, row)
        self.assertEqual(admission and admission.session_id, MAIN)
        self.assertIsNotNone(obs.run_context(binding, task, run, admission, "gen"))
        for t_over, r_over in (({"assignee": "x"}, {}), ({"workstream": "y"}, {}), ({"created_at": "1"}, {}),
                               ({}, {"profile": "default"}), ({}, {"task_id": "t_z"}), ({}, {"id": True}),
                               ({}, {"ended_at": 1.8e9}), ({}, {"started_at": float("nan")}),
                               ({"created_at": 10**400}, {}), ({}, {"started_at": 10**400}),
                               ({}, {"ended_at": 10**400})):
            self.assertIsNone(obs.run_context(binding, {**task, **t_over}, {**run, **r_over}, admission, "gen"),
                              (t_over, r_over))
        for gen in ("", None, 5):
            self.assertIsNone(obs.run_context(binding, task, run, admission, gen), gen)
        self.assertIsNone(obs.run_context(binding, None, run, admission, "gen"))
        self.assertIsNone(obs.run_context(binding, task, run, None, "gen"))
        for over in ({"payload": "{bad"}, {"payload": _admitted(3, MAIN, board="b2")}, {"payload": _admitted(4, MAIN)},
                     {"payload": _admitted(3, "")}, {"payload": None}, {"id": 0}, {"id": True}, {"created_at": "x"},
                     {"payload": "[1]"}, {"created_at": 10**400}):
            self.assertIsNone(obs.admission_record(BOARD, TASK, 3, {**row, **over}), over)
        self.assertIsNone(obs.admission_record(BOARD, TASK, 3, None))


if __name__ == "__main__":
    unittest.main()
