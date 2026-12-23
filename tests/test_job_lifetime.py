"""Managed host jobs (`harness.runtime_parts.managed_job`): real processes hold their slots until the job is gone."""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

from factonio.foundation import git_cli
from factonio.harness.resource_queue import ResourceError, ResourceRequest
from factonio.harness.runtime_parts import managed_job as mj
from factonio.harness.runtime_parts import resource_slots as rs

WAIT_S = 60.0
# Reports itself in the file argv[1], then runs until the file `release` exists. Ignores SIGTERM.
HOLD = """import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
name = sys.argv[1]
with open(name + ".tmp", "w") as fh:
    fh.write(f"{os.getpid()} {os.getppid()}")
os.rename(name + ".tmp", name)
deadline = time.monotonic() + 120
while not os.path.exists("release") and time.monotonic() < deadline:
    time.sleep(0.01)
"""
# Starts HOLD as an orphan in its own session with every descriptor closed, then exits 0.
DETACH = f"""import os, sys, time
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        os.closerange(0, 256)
        os.execv(sys.executable, [sys.executable, "-c", {HOLD!r}, "detached"])
    os._exit(0)
os.wait()
while not os.path.exists("detached"):
    time.sleep(0.01)
"""
WORKER = """import json, sys
from factonio.harness.resource_queue import ResourceRequest
from factonio.harness.runtime_parts.managed_job import run_managed_command
from factonio.harness.runtime_parts.resource_slots import resource_slots
with resource_slots(ResourceRequest("browser", 1)) as lease:
    run_managed_command(json.loads(sys.argv[1]), sys.argv[2], float(sys.argv[3]), None, lease)
"""


def python(script: str, *argv: str) -> list[str]:
    return [sys.executable, "-c", script, *argv]


DETACH_THEN_HOLD = f"{shlex.join(python(DETACH))}; exec {shlex.join(python(HOLD, 'leader'))}"


def stat_fields(pid: int) -> list[str]:
    """``[state, parent pid, ...]``"""
    return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()


def alive(pid: int) -> bool:
    try:
        return stat_fields(pid)[0] != "Z"
    except OSError:
        return False


