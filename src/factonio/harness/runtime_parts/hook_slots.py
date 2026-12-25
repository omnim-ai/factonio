"""Admission of a hook that declares ``resource``: it takes its host slots (`resource_slots`) before the host hook lock
and before any of its time counts, and keeps them for every attempt and its report gate.

Slots always come before the host lock, so two runs never hold one each. The one order this cannot fix is a hook whose
own command starts another hook run: whatever that run would wait for may itself be waiting for the calling hook. Such a
nested request is admitted at once or refused, never queued.
"""

from __future__ import annotations

import contextlib
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, ContextManager, Iterator, Mapping, Optional

from ..resource_queue import ResourceError, ResourceRequest
from .hook_runs import NOT_RUN_PREFIX
from .host_lock import nested_hook_run
from .managed_job import JobLost, run_managed_command
from .resource_slots import ResourceLease, resource_slots

WAIT_EVENT_S = 60.0  # below `trail.live_progress.MIN_STALE_S`, so a waiting run never looks abandoned

# Runs ``(command, cwd, timeout, env)`` in the granted slots.
ManagedRun = Callable[[Any, Path, int, Mapping[str, str]], dict[str, Any]]


class _Withdrawn(Exception):
    """The run stopped while the hook was still waiting."""


@contextlib.contextmanager
def _hook_slots(request: ResourceRequest, runner_id: str, stopped: Callable[[], bool],
                waiting: Callable[[], None]) -> Iterator[ResourceLease]:
    if runner_id != "host":
        raise ResourceError(f"slots are available only on the host runtime, not on {runner_id}")
    if sys.platform != "linux":
        raise ResourceError("slots need Linux process supervision")
    next_event = 0.0

    def on_wait() -> None:
        nonlocal next_event
        if stopped():
            raise _Withdrawn
        if nested_hook_run():
            raise ResourceError("none are free now, and a run started by another hook cannot wait for them: that hook "
                                "may be holding them up")
        if time.monotonic() >= next_event:
            waiting()
            next_event = time.monotonic() + WAIT_EVENT_S

    with resource_slots(request, on_wait) as lease:
        yield lease


def _managed_run(lease: ResourceLease) -> ManagedRun:
    def run(command: Any, cwd: Path, timeout: int, env: Mapping[str, str]) -> dict[str, Any]:
        try:
            return run_managed_command(command, cwd, timeout, env, lease)
        except ResourceError as exc:
            why = str(exc) if isinstance(exc, JobLost) else f"{NOT_RUN_PREFIX}{exc}"
            return {"command": command, "exit_code": None, "ok": False, "timed_out": False, "stdout": "", "stderr": why}

    return run


def admit_hook(hook: Mapping[str, Any], runner_id: str, control: tuple[ContextManager[Any], threading.Event],
               waiting: Callable[[], None], execute: Callable[[Optional[ManagedRun]], dict[str, Any]],
               refuse: Callable[[str], dict[str, Any]]) -> Optional[dict[str, Any]]:
    """The result of ``execute`` while the slots ``hook`` declares and then the turn of ``control`` (``(turn,
    aborted)``) are held; ``execute`` gets the runner of its command, None for a hook that declares none (no resource
    state is touched). When the slots cannot be granted it is the result of ``refuse`` with the reason, and None when
    the run was ``aborted`` first. While the hook waits, ``waiting`` is called at once and then every `WAIT_EVENT_S`."""
    turn, aborted = control
    if "resource" not in hook:
        with turn:
            return None if aborted.is_set() else execute(None)
    request = ResourceRequest(**hook["resource"])
    try:
        with _hook_slots(request, runner_id, aborted.is_set, waiting) as lease, turn:
            return None if aborted.is_set() else execute(_managed_run(lease))
    except _Withdrawn:
        return None
    except ResourceError as exc:
        return refuse(f"{NOT_RUN_PREFIX}cannot reserve {request.slots} slot(s) of host resource {request.name}: {exc}")
