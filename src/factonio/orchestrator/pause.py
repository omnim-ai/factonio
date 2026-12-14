"""Workstream pause enforcement on the board: the hold Card, its reconciliation hooks and the read-only snapshot.

The Decision Trail decides whether a Workstream is paused (`verification.pause.pause_state`); the board enforces it.
One unassigned, ``blocked`` hold Card per pause (``[pause] <workstream>``) parents every non-running, non-terminal Card
of the Workstream, so Hermes's own dependency gate keeps them unstarted. Reconciliation links late Cards on every
dispatch tick and Card completion, and the ``kanban_task_claimed`` hook parks a claim that slipped through. The board
is written only through public `hermes_cli.kanban_db` functions; every decision is the pure core's. The owner actions
(`pause_workstream`, `resume_workstream`) live in `orchestrator.pause_actions`.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional

from ..config.config import PLUGIN_ID, kanban_spawn_lock
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, create_workstream_task, resolve_kanban_db_path
from ..trail.pause import all_latest_pause_rows, latest_pause_rows
from ..trail.store import parse_iso
from ..verification.panel import classify_phase
from ..verification.pause import PAUSE_BLOCK_PREFIX, TERMINAL_STATUSES, pause_state
from .common import facade

HOLD_KEY_PREFIX = "factonio-pause:"
_COLS = (f"id, title, status, assignee, body, skills, idempotency_key, branch_name, workspace_path, created_at, "
         f"started_at, completed_at, {KANBAN_WORKSTREAM_COLUMN} AS workstream")
_LOCAL = threading.local()  # set while this thread holds the board lock here: its own hooks must not re-take it


@contextmanager
def board_lock(board: Optional[str]) -> Iterator[None]:
    """`kanban_spawn_lock` (not re-entrant), marking this thread so hooks fired by its own Kanban writes skip."""
    with kanban_spawn_lock(resolve_kanban_db_path(board)):
        _LOCAL.held = True
        try:
            yield
        finally:
            _LOCAL.held = False


# --- board reads (through the write connection the caller holds) ---------------------------------------------


def workstream_tasks(conn: sqlite3.Connection, workstream: str) -> list[dict[str, Any]]:
    rows = conn.execute(f"SELECT {_COLS} FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ? AND status != 'archived' "
                        "ORDER BY created_at ASC, rowid ASC", (workstream,)).fetchall()
    return [dict(r) for r in rows]


def _is_hold(task: Mapping[str, Any]) -> bool:
    return str(task.get("idempotency_key") or "").startswith(HOLD_KEY_PREFIX) and not task.get("assignee")


def work_cards(tasks: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [t for t in tasks if not _is_hold(t)]


def holdable(tasks: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [t for t in work_cards(tasks) if t["status"] not in TERMINAL_STATUSES and t["status"] != "running"]


def _open_holds(tasks: Iterable[Mapping[str, Any]]) -> list[str]:
    return [str(t["id"]) for t in tasks if _is_hold(t) and t["status"] not in TERMINAL_STATUSES]


def _hold_key(conn: sqlite3.Connection, decision_id: str) -> str:
    """The idempotency key of the next hold Card of one pause: Hermes replays a finished Card for a reused key, so a
    hold someone closed during the pause is replaced under a numbered key."""
    base = f"{HOLD_KEY_PREFIX}{decision_id}"
    used = conn.execute("SELECT COUNT(*) FROM tasks WHERE idempotency_key = ? OR idempotency_key LIKE ?",
                        (base, f"{base}:%")).fetchone()[0]
    return base if not used else f"{base}:{used}"


def _ensure_hold(conn: sqlite3.Connection, workstream: str, decision_id: str) -> str:
    open_holds = _open_holds(workstream_tasks(conn, workstream))
    if open_holds:
        return open_holds[0]
    return str(create_workstream_task(
        conn, workstream=workstream, title=f"[pause] {workstream}"[:120], created_by=PLUGIN_ID, initial_status="blocked",
        idempotency_key=_hold_key(conn, decision_id), workspace_kind="scratch",
        body=(f"Factonio holds the queued Cards of Workstream `{workstream}` while it is paused (decision "
              f"`{decision_id}`). Do not complete or archive this Card: run `hermes factonio resume {workstream}`."),
    ))


def _link_held(conn: sqlite3.Connection, hold_id: str, tasks: list[dict[str, Any]]) -> list[str]:
    """Link every holdable Card under ``hold_id`` (running Cards never); returns the Cards now held."""
    from hermes_cli import kanban_db

    linked = set(kanban_db.child_ids(conn, hold_id))
    for task in holdable(tasks):
        if task["id"] in linked:
            continue
        try:
            kanban_db.link_tasks(conn, hold_id, str(task["id"]))
            linked.add(task["id"])
        except ValueError:  # started meanwhile (a running Card cannot be linked) or a cycle: never held
            continue
    return sorted(str(t["id"]) for t in holdable(tasks) if t["id"] in linked)


def hold_cards(conn: sqlite3.Connection, workstream: str, decision_id: str) -> tuple[str, list[str]]:
    hold_id = _ensure_hold(conn, workstream, decision_id)
    return hold_id, _link_held(conn, hold_id, workstream_tasks(conn, workstream))


def block_reason(conn: sqlite3.Connection, task_id: str) -> str:
    from hermes_cli import kanban_db

    blocks = [e for e in kanban_db.list_events(conn, task_id) if e.kind == "blocked"]
    return str((blocks[-1].payload or {}).get("reason") or "") if blocks else ""


def release_holds(conn: sqlite3.Connection, workstream: str, *, summary: str) -> list[str]:
    """Complete every open hold Card (Hermes's compare-and-set: one caller wins), then unblock the Cards that stopped
    with a ``workstream_paused:`` reason; returns the unblocked Card ids."""
    from hermes_cli import kanban_db

    tasks = workstream_tasks(conn, workstream)
    for hold_id in _open_holds(tasks):
        kanban_db.complete_task(conn, hold_id, result="resumed", summary=summary)
    unblocked = []
    for task in work_cards(tasks):
        if task["status"] == "blocked" and block_reason(conn, task["id"]).startswith(PAUSE_BLOCK_PREFIX):
            if kanban_db.unblock_task(conn, task["id"]):
                unblocked.append(str(task["id"]))
    return unblocked


def latest_state(workstream: str) -> dict[str, Any]:
    rows = latest_pause_rows([workstream])
    return pause_state([rows[workstream]] if workstream in rows else [])


# --- facts --------------------------------------------------------------------------------------------------------


def _local_head(workspace: Any) -> Optional[str]:
    from ..repos.git_ops import verify_commit

    if not isinstance(workspace, str) or not Path(workspace).is_dir():
        return None
    try:
        return verify_commit(Path(workspace), "HEAD")
    except Exception:
        return None


def running_cards(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"card_id": t["id"], "phase": classify_phase(dict(t)), "title": t["title"], "branch": t.get("branch_name"),
             "head_sha": _local_head(t.get("workspace_path"))} for t in work_cards(tasks) if t["status"] == "running"]


# --- read-only status ---------------------------------------------------------------------------------------------


def pause_snapshot(workstream: str, *, board: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The live pause summary of a paused Workstream (``None`` when not paused) without ``pending_decisions``:
    ``decision_id``, ``paused_at_ms``, ``actor``, ``why``, ``running``, ``held``, ``forge_operations``,
    ``review_href``. Reads only; ``ValueError`` when the pause state cannot be read."""
    from ..foundation.store_kanban import open_kanban_ro

    try:
        state = latest_state(workstream)
    except (sqlite3.Error, OSError) as exc:
        raise ValueError(f"the pause state of {workstream!r} cannot be read: {exc}") from None
    if not state["paused"]:
        return None
    row = state["decision"]
    conn = open_kanban_ro(resolve_kanban_db_path(board), strict=True)
    tasks: list[dict[str, Any]] = []
    if conn is not None:
        with closing(conn):
            conn.row_factory = sqlite3.Row
            tasks = workstream_tasks(conn, workstream)
    raw = row.get("evidence")
    evidence: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return {"decision_id": row["id"], "paused_at_ms": int(parse_iso(str(row["ts"])).timestamp() * 1000),
            "actor": row.get("actor"), "why": row.get("why"), "running": running_cards(tasks),
            "held": [str(t["id"]) for t in holdable(tasks)],
            "forge_operations": list(evidence.get("forge_operations") or []), "review_href": f"/v2/workstreams/{workstream}"}


# --- reconciliation hooks -----------------------------------------------------------------------------------------


def _open_hold_workstreams(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute(
        f"SELECT DISTINCT {KANBAN_WORKSTREAM_COLUMN} FROM tasks WHERE idempotency_key LIKE ? "
        "AND status NOT IN ('done', 'archived')", (f"{HOLD_KEY_PREFIX}%",)).fetchall()}


def reconcile_holds(*, board: Optional[str] = None) -> dict[str, list[str]]:
    """Hold every queued Card of each paused Workstream and release the hold Cards a recorded resume left open (a
    crash after the resume row). ``{held, released}`` Workstreams; idempotent, and a no-op (no lock, no board read)
    when no Workstream was ever paused."""
    from hermes_cli.kanban_db_connect import connect_closing

    out: dict[str, list[str]] = {"held": [], "released": []}
    latest = all_latest_pause_rows()
    if not latest:
        return out
    paused = {ws: row for ws, row in latest.items() if pause_state([row])["paused"]}
    with board_lock(board), connect_closing(board=board) as conn:
        for ws, row in sorted(paused.items()):
            hold_cards(conn, ws, str(row["id"]))
            out["held"].append(ws)
        for ws in sorted(_open_hold_workstreams(conn) - set(paused)):
            release_holds(conn, ws, summary=f"Workstream {ws} resumed")
            out["released"].append(ws)
    return out


def _card_workstream(conn: sqlite3.Connection, task_id: Any) -> str:
    row = conn.execute(f"SELECT {KANBAN_WORKSTREAM_COLUMN} FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return str(row[0] or "") if row is not None else ""


def park_claim(task_id: str, run_id: Any, *, board: Optional[str] = None) -> bool:
    """Return a just-claimed Card of a paused Workstream to ``todo`` under its hold Card before it does any work
    (its run ends ``blocked`` without counting as a failure). ``True`` when parked."""
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    if not any(pause_state([row])["paused"] for row in all_latest_pause_rows().values()):
        return False  # nothing paused: never touch the board
    with connect_closing(board=board) as conn:
        workstream = _card_workstream(conn, task_id)
        if not workstream:
            return False
        state = latest_state(workstream)
        if not state["paused"]:
            return False
        decision_id = str(state["decision"]["id"])
        with board_lock(board):
            hold_id = _ensure_hold(conn, workstream, decision_id)
        kanban_db.link_tasks(conn, hold_id, task_id, expected_child_run_id=int(run_id))
        return bool(kanban_db.block_task(conn, task_id, kind="dependency", expected_run_id=int(run_id),
                                         reason=f"held by the pause of workstream {workstream} ({decision_id})"))


def _hook_board(board: Any) -> Optional[str]:
    """The board a hook payload names, ``None`` for the current one: Hermes fires hooks with
    ``board=get_current_board()``, which would outrank a ``HERMES_KANBAN_DB`` pin in its own resolvers."""
    slug = board if isinstance(board, str) and board else None
    if slug is None:
        return None
    from hermes_cli.kanban_db import get_current_board

    return None if slug == get_current_board() else slug


def _hook(name: str, fn: Any, **kwargs: Any) -> None:
    if getattr(_LOCAL, "held", False):  # fired by this module's own write: the caller already reconciles
        return
    try:
        fn(**kwargs)
    except Exception as exc:  # an observer never breaks a Kanban transition; the next reconciliation repeats it
        facade().logger.warning("factonio pause %s hook failed: %s", name, exc)


def on_task_claimed(**kwargs: Any) -> None:
    """`kanban_task_claimed`: park a claim of a paused Workstream."""
    if kwargs.get("task_id") and kwargs.get("run_id") is not None:
        _hook("claim", park_claim, task_id=str(kwargs["task_id"]), run_id=kwargs["run_id"],
              board=_hook_board(kwargs.get("board")))


def _reconcile_card(task_id: str, board: Optional[str]) -> None:
    from hermes_cli.kanban_db_connect import connect_closing

    if not any(pause_state([row])["paused"] for row in all_latest_pause_rows().values()):
        return  # nothing paused: never touch the board
    with connect_closing(board=board) as conn:
        workstream = _card_workstream(conn, task_id)
    if workstream and latest_state(workstream)["paused"]:
        reconcile_holds(board=board)


def on_task_completed(**kwargs: Any) -> None:
    """`kanban_task_completed`: hold the Cards a completion just made ready in a paused Workstream."""
    if kwargs.get("task_id"):
        _hook("completed", _reconcile_card, task_id=str(kwargs["task_id"]), board=_hook_board(kwargs.get("board")))


def on_dispatch_tick(**kwargs: Any) -> None:
    """`on_kanban_dispatch_tick`: reconcile every pause (skipped on a dry run)."""
    if not kwargs.get("dry_run"):
        _hook("tick", reconcile_holds, board=_hook_board(kwargs.get("board")))