@unittest.skipUnless(sys.platform == "linux", "managed jobs need Linux process supervision")
class TestManagedJob(unittest.TestCase):
    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home())
        data = self.home / "plugin-data" / "factonio"
        data.mkdir(parents=True, exist_ok=True)
        (data / "resources.json").write_text('{"browser":2}')
        self.cwd = self.home / "job"
        self.cwd.mkdir()
        self.addCleanup(self.drain)

    def drain(self) -> None:
        (self.cwd / "release").touch()
        self.until(lambda: self.in_use() == 0)

    def until(self, ready: Callable[[], Any]) -> None:
        deadline = time.monotonic() + WAIT_S
        while not ready():
            self.assertLess(time.monotonic(), deadline, "timed out waiting")
            time.sleep(0.01)

    def in_use(self) -> int:
        return rs.read_pools()[0].in_use

    def lease(self, slots: int = 1) -> rs.ResourceLease:
        lease = rs.enqueue(ResourceRequest("browser", slots))
        self.addCleanup(lease.close)
        return lease

    def run_job(self, command: Any, timeout: float = WAIT_S, slots: int = 1,
                env: dict[str, str] | None = None) -> dict[str, Any]:
        """One managed command whose lease is closed as soon as it returns."""
        lease = self.lease(slots)
        self.assertTrue(lease.poll())
        try:
            return mj.run_managed_command(command, self.cwd, timeout, env, lease)
        finally:
            lease.close()

    def pids(self, name: str) -> tuple[int, int]:
        """``(pid, parent pid)`` HOLD reported once it was running."""
        self.until((self.cwd / name).exists)
        pid, parent = (self.cwd / name).read_text().split()
        return int(pid), int(parent)

    def worker(self, command: Any, timeout: float = WAIT_S) -> subprocess.Popen[bytes]:
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT / "src"), *filter(None, sys.path)])}
        proc = subprocess.Popen(python(WORKER, json.dumps(command), str(self.cwd), str(timeout)), env=env)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        return proc

    def test_command_contract_is_the_plain_runner_plus_slot_variables(self) -> None:
        show = 'printf "%s|%s|%s|" "$FACTONIO_RESOURCE_NAME" "$FACTONIO_RESOURCE_SLOTS" "${GH_TOKEN-none}"'
        stale = {"FACTONIO_RESOURCE_NAME": "gpu", "FACTONIO_RESOURCE_SLOTS": "7", "GH_TOKEN": "x"}
        with mock.patch.dict(os.environ, stale):
            self.assertEqual(self.run_job(show, slots=2)["stdout"], "browser|0,1|none|")
        self.assertEqual(self.run_job(show, env={**stale, "PATH": os.defpath})["stdout"], "browser|0|x|")
        argv = python("import sys; print(sys.argv[1:]); sys.stdout.flush(); sys.stdout.buffer.write(b'\\xff\\r\\n'); "
                      "sys.stderr.write('e' * 9000); sys.exit(3)", "a b", "", "$HOME", "é\n", "\udcff")
        for command in (argv, shlex.join(argv[:-1]), "kill -9 $$", ["true"]):
            with self.subTest(command=command), git_cli.capture_full_streams() as full:
                managed = self.run_job(command)
                plain = git_cli.run_process_captured(command, self.cwd, WAIT_S, max_output_chars=mj.MAX_OUTPUT_CHARS)
                self.assertEqual({**managed, "duration_s": 0}, {**plain, "duration_s": 0})
                self.assertEqual(full[0], full[1])
        self.assertEqual(self.in_use(), 0)

    def test_command_gets_no_lease_handle_and_supervision_ignores_checkout_modules(self) -> None:
        for name in ("json", "ctypes", "subprocess"):
            (self.cwd / f"{name}.py").write_text("raise SystemExit(9)")
        with mock.patch.dict(os.environ, {"PYTHONPATH": str(self.cwd)}):
            res = self.run_job("ls -l /proc/self/fd")
        self.assertEqual(res["exit_code"], 0, res)
        self.assertNotIn("resource-queue", res["stdout"])

    def test_spawn_failure_reports_the_shell_codes_and_frees_the_slot(self) -> None:
        (self.cwd / "plain").touch()
        for command, code in ((["./missing"], 127), (["./plain"], 126)):
            self.assertEqual((self.run_job(command)["exit_code"], self.in_use()), (code, 0))

    def test_spawn_is_refused_without_a_grant_or_supervision(self) -> None:
        ran = ["touch", "ran"]
        held, waiting = self.lease(2), self.lease()
        self.assertEqual((held.poll(), waiting.poll()), ((0, 1), ()))
        held.close()
        for lease in (held, waiting):
            with self.assertRaisesRegex(ResourceError, "no granted"):
                mj.run_managed_command(ran, self.cwd, 5, None, lease)
        waiting.close()
        for patch, error in ((mock.patch.object(mj.sys, "platform", "darwin"), "need Linux"),
                             (mock.patch.object(mj.sys, "executable", "/missing/python"), "could not start"),
                             (mock.patch.object(mj, "GUARDIAN", self.cwd / "missing.py"), "cannot supervise")):
            with self.subTest(error), patch, self.assertRaisesRegex(ResourceError, error):
                self.run_job(ran)
            self.assertEqual(self.in_use(), 0)
        self.assertFalse((self.cwd / "ran").exists())

    def test_descendant_that_detached_and_closed_its_streams_keeps_the_slot(self) -> None:
        res = self.run_job(python(DETACH))
        pid, _ = self.pids("detached")
        self.assertEqual((res["exit_code"], alive(pid), self.in_use()), (0, True, 1))
        waiting = self.lease(2)
        self.assertEqual(waiting.poll(), ())
        (self.cwd / "release").touch()
        self.until(waiting.poll)
        self.assertFalse(alive(pid))

    def test_descendant_of_a_killed_worker_keeps_the_slot_until_it_stops(self) -> None:
        other, worker = self.lease(), self.worker(python(HOLD, "leader"))
        self.assertTrue(other.poll())
        pid, _ = self.pids("leader")
        third = self.lease()
        worker.kill()
        worker.wait(WAIT_S)
        self.assertEqual((third.poll(), alive(pid), self.in_use()), ((), True, 2))
        (self.cwd / "release").touch()
        self.until(third.poll)
        self.assertFalse(alive(pid))

    def test_descendant_keeps_the_slot_when_the_outer_supervisor_is_killed(self) -> None:
        self.run_job(python(DETACH))
        pid, _ = self.pids("detached")
        inner = int(stat_fields(pid)[1])
        outer = int(stat_fields(inner)[1])
        os.kill(outer, signal.SIGKILL)
        self.until(lambda: not alive(outer))
        self.assertEqual((alive(pid), self.in_use()), (True, 1))
        (self.cwd / "release").touch()
        self.until(lambda: self.in_use() == 0)
        self.assertFalse(alive(pid))

    def test_descendant_is_stopped_when_the_runner_or_inner_supervisor_is_killed(self) -> None:
        for victim_name in ("runner", "inner supervisor"):
            with self.subTest(victim_name):
                (self.cwd / "leader").unlink(missing_ok=True)
                with ThreadPoolExecutor(1) as pool:
                    job = pool.submit(self.run_job, python(HOLD, "leader"))
                    pid, runner = self.pids("leader")
                    os.kill(runner if victim_name == "runner" else int(stat_fields(runner)[1]), signal.SIGKILL)
                    with self.assertRaisesRegex(ResourceError, "lost before it reported"):
                        job.result(WAIT_S)
                self.until(lambda: self.in_use() == 0)
                self.assertFalse(alive(pid))

    def test_timeout_kills_the_whole_job_and_frees_the_slot(self) -> None:
        res = self.run_job(DETACH_THEN_HOLD, timeout=3)
        self.assertEqual((res["exit_code"], res["timed_out"], res["ok"], res["stderr"]),
                         (None, True, False, "Timed out after 3s"))
        self.until(lambda: self.in_use() == 0)
        self.assertEqual([alive(self.pids(name)[0]) for name in ("leader", "detached")], [False, False])

    def test_timeout_still_applies_after_the_worker_died(self) -> None:
        worker = self.worker(python(HOLD, "leader"), timeout=3)
        pid, _ = self.pids("leader")
        worker.kill()
        worker.wait(WAIT_S)
        self.until(lambda: self.in_use() == 0)
        self.assertFalse(alive(pid))

    def test_cancellation_stops_the_job_before_it_propagates(self) -> None:
        class Cancelled(BaseException):
            pass

        def cancel(*_: object) -> None:
            raise Cancelled

        def when_running() -> None:
            self.pids("leader")
            os.kill(os.getpid(), signal.SIGUSR1)

        self.addCleanup(signal.signal, signal.SIGUSR1, signal.signal(signal.SIGUSR1, cancel))
        thread = threading.Thread(target=when_running)
        thread.start()
        with self.assertRaises(Cancelled):
            self.run_job(DETACH_THEN_HOLD)
        thread.join()
        self.assertEqual([alive(self.pids(name)[0]) for name in ("leader", "detached")], [False, False])
        self.assertEqual(self.in_use(), 0)

    def test_cancellation_during_handoff_never_starts_the_command(self) -> None:
        real = subprocess.Popen

        def interrupted(*args: Any, **kwargs: Any) -> Any:
            guardian = real(*args, **kwargs)
            assert guardian.stdin is not None and guardian.stdout is not None
            guardian.stdin.write(b'{"command": ["touch", "ran"], ')
            guardian.stdin.close()
            guardian.stdout.close()
            self.addCleanup(guardian.wait)
            raise KeyboardInterrupt

        with mock.patch.object(mj.subprocess, "Popen", interrupted), self.assertRaises(KeyboardInterrupt):
            self.run_job(["touch", "ran"])
        self.until(lambda: self.in_use() == 0)
        self.assertFalse((self.cwd / "ran").exists())


if __name__ == "__main__":
    unittest.main()
