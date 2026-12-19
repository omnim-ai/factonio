"""Shell of a Verify run (#580): one `spawn_verification_pair` attempt behind an opaque ``run_id`` that any session on
the board can read, so a Mechanical Verification longer than the caller's wait still ends in a definite state.

Runs live beside the board (``<kanban.db>.factonio-verify-runs/``): ``<run_id>.json`` (the request's identity, then
its recorded outcome), ``<run_id>.lock`` (an exclusive ``flock`` its executor holds until the outcome is recorded:
the OS releases it when the executor dies) and ``active-<key>.json`` (the unfinished run of one request identity).
Claims and publications run under the board's creation lock (`kanban_spawn_lock`), held only briefly and never
through the gate. The state decision is `verification.pause.run_state`.

shortcut: run records are never pruned (about 1 KB each); prune finished ones with board housekeeping if a board
accumulates many thousands.
"""

from __future__ import annotations

import contextvars
import fcntl
import json
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import kanban_spawn_lock, resolve_rigor
from ..foundation.store_kanban import CardStateUnknown, open_board, open_board_ro, resolve_kanban_db_path
from ..foundation.vocabulary import StateUnknown, refusal_fields
from ..trail import get_decision, query_decisions_in_append_order, scrub_public
from ..trail.live_progress import atomic_write_json, read_regular_json, real_dir
from ..verification.pause import outcome_card_ids, parse_run_id, round_lane_ids, run_identity, run_joinable, run_state
from .common import facade

# How long `factonio_spawn_verify` waits for an outcome before it returns the ``running`` handle: quick rounds keep
# their synchronous answer, a slow Mechanical Verification continues in the background.
SPAWN_VERIFY_WAIT_SECONDS = 3.0
_POLL_SECONDS = 0.05
RUNS_DIR_SUFFIX = ".factonio-verify-runs"
INVALID_RUN_ID = "verify_run_id must be a Verify run id (vr_...) issued on this board"
_O_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def board_lock(board: Optional[str]) -> Any:
    """The board's Card creation lock (`kanban_spawn_lock`), the one `spawn_verification_pair` creates under."""
    return kanban_spawn_lock(resolve_kanban_db_path(board))


def runs_dir(board: Optional[str]) -> Path:
    db = resolve_kanban_db_path(board)
    return db.with_name(db.name + RUNS_DIR_SUFFIX)


def _pointer(key: str) -> str:
    return f"active-{key.rsplit(':', 1)[-1]}.json"


def _read(directory: Path, name: str) -> Any:
    return read_regular_json(directory / name)


def owner_alive(directory: Path, run_id: str) -> bool:
    """Whether the run's executor still holds its ownership lock. A missing or unreadable lock reads as dead."""
    try:
        fd = os.open(directory / f"{run_id}.lock", os.O_RDONLY | _O_FLAGS)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)  # also releases the probe's own shared lock
    return False


def _identity_key(kwargs: Mapping[str, Any]) -> Optional[str]:
    """The key equivalent requests share (`verification.pause.run_identity`), ``None`` when the request cannot be resolved
    yet: `spawn_verification_pair` then reports why, and the run joins nothing."""
    try:
        repo = facade().get_repo(str(kwargs["repo_spec"]))
        if repo is None:
            return None
        facts = {k: kwargs.get(k) for k in ("workstream", "unit", "pr_number", "branch", "head_sha", "panel_models",
                                           "fast_path", "gate_verify_on_ci", "has_ui", "impl_card_id")}
        identity = run_identity({
            **facts, "repo": repo["repo"], "base_branch": kwargs.get("base_branch") or "(default)",
            "rigor": resolve_rigor(repo_slug=str(repo["slug"]), override=kwargs.get("rigor")),
            "mechanical_only": bool(kwargs.get("mechanical_only")),
        })
    except (ValueError, TypeError, KeyError):
        return None
    return identity["key"] if identity is not None else None


