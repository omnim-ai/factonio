"""Host-local Verify runs behind `factonio_spawn_verify`: admission, completion and lookup.

A Verify can outlast its caller's tool deadline, so it runs once on its own daemon thread and the caller waits for it
at most `VERIFY_WAIT_S`. Handles live in this process only: active runs plus the latest `MAX_FINISHED_RUNS` replies.
The Decision Trail and the Cards stay the durable record; a missing handle proves nothing about the checks.
"""

from __future__ import annotations

import contextvars
import json
import threading
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Optional

from ..foundation.kanban_subscribe import calling_session_identity
from ..foundation.store_kanban import current_board, get_hermes_home_path, resolve_kanban_db_path
from ..foundation.vocabulary import StateUnknown, barrier_text, is_host_path_value, scrub_public

RunState = Literal["running", "pass", "fail"]
Scope = tuple[str, str]  # (Hermes home, board file)

VERIFY_WAIT_S = 10.0  # how long a caller waits for the finished result, never a limit on the checks
MAX_ACTIVE_RUNS = 8
MAX_FINISHED_RUNS = 64
RUN_THREAD_NAME = "factonio-verify-run"

BUSY = (f"Verify was not started: {MAX_ACTIVE_RUNS} Verify runs are already active on this host. Start it again after "
        "one finishes.")
NOT_LAUNCHED = "Verify was not started: the host could not start its worker thread. No check ran and no Card exists."
UNKNOWN_RUN = (
    "No Verify run with this verify_run_id is known here. IDs belong to one Hermes home and board and are lost when the "
    f"host restarts or after {MAX_FINISHED_RUNS} later runs finish. This says nothing about the checks: inspect the "
    "Decision Trail and the Cards before starting another Verify.")
INTERNAL_FAILURE = ("Verify stopped on an internal error ({kind}). Inspect the Decision Trail and the Cards before "
                    "starting another Verify.")


class VerifyRunError(RuntimeError):
    """A run this module itself refused or gave up on; its text is fixed and public."""


# --- decisions (pure) ------------------------------------------------------------------------------------------------


def request_key(scope: Scope, caller: tuple[str, ...], args: Mapping[str, Any]) -> str:
    """The identity of one start request: equal only for the same home, board, caller and argument values (object key
    order is ignored, JSON types are not)."""
    return json.dumps([scope, caller, args], sort_keys=True)


def admission(joinable: bool, active: int) -> Literal["join", "start", "refuse"]:
    if joinable:
        return "join"
    return "start" if active < MAX_ACTIVE_RUNS else "refuse"


def with_state(result: Mapping[str, Any]) -> dict[str, Any]:
    """``result`` plus its ``state``: ``pass`` only for a Verify invocation that itself succeeded, never inferred from
    its receipt."""
    passed = result.get("ok") is True
    state: RunState = "pass" if passed else "fail"
    return {**result, "ok": passed, "state": state}


def running_reply(run_id: str) -> dict[str, Any]:
    state: RunState = "running"
    return {"state": state, "ok": False, "verify_run_id": run_id,
            "hint": f'factonio_status(verify_run_id="{run_id}")'}


def failure_result(exc: BaseException) -> dict[str, Any]:
    """The public result of a Verify that raised: a refusal keeps its reason (paths and secrets withheld) and
    its ``workstream`` / ``blocked_by``; any other exception is named by type only."""
    blocked_by = getattr(exc, "blocked_by", None)
    refusal = {"workstream": getattr(exc, "workstream", None), "blocked_by": blocked_by} if blocked_by else {}
    known = isinstance(exc, (StateUnknown, ValueError, VerifyRunError))
    reason = barrier_text(str(exc)) if known else INTERNAL_FAILURE.format(kind=type(exc).__name__)
    return {"ok": False, **refusal, "error": reason}


def _without_host_paths(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _without_host_paths(v) for k, v in value.items()
                if not (str(k).endswith("_path") and is_host_path_value(v))}
    if isinstance(value, (list, tuple)):
        return [_without_host_paths(v) for v in value]
    return barrier_text(value) if is_host_path_value(value) else value


def finished_reply(run_id: str, result: Mapping[str, Any]) -> str:
    """The stored lookup reply as JSON text, so no later read or caller can change it."""
    public = _without_host_paths(scrub_public(with_state(result)))
    return json.dumps({**public, "verify_run_id": run_id}, default=str)


# --- the live runs ---------------------------------------------------------------------------------------------------


