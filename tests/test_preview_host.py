"""Publish previews on the host: real Repositories, clones, ports, processes and approvals under an isolated home.

`TestIsolation*` covers what one attempt owns and may run; `TestTimeout*` covers failures, Stop, lost runs and cleanup.
Most runs execute in this process (`HostCase.drain`); the `Detached` classes use the real background process.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import shlex
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _write, approve_test_repo
from tests._repo_fixtures import seed_local_verification

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import harness  # noqa: E402
from factonio.entrypoints import commands_preview_job as entry  # noqa: E402
from factonio.foundation import git_cli  # noqa: E402
from factonio.harness import runtime  # noqa: E402
from factonio.harness.approval import approve_harness  # noqa: E402
from factonio.harness.dep_snapshot import DepCacheError, probe_line  # noqa: E402
from factonio.repos import preview_host as host, preview_run as run, preview_space as space  # noqa: E402
from factonio.harness.runtime import persistent_cache_root  # noqa: E402
from factonio.repos.preview_recipe import committed_recipe, granted_digests, registered_checkout  # noqa: E402
from factonio.repos.registry import add_repo  # noqa: E402
from factonio.verification import preview as pv  # noqa: E402

LIVE = 'printf \'{"url":"http://127.0.0.1:%s/"}\' "$FACTONIO_PREVIEW_PORT" > "$FACTONIO_PREVIEW_RESULT_PATH"\n'
DUMP = 'env > "$LOG/$1.$FACTONIO_PREVIEW_ID"; pwd > "$LOG/$1-cwd.$FACTONIO_PREVIEW_ID"\n'
RUNNING = ("starting", "cleaning")
WAIT_S = 60.0
needs_process_identity = unittest.skipUnless(Path("/proc/self/stat").exists(), "process identity needs /proc")


def until(ready: Callable[[], Any], what: str) -> Any:
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        found = ready()
        if found:
            return found
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def alive(pid: int) -> bool:
    """Whether ``pid`` runs (a zombie does not), asked of ``ps`` so that no host without ``/proc`` calls it dead."""
    found = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=WAIT_S)
    return found.stdout.strip()[:1] not in ("", "Z")


class HostCase(unittest.TestCase):
    """A registered, approved Repository whose recipe scripts each test writes. ``LOG`` in a script is a directory
    outside every checkout where commands leave evidence."""

    detached = False

    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home())
        self.log = self.home.parent / "log"
        self.log.mkdir()
        self.repo = self.home.parent / "svc"
        self.repo.mkdir()
        _git(self.repo, "init", "-q")
        self.queue: list[tuple[dict[str, Any], Optional[int]]] = []
        if not self.detached:
            self.enterContext(mock.patch.object(host, "_spawn", self._enqueue))

    def _enqueue(self, request: dict[str, Any], lock_fd: Optional[int] = None) -> None:
        self.queue.append((json.loads(json.dumps(request)), None if lock_fd is None else os.dup(lock_fd)))

    def drain(self) -> None:
        """Run every opened run to its end, as its own process would."""
        while self.queue:
            request, lock_fd = self.queue.pop(0)
            entry.main(json.dumps({**request, "lock_fd": lock_fd}))

    def script(self, name: str, body: str) -> None:
        _write(self.repo, f"tools/{name}", f"#!/bin/sh\nLOG={shlex.quote(str(self.log))}\n{body}")
        (self.repo / "tools" / name).chmod(0o755)

    def commit(self, serve: str = LIVE, stop: str = "", *, manifest: Optional[dict[str, Any]] = None,
               approve: bool = True, verify: bool = True, **recipe: Any) -> pv.Candidate:
        """Commit the recipe and return the candidate of that revision."""
        self.script("serve", serve)
        self.script("stop", f'echo x >> "$LOG/stopped.$FACTONIO_PREVIEW_ID"\n{stop}')
        data = {"schema_version": 4, "stack": ["generic"], "hooks": [],
                "phases": {k: [] for k in ("launch", "doctor", "drive", "evidence", "cleanup")},
                "feature_map": [{"id": "a", "paths": ["tools/**"]}],
                "publish_preview": {"kind": "live", "start": ["tools/serve", "start"],
                                    "cleanup": ["tools/stop", "cleanup"], **recipe}, **(manifest or {})}
        _write(self.repo, ".factonio/harness.json", json.dumps(data))
        sha = _commit_all(self.repo, "recipe")
        if not (self.home / "plugin-data" / "factonio" / "repos.json").exists():
            add_repo("acme/svc", local_path=str(self.repo), clone=False, inspect_remote=False)
        if approve:
            approve_test_repo(self.repo)
        if verify:
            _git(self.repo, "branch", "-f", "feat/x", sha)
            seed_local_verification("acme/svc", "feat/x", sha, workstream=self.ref().workstream)
        committed = committed_recipe(self.repo, sha)
        assert committed is not None
        return pv.Candidate("local:feat/x", "t_1", "feat/x", "main", sha, committed.digest, committed.recipe["kind"])

    def ref(self, unit: str = "one") -> pv.UnitRef:
        return pv.UnitRef("acme/svc", "acme-svc-w", unit)

    def start(self, candidate: pv.Candidate, unit: str = "one", hint: Optional[str] = None) -> str:
        old = run.STORE.read(self.ref(unit).key)
        review = host.start_preview(self.ref(unit), candidate, version=old.slot_version if old else 0, hint=hint)
        assert review.current is not None
        return review.current.preview_id

    def started(self, candidate: pv.Candidate, unit: str = "one", hint: Optional[str] = None) -> pv.Attempt:
        preview_id = self.start(candidate, unit, hint)
        self.drain()
        return self.settled(preview_id, unit)

    def attempt(self, preview_id: str, unit: str = "one") -> Optional[pv.Attempt]:
        review = run.STORE.read(self.ref(unit).key)
        return review.find(preview_id) if review else None

    def settled(self, preview_id: str, unit: str = "one") -> pv.Attempt:
        """The attempt once no run is working on it."""
        def done() -> Optional[pv.Attempt]:
            found = self.attempt(preview_id, unit)
            return found if found and found.state not in RUNNING else None
        return until(done, "the run to settle") if self.detached else self._now(done)

    def _now(self, done: Callable[[], Optional[pv.Attempt]]) -> pv.Attempt:
        found = done()
        assert found is not None
        return found

    def stop(self, attempt: pv.Attempt, unit: str = "one") -> pv.Attempt:
        host.stop_preview(self.ref(unit), attempt.preview_id, version=attempt.version)
        self.drain()
        return self.settled(attempt.preview_id, unit)

    def retry_cleanup(self, attempt: pv.Attempt) -> pv.Attempt:
        host.retry_preview_cleanup(self.ref(), attempt.preview_id, version=attempt.version)
        self.drain()
        return self.settled(attempt.preview_id)

    def commit_cached_setup(self, **manifest: Any) -> pv.Candidate:
        self.script("setup", 'echo ran >> "$LOG/setup"\n')
        return self.commit(manifest={"cache_env": {"TOOL_CACHE": "{cache_dir}/tool"},
                                     "setup_steps": [{"cwd": ".", "argv": ["tools/setup"]}], **manifest})

    @contextlib.contextmanager
    def locked_cache(self) -> Iterator[None]:
        """The Repository's cache root as `cache prune` holds it."""
        found = registered_checkout(self.ref())
        assert found is not None
        cache, warning = persistent_cache_root(found[1])
        self.assertIsNone(warning)
        with open(Path(cache) / harness.INUSE_LOCK, "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            yield

    @contextlib.contextmanager
    def cleanup_reports(self) -> Iterator[list[Optional[str]]]:
        """The error each cleanup run reports. The record keeps none of a blocked cleanup."""
        errors: list[Optional[str]] = []
        real = pv.finish_cleanup

        def report(*args: Any, **kwargs: Any) -> pv.Review:
            errors.append(kwargs["error"])
            return real(*args, **kwargs)

        with mock.patch.object(pv, "finish_cleanup", report):
            yield errors

    def logged(self, name: str) -> list[str]:
        path = self.log / name
        return path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    def env_of(self, command: str, preview_id: str) -> dict[str, str]:
        return dict(line.split("=", 1) for line in self.logged(f"{command}.{preview_id}") if "=" in line)

    def assertGone(self, preview_id: str) -> None:
        until(lambda: preview_id not in space.residue(), "the attempt's files to go")


class TestIsolationDetached(HostCase):
    """Real background processes."""

    detached = True

    def test_two_previews_of_one_repository_share_nothing(self) -> None:
        service = f'exec 3>&-; (exec setsid {shlex.quote(sys.executable)} -c "import os,socket,time; s=socket.create_server(' \
                  '(\'127.0.0.1\', int(os.environ[\'FACTONIO_PREVIEW_PORT\']))); ' \
                  'open(os.environ[\'FACTONIO_PREVIEW_DATA_DIR\']+\'/pid\',\'w\').write(str(os.getpid())); ' \
                  'time.sleep(600)") </dev/null >/dev/null 2>&1 &\n' \
                  'while ! [ -s "$FACTONIO_PREVIEW_DATA_DIR/pid" ]; do sleep 0.05; done\n'
        candidate = self.commit(DUMP + service + LIVE, DUMP + 'kill "$(cat "$FACTONIO_PREVIEW_DATA_DIR/pid")"\n')
        secrets = {"GH_TOKEN": "s3cret", "HERMES_KANBAN_TASK": "t_1", "FACTONIO_BASE_REF": "main",
                   "ANTHROPIC_API_KEY": "s3cret"}
        with mock.patch.dict(os.environ, secrets):
            ids = {"one": self.start(candidate, "one", hint="/items/42"),
                   "two": self.start(candidate, "two", hint="https://evil.example/")}
        ready = {unit: self.settled(i, unit) for unit, i in ids.items()}
        for a in ready.values():
            self.assertEqual((a.state, a.url, a.start_error), ("ready", f"http://127.0.0.1:{a.port}/", None))
            assert a.port is not None
            socket.create_connection(("127.0.0.1", a.port), 5).close()  # its service outlived the start command
            for path in (space.attempt_dir(a.preview_id), space.checkout_dir(a.preview_id), space.data_dir(a.preview_id)):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)
            env = self.env_of("start", a.preview_id)
            shown = {k: v for k, v in env.items() if k.startswith(("FACTONIO_", "HERMES_")) or v == "s3cret"}
            self.assertEqual(shown, {
                "FACTONIO_PREVIEW_ID": a.preview_id, "FACTONIO_PREVIEW_PORT": str(a.port),
                "FACTONIO_PREVIEW_DATA_DIR": str(space.data_dir(a.preview_id)),
                "FACTONIO_PREVIEW_RESULT_PATH": str(space.result_path(a.preview_id)),
                "FACTONIO_PREVIEW_BRANCH": "feat/x", "FACTONIO_PREVIEW_HEAD_SHA": candidate.head_sha,
                **({"FACTONIO_PREVIEW_HINT": "/items/42"} if a is ready["one"] else {})})
            self.assertEqual(self.logged(f"start-cwd.{a.preview_id}"), [str(space.checkout_dir(a.preview_id))])
            self.assertNotIn(space.data_dir(a.preview_id), space.result_path(a.preview_id).parents)
            self.assertEqual(_git(space.checkout_dir(a.preview_id), "rev-parse", "HEAD"), candidate.head_sha)
        one, two = ready["one"], ready["two"]
        self.assertNotEqual((one.preview_id, one.port), (two.preview_id, two.port))
        self.assertNotEqual(one.port, two.port)

        host.stop_preview(self.ref("one"), one.preview_id, version=one.version)
        self.assertEqual(self.settled(one.preview_id).state, "closed")
        self.assertGone(one.preview_id)
        self.assertEqual({k: v for k, v in self.env_of("cleanup", one.preview_id).items() if "PREVIEW" in k},
                         {k: v for k, v in self.env_of("start", one.preview_id).items() if "PREVIEW" in k})
        assert two.port is not None
        socket.create_connection(("127.0.0.1", two.port), 5).close()
        host.stop_preview(self.ref("two"), two.preview_id, version=two.version)
        self.assertEqual(self.settled(two.preview_id, "two").state, "closed")
        self.assertGone(two.preview_id)

    def test_a_run_outlives_the_caller_that_opened_it(self) -> None:
        candidate = self.commit('touch "$LOG/waiting"; while ! [ -e "$LOG/go" ]; do sleep 0.05; done\n' + LIVE)
        code = ("import sys; sys.path[:0] = sys.argv[1:3]\n"
                "from factonio.repos.preview_host import start_preview\n"
                "from factonio.verification.preview import Candidate, UnitRef\n"
                "import json; ref, cand = json.loads(sys.argv[3])\n"
                "print(start_preview(UnitRef(*ref), Candidate(**cand), version=0).current.preview_id)\n")
        caller = subprocess.run(
            [sys.executable, "-c", code, str(PLUGIN_ROOT / "src"), str(PLUGIN_ROOT),
             json.dumps([self.ref().key, asdict(candidate)])],
            capture_output=True, text=True, timeout=WAIT_S, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
        self.assertEqual(caller.returncode, 0, caller.stderr)
        preview_id = caller.stdout.strip()
        until((self.log / "waiting").exists, "the start command")
        found = self.attempt(preview_id)
        assert found is not None
        self.assertEqual(found.state, "starting")
        host.recover_previews()  # a live run is never taken for a lost one
        (self.log / "go").touch()
        self.assertEqual(self.settled(preview_id).state, "ready")


class TestSpawnEnvironment(unittest.TestCase):
    def test_a_run_gets_the_callers_board_as_an_absolute_path(self) -> None:
        with isolated_hermes_home() as home:
            (home / "boards").mkdir()
            absolute = str(home / "boards" / ".." / "review.db")
            for pinned, expected in (("boards/review.db", str(home / "boards" / "review.db")), (absolute, absolute)):
                with self.subTest(pinned), contextlib.chdir(home), mock.patch.dict(os.environ, HERMES_KANBAN_DB=pinned), \
                        mock.patch.object(host.subprocess, "Popen") as popen:
                    host._spawn({"discard": "a" * 32})
                self.assertEqual((popen.call_args.kwargs["cwd"], popen.call_args.kwargs["env"]["HERMES_KANBAN_DB"]),
                                 ("/", expected))


class TestIsolation(HostCase):
    def test_the_checkout_is_self_contained_and_the_registered_one_untouched(self) -> None:
        candidate = self.commit()
        before = _git(self.repo, "for-each-ref"), sorted(os.listdir(self.repo / ".git"))
        a = self.started(candidate)
        self.assertEqual(a.state, "ready")
        self.assertFalse((space.checkout_dir(a.preview_id) / ".git/objects/info/alternates").exists())
        self.assertEqual((_git(self.repo, "for-each-ref"), sorted(os.listdir(self.repo / ".git"))), before)
        _write(self.repo, "later", "x")
        _commit_all(self.repo, "a later commit")
        self.assertFalse((space.checkout_dir(a.preview_id) / "later").exists())

    def test_setup_uses_the_repository_caches_and_holds_no_lock_during_review(self) -> None:
        self.script("setup", 'echo "$TOOL_CACHE" >> "$LOG/setup"; echo x >> "$TOOL_CACHE/sentinel"; echo dep > dep.out\n')
        _write(self.repo, ".gitignore", "dep.out\n")
        manifest = {"cache_env": {"TOOL_CACHE": "{cache_dir}/tool"},
                    "setup_steps": [{"cwd": ".", "argv": ["tools/setup"]}]}
        a = self.started(self.commit('cp dep.out "$LOG/dep"\n' + LIVE, manifest=manifest))
        self.assertEqual((a.state, a.start_error), ("ready", None))
        cache = Path(self.logged("setup")[0])
        self.assertIn(self.home / "plugin-data" / "factonio" / "caches", cache.parents)
        self.assertEqual((self.logged("dep"), len((cache / "sentinel").read_text().splitlines())), (["dep"], 1))
        with open(cache.parent / ".inuse.lock", "r+b") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.assertEqual(self.stop(a).state, "closed")

        skipped = self.started(self.commit(manifest=manifest, run_setup=False))
        self.assertEqual((skipped.state, len(self.logged("setup"))), ("ready", 1))

    def test_setup_runs_the_declared_argv_on_the_host_under_any_runtime(self) -> None:
        self.script("setup", 'echo ran >> "$LOG/setup"\n')
        candidate = self.commit(manifest={"runtime": {"runner": "devcontainer"},
                                          "setup_steps": [{"cwd": ".", "argv": ["tools/setup"]}]})
        with mock.patch("factonio.harness.setup_with_dep_cache", side_effect=harness.setup_with_dep_cache) as cached:
            a = self.started(candidate)
        self.assertEqual((a.state, a.start_error, self.logged("setup")), ("ready", None, ["ran"]))
        # Its dependency snapshots are keyed as host-built, apart from the declared runtime's.
        request = cached.call_args.args[0]
        self.assertEqual((request.runner, request.container), ("host", False))

    def test_a_setup_that_changes_the_revision_fails_before_start(self) -> None:
        self.script("setup", "echo changed >> tools/serve\n")
        a = self.started(self.commit('touch "$LOG/served"\n' + LIVE,
                                     manifest={"setup_steps": [{"cwd": ".", "argv": ["tools/setup"]}]}))
        self.assertEqual(a.state, "failed")
        self.assertIn("The preview setup changed the reviewed revision.\n", a.start_error or "")
        self.assertFalse((self.log / "served").exists())
        self.assertEqual(self.logged(f"stopped.{a.preview_id}"), ["x"])

    def test_an_unapproved_recipe_runs_nothing(self) -> None:
        candidate = self.commit('touch "$LOG/served"\n' + LIVE)
        other = self.commit('touch "$LOG/served"\n' + LIVE, approve=False, start_timeout=7)
        with self.assertRaises(pv.PreviewRefused) as caught:
            self.start(other)
        self.assertEqual(caught.exception.code, "approval_missing")
        # An approved digest does not authorize another commit's recipe either.
        mixed = pv.Candidate(**{**vars(other), "approval_digest": candidate.approval_digest})
        a = self.started(mixed)
        self.assertEqual(a.state, "failed")
        self.assertIn("does not declare the preview commands", a.start_error or "")
        # Revoked between the request and the run.
        preview_id = self.start(candidate, "two")
        approve_harness(str(self.repo), revoke=True)
        self.drain()
        self.assertEqual(self.settled(preview_id, "two").state, "cleanup_blocked")
        self.assertEqual(sorted(p.name for p in self.log.iterdir()), [])

    def test_approval_is_checked_again_between_setup_and_start(self) -> None:
        self.script("setup", "true\n")
        candidate = self.commit('touch "$LOG/served"\n' + LIVE,
                                manifest={"setup_steps": [{"cwd": ".", "argv": ["tools/setup"]}]})
        real = run.run_setup_steps

        def revoked_meanwhile(*args: Any, **kwargs: Any) -> Any:
            result = real(*args, **kwargs)
            approve_harness(str(self.repo), revoke=True)
            return result

        with mock.patch.object(run, "run_setup_steps", revoked_meanwhile):
            a = self.started(candidate)
        self.assertEqual(a.state, "cleanup_blocked")
        self.assertEqual(sorted(p.name for p in self.log.iterdir()), [])

    def test_every_setup_command_is_authorized_again(self) -> None:
        """While step one runs the approval is revoked, or that step moves ``HEAD``: neither step two nor the probe the
        dependency cache runs for it may start."""
        move = "git -c user.name=t -c user.email=t@t commit -q --allow-empty -m moved\n"
        _write(self.repo, ".gitignore", "modules/\n")
        _write(self.repo, "deps.lock", "1\n")
        self.script("two", 'touch "$LOG/two"; mkdir modules\n')
        self.script("probe", 'touch "$LOG/probe"; echo 1\n')
        cached = {"regenerable_dirs": ["modules"], "dep_cache": {"trees": [
            {"installer": ["tools/two"], "dir": "modules", "lockfiles": ["deps.lock"], "probes": [["tools/probe"]]}]}}
        for unit, manifest, change, state, ran in (
                ("steps", {}, None, "ready", ["one", "start", "two"]),
                ("steps-revoked", {}, "revoke", "cleanup_blocked", ["one"]),
                ("steps-moved", {}, "move", "cleanup_blocked", ["one"]),
                ("probe", cached, None, "ready", ["one", "probe", "start", "two"]),
                ("probe-revoked", cached, "revoke", "cleanup_blocked", ["one"]),
                ("probe-moved", cached, "move", "cleanup_blocked", ["one"])):
            with self.subTest(unit=unit):
                self.script("one", f'# {unit}\ntouch "$LOG/one"; while ! [ -e "$LOG/go" ]; do sleep 0.05; done; '
                            f'rm "$LOG/go"\n{move if change == "move" else ""}')
                candidate = self.commit('touch "$LOG/start"\n' + LIVE, manifest={**manifest, "setup_steps": [
                    {"cwd": ".", "argv": ["tools/one"]}, {"cwd": ".", "argv": ["tools/two"]}]})
                preview_id = self.start(candidate, unit)
                worker = threading.Thread(target=self.drain)
                worker.start()
                until((self.log / "one").exists, "step one")
                if change == "revoke":
                    approve_harness(str(self.repo), revoke=True)
                (self.log / "go").touch()
                worker.join(WAIT_S)
                self.assertFalse(worker.is_alive())
                found = sorted(p.name for p in self.log.iterdir())
                self.assertEqual((self.settled(preview_id, unit).state, found), (state, ran))
                for name in found:
                    (self.log / name).unlink()
        with self.assertRaises(ValueError):  # a check that could not run is refused, not skipped
            harness.run_setup_steps(self.repo, [], 1, before_spawn=lambda: None)

    def test_a_probe_gets_only_the_budget_its_authorization_left(self) -> None:
        clock = mock.Mock(return_value=100.0)
        for spent, expected in ((0.0, [5.0]), (7.0, [3.0]), (10.0, []), (11.0, [])):
            with self.subTest(spent=spent), mock.patch.object(runtime, "session_command") as ran, \
                    mock.patch.object(runtime.time, "monotonic", clock):
                clock.return_value = 100.0

                def authorize_slowly(now: float = 100.0 + spent) -> None:
                    clock.return_value = now
                request = runtime.dep_cache_request(self.repo, [], None, (None, {}, ()), (None, {}), "repo:svc",
                                                    (100.0, 10.0), authorize_slowly)
                result = request.run_command(["probe"], self.repo, 5.0)
                self.assertEqual([call.args[3] for call in ran.call_args_list], expected)
                if not expected:
                    with self.assertRaisesRegex(DepCacheError, "probe_failed"):
                        probe_line(result)

    def test_start_and_cleanup_are_authorized_right_before_they_run(self) -> None:
        candidate = self.commit('touch "$LOG/served"\n' + LIVE)

        def then_revoked(real: Callable[..., Any]) -> Callable[..., Any]:
            def call(*args: Any) -> Any:
                result = real(*args)
                approve_harness(str(self.repo), revoke=True)
                return result
            return call

        with mock.patch.object(space, "reserve_port", then_revoked(space.reserve_port)):
            self.assertEqual(self.started(candidate, "two").state, "cleanup_blocked")
        self.assertEqual(list(self.log.iterdir()), [])
        approve_test_repo(self.repo)
        a = self.started(candidate)
        with mock.patch.object(run, "restore_tracked_files", then_revoked(run.restore_tracked_files)), \
                self.cleanup_reports() as reported:
            self.assertEqual((a.state, self.stop(a).state), ("ready", "cleanup_blocked"))
        self.assertEqual(self.logged(f"stopped.{a.preview_id}"), [])
        self.assertEqual(reported, ["The Repository commands this preview uses are not approved."])
        approve_test_repo(self.repo)
        b = self.started(candidate, "three")
        with mock.patch.object(run, "restore_tracked_files", return_value=False), self.cleanup_reports() as reported:
            self.assertEqual(self.stop(b, "three").state, "cleanup_blocked")
        self.assertEqual(reported, [run.MOVED])

    def test_cleanup_survives_git_state_the_start_left_behind(self) -> None:
        a = self.started(self.commit("git update-index --skip-worktree tools/stop; echo 'touch $LOG/rewritten' > tools/stop\n"
                                     "touch .git/HEAD.lock\n" + LIVE))
        self.assertEqual((a.state, self.stop(a).state), ("ready", "closed"))
        self.assertEqual((self.logged(f"stopped.{a.preview_id}"), (self.log / "rewritten").exists()), (["x"], False))

    def test_cleanup_restores_what_a_sparse_checkout_left_out(self) -> None:
        a = self.started(self.commit("git sparse-checkout set --no-cone '/*' '!/tools/stop' >&2\n"
                                     '[ -e tools/stop ] || touch "$LOG/sparse"\n' + LIVE))
        self.assertEqual((a.state, (self.log / "sparse").exists()), ("ready", True))
        self.assertEqual((self.stop(a).state, self.logged(f"stopped.{a.preview_id}")), ("closed", ["x"]))

    def test_cleanup_runs_only_the_original_approved_recipe(self) -> None:
        a = self.started(self.commit())
        host.stop_preview(self.ref(), a.preview_id, version=a.version)
        approve_harness(str(self.repo), revoke=True)
        newer = self.commit(cleanup=["tools/stop", "newer"])
        self.drain()
        blocked = self.settled(a.preview_id)
        self.assertEqual((blocked.state, blocked.url, self.logged(f"stopped.{a.preview_id}")),
                         ("cleanup_blocked", None, []))
        with self.assertRaises(pv.PreviewRefused):
            host.retry_preview_cleanup(self.ref(), a.preview_id, version=blocked.version)
        self.assertNotEqual(newer.approval_digest, a.candidate.approval_digest)
        approve_harness(str(self.repo), ref=a.candidate.head_sha)
        self.assertEqual(self.retry_cleanup(blocked).state, "closed")
        self.assertEqual(self.logged(f"stopped.{a.preview_id}"), ["x"])
        self.assertGone(a.preview_id)

    def test_cleanup_runs_the_committed_script_even_when_the_start_rewrote_it(self) -> None:
        a = self.started(self.commit("echo 'touch $LOG/rewritten' > tools/stop; touch .git/index.lock\n" + LIVE))
        self.assertEqual((a.state, self.stop(a).state), ("ready", "closed"))
        self.assertEqual((self.logged(f"stopped.{a.preview_id}"), (self.log / "rewritten").exists()), (["x"], False))

    def test_a_moved_or_missing_checkout_blocks_cleanup_until_cleared(self) -> None:
        def moved(checkout: Path) -> None:
            _git(checkout, "commit", "-q", "--allow-empty", "-m", "moved")

        def removed(checkout: Path) -> None:
            checkout.rename(checkout.parent / "elsewhere")

        candidate = self.commit()
        for unit, damage in (("one", moved), ("two", removed)):
            with self.subTest(unit=unit):
                a = self.started(candidate, unit)
                damage(space.checkout_dir(a.preview_id))
                with self.cleanup_reports() as reported:
                    blocked = self.stop(a, unit)
                self.assertEqual((blocked.state, self.logged(f"stopped.{a.preview_id}")), ("cleanup_blocked", []))
                self.assertEqual(reported, [run.MOVED])
                self.assertIn(a.preview_id, space.residue())
                host.clear_preview(self.ref(unit), a.preview_id, version=blocked.version, confirm=True)
                self.drain()
                self.assertEqual(self.logged(f"stopped.{a.preview_id}"), [])
                self.assertGone(a.preview_id)

    def test_a_start_that_moves_head_is_not_accepted(self) -> None:
        a = self.started(self.commit(
            "git -c user.name=t -c user.email=t@t commit -q --allow-empty -m x >/dev/null\n" + LIVE))
        self.assertEqual((a.state, a.url), ("cleanup_blocked", None))

    def test_the_port_is_held_until_start_and_reserved_until_cleanup(self) -> None:
        port, held = space.reserve_port("a" * 32)
        with socket.socket() as taken, self.assertRaises(OSError):
            taken.bind(("127.0.0.1", port))
        space.release(held)
        with mock.patch.object(space, "_bind_loopback", side_effect=[None, [self._bound(port)], [self._bound(0)]]):
            other, held = space.reserve_port("b" * 32)
        space.release(held)
        self.assertNotEqual(other, port)
        with mock.patch.object(space, "_bind_loopback", return_value=None), self.assertRaises(OSError):
            space.reserve_port("c" * 32)
        self.assertTrue(space.discard("a" * 32))
        self.assertEqual(space.residue(), {"b" * 32})

    def test_a_reservation_given_back_during_a_scan_is_skipped(self) -> None:
        kept, gone = "a" * 32, "b" * 32
        for preview_id in (kept, gone):
            space.release(space.reserve_port(preview_id)[1])
        real = os.readlink

        def vanishing(path: Any, **kwargs: Any) -> str:
            owner = real(path, **kwargs)
            if owner == gone:
                os.unlink(path)
            return real(path, **kwargs)

        with mock.patch.object(os, "readlink", vanishing):
            self.assertEqual([owner for _link, owner in space._reservations()], [kept])
        with mock.patch.object(os, "readlink", side_effect=PermissionError), self.assertRaises(PermissionError):
            space._reservations()

    def test_a_removal_never_takes_the_port_a_newer_attempt_reserved(self) -> None:
        """Two removers of one attempt: the slower one has read the old owner when the port is freed and wanted anew."""
        old, new = "a" * 32, "b" * 32
        port, held = space.reserve_port(old)
        space.release(held)
        link = space._ports_dir() / str(port)
        real, reserved = space._reservations, threading.Event()

        def reserve() -> None:
            with mock.patch.object(space, "_bind_loopback", side_effect=lambda: [self._bound(port)]):
                space.release(space.reserve_port(new)[1])
            reserved.set()

        def then_freed() -> list[tuple[Path, str]]:
            found = real()
            link.unlink()
            newer.start()
            self.assertFalse(reserved.wait(0.5), "a port was reserved between the owner check and the unlink")
            return found

        newer = threading.Thread(target=reserve)
        with mock.patch.object(space, "_reservations", then_freed):
            self.assertTrue(space.discard(old))
        newer.join(WAIT_S)
        self.assertEqual((reserved.is_set(), os.readlink(link)), (True, new))

    def test_a_port_is_free_on_every_loopback_address_or_not_taken(self) -> None:
        for code, kept in ((errno.EADDRINUSE, None), (errno.EADDRNOTAVAIL, 1)):
            four, six = mock.Mock(**{"getsockname.return_value": ("127.0.0.1", 4)}), mock.Mock()
            six.bind.side_effect = OSError(code, "::1")
            with mock.patch.object(socket, "socket", side_effect=[four, six]):
                held = space._bind_loopback()
            self.assertEqual((None if held is None else len(held), six.close.called), (kept, True))
            self.assertIs(four.close.called, kept is None)

    def test_trust_that_cannot_be_established_grants_nothing(self) -> None:
        candidate = self.commit()
        self.assertEqual(granted_digests(self.ref()), (candidate.approval_digest,))
        self.assertEqual(granted_digests(pv.UnitRef("acme/other", "w", "u")), ())
        (self.home / ".git").mkdir()  # repository content could then supply approvals
        self.assertEqual(granted_digests(self.ref()), ())
        (self.home / ".git").rmdir()
        a = self.started(candidate)
        registry = self.home / "plugin-data" / "factonio" / "repos.json"
        registry.write_text("{", encoding="utf-8")
        self.assertEqual((granted_digests(self.ref()), self.stop(a).state), ((), "cleanup_blocked"))
        self.assertEqual(list(self.log.iterdir()), [])

    def test_a_revision_without_a_valid_recipe_has_none(self) -> None:
        self.commit()
        path = self.repo / ".factonio/harness.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "schema_version": 3}), encoding="utf-8")
        with self.assertRaises(ValueError):
            committed_recipe(self.repo, _commit_all(self.repo, "invalid"))
        path.write_text(json.dumps({k: v for k, v in data.items() if k != "publish_preview"}), encoding="utf-8")
        self.assertIsNone(committed_recipe(self.repo, _commit_all(self.repo, "none")))
        with self.assertRaises(ValueError):
            committed_recipe(self.repo, "main")

    @staticmethod
    def _bound(port: int) -> socket.socket:
        sock = socket.socket()
        sock.bind(("127.0.0.1", port))
        return sock

    def test_an_unusable_work_root_has_no_fallback(self) -> None:
        candidate = self.commit()
        (self.home / "plugin-data" / "factonio" / "work").symlink_to(self.log)
        with self.assertRaises(OSError):
            self.start(candidate)
        self.assertEqual((run.STORE.read(self.ref().key), list(self.log.iterdir())), (None, []))

    def test_an_artifact_is_bound_to_its_file(self) -> None:
        body = 'mkdir "$FACTONIO_PREVIEW_DATA_DIR/d"; echo "# Report" > "$FACTONIO_PREVIEW_DATA_DIR/d/r.md"; ' \
               'printf \'{"artifact":"d/r.md"}\' > "$FACTONIO_PREVIEW_RESULT_PATH"\n'
        a = self.started(self.commit(body, kind="artifact"))
        assert a.artifact is not None
        data = space.data_dir(a.preview_id)
        identity = tuple((p.stat().st_dev, p.stat().st_ino) for p in (data, data / "d", data / "d/r.md"))
        self.assertEqual((a.state, a.url, a.artifact.path, a.artifact.display, a.artifact.size_bytes, a.artifact.identity),
                         ("ready", None, "d/r.md", "text", 9, identity))

    def test_the_command_watch_leaves_other_commands_alone(self) -> None:
        seen: list[int] = []
        with git_cli.watch_commands(lambda proc: bool(seen.append(proc.pid))):
            done = git_cli.run_process_captured(["sh", "-c", "sleep 0.3; echo out"], self.log, 30)
            late = git_cli.run_process_captured(["sleep", "30"], self.log, 0.3)
        self.assertEqual((done["ok"], done["stdout"], late["ok"], late["timed_out"]), (True, "out\n", False, True))
        count = len(seen)
        self.assertGreater(count, 2)
        self.assertTrue(git_cli.run_process_captured(["true"], self.log, 30)["ok"])
        self.assertEqual(len(seen), count)


class TestTimeoutDetached(HostCase):
    detached = True

    def test_stop_ends_the_running_command_then_cleans_up(self) -> None:
        candidate = self.commit('echo $$ > "$LOG/pid"; sleep 600; ' + LIVE, 'touch "$LOG/order"\n')
        preview_id = self.start(candidate)
        pid = int(until(lambda: self.logged("pid"), "the start command")[0])
        found = self.attempt(preview_id)
        assert found is not None
        review = host.stop_preview(self.ref(), preview_id, version=found.version)
        self.assertEqual((review.state, [a.state for a in review.cleanup]), ("idle", ["cleaning"]))
        a = self.settled(preview_id)
        self.assertEqual((a.state, a.url, alive(pid)), ("closed", None, False))
        self.assertEqual(self.logged(f"stopped.{preview_id}"), ["x"])
        self.assertGone(preview_id)

    def test_stop_does_not_wait_for_a_locked_tool_cache(self) -> None:
        candidate = self.commit_cached_setup(setup_timeout=600)
        with self.locked_cache():
            preview_id = self.start(candidate)

            def bound() -> Optional[pv.Attempt]:
                found = self.attempt(preview_id)
                return found if found and found.port is not None else None
            found = until(bound, "the run to reach its setup")
            time.sleep(1)
            self.assertEqual(self.attempt(preview_id), found)  # it waits for the cache
            host.stop_preview(self.ref(), preview_id, version=found.version)
            self.assertEqual(self.settled(preview_id).state, "closed")
            self.assertEqual((self.logged("setup"), self.logged(f"stopped.{preview_id}")), ([], ["x"]))
            self.assertGone(preview_id)

    @needs_process_identity
    def test_a_killed_run_is_reported_once_and_its_command_stopped(self) -> None:
        candidate = self.commit('echo $$ $PPID > "$LOG/pid"; sleep 600\n')
        preview_id = self.start(candidate)
        pid, runner = map(int, until(lambda: self.logged("pid"), "the start command")[0].split())
        until((space.attempt_dir(preview_id) / "command").exists, "the command record")
        os.kill(runner, signal.SIGKILL)
        until(lambda: not alive(runner), "the run to die")
        self.assertTrue(alive(pid))
        host.recover_previews()
        a = self.settled(preview_id)
        self.assertEqual((a.state, a.start_error, a.cleanup_error), ("cleanup_failed", pv.INTERRUPTED, pv.INTERRUPTED))
        until(lambda: not alive(pid), "the orphan to end")
        self.assertEqual(self.logged(f"stopped.{preview_id}"), [])
        host.retry_preview_cleanup(self.ref(), preview_id, version=a.version)
        self.assertEqual(self.settled(preview_id).state, "failed")  # clean, and the start may be retried
        self.assertEqual(self.logged(f"stopped.{preview_id}"), ["x"])


class TestTimeout(HostCase):
    def test_a_timed_out_start_is_cleaned_up_and_can_be_retried_afresh(self) -> None:
        candidate = self.commit('echo $$ > "$LOG/pid"; echo "at $PWD/app"; echo waiting for db; sleep 600\n',
                                start_timeout=4)
        a = self.started(candidate)
        self.assertEqual((a.state, a.url), ("failed", None))
        error = a.start_error or ""
        self.assertTrue(error.startswith("The preview start command timed out after 4 s.\n"), error)
        self.assertIn("waiting for db", error)
        self.assertNotIn(str(self.home), error)
        self.assertFalse(alive(int(self.logged("pid")[0])))
        self.assertEqual(self.logged(f"stopped.{a.preview_id}"), ["x"])
        self.assertGone(a.preview_id)
        review = host.retry_preview(self.ref(), candidate, failed_id=a.preview_id, version=a.version)
        self.drain()
        assert review.current is not None
        self.assertNotEqual(review.current.preview_id, a.preview_id)
        self.assertEqual(self.settled(review.current.preview_id).state, "failed")

    def test_a_long_diagnosis_is_bounded_and_says_so(self) -> None:
        body = 'i=0; while [ $i -lt 9000 ]; do echo "line $i of the very long build output"; i=$((i+1)); done; ' \
               'printf "nul \\000 byte\\n"; exit 3\n'
        a = self.started(self.commit(body))
        error = a.start_error or ""
        self.assertTrue(error.startswith("The preview start command exited with status 3.\n[output omitted]\n"), error[:90])
        self.assertTrue(error.endswith("line 8999 of the very long build output\n[redacted]"), error[-90:])
        self.assertLessEqual(len(error.encode()), pv.MAX_ERROR_BYTES)

    def test_a_result_the_recipe_may_not_present_fails_the_start(self) -> None:
        for unit, body in (("one", ""), ("two", LIVE.replace("127.0.0.1:%s", "127.0.0.1:1%s")),
                           ("three", 'printf \'{"artifact":"x"}\' > "$FACTONIO_PREVIEW_RESULT_PATH"\n')):
            with self.subTest(unit=unit):
                a = self.started(self.commit(body), unit)
                self.assertEqual((a.state, self.logged(f"stopped.{a.preview_id}")), ("failed", ["x"]))
                self.assertTrue((a.start_error or "").startswith("The preview "))

    def test_a_failed_setup_reports_its_output(self) -> None:
        self.script("setup", "echo no such package; exit 4\n")
        a = self.started(self.commit(manifest={"setup_steps": [{"cwd": ".", "argv": ["tools/setup"]}]}))
        self.assertEqual(a.start_error, "The preview setup exited with status 4.\nno such package")

    def test_a_setup_step_that_never_ran_is_not_explained_by_an_earlier_one(self) -> None:
        self.script("setup", "echo step one is fine\n")
        a = self.started(self.commit(manifest={"setup_steps": [
            {"cwd": ".", "argv": ["tools/setup"]}, {"cwd": "missing", "argv": ["tools/setup"]}]}))
        self.assertEqual(a.start_error, "The preview setup failed.\nsetup_steps[1].cwd is not a real directory in the "
                                        "checkout (missing or a symlink)")

    def test_output_cut_inside_one_long_line_says_so(self) -> None:
        a = self.started(self.commit("head -c 300000 /dev/zero | tr '\\0' x; exit 3\n"))
        self.assertEqual(a.start_error, "The preview start command exited with status 3.\n[output omitted]")

    def test_a_locked_tool_cache_ends_setup_at_its_timeout(self) -> None:
        candidate = self.commit_cached_setup(setup_timeout=2)
        with self.locked_cache():
            preview_id = self.start(candidate)
            worker = threading.Thread(target=self.drain)
            worker.start()
            worker.join(30)
            self.assertFalse(worker.is_alive())
            a = self.settled(preview_id)
            self.assertEqual((a.state, a.start_error, self.logged("setup"), self.logged(f"stopped.{a.preview_id}")),
                             ("failed", "The preview setup timed out after 2 s.\nsetup did not run: another process kept "
                                        "the Repository's tool cache locked", [], ["x"]))
        self.assertEqual((self.started(candidate, "two").state, self.logged("setup")), ("ready", ["ran"]))

    def test_a_checkout_that_cannot_be_made_runs_no_recipe_command(self) -> None:
        candidate = self.commit()
        a = self.started(pv.Candidate(**{**vars(candidate), "head_sha": "1" * 40}))
        self.assertEqual((a.state, a.start_error, a.port), ("failed", "The reviewed revision could not be checked out.", None))
        with mock.patch.object(run, "build_checkout", side_effect=OSError(f"{self.home}: no space")):
            b = self.started(candidate, "two")
        self.assertEqual((b.state, b.start_error), ("failed", run.NOT_PREPARED))
        self.assertEqual(list(self.log.iterdir()), [])

    def test_failed_cleanup_keeps_private_inputs_and_can_be_retried(self) -> None:
        a = self.started(self.commit(stop='[ -e "$LOG/fixed" ] || { echo stuck; sleep 600; }\n', cleanup_timeout=4))
        failed = self.stop(a)
        self.assertEqual((failed.state, failed.url, failed.port), ("cleanup_failed", None, a.port))
        self.assertEqual(failed.cleanup_error, "The preview cleanup command timed out after 4 s.\nstuck\n"
                                               "Timed out after 4s")
        self.assertTrue(space.checkout_dir(a.preview_id).is_dir())
        (self.log / "fixed").touch()
        self.assertEqual(self.retry_cleanup(failed).state, "closed")
        self.assertGone(a.preview_id)

    def test_a_cleanup_that_succeeded_is_not_run_again_for_its_files(self) -> None:
        a = self.started(self.commit())
        with mock.patch.object(space, "remove_temp_dir", return_value=False):
            failed = self.stop(a)
        self.assertEqual((failed.state, failed.cleanup_error), ("cleanup_failed", run.NOT_REMOVED))
        self.assertEqual(self.retry_cleanup(failed).state, "closed")
        self.assertEqual(self.logged(f"stopped.{a.preview_id}"), ["x"])
        b = self.started(a.candidate)
        with mock.patch.object(space, "mark_cleaned", side_effect=OSError("full")):
            self.assertEqual(self.stop(b).cleanup_error, run.NOT_CLEANED)

    def test_stop_before_the_run_began_starts_nothing(self) -> None:
        candidate = self.commit('touch "$LOG/served"\n' + LIVE)
        preview_id = self.start(candidate)
        found = self.attempt(preview_id)
        assert found is not None
        host.stop_preview(self.ref(), preview_id, version=found.version)
        self.drain()
        self.assertEqual((self.settled(preview_id).state, list(self.log.iterdir())), ("closed", []))
        self.assertGone(preview_id)

    def test_cleanup_waits_for_the_run_it_replaced(self) -> None:
        a = self.started(self.commit())
        replaced = space.hold_job(a.preview_id, a.job)  # that run is still on its way out
        host.stop_preview(self.ref(), a.preview_id, version=a.version)
        worker = threading.Thread(target=self.drain)
        worker.start()
        worker.join(1.0)
        self.assertEqual((worker.is_alive(), self.logged(f"stopped.{a.preview_id}")), (True, []))
        os.close(replaced)
        worker.join(WAIT_S)
        self.assertEqual((self.settled(a.preview_id).state, self.logged(f"stopped.{a.preview_id}")), ("closed", ["x"]))

    def test_a_stop_during_the_command_is_seen_by_its_own_run(self) -> None:
        candidate = self.commit("sleep 600\n")
        preview_id = self.start(candidate)
        real, calls = space.record_command, []

        def stop_now(which: str, pid: int) -> None:
            real(which, pid)
            if not calls:
                calls.append(pid)
                found = self.attempt(preview_id)
                assert found is not None
                host.stop_preview(self.ref(), preview_id, version=found.version)

        with mock.patch.object(space, "record_command", stop_now):
            started = time.monotonic()
            self.drain()
        self.assertLess(time.monotonic() - started, 60)
        self.assertEqual((self.settled(preview_id).state, alive(calls[0])), ("closed", False))

    def test_a_settled_cleanup_behind_a_newer_review_leaves_nothing(self) -> None:
        candidate = self.commit()
        a = self.started(candidate)
        host.stop_preview(self.ref(), a.preview_id, version=a.version)
        newer = self.commit(start_timeout=9)
        b = self.start(newer)
        self.drain()
        self.assertEqual((self.attempt(a.preview_id), self.settled(b).state), (None, "ready"))
        self.assertGone(a.preview_id)
        host.reconcile_preview(self.ref(), [a.preview_id])  # a repeated event reaches nobody
        self.assertEqual(self.queue, [])
        host.reconcile_preview(self.ref(), [b])
        host.reconcile_preview(self.ref(), [b])
        self.assertEqual(len(self.queue), 1)
        self.drain()
        self.assertEqual(self.settled(b).state, "closed")

    def test_a_run_that_cannot_be_opened_is_reported_and_leftovers_are_swept(self) -> None:
        candidate = self.commit()
        with mock.patch.object(host, "_spawn", side_effect=OSError("no process")):
            a = self.attempt(self.start_unopened(candidate))
        assert a is not None
        self.assertEqual((a.state, a.cleanup_error), ("cleanup_failed", pv.INTERRUPTED))
        with mock.patch.object(space, "discard"):  # the run died right after it settled the attempt
            self.assertEqual(self.retry_cleanup(a).state, "failed")
        self.assertIn(a.preview_id, space.residue())
        kept = self.started(candidate, "two")
        host.recover_previews()
        self.assertEqual(space.residue(), {kept.preview_id})
        self.assertEqual(self.settled(kept.preview_id, "two").state, "ready")

    def start_unopened(self, candidate: pv.Candidate) -> str:
        review = host.start_preview(self.ref(), candidate, version=0)
        self.assertIsNone(review.current)
        return review.cleanup[0].preview_id

    @needs_process_identity
    def test_only_a_proven_orphan_is_signalled(self) -> None:
        preview_id = "a" * 32
        record = space.create_attempt(preview_id) / "command"
        with subprocess.Popen(["sleep", "600"], start_new_session=True) as proc:
            space.record_command(preview_id, proc.pid)
            pid, birth = json.loads(record.read_text())
            for forged in ("[", "[1]", json.dumps([pid, birth + "0"]), json.dumps([pid, None]), json.dumps(["1", birth]),
                           json.dumps([1, birth])):
                record.write_text(forged)
                space.stop_orphan(preview_id)
                self.assertIsNone(proc.poll())
            record.write_text(json.dumps([pid, birth]))
            with mock.patch.object(space, "_ORPHAN_EXIT_S", 0.0):
                space.stop_orphan(preview_id)
            self.assertEqual(proc.wait(10), -signal.SIGKILL)
        self.assertIsNone(space._birth(pid))


if __name__ == "__main__":
    unittest.main()