def _claim(kwargs: Mapping[str, Any], board: Optional[str]) -> tuple[str, Optional[int]]:
    """``(run_id, ownership fd)`` of a new run, or ``(run_id, None)`` joining the live unfinished run of the same
    identity. The new run's lock is held and its record written before the board lock is released."""
    key = _identity_key(kwargs)
    directory = runs_dir(board)
    with board_lock(board):
        if key is not None:
            pointer = _read(directory, _pointer(key))
            other = parse_run_id(pointer.get("run_id")) if isinstance(pointer, Mapping) else None
            if other is not None and run_joinable(_read(directory, f"{other}.json"), key,
                                              owner_alive=owner_alive(directory, other)):
                return other, None
        run_id = f"vr_{uuid.uuid4().hex[:20]}"
        record = {"version": 1, "run_id": run_id, "workstream": str(kwargs.get("workstream")), "identity_key": key,
                  "outcome": None}
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            if not real_dir(directory):
                raise OSError(f"{directory.name} is not a real directory")
            fd = os.open(directory / f"{run_id}.lock", os.O_RDWR | os.O_CREAT | os.O_EXCL | _O_FLAGS, 0o600)
        except OSError as exc:
            raise CardStateUnknown(f"the board's Verify runs cannot be recorded ({exc})",
                                   str(kwargs.get("workstream"))) from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            atomic_write_json(directory, f"{run_id}.json", record, prefix=".run-")
            if key is not None:
                atomic_write_json(directory, _pointer(key), {"run_id": run_id}, prefix=".run-")
        except OSError as exc:
            os.close(fd)
            raise CardStateUnknown(f"the board's Verify runs cannot be recorded ({exc})",
                                   str(kwargs.get("workstream"))) from None
        except BaseException:
            os.close(fd)
            raise
        return run_id, fd


def _publish(run_id: str, result: Mapping[str, Any], board: Optional[str]) -> None:
    """Record ``result`` as the run's outcome (once) and retire its identity pointer. A failure leaves no outcome:
    the run then reads as stopped, never as passed."""
    directory = runs_dir(board)
    try:  # the caller's own fields as a synchronous round returns them; `run_state` scrubs what it projects
        clean = json.loads(json.dumps(result, default=str, allow_nan=False))
    except ValueError:  # a non-finite number: keep the scrubbed copy (`null`) instead of losing the outcome
        clean = json.loads(json.dumps(scrub_public(result), default=str))
    with board_lock(board):
        record = _read(directory, f"{run_id}.json")
        if not isinstance(record, Mapping) or record.get("run_id") != run_id or record.get("outcome") is not None:
            raise OSError(f"Verify run {run_id} has no unfinished record to complete")
        atomic_write_json(directory, f"{run_id}.json", {**record, "outcome": {"result": clean}}, prefix=".run-")
        key = record.get("identity_key")
        if isinstance(key, str):
            pointer = _read(directory, _pointer(key))
            if isinstance(pointer, Mapping) and pointer.get("run_id") == run_id:
                (directory / _pointer(key)).unlink(missing_ok=True)


def _execute(run_id: str, fd: int, kwargs: Mapping[str, Any]) -> tuple[dict[str, Any], Optional[Exception]]:
    """Run the Verify round as the run's owner, record its outcome, then release ownership."""
    error: Optional[Exception] = None
    try:
        try:
            result = facade().spawn_verification_pair(**kwargs)
        except Exception as exc:
            result, error = {"ok": False, **refusal_fields(exc), "error": str(exc)}, exc
        try:
            _publish(run_id, result, kwargs.get("board"))
        except Exception as exc:  # the run then reads as stopped (not passed); the caller still gets its result
            facade().logger.warning("Verify run %s: its outcome could not be recorded (%s)", run_id, exc)
    finally:
        os.close(fd)
    return result, error


def _evidence(record: Mapping[str, Any], board: Optional[str]) -> dict[str, Any]:
    """The stored facts a successful outcome names (`verification.pause.run_state`)."""
    outcome = record.get("outcome")
    result = outcome.get("result") if isinstance(outcome, Mapping) else None
    if not isinstance(result, Mapping) or result.get("ok") is not True:
        return {}
    ids = outcome_card_ids(result)
    try:
        decision = result.get("mechanical_verify_decision_id")
        receipt = get_decision(str(decision)) if decision else None
        with open_board_ro(board) as conn:
            cards = [str(r[0]) for r in conn.execute(
                f"SELECT id FROM tasks WHERE id IN ({','.join('?' for _ in ids)})", ids)] if ids else []
        code = result.get("verify_code_task_id")
        rows = query_decisions_in_append_order(("spawn_verify",), workstream=str(record.get("workstream"))) \
            if code else []
    except (StateUnknown, OSError, ValueError, sqlite3.Error) as exc:
        return {"unreadable": str(exc)}
    recorded = any(isinstance(r.get("evidence"), Mapping) and code in round_lane_ids(r["evidence"]) for r in rows)
    return {"receipt": receipt, "cards": cards, "round_recorded": recorded}


def _state(run_id: str, board: Optional[str]) -> tuple[dict[str, Any], Any]:
    """``(public state, record)`` of the run, rechecking the record when its executor is gone (it records its
    outcome before releasing ownership)."""
    directory = runs_dir(board)
    record = _read(directory, f"{run_id}.json")
    alive = False
    if isinstance(record, Mapping) and record.get("outcome") is None:
        alive = owner_alive(directory, run_id)
        if not alive:
            record = _read(directory, f"{run_id}.json")
    evidence = _evidence(record, board) if isinstance(record, Mapping) else {}
    return run_state(run_id, record, owner_alive=alive, evidence=evidence), record


