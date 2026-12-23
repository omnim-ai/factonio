"""Run one host command inside granted resource slots (`resource_slots`). `job_guardian` holds a duplicate of the lease,
so the slots stay taken until the whole job is gone, even when this worker dies or closes its lease first.

Linux only: elsewhere a job's orphans cannot be tracked, so the command is refused. A process started for the job by an
outside service (`systemd-run`, a container daemon) is not part of the job.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from ...foundation.git_cli import minimal_subprocess_env, publish_full_streams
from ..resource_queue import ResourceError
from ..schema import MAX_OUTPUT_CHARS
from .resource_slots import ResourceLease

RESOURCE_NAME_ENV = "FACTONIO_RESOURCE_NAME"
RESOURCE_SLOTS_ENV = "FACTONIO_RESOURCE_SLOTS"
GUARDIAN = Path(__file__).resolve().with_name("job_guardian.py")
SETTLE_S = 1.0
CANCEL_S = 5.0


def _settle(guardian: subprocess.Popen[bytes], timeout: float) -> None:
    """Reap the guardian, in the background when the job outlives ``timeout``."""
    try:
        guardian.wait(timeout)
    except subprocess.TimeoutExpired:
        threading.Thread(target=guardian.wait, name="factonio-job-guardian", daemon=True).start()


def _supervised(request: bytes, lease_fd: int) -> bytes:
    """The guardian's reply, empty or cut short when it was lost. An exception stops the job before it propagates."""
    try:
        guardian = subprocess.Popen(
            [sys.executable, "-I", "-S", str(GUARDIAN)], cwd="/", env=minimal_subprocess_env(), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, pass_fds=(lease_fd,))
    except OSError as exc:
        raise ResourceError(f"the command did not run: its supervisor could not start: {exc.strerror}") from exc
    assert guardian.stdin is not None and guardian.stdout is not None
    try:
        with guardian.stdout:
            with contextlib.suppress(BrokenPipeError), guardian.stdin:
                guardian.stdin.write(request)
            reply = guardian.stdout.read()
    except BaseException:
        guardian.terminate()
        _settle(guardian, CANCEL_S)
        raise
    _settle(guardian, SETTLE_S)
    if guardian.returncode is not None and guardian.returncode > 0:  # it fails only before the command starts
        raise ResourceError("the command did not run: this host cannot supervise its processes")
    return reply


def run_managed_command(command: Any, cwd: Union[str, Path], timeout: Union[int, float],
                        env: Optional[Mapping[str, str]], lease: ResourceLease, *,
                        max_output_chars: int = MAX_OUTPUT_CHARS) -> dict[str, Any]:
    """`git_cli.run_process_captured` for a command that uses ``lease``'s granted slots, which it finds in
    `RESOURCE_NAME_ENV` and `RESOURCE_SLOTS_ENV` (ascending, comma-separated). `ResourceError` when it cannot be
    supervised or its outcome was lost. The caller still closes ``lease``; that frees the slots only once the job is
    gone. A descendant that outlives a command that finished keeps them until it exits."""
    if lease.fd is None or not lease.granted:
        raise ResourceError("the command did not run: it holds no granted resource slots")
    if sys.platform != "linux":
        raise ResourceError("the command did not run: resource slots need Linux process supervision")
    child_env = {**(minimal_subprocess_env() if env is None else env), RESOURCE_NAME_ENV: lease.request.name,
                 RESOURCE_SLOTS_ENV: ",".join(map(str, sorted(lease.granted)))}
    request = {"command": command, "cwd": os.path.abspath(cwd), "timeout": timeout, "env": child_env,
               "max_output_chars": max_output_chars}
    reply = _supervised(json.dumps(request).encode("ascii"), lease.fd)
    try:
        result, streams = json.loads(reply)
    except (ValueError, RecursionError):
        raise ResourceError("the command's supervisor was lost before it reported an outcome") from None
    for out, err in streams:
        publish_full_streams(out, err)
    return result
