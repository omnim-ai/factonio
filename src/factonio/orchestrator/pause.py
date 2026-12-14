"""Workstream pause enforcement on the board: the hold Card, its reconciliation hooks and the read-only snapshot.

The Decision Trail decides whether a Workstream is paused (`verification.pause.pause_state`); the board enforces it.
One unassigned, ``blocked`` hold Card per pause (``[pause] <workstream>``) parents every non-running, non-terminal Card
of the Workstream, so Hermes's own dependency gate keeps them unstarted. Only the owner's resume completes it, last; a
hold still open under a resume marks that resume incomplete (`Resume incomplete`), and the Workstream stays held.
Reconciliation (`orchestrator.pause_reconcile`) links late Cards on every dispatch tick and Card completion, and the
``kanban_task_claimed`` hook parks a claim that slipped through; both decide from the pause / resume row read under
`board_lock`, and neither ever finishes a resume. The board is written
only through public `hermes_cli.kanban_db` functions; every decision is the pure core's. The owner actions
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
from ..foundation.vocabulary import PAUSE_HOLD_KEY_PREFIX as HOLD_KEY_PREFIX
from ..trail.pause import all_latest_pause_rows, latest_pause_rows
from ..trail.store import parse_iso
from ..verification.panel import classify_phase
from ..verification.pause import PAUSE_BLOCK_PREFIX, TERMINAL_STATUSES, gate_refusal, pause_state, pause_status
from .common import facade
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


def open_hold_ids(conn: sqlite3.Connection, workstream: str) -> list[str]:
    """Open hold Cards; under a resumed Workstream one marks a resume the owner has not finished (`Resume incomplete`)."""
    return _open_holds(workstream_tasks(conn, workstream))


def holding_decision(conn: sqlite3.Connection, workstream: str, row: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The decision whose hold keeps ``workstream`` held: its pause, or its resume while that resume is incomplete;
    ``None`` when nothing holds it. ``row`` is the Workstream's newest pause / resume row."""
    if row is None:
        return None
    return str(row["id"]) if pause_state([row])["paused"] or open_hold_ids(conn, workstream) else None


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
        idempotency_key=_hold_key(conn, decision_id), workspace_kind="scratch", pause_hold=True,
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


def pause_blocked(conn: sqlite3.Connection, tasks: Iterable[Mapping[str, Any]]) -> list[str]:
    """Work Cards whose latest block is the pause's own (``workstream_paused:``): the only blocks resume undoes."""
    return [str(t["id"]) for t in work_cards(tasks)
            if t["status"] == "blocked" and block_reason(conn, t["id"]).startswith(PAUSE_BLOCK_PREFIX)]


def release_holds(conn: sqlite3.Connection, workstream: str, *, summary: str) -> list[str]:
    """Unblock the Cards that stopped with a ``workstream_paused:`` reason, then complete every open hold Card
    (Hermes's compare-and-set: one caller wins); returns the unblocked Card ids. Unblocking first keeps the open hold
    as the durable `Resume incomplete` marker a crash at any step leaves for the owner's next resume."""
    from hermes_cli import kanban_db

    unblocked = [card for card in pause_blocked(conn, workstream_tasks(conn, workstream))
                 if kanban_db.unblock_task(conn, card)]
    for hold_id in _open_holds(workstream_tasks(conn, workstream)):
        kanban_db.complete_task(conn, hold_id, result="resumed", summary=summary)
    return unblocked


