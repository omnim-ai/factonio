"""The process that holds a managed job's slots until every process of the job is gone (Linux; started only by
`managed_job`, by path, in an isolated interpreter that can import nothing from a checkout).

It becomes two nested supervisors and a runner. Each supervisor keeps the inherited lease descriptor open and is a
child subreaper, so a descendant that detaches, changes session or closes every descriptor is still its child once
orphaned. A supervisor exits only when the kernel reports no children left. There are two so that killing either one
frees nothing. The runner is `git_cli.run_process_captured`, so output capture and the timeout keep one contract.

A lost worker does not stop the job: the timeout still applies and the slots stay held until the job ends. SIGTERM
(cancellation), a timeout and a lost runner or inner supervisor all kill whatever is left of the job.
"""

from __future__ import annotations

import contextlib
import ctypes
import importlib.util
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any, NoReturn

PR_SET_CHILD_SUBREAPER = 36
KILL_INTERVAL_S = 0.05
GIT_CLI = Path(__file__).resolve().parents[2] / "foundation" / "git_cli.py"


def _load_git_cli() -> Any:
    spec = importlib.util.spec_from_file_location("git_cli", GIT_CLI)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _become_subreaper() -> None:
    if ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError("this kernel cannot supervise orphaned processes")


def _children() -> list[int]:
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        with contextlib.suppress(OSError):  # it exited meanwhile
            stat = Path("/proc", pid, "stat").read_bytes()
            if int(stat.rpartition(b")")[2].split()[1]) == os.getpid():
                found.append(int(pid))
    return found


def _stop_job(*_: object) -> None:
    """SIGKILL every direct child, again on each SIGALRM: the orphans of a killed child become direct children. Only
    this process reaps them, so no pid can have been reused."""
    try:
        with contextlib.suppress(OSError):
            for pid in _children():
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
    finally:
        signal.setitimer(signal.ITIMER_REAL, KILL_INTERVAL_S)  # armed last, so a slow scan never nests


def _supervise(child: int) -> NoReturn:
    os.close(0)
    os.close(1)  # the worker reads until the runner closes the last copy
    while True:
        try:
            pid, status = os.wait()
        except ChildProcessError:
            os._exit(0)
        if pid == child and status != 0:
            _stop_job()


def main() -> NoReturn:
    try:
        request = json.loads(sys.stdin.buffer.read())
    except (ValueError, RecursionError):  # the worker was lost before it sent the whole request
        sys.exit(1)
    git_cli = _load_git_cli()
    signal.signal(signal.SIGALRM, _stop_job)
    signal.signal(signal.SIGTERM, _stop_job)
    for _ in range(2):
        _become_subreaper()
        child = os.fork()
        if child:
            _supervise(child)
    with git_cli.capture_full_streams() as streams:
        result = git_cli.run_process_captured(**request)
    with contextlib.suppress(BrokenPipeError):  # the worker is gone
        sys.stdout.write(json.dumps([result, streams]))
        sys.stdout.flush()
    os._exit(1 if result["timed_out"] else 0)


if __name__ == "__main__":
    main()