@dataclass
class _Run:
    """One active run. Only its thread and its waiting callers keep it (and any exception) once it has finished."""

    run_id: str
    scope: Scope
    key: str
    done: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] = field(default_factory=dict)
    error: Optional[BaseException] = None


class VerifyRuns:
    """The runs of one plugin host. ``_lock`` guards the two maps only: never a wait, a check or a Card."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: dict[str, _Run] = {}  # request key -> run
        self._finished: OrderedDict[str, tuple[Scope, str]] = OrderedDict()  # run id -> (scope, reply), oldest first

    def start(self, scope: Scope, key: str, operation: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Join the active run of ``key``, else run ``operation`` once in a copy of the caller's context. Returns its
        result plus ``state``, or `running_reply` after `VERIFY_WAIT_S`; an exception it raised by then is raised."""
        with self._lock:
            run = self._active.get(key)
            decision = admission(run is not None, len(self._active))
            if decision == "start":
                run = self._active[key] = _Run(f"vr_{uuid.uuid4().hex}", scope, key)
        if run is None:
            raise VerifyRunError(BUSY)
        if decision == "start":
            self._launch(run, operation)
        if not run.done.wait(VERIFY_WAIT_S):
            return running_reply(run.run_id)
        if run.error is not None:
            raise run.error
        return with_state(run.result)

    def read(self, scope: Scope, run_id: Any) -> dict[str, Any]:
        """The current reply of ``run_id`` in ``scope``; starts and changes nothing."""
        if isinstance(run_id, str):
            with self._lock:
                if any(r.run_id == run_id and r.scope == scope for r in self._active.values()):
                    return running_reply(run_id)
                owner, reply = self._finished.get(run_id, (None, ""))
            if owner == scope:
                found: dict[str, Any] = json.loads(reply)
                return found
        return {"ok": False, "state": "fail", "error": UNKNOWN_RUN}

    def _launch(self, run: _Run, operation: Callable[[], dict[str, Any]]) -> None:
        context = contextvars.copy_context()  # the board, home and chat session the Cards subscribe to
        try:
            threading.Thread(target=context.run, args=(self._execute, run, operation), name=RUN_THREAD_NAME,
                             daemon=True).start()
        except Exception:
            self._settle(run, {}, VerifyRunError(NOT_LAUNCHED))

    def _execute(self, run: _Run, operation: Callable[[], dict[str, Any]]) -> None:
        result: dict[str, Any] = {}
        error: Optional[BaseException] = None
        try:
            result = dict(operation())
        except Exception as exc:
            error = exc
        except BaseException as exc:  # a thread exit is a failed run too, and callers catch only `Exception`
            error = VerifyRunError(INTERNAL_FAILURE.format(kind=type(exc).__name__))
        self._settle(run, result, error)

    def _settle(self, run: _Run, result: dict[str, Any], error: Optional[BaseException]) -> None:
        """Publish the one terminal result and release the admission, whatever the result holds."""
        try:
            reply = finished_reply(run.run_id, result if error is None else failure_result(error))
        except Exception as exc:
            reply = finished_reply(run.run_id, {"ok": False, "error": INTERNAL_FAILURE.format(kind=type(exc).__name__)})
        run.result, run.error = result, error
        with self._lock:
            del self._active[run.key]
            self._finished[run.run_id] = (run.scope, reply)
            while len(self._finished) > MAX_FINISHED_RUNS:
                self._finished.popitem(last=False)
        run.done.set()


VERIFY_RUNS = VerifyRuns()


# --- the calling context ---------------------------------------------------------------------------------------------


def calling_scope() -> Scope:
    return str(get_hermes_home_path().resolve()), str(resolve_kanban_db_path().resolve())


def pinned_board() -> Optional[str]:
    """The caller's board by name, so switching boards during a run never moves its Cards; ``None`` when a pinned
    `kanban.db` (``HERMES_KANBAN_DB``) decides instead."""
    board = current_board()
    return board if resolve_kanban_db_path(board) == resolve_kanban_db_path() else None


def start_verify_run(args: Mapping[str, Any], session_id: Optional[str],
                     operation: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """`VerifyRuns.start` for the calling home, board and session."""
    scope = calling_scope()
    return VERIFY_RUNS.start(scope, request_key(scope, calling_session_identity(session_id), args), operation)


def read_verify_run(run_id: Any) -> dict[str, Any]:
    """`VerifyRuns.read` for the calling home and board."""
    return VERIFY_RUNS.read(calling_scope(), run_id)