def card_refusal(conn: sqlite3.Connection, workstream: str, resume_of: Optional[str]) -> Optional[str]:
    """The pause gate of the single Card creation point (`store_kanban.create_workstream_task`, which runs it under
    `kanban_spawn_lock`): refuses while the governing pause / resume row read here is a pause, or a resume whose hold
    is still open, unless ``resume_of`` is that incomplete resume finishing its own start. An unreadable Trail
    refuses (raises), except for the first Card of a Workstream with no Card on the board in any status: pause
    refuses such a Workstream, so it has never been paused."""
    try:
        row = latest_pause_rows([workstream]).get(workstream)
    except (sqlite3.Error, OSError, ValueError):
        if conn.execute(f"SELECT 1 FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ? LIMIT 1", (workstream,)).fetchone():
            raise
        return None
    hold_open = row is not None and bool(open_hold_ids(conn, workstream))
    return gate_refusal(workstream, row, hold_open=hold_open, action="creating a Card", resume_of=resume_of)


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
    """The live pause summary of a paused or resume-incomplete Workstream (``None`` otherwise) without
    ``pending_decisions``: ``status`` (``Paused`` / ``Resume incomplete``), ``decision_id``, ``paused_at_ms``,
    ``actor``, ``why``, ``running``, ``held``, ``forge_operations``, ``review_href``. Reads only; ``ValueError`` when
    the pause state cannot be read."""
    from ..foundation.store_kanban import open_kanban_ro

    try:
        rows = latest_pause_rows([workstream])
        conn = open_kanban_ro(resolve_kanban_db_path(board), strict=True)
        tasks: list[dict[str, Any]] = []
        if conn is not None:
            with closing(conn):
                conn.row_factory = sqlite3.Row
                tasks = workstream_tasks(conn, workstream)
    except (sqlite3.Error, OSError) as exc:
        raise ValueError(f"the pause state of {workstream!r} cannot be read: {exc}") from None
    row = rows.get(workstream)
    status = pause_status(row, bool(_open_holds(tasks)))
    if status is None or row is None:
        return None
    raw = row.get("evidence")
    evidence: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return {"status": status, "decision_id": row["id"],
            "paused_at_ms": int(parse_iso(str(row["ts"])).timestamp() * 1000),
            "actor": row.get("actor"), "why": row.get("why"), "running": running_cards(tasks),
            "held": [str(t["id"]) for t in holdable(tasks)],
            "forge_operations": list(evidence.get("forge_operations") or []), "review_href": f"/v2/workstreams/{workstream}"}


# --- reconciliation hooks -----------------------------------------------------------------------------------------


def card_workstream(conn: sqlite3.Connection, task_id: Any) -> str:
    row = conn.execute(f"SELECT {KANBAN_WORKSTREAM_COLUMN} FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return str(row[0] or "") if row is not None else ""


def park_claim(task_id: str, run_id: Any, *, board: Optional[str] = None) -> bool:
    """Return a just-claimed Card of a paused (or resume-incomplete) Workstream to ``todo`` under its hold Card before
    it does any work (its run ends ``blocked`` without counting as a failure). ``True`` when parked. Decides from the
    pause / resume row read under the board lock, so a resume that finished meanwhile parks nothing."""
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    if not all_latest_pause_rows():
        return False  # hint only (never paused: never touch the board); the decision is re-read under the lock
    with board_lock(board), connect_closing(board=board) as conn:
        workstream = card_workstream(conn, task_id)
        if not workstream:
            return False
        decision_id = holding_decision(conn, workstream, latest_pause_rows([workstream]).get(workstream))
        if decision_id is None:
            return False
        hold_id = _ensure_hold(conn, workstream, decision_id)
        kanban_db.link_tasks(conn, hold_id, task_id, expected_child_run_id=int(run_id))
        return bool(kanban_db.block_task(conn, task_id, kind="dependency", expected_run_id=int(run_id),
                                         reason=f"held by the pause of workstream {workstream} ({decision_id})"))


def hook_board(board: Any) -> Optional[str]:
    """The board a hook payload names, ``None`` for the current one: Hermes fires hooks with
    ``board=get_current_board()``, which would outrank a ``HERMES_KANBAN_DB`` pin in its own resolvers."""
    slug = board if isinstance(board, str) and board else None
    if slug is None:
        return None
    from hermes_cli.kanban_db import get_current_board

    return None if slug == get_current_board() else slug


def run_hook(name: str, fn: Any, **kwargs: Any) -> None:
    if getattr(_LOCAL, "held", False):  # fired by this module's own write: the caller already reconciles
        return
    try:
        fn(**kwargs)
    except Exception as exc:  # an observer never breaks a Kanban transition; the next reconciliation repeats it
        facade().logger.warning("factonio pause %s hook failed: %s", name, exc)


def on_task_claimed(**kwargs: Any) -> None:
    """`kanban_task_claimed`: park a claim of a paused Workstream."""
    if kwargs.get("task_id") and kwargs.get("run_id") is not None:
        run_hook("claim", park_claim, task_id=str(kwargs["task_id"]), run_id=kwargs["run_id"],
              board=hook_board(kwargs.get("board")))