def verify_run_status(verify_run_id: Any, board: Optional[str] = None) -> dict[str, Any]:
    """Read-only public state of one Verify run by its exact id (`verification.pause.run_state`); never runs a check or
    creates a Card."""
    run_id = parse_run_id(verify_run_id)
    if run_id is None:
        return {"ok": False, "state": "fail", "run_id": None, "public_errors": [INVALID_RUN_ID]}
    return _state(run_id, board)[0]


def _wait(run_id: str, board: Optional[str], deadline: Optional[float]) -> tuple[dict[str, Any], Any]:
    """The run's state once it leaves ``running`` or at ``deadline`` (``None``: block on its ownership lock until
    its executor finishes or dies; no board lock is held while waiting)."""
    if deadline is None:
        try:
            fd = os.open(runs_dir(board) / f"{run_id}.lock", os.O_RDONLY | _O_FLAGS)
        except OSError:
            fd = None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH)
            except OSError:
                pass  # the state below then reads the record as it is
            finally:
                os.close(fd)
        return _state(run_id, board)
    while True:
        state, record = _state(run_id, board)
        if state["state"] != "running" or time.monotonic() >= deadline:
            return state, record
        time.sleep(_POLL_SECONDS)


def _response(state: Mapping[str, Any], record: Any, *, joined: bool, session_id: Optional[str],
              board: Optional[str]) -> dict[str, Any]:
    """The caller's response: ``running`` alone, else the recorded result (the same fields a synchronous round
    returns) with ``state``, ``run_id``, the decided ``ok`` and, on ``fail``, ``public_errors``. A joined passing
    round reads as reused, and its Cards gain the joining caller's session."""
    if state["state"] == "running":
        return dict(state)
    outcome = record.get("outcome") if isinstance(record, Mapping) else None
    result = outcome.get("result") if isinstance(outcome, Mapping) else None
    res: dict[str, Any] = {**(result if isinstance(result, Mapping) else {}),
                           **{k: state[k] for k in ("ok", "state", "run_id", "public_errors") if k in state}}
    res.setdefault("mechanical_verify_status", state.get("mechanical_verify_status"))
    ids = outcome_card_ids(res)
    if state["state"] == "pass" and joined and ids and res.get("mechanical_only") is not True:
        res["round_reused"] = True
        try:
            with open_board(board) as conn:
                res["subscribed"] = all([facade().auto_subscribe_task(conn, i, session_id=session_id) for i in ids])
        except (StateUnknown, OSError):
            res["subscribed"] = False
    return res


def spawn_verify_run(kwargs: Mapping[str, Any], *, session_id: Optional[str] = None,
                     wait: float = SPAWN_VERIFY_WAIT_SECONDS) -> dict[str, Any]:
    """`factonio_spawn_verify`: start (or join an equivalent live) Verify run of `spawn_verification_pair` with
    ``kwargs``, and return its outcome when it is recorded within ``wait`` seconds, else ``{ok: false, state:
    "running", run_id}``. The owner's run continues in a background thread in the caller's context; its outcome is
    recorded whether or not anyone asks."""
    board = kwargs.get("board")
    run_id, fd = _claim(kwargs, board)
    if fd is not None:
        context = contextvars.copy_context()
        try:
            threading.Thread(target=context.run, args=(_execute, run_id, fd, kwargs), name=f"factonio-{run_id}").start()
        except BaseException:
            os.close(fd)  # never started: the run reads as stopped
            raise
    state, record = _wait(run_id, board, time.monotonic() + wait)
    return _response(state, record, joined=fd is None, session_id=session_id, board=board)


def run_verify(kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """`hermes factonio verify`: the same Verify run, synchronously, with `spawn_verification_pair`'s own result and
    exceptions. Joining an equivalent live run waits for it and returns its recorded result (``ValueError`` when it
    failed to start a round or stopped without an outcome)."""
    board = kwargs.get("board")
    run_id, fd = _claim(kwargs, board)
    if fd is not None:
        result, error = _execute(run_id, fd, kwargs)
        if error is not None:
            raise error
        return result
    state, record = _wait(run_id, board, None)
    res = _response(state, record, joined=True, session_id=None, board=board)
    if state["state"] == "fail" and "mechanical_verify_receipt" not in res:
        message = str(res.get("error") or state["public_errors"][0])
        if res.get("blocked_by") == "state_unknown":
            raise CardStateUnknown(message, res.get("workstream"))
        raise ValueError(message)
    return res


__all__ = ["INVALID_RUN_ID", "SPAWN_VERIFY_WAIT_SECONDS", "run_verify", "runs_dir", "spawn_verify_run",
           "verify_run_status"]
