"""`factonio_spawn_verify` runs that outlast their caller, read back with `factonio_status(verify_run_id=...)`.

Every case crosses the registered JSON tools. The delayed rounds use real git, Mechanical Verification, the ledger and
`kanban.db`, held at one step; admission, retention and mapping cases use a stub operation.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.orchestrator import verify_runs
from tests._harness_fixtures import start_approval_stub
from tests._mechanical_verify import WORKSTREAM, _feature_repo, _register_repo, skipped_mechanical_verify
from tests._repo_fixtures import _get_task, _task_count, _tools, _trail_rows

setUpModule = start_approval_stub

WAIT = 60.0  # a failing test's bound, never an expected duration
SPAWN = "factonio.orchestrator.spawn_verification_pair"
GATE = "factonio.orchestrator.run_mechanical_verify"
CHECKS = "factonio.orchestrator.mechanical_verify.run_mechanical_verify_local"


class _Held:
    """``real``, held at its start until `release`."""

    def __init__(self, real: Callable[..., Any]) -> None:
        self.real, self.calls = real, 0
        self.entered, self.released = threading.Event(), threading.Event()

    def __call__(self, *args: Any, **kw: Any) -> Any:
        self.calls += 1
        self.entered.set()
        assert self.released.wait(WAIT), "never released"
        return self.real(*args, **kw)

    def release(self) -> None:
        """Let it go and wait for its run to end, without any status read."""
        self.released.set()
        _join_runs()


def _join_runs() -> None:
    for thread in threading.enumerate():
        if thread.name == verify_runs.RUN_THREAD_NAME:
            thread.join(WAIT)
            assert not thread.is_alive(), "the Verify run never ended"


@contextlib.contextmanager
def _holding(target: str, real: Callable[..., Any], wait_s: float = 0.2) -> Iterator[_Held]:
    """``target`` held, under a caller wait scaled down to ``wait_s``; always released before the fixture goes."""
    held = _Held(real)
    with mock.patch(target, held), mock.patch.object(verify_runs, "VERIFY_WAIT_S", wait_s):
        try:
            yield held
        finally:
            held.release()


def _real(name: str) -> Callable[..., Any]:
    import factonio.orchestrator as facade

    real: Callable[..., Any] = getattr(facade, name)
    return real


class _ToolCase(unittest.TestCase):
    def setUp(self) -> None:
        runs = mock.patch.object(verify_runs, "VERIFY_RUNS", verify_runs.VerifyRuns())
        runs.start()
        self.addCleanup(runs.stop)
        self.tools = _tools()

    def call(self, tool: str, args: dict[str, Any], **kw: Any) -> dict[str, Any]:
        text = self.tools[tool]["handler"](args, **kw)
        self.assertTrue(text)
        reply: dict[str, Any] = json.loads(text)
        return reply

    def spawn(self, session_id: str = "s1", **args: Any) -> dict[str, Any]:
        return self.call("factonio_spawn_verify", {"repo": "acme/svc", "workstream": WORKSTREAM, **args},
                         session_id=session_id)

    def status(self, run_id: Any, **args: Any) -> dict[str, Any]:
        return self.call("factonio_status", {"verify_run_id": run_id, **args}, session_id="another")

    def assert_running(self, reply: dict[str, Any]) -> str:
        run_id = reply.get("verify_run_id")
        self.assertTrue(isinstance(run_id, str) and run_id.strip(), reply)
        self.assertEqual(reply, {"state": "running", "ok": False, "verify_run_id": run_id,
                                 "hint": f'factonio_status(verify_run_id="{run_id}")'})
        return str(run_id)

    def assert_unknown(self, reply: dict[str, Any]) -> None:
        self.assertEqual(reply, {"ok": False, "state": "fail", "error": verify_runs.UNKNOWN_RUN})


@contextlib.contextmanager
def _repo() -> Iterator[tuple[Path, str]]:
    """``(home, head)`` of a registered harnessed Repository with an unpublished ``feat`` branch."""
    with isolated_hermes_home(stores=True) as home:
        repo, _, head = _feature_repo(home)
        _register_repo(repo, specs=(WORKSTREAM,))
        yield home, head


def _subscriptions(task_id: str) -> list[tuple[Any, ...]]:
    from hermes_cli.kanban_db_connect import connect_closing
    from hermes_cli.kanban_db_notify import list_notify_subs

    with connect_closing() as conn:
        return [(s["platform"], s["chat_id"], s["thread_id"]) for s in list_notify_subs(conn, task_id)]


def _started_build() -> str:
    """The Build Card of a Workstream whose start is on the Decision Trail."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import trail

    trail.log_decision("start_workstream", workstream=WORKSTREAM, phase="define", result="spawned")
    with connect_closing() as conn:
        return str(kb.create_task(conn, title="[build] unit", assignee="factonio", tenant=WORKSTREAM,
                                  skills=["factonio:build"]))


