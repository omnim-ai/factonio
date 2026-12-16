"""Worker model-call observation (`metrics/observation.py`, `metrics/observation_store.py`,
`metrics/worker_observation.py`): real public ``post_api_request`` dispatch through Hermes's `PluginManager`, exact
board/Card/run/session attribution (retries separate, replays once, child and unrelated sessions excluded), bounded
non-blocking loss handling, privacy, 30-day call expiry with surviving run summaries, and the public reader contract.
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

from factonio.metrics import observation as obs  # noqa: E402
from factonio.metrics import observation_store as store  # noqa: E402
from factonio.metrics import worker_observation as wo  # noqa: E402

DAY = 86_400.0
MAIN, CHILD = "sess-main-1", "sess-child-9"
TASK, WS, BOARD = "t_obs1", "acme-api-i7", "default"
SECRET = "sk-" + "Z" * 40
SENSITIVE = ("PROMPT-TEXT-123", "RESPONSE-TEXT-456", "TOOL-ARGS-789", SECRET, "api.example.test", MAIN, CHILD,
             ":api:", "/home/")


def _admitted(run_id: int, session: str, board: str = BOARD, task: str = TASK) -> str:
    request = "kanban:" + json.dumps([board, task, run_id], separators=(",", ":"))
    return json.dumps({"db": "/home/x/state.db", "session_id": session, "request_id": request, "pid": 1})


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


def _call(rid: str, *, session: str = MAIN, ago: float = 100.0, dur: float = 2.0, out: Any = 120,
          now: Optional[float] = None, turn_session: Optional[str] = None) -> dict[str, Any]:
    """A realistic ``post_api_request`` payload, sensitive fields included."""
    start = (now or time.time()) - ago
    turn = f"{turn_session or session}:{TASK}:0a1b2c3d"  # Hermes's `<session at turn start>:<task>:<hex8>` turn id
    return dict(task_id=TASK, turn_id=turn, api_request_id=f"{turn}:api:{rid}", session_id=session, platform="cli",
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
        self.observer = loaded.Observer(idle_exit_s=0.05)
        stack.enter_context(mock.patch.object(loaded, "OBSERVER", self.observer))

    def fire(self, payload: dict[str, Any], env: Optional[dict[str, str]] = None) -> list[Any]:
        with mock.patch.dict(os.environ, env or _env()):
            return self.mgr.invoke_hook("post_api_request", **payload)

    def settle(self) -> None:
        self.observer.flush(5.0)
        self.observer.stopping = False


class TestObservationPublicHook(_HookCase):
    def test_observation_records_exact_runs_and_counts_a_replay_once(self):
        first = _call("a", ago=900, now=self.now)
        self.assertEqual(self.fire(first), [])
        self.fire(first)  # replay
        self.fire(_call("b", ago=800, dur=4.0, out=300, now=self.now))
        # A mid-turn compression rotated the session id; the turn began in the admitted session.
        self.fire(_call("d", session="sess-continued", turn_session=MAIN, ago=700, dur=1.0, out=30, now=self.now))
        self.fire(_call("c", session=MAIN + "b", ago=50, now=self.now), _env(run_id=2))  # second attempt
        self.settle()
        runs = _by_run(self.home)
        self.assertEqual(sorted(runs), [1, 2])
        one = runs[1]
        self.assertEqual((one.calls, one.duration_sum, one.output_sum, one.output_calls), (3, 7.0, 450, 3))
        self.assertEqual((one.task_id, one.workstream, one.phase, one.route, one.model),
                         (TASK, WS, "build", "anthropic", "claude-opus-4"))
        self.assertTrue(one.complete)
        self.assertEqual(runs[2].calls, 1)
        self.assertNotEqual(one.key, runs[2].key)

    def test_observation_excludes_child_unrelated_profile_and_title_only_contexts(self):
        self.fire(_call("child", session=CHILD, ago=900, now=self.now))  # a delegated child of the same worker
        self.fire(_call("c2", session=CHILD, turn_session=f"{CHILD}:{MAIN}", ago=900, now=self.now))
        self.fire(_call("c3", session=CHILD, turn_session=MAIN + "x", ago=900, now=self.now))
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

    def test_observation_invalid_event_of_the_bound_session_is_loss_not_a_sample(self):
        self.fire(_call("ok", ago=900, now=self.now))
        for bad in ({"api_duration": float("nan")}, {"api_duration": True}, {"usage": {"output_tokens": -1}},
                    {"usage": {"output_tokens": 1.5}}, {"started_at": "1800000000"}, {"api_request_id": "x" * 513}):
            self.fire({**_call("bad", ago=900, now=self.now), **bad})
        self.fire({**_call("child-bad", session=CHILD, now=self.now), "api_duration": -1})
        self.settle()
        run = _by_run(self.home)[1]
        self.assertEqual((run.calls, run.lost, run.complete), (1, 6, False))

    def test_observation_missing_usage_stays_missing_and_zero_is_ambiguous(self):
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
            self.fire(_call("a", ago=900, now=self.now))
            self.fire({**_call("b", ago=900, now=self.now), "provider": f"https://{SECRET}"})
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
        self.db = self.home / "plugin-data/factonio/observations.db"

    def _hook(self, observer: wo.Observer) -> Any:
        hook = wo.make_post_api_request_hook(mock.Mock(profile_name="factonio"), observer)

        def fire(payload: dict[str, Any]) -> Any:
            with mock.patch.dict(os.environ, _env()):
                return hook(**payload)
        return fire

    def test_observation_full_queue_never_waits_and_records_the_loss(self):
        gate = threading.Event()

        def slow_write(*args: Any, **kwargs: Any) -> Any:
            gate.wait(5)
            return store.record_calls(*args, db_path=self.db, **kwargs)

        observer = wo.Observer(write=slow_write, idle_exit_s=0.05)
        hook = self._hook(observer)
        started = time.monotonic()
        for i in range(wo.QUEUE_MAX + 40):
            self.assertIsNone(hook(_call(f"q{i}", ago=500 - i * 0.1, now=self.now)))
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertGreaterEqual(sum(observer.dropped.values()), 40 - wo.BATCH_MAX)
        gate.set()
        observer.flush(10.0)
        run = next(iter(_by_run(self.home).values()))
        self.assertEqual(run.calls + run.lost, wo.QUEUE_MAX + 40)
        self.assertGreater(run.lost, 0)
        self.assertFalse(run.complete)
        self.assertEqual([t.name for t in threading.enumerate() if t.name == "factonio-observation-writer"], [])

    def test_observation_locked_or_damaged_store_and_board_never_reach_the_hook(self):
        observer = wo.Observer(write=lambda *a, **k: store.record_calls(*a, db_path=self.db, **k), idle_exit_s=0.05)
        hook = self._hook(observer)
        store.record_calls(obs.run_context(*self._binding_rows()), [], now=self.now, db_path=self.db)
        locker = sqlite3.connect(self.db, isolation_level=None)
        locker.execute("BEGIN EXCLUSIVE")
        hook(_call("locked", ago=900, now=self.now))
        observer.flush(5.0)
        locker.execute("ROLLBACK")
        locker.close()
        observer.stopping = False
        hook(_call("after", ago=800, now=self.now))
        observer.flush(5.0)
        run = next(iter(_by_run(self.home).values()))
        self.assertEqual((run.calls, run.lost), (1, 1))
        self.db.write_bytes(b"not a database" * 100)
        observer.stopping = False
        self.assertIsNone(hook(_call("damaged", ago=700, now=self.now)))
        observer.flush(5.0)
        self.assertEqual(store.read_run_summaries(["x"], db_path=self.db)[0], "unavailable")
        broken = wo.Observer(attribution=mock.Mock(side_effect=sqlite3.OperationalError("locked")), idle_exit_s=0.05)
        self.assertIsNone(self._hook(broken)(_call("board", now=self.now)))
        broken.flush(5.0)

    def _binding_rows(self) -> tuple[Any, ...]:
        binding = obs.worker_binding(_env(), "factonio", WS)
        assert binding is not None
        task, run, _ = wo._board_attribution(binding)
        return binding, task, run

    def test_observation_registration_survives_a_host_without_the_hook(self):
        import factonio

        ctx = mock.Mock()
        ctx.register_hook.side_effect = ValueError("unknown hook post_api_request")
        self.assertIsNone(factonio._register_worker_observation(ctx))
        hook = wo.make_post_api_request_hook(mock.Mock(profile_name="factonio"),
                                             mock.Mock(offer=mock.Mock(side_effect=RuntimeError("boom"))))
        with mock.patch.dict(os.environ, _env()):
            self.assertIsNone(hook(**_call("x", now=self.now)))
            self.assertIsNone(hook())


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
        task, run, _ = wo._board_attribution(binding)
        ctx = obs.run_context(binding, task, run)
        assert ctx is not None
        self.ctx: obs.RunContext = ctx

    def _fact(self, rid: str, ended_ago: float) -> obs.CallFact:
        fact = obs.call_fact(_call(rid, ago=ended_ago + 2.0, now=self.now))
        assert fact is not None
        return fact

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

    def test_observation_reader_recomputes_the_run_key_from_board_rows(self):
        with sqlite3.connect(self.home / "kanban.db") as conn:
            created, started = conn.execute("SELECT t.created_at, r.started_at FROM tasks t JOIN task_runs r "
                                            "ON r.task_id = t.id WHERE r.id = 1").fetchone()
        self.assertEqual(obs.run_key(BOARD, TASK, created, 1, started), self.ctx.key)
        self.assertNotEqual(obs.run_key("other", TASK, created, 1, started), self.ctx.key)
        self.assertNotEqual(obs.run_key(BOARD, TASK, created + 1, 1, started), self.ctx.key)


class TestObservationShortLivedWorker(unittest.TestCase):
    def test_observation_final_call_persists_when_a_short_lived_worker_exits(self):
        with isolated_hermes_home() as home:
            profile = _worker_profile(home)
            now = time.time()
            _seed(home / "kanban.db", now)
            script = ("import json, sys\nfrom hermes_cli.plugins import PluginManager\nm = PluginManager()\n"
                      "m.discover_and_load(force=True)\nm.invoke_hook('post_api_request', **json.loads(sys.argv[1]))\n")
            payload = {k: v for k, v in _call("final", ago=50, now=now).items() if k != "assistant_message"}
            env = {**os.environ, **_env(), "HERMES_HOME": str(profile), "PYTHONPATH": os.pathsep.join(sys.path)}
            done = subprocess.run([sys.executable, "-c", script, json.dumps(payload)], env=env, timeout=120,
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            self.assertEqual([s.calls for s in _summaries(home).values()], [1])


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
        for label in ("https://x.test", "/usr/bin/model", "a/b/c", "~/m", "../m", "x" * 81, SECRET, "ghp_abc",
                      "my-token", "a\nb", "mo del", "holdout/s1"):
            self.assertIsNone(obs.safe_label(label), label)
            fact = obs.call_fact({**_call("a", now=now), "provider": label, "model": label})
            self.assertEqual((fact.provider, fact.model), ("unknown", "unknown"))  # type: ignore[union-attr]
        self.assertEqual(obs.safe_label("anthropic/claude-sonnet-4.5"), "anthropic/claude-sonnet-4.5")

    def test_observation_phase_comes_from_skills_only(self):
        self.assertEqual(obs.observed_phase('["factonio:implement"]'), "build")
        self.assertEqual(obs.observed_phase(["factonio:verify-formal"]), "verify-formal")
        self.assertEqual(obs.observed_phase(["factonio:verify-specialist"]), "verify-specialist")
        self.assertEqual(obs.observed_phase(None), "other")

    def test_observation_run_context_rejects_mismatched_board_rows(self):
        binding = obs.WorkerBinding(BOARD, TASK, 3, WS)
        task = {"id": TASK, "assignee": "factonio", "workstream": WS, "skills": "[]", "created_at": 1.8e9}
        run = {"id": 3, "task_id": TASK, "profile": "factonio", "started_at": 1.8e9 + 5, "ended_at": None}
        self.assertIsNotNone(obs.run_context(binding, task, run))
        for t_over, r_over in (({"assignee": "x"}, {}), ({"workstream": "y"}, {}), ({"created_at": "1"}, {}),
                               ({}, {"profile": "default"}), ({}, {"task_id": "t_z"}), ({}, {"id": True}),
                               ({}, {"ended_at": 1.8e9}), ({}, {"started_at": float("nan")})):
            self.assertIsNone(obs.run_context(binding, {**task, **t_over}, {**run, **r_over}), (t_over, r_over))
        self.assertIsNone(obs.run_context(binding, None, run))
        self.assertFalse(obs.session_admitted(binding, "{bad", MAIN))
        self.assertFalse(obs.session_admitted(binding, _admitted(3, MAIN, board="b2"), MAIN))
        self.assertTrue(obs.session_admitted(binding, _admitted(3, MAIN), MAIN))
        self.assertTrue(obs.session_admitted(binding, _admitted(3, MAIN), "s2", f"{MAIN}:t:1"))
        for turn in (None, MAIN, f"x{MAIN}:t", f"{MAIN}x:t"):
            self.assertFalse(obs.session_admitted(binding, _admitted(3, MAIN), "s2", turn), turn)
        self.assertFalse(obs.session_admitted(binding, _admitted(3, ""), "", ":t"))


if __name__ == "__main__":
    unittest.main()