class TestDelayedPass(_ToolCase):
    def _spawn_from_chat(self, **args: Any) -> dict[str, Any]:
        """The start of a gateway turn that ends (its session variables cleared) as soon as the tool replies."""
        from gateway.session_context import clear_session_vars, set_session_vars

        def turn() -> dict[str, Any]:
            tokens = set_session_vars(platform="telegram", chat_id="chat-7", thread_id="42", chat_type="group")
            try:
                return self.spawn(**args)
            finally:
                clear_session_vars(tokens)

        return contextvars.copy_context().run(turn)

    def test_the_round_finishes_without_a_poll_and_keeps_its_caller(self) -> None:
        with _repo() as (home, head):
            build = _started_build()
            from tests._repo_fixtures import seed_build
            seed_build(WORKSTREAM, build, "api", repository="acme/svc", created=1, seq=1,
                       handoff=dict(branch="feat", head_sha=head))
            with _holding(CHECKS, _real("run_mechanical_verify_local")) as held:
                run_id = self.assert_running(self._spawn_from_chat(
                    branch="feat", head_sha=head, impl_card_id=build, unit="api", has_ui=True))
                self.assertTrue(held.entered.wait(WAIT))
                self.assertEqual((_trail_rows("mechanical_verify"), _task_count()), ([], 1))
                self.assertEqual(self.status(run_id)["state"], "running")
                held.release()
                self.assertEqual(held.calls, 1)

            receipts, rounds = _trail_rows("mechanical_verify"), _trail_rows("spawn_verify")
            self.assertEqual(([r["result"] for r in receipts], len(rounds), _task_count()), (["pass"], 1, 3))
            reply = self.status(run_id)
            self.assertEqual((reply["state"], reply["ok"], reply["verify_run_id"]), ("pass", True, run_id))
            self.assertEqual((reply["branch"], reply["head_sha"], reply["unit"]), ("feat", head, "api"))
            self.assertEqual((reply["mechanical_verify_status"], reply["mechanical_verify_decision_id"]),
                             ("pass", receipts[0]["id"]))
            code, behavior = reply["verify_code_task_id"], reply["verify_behavior_task_id"]
            self.assertEqual(reply["spawned_cards"], [code, behavior])
            evidence = rounds[0]["evidence"]
            self.assertEqual((evidence["mechanical_verify_decision_id"], evidence["head_sha"], evidence["unit"],
                              evidence["verify_code_task_id"], evidence["verify_behavior_task_id"]),
                             (receipts[0]["id"], head, "api", code, behavior))
            for card, title in ((code, "[verify:code]"), (behavior, "[verify:behavior]")):
                task = _get_task(card)
                self.assertTrue(task.title.startswith(title), task.title)
                for stamp in (receipts[0]["id"], head, "- Unit: `api`"):
                    self.assertIn(stamp, task.body)
                self.assertEqual(self._parents(card), [build])
                self.assertEqual(_subscriptions(card), [("telegram", "chat-7", "42")])
            self.assertEqual(self.status(run_id), reply)
            self.assertIn(str(home), json.dumps(reply))
            self.assertEqual((len(_trail_rows("mechanical_verify")), _task_count()), (1, 3))

    @staticmethod
    def _parents(card: str) -> list[str]:
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            return [str(r[0]) for r in conn.execute("SELECT parent_id FROM task_links WHERE child_id = ?", (card,))]

    def test_switching_boards_during_a_run_does_not_move_its_cards(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_boards import create_board

        with _repo() as (_, head), _holding(GATE, skipped_mechanical_verify) as held:
            for name in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD"):
                os.environ.pop(name)
            create_board("other")
            run_id = self.assert_running(self.spawn(branch="feat", head_sha=head))
            kb.set_current_board("other")
            self.assert_unknown(self.status(run_id))
            held.release()
            self.assertEqual(_task_count(), 0)
            kb.clear_current_board()
            reply = self.status(run_id)
            self.assertEqual((reply["state"], len(reply["spawned_cards"]), _task_count()), ("pass", 2, 2))

    def test_the_caller_never_waits_longer_than_ten_seconds(self) -> None:
        self.assertLessEqual(verify_runs.VERIFY_WAIT_S, 10.0)
        real, waits = threading.Event.wait, []

        def wait(event: threading.Event, timeout: Optional[float] = None) -> bool:
            if threading.current_thread() is threading.main_thread() and timeout is not None:
                waits.append(timeout)
                timeout = 0.01
            return real(event, timeout)

        with isolated_hermes_home(stores=True), _holding(SPAWN, lambda *a, **kw: {"ok": True},
                                                         verify_runs.VERIFY_WAIT_S):
            with mock.patch.object(threading.Event, "wait", wait):
                self.assert_running(self.spawn())
            self.assertEqual(waits, [verify_runs.VERIFY_WAIT_S])

    def test_a_fast_round_returns_its_finished_payload_at_once(self) -> None:
        with _repo() as (_, head), mock.patch.object(verify_runs, "VERIFY_WAIT_S", WAIT):
            reply = self.spawn(branch="feat", head_sha=head, has_ui=True)
            self.assertEqual((reply["state"], reply["ok"], len(reply["spawned_cards"])), ("pass", True, 2))
            self.assertTrue(reply["harness_path"])  # existing payload fields stay on the direct reply
            only = self.spawn(branch="feat", head_sha=head, mechanical_only=True)
            self.assertEqual((only["state"], only["status"], only["reused"], only["spawned_cards"]),
                             ("pass", "pass", True, []))


class TestStoppedRun(_ToolCase):
    def _delayed(self, target: str, real: Callable[..., Any], during: Callable[[], Any] = lambda: None,
                 **args: Any) -> dict[str, Any]:
        """The finished lookup reply of a run held at ``target`` past its caller's wait."""
        with _holding(target, real) as held:
            run_id = self.assert_running(self.spawn(**args))
            self.assertTrue(held.entered.wait(WAIT))
            during()
            held.release()
        reply = self.status(run_id)
        self.assertEqual((reply["ok"], reply["verify_run_id"]), (reply["state"] == "pass", run_id), reply)
        return reply

    def test_a_failed_gate_keeps_its_result_and_creates_no_card(self) -> None:
        real = _real("run_mechanical_verify_local")

        def failing(*args: Any, **kw: Any) -> dict[str, Any]:
            res = real(*args, **kw)
            return {**res, "mechanical_checks": {**res["mechanical_checks"], "ok": False, "status": "fail"}}

        with _repo() as (_, head):
            reply = self._delayed(CHECKS, failing, branch="feat", head_sha=head)
            row = _trail_rows("mechanical_verify")[0]
            self.assertEqual((reply["state"], reply["mechanical_verify_status"], reply["blocked_by"]),
                             ("fail", "fail", "mechanical_verification"))
            self.assertEqual((reply["mechanical_verify_decision_id"], row["result"]), (row["id"], "fail"))
            self.assertTrue(reply["mechanical_verify_reasons"])
            self.assertEqual((reply["spawned_cards"], _task_count(), _trail_rows("spawn_verify")), ([], 0, []))

    def test_pending_ci_ends_the_run(self) -> None:
        with _repo() as (_, head):
            gate = {"ok": True, "head_sha": head, "base_branch": "main", "contexts_truncated": False,
                    "checks": {"passed": [], "failed": [], "pending": ["ci"]}, "head_rollup_state": "PENDING",
                    "approval_gates": [], "review_automation_running": False}
            reply = self._delayed("factonio.repos.inspect_pr_gate", lambda *a, **kw: dict(gate), change_id=7,
                                  head_sha=head, gate_verify_on_ci="always")
            self.assertEqual((reply["state"], reply["mechanical_verify_status"], reply["spawned_cards"]),
                             ("fail", "pending", []))
            self.assertTrue(reply["mechanical_verify_reasons"])
            self.assertEqual(_task_count(), 0)

    def test_a_round_refused_after_a_passing_gate_is_a_failure(self) -> None:
        from factonio.orchestrator import pause_workstream

        with _repo() as (_, head):
            _started_build()
            reply = self._delayed(CHECKS, _real("run_mechanical_verify_local"),
                                  lambda: pause_workstream(WORKSTREAM), branch="feat", head_sha=head)
            self.assertEqual([r["result"] for r in _trail_rows("mechanical_verify")], ["pass"])
            self.assertEqual((reply["state"], _trail_rows("spawn_verify")), ("fail", []))
            self.assertIn("paused", reply["error"])

    def test_mechanical_only_passes_without_cards(self) -> None:
        with _repo() as (_, head):
            reply = self._delayed(CHECKS, _real("run_mechanical_verify_local"), branch="feat", head_sha=head,
                                  mechanical_only=True)
            self.assertEqual((reply["state"], reply["status"], reply["spawned_cards"], _task_count()),
                             ("pass", "pass", [], 0))

    def test_errors_are_failures_without_private_text(self) -> None:
        from factonio.foundation.store_kanban import CardStateUnknown

        def raising(exc: BaseException) -> Callable[..., Any]:
            def run(*args: Any, **kw: Any) -> Any:
                raise exc
            return run

        cases: tuple[tuple[BaseException, dict[str, Any], str], ...] = (
            (OSError("cannot read /home/me/secret.db"), {}, "internal error (OSError)"),
            (SystemExit("/home/me/secret.db"), {}, "internal error (SystemExit)"),
            (ValueError("the Specification `/home/me/secret.db` is missing"), {}, "the Specification `"),
            (CardStateUnknown("kanban.db locked", WORKSTREAM),
             {"workstream": WORKSTREAM, "blocked_by": "state_unknown"}, "kanban.db locked"),
        )
        with isolated_hermes_home(stores=True):
            for exc, fields, text in cases:
                with self.subTest(exc=type(exc).__name__):
                    reply = self._delayed(SPAWN, raising(exc))
                    self.assertEqual({k: v for k, v in reply.items() if k not in ("error", "verify_run_id")},
                                     {"ok": False, "state": "fail", "workstream": WORKSTREAM, **fields})
                    self.assertIn(text, reply["error"])
                    if isinstance(exc, ValueError):
                        self.assertEqual(reply["error"], str(exc))
                    else:
                        self.assertNotIn("secret.db", reply["error"])
            for bad in ({"ok": "yes"}, {}, None):
                with self.subTest(result=bad):
                    self.assertEqual(self._delayed(SPAWN, mock.Mock(return_value=bad))["state"], "fail")

    def test_a_fast_refusal_and_a_failed_launch_are_failures_that_free_their_slot(self) -> None:
        with isolated_hermes_home(stores=True):
            with mock.patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
                self.assertEqual(self.spawn(), {"ok": False, "state": "fail", "error": verify_runs.NOT_LAUNCHED})
            refused = self.spawn(branch="feat")
            self.assertEqual((refused["ok"], refused["state"]), (False, "fail"))
            self.assertIn("not registered", refused["error"])
            with mock.patch(SPAWN, return_value={"ok": True}) as spawn:
                self.assertEqual(self.spawn(), {"ok": True, "state": "pass"})
                self.assertEqual(spawn.call_count, 1)


class TestRunLookup(_ToolCase):
    def setUp(self) -> None:
        super().setUp()
        home = isolated_hermes_home(stores=True)
        home.__enter__()
        self.addCleanup(home.__exit__, None, None, None)

    @staticmethod
    def _echo(*args: Any, **kw: Any) -> dict[str, Any]:
        return {"ok": True, "pr_number": args[2], "unit": kw.get("unit")}

    def test_identical_active_starts_share_one_run(self) -> None:
        with _holding(SPAWN, self._echo) as held:
            fast_path = {"enabled": True, "changed_files": ["a.py"]}
            replies: list[dict[str, Any]] = []
            callers = [threading.Thread(target=lambda: replies.append(self.spawn(change_id=7, fast_path=fast_path)))
                       for _ in range(6)]
            for caller in callers:
                caller.start()
            for caller in callers:
                caller.join(WAIT)
            replies.append(self.spawn(fast_path=dict(reversed(fast_path.items())), change_id=7))
            self.assertEqual(len({self.assert_running(r) for r in replies}), 1)
            self.assertEqual((len(replies), held.calls), (7, 1))

    def test_a_joined_caller_gets_the_finished_result(self) -> None:
        with _holding(SPAWN, self._echo) as held:
            self.assert_running(self.spawn(change_id=7))
            with mock.patch.object(verify_runs, "VERIFY_WAIT_S", WAIT):
                threading.Timer(0.05, held.released.set).start()
                self.assertEqual(self.spawn(change_id=7), {"ok": True, "pr_number": 7, "unit": None, "state": "pass"})
            self.assertEqual(held.calls, 1)

    def test_different_requests_and_callers_never_share_a_run(self) -> None:
        with _holding(SPAWN, self._echo, 0.01) as held:
            starts = [self.spawn(change_id=7), self.spawn(change_id="7"), self.spawn(change_id=7, unit="api"),
                      self.spawn(change_id=7, mechanical_only=False), self.spawn("s2", change_id=7)]
            with mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": "other-chat"}):
                starts.append(self.spawn(change_id=7))
            ids = [self.assert_running(r) for r in starts]
            self.assertEqual((len(set(ids)), held.calls), (6, 6))
            held.release()
            self.assertEqual([(r["pr_number"], r["unit"]) for r in map(self.status, ids)],
                             [(7, None), ("7", None), (7, "api"), (7, None), (7, None), (7, None)])

    def test_a_later_message_of_the_same_chat_joins(self) -> None:
        with _holding(SPAWN, self._echo, 0.01) as held:
            ids = set()
            for message in ("1", "2"):
                with mock.patch.dict(os.environ, {"HERMES_SESSION_KEY": "chat", "HERMES_SESSION_MESSAGE_ID": message}):
                    ids.add(self.assert_running(self.spawn(change_id=7)))
            self.assertEqual((len(ids), held.calls), (1, 1))

    def test_a_start_after_completion_is_fresh_and_leaves_the_earlier_reply(self) -> None:
        with _holding(SPAWN, lambda *a, **kw: {"ok": True, "round": 1}) as held:
            first = self.assert_running(self.spawn(change_id=7))
            held.release()
        with mock.patch(SPAWN, return_value={"ok": False, "round": 2}) as later:
            self.assertEqual(self.spawn(change_id=7)["round"], 2)
            for _ in range(2):
                self.assertEqual(self.status(first),
                                 {"ok": True, "round": 1, "workstream": WORKSTREAM, "state": "pass", "verify_run_id": first})
            self.assertEqual(later.call_count, 1)

    def test_the_caller_cannot_change_a_run_through_its_arguments(self) -> None:
        seen: list[Any] = []
        with _holding(SPAWN, lambda *a, **kw: seen.append(kw["fast_path"]) or {"ok": True}) as held:
            args: dict[str, Any] = {"enabled": True}
            self.assert_running(self.spawn(fast_path=args))
            args["enabled"] = False
            held.release()
        self.assertEqual(seen, [{"enabled": True}])

    def test_a_selector_that_names_no_run_fails_and_starts_nothing(self) -> None:
        with _holding(SPAWN, self._echo) as held:
            run_id = self.assert_running(self.spawn(change_id=7))
            for bad in (None, "", " ", 7, True, [run_id], {"id": run_id}, f" {run_id}", run_id.upper(), "vr_0"):
                with self.subTest(bad=bad):
                    self.assert_unknown(self.status(bad))
            for extra in ({"workstream": WORKSTREAM}, {"repo": "acme/svc"}, {"all": False}):
                with self.subTest(extra=extra):
                    mixed = self.status(run_id, **extra)
                    self.assertEqual((mixed["ok"], mixed["state"], set(mixed)), (False, "fail", {"ok", "state", "error"}))
                    self.assertIn("alone", mixed["error"])
            self.assertEqual(held.calls, 1)
        self.assertNotIn("verify_run_id", self.call("factonio_status", {}))
        self.assertIn("verify_run_id", self.tools["factonio_status"]["schema"]["parameters"]["properties"])

    def test_a_run_is_read_only_from_its_own_home_and_board(self) -> None:
        with _holding(SPAWN, self._echo) as held:
            run_id = self.assert_running(self.spawn(change_id=7))
            home = Path(os.environ["HERMES_HOME"])
            elsewhere = ({"HERMES_HOME": str(home / "profiles" / "p2")}, {"HERMES_KANBAN_DB": str(home / "b2.db")})

            def outside() -> None:
                for env in elsewhere:
                    with self.subTest(env=env), mock.patch.dict(os.environ, env):
                        self.assert_unknown(self.status(run_id))

            outside()
            held.release()
            outside()
            self.assertEqual(self.status(run_id)["state"], "pass")

    def test_active_work_is_bounded_and_recovers(self) -> None:
        with _holding(SPAWN, self._echo, 0.01) as held:
            ids = [self.assert_running(self.spawn(change_id=n)) for n in range(verify_runs.MAX_ACTIVE_RUNS)]
            self.assertEqual(self.spawn(change_id=99), {"ok": False, "state": "fail", "error": verify_runs.BUSY})
            self.assertEqual(self.assert_running(self.spawn(change_id=0)), ids[0])
            self.assertEqual(held.calls, verify_runs.MAX_ACTIVE_RUNS)
            held.release()
            self.assertEqual(self.spawn(change_id=99)["state"], "pass")

    def test_only_the_latest_64_completions_are_kept_and_never_a_live_run_dropped(self) -> None:
        runs, scope = verify_runs.VERIFY_RUNS, verify_runs.calling_scope()
        with _holding(SPAWN, self._echo) as held:
            live = self.assert_running(self.spawn(change_id=7))
            finished: list[str] = []
            real = verify_runs.finished_reply

            def noting(run_id: str, result: Any) -> str:
                finished.append(run_id)
                return real(run_id, result)

            with mock.patch.object(verify_runs, "finished_reply", noting):
                for n in range(65):
                    runs.start(scope, f"k{n}", lambda: {"ok": True})
            self.assertEqual(self.status(live)["state"], "running")
            self.assert_unknown(self.status(finished[0]))
            self.assertEqual([self.status(i)["state"] for i in finished[1:]], ["pass"] * 64)
            held.release()
            self.assertEqual(self.status(live)["state"], "pass")
            self.assert_unknown(self.status(finished[1]))

    def test_a_lookup_keeps_local_paths_and_rechecks_current_scenarios(self) -> None:
        result = {"ok": False, "harness_path": "/home/me/r/.factonio/verify.md", "acceptance_path": None,
                  "public_errors": ["ruff failed in svc/core.py", "missing /home/me/r/x.py"],
                  "panel": {"lanes": [{"label": "a/b", "spec_path": "/home/me/spec.md"}]}}
        with _holding(SPAWN, lambda *a, **kw: result) as held:
            run_id = self.assert_running(self.spawn())
            held.release()
        reply = self.status(run_id)
        self.assertEqual({k: reply[k] for k in result}, result)
        from factonio.config.config import contract_version_path

        directory = contract_version_path(WORKSTREAM, "").parent.parent / "holdout"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "spec.md").touch()
        self.assertNotIn("spec.md", json.dumps(self.status(run_id)))
        (directory / "broken").symlink_to("missing")
        self.assertNotIn("/home/me", json.dumps(self.status(run_id)))

    def test_a_status_read_does_not_wait_for_the_run(self) -> None:
        with _holding(SPAWN, self._echo):
            run_id = self.assert_running(self.spawn())
            with mock.patch.object(verify_runs, "VERIFY_WAIT_S", WAIT):
                started = time.monotonic()
                self.assert_running(self.status(run_id))
                self.assertLess(time.monotonic() - started, WAIT / 2)


if __name__ == "__main__":
    unittest.main()
