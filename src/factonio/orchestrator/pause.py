"""Workstream pause enforcement on the board: the hold Card, its reconciliation hooks and the read-only snapshot.

The Decision Trail decides whether a Workstream is paused (`verification.pause.pause_state`); the board enforces it.
One unassigned, ``blocked`` hold Card per pause (``[pause] <workstream>``), on the board the pause entry records and
no other, parents every non-running, non-terminal Card of the Workstream there, so Hermes's own dependency gate keeps
them unstarted. Only the owner's resume completes it, last; a hold still open under a resume marks that resume
incomplete (`Resume incomplete`), and the Workstream stays held.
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

from ..config.config import PLUGIN_ID, WORKER_PROFILE, kanban_spawn_lock
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    BoardUnavailable,
    CardCreationRefused,
    board_file,
    check_card_creation,
    create_workstream_task,
    open_board,
    open_kanban_ro,
    resolve_kanban_db_path,
)
from ..foundation.vocabulary import PAUSE_HOLD_KEY_PREFIX as HOLD_KEY_PREFIX
from ..trail.pause import all_latest_pause_rows, latest_pause_rows
from ..trail.store import resolve_db_path, trail_db_exists, trail_writable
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


def row_board(row: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The board (real path of its `kanban.db`) a pause / resume row recorded, ``None`` when it names none."""
    evidence = row.get("evidence") if row is not None else None
    board = evidence.get("board") if isinstance(evidence, Mapping) else None
    return board if isinstance(board, str) and board else None


def on_pause_board(conn: sqlite3.Connection, row: Mapping[str, Any]) -> bool:
    """Whether ``conn`` is the board pause / resume ``row`` holds: holds are created, reconciled and released only
    there. A row that records no board holds the board that reads it."""
    board = row_board(row)
    return board is None or board == board_file(conn)


def hold_open(conn: sqlite3.Connection, workstream: str, row: Mapping[str, Any]) -> bool:
    """Whether ``row``'s board still has an open hold Card for ``workstream`` (under a resume: `Resume incomplete`),
    read through ``conn`` on that board, else read-only there. A missing pause board is ``state_unknown``."""
    if on_pause_board(conn, row):
        return bool(open_hold_ids(conn, workstream))
    other = open_kanban_ro(str(row_board(row)), strict=True)
    if other is None:
        raise ValueError(f"state_unknown: the board {row_board(row)} that holds workstream {workstream!r} is missing")
    with closing(other):
        other.row_factory = sqlite3.Row
        return bool(open_hold_ids(other, workstream))


def holding_decision(conn: sqlite3.Connection, workstream: str, row: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The decision whose hold keeps ``workstream`` held on ``conn``'s board: its pause, or its resume while that
    resume is incomplete; ``None`` when nothing holds it there (another board's pause never holds this one).
    ``row`` is the Workstream's newest pause / resume row."""
    if row is None or not on_pause_board(conn, row):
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


def governing_row(conn: sqlite3.Connection, workstream: str) -> Optional[dict[str, Any]]:
    """The Workstream's newest pause / resume row, read strictly (`trail.pause.TrailMissing`, ``sqlite3.Error`` or
    ``OSError`` when the Trail is missing or unreadable). An open hold Card with no such row means the Trail lost the
    pause that created it: ``ValueError`` (``state_unknown``), never "not paused"."""
    row = latest_pause_rows([workstream]).get(workstream)
    if row is None and open_hold_ids(conn, workstream):
        raise ValueError(f"state_unknown: workstream {workstream!r} has an open pause hold Card but the Decision Trail "
                         "has no pause or resume decision for it")
    return row


def card_refusal(conn: sqlite3.Connection, workstream: str, resume_of: Optional[str]) -> Optional[str]:
    """The pause gate of the single Card creation point (`store_kanban.create_workstream_task`, which runs it under
    `kanban_spawn_lock`): refuses while the governing pause / resume row read here is a pause, or a resume whose hold
    is still open on its board, unless ``resume_of`` is that incomplete resume finishing its own start. It refuses on
    every board, not only the pause's. A missing or unreadable Trail raises (`governing_row`), for every Workstream
    including one with no Card yet."""
    row = governing_row(conn, workstream)
    unfinished = row is not None and not pause_state([row])["paused"] and hold_open(conn, workstream, row)
    return gate_refusal(workstream, row, hold_open=unfinished, action="creating a Card", resume_of=resume_of)


def require_start_state(conn: sqlite3.Connection, workstream: str) -> None:
    """Raise `CardCreationRefused` unless Workstream start may record its Trail entry and then create its first Card on
    ``conn``: the creation point's checks against a readable Trail. With no `trail.db` yet and no Factonio Card on the
    board in any status (a fresh install), start first creates the empty store, which the creation point then reads
    like any other; a missing Trail beside Factonio Cards is lost state (``state_unknown``)."""
    try:
        present = trail_db_exists(resolve_db_path(None))
    except OSError as exc:
        raise CardCreationRefused(f"state_unknown: the Decision Trail cannot be read ({exc})") from None
    if not present:
        if conn.execute("SELECT 1 FROM tasks WHERE created_by = ? OR assignee = ? LIMIT 1",
                        (PLUGIN_ID, WORKER_PROFILE)).fetchone():
            raise CardCreationRefused("state_unknown: the Decision Trail is missing while the board holds Factonio "
                                      "Cards, so pause and resume state is lost; refusing to start a Workstream")
        # shortcut: a start whose Card then fails leaves this empty store behind; harmless (no Factonio Card exists,
        # so no pause state is lost), removing it needs a Trail delete under every Trail writer's lock.
        if not trail_writable():  # creates the empty store the start row is written to
            raise CardCreationRefused("state_unknown: the Decision Trail cannot be created, so the Workstream start "
                                      "cannot be recorded")
    check_card_creation(conn, workstream)


def latest_state(workstream: str, conn: Optional[sqlite3.Connection] = None) -> dict[str, Any]:
    """`pause_state` of the governing row: with the board ``conn``, through `governing_row` (lost state raises)."""
    row = governing_row(conn, workstream) if conn is not None else latest_pause_rows([workstream]).get(workstream)
    return pause_state([row] if row is not None else [])


def open_hold_workstreams(conn: sqlite3.Connection) -> list[str]:
    """Workstreams with an open hold Card, read from the board alone (the fail-closed fallback of the hooks)."""
    rows = conn.execute(f"SELECT DISTINCT {KANBAN_WORKSTREAM_COLUMN} FROM tasks WHERE idempotency_key LIKE ? AND "
                        "COALESCE(assignee, '') = '' AND status NOT IN ('done', 'archived')",
                        (f"{HOLD_KEY_PREFIX}%",)).fetchall()
    return sorted(str(r[0]) for r in rows if r[0])


def relink_open_hold(conn: sqlite3.Connection, workstream: str) -> Optional[str]:
    """Link the Workstream's holdable Cards under its open hold Card without reading the Trail; ``None`` when no hold
    is open. Used only when the Trail cannot be read: it keeps what the board already holds, and creates nothing."""
    holds = open_hold_ids(conn, workstream)
    if not holds:
        return None
    _link_held(conn, holds[0], workstream_tasks(conn, workstream))
    return holds[0]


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
    try:
        rows = latest_pause_rows([workstream])
        held_on = row_board(rows.get(workstream))  # the pause's own board, whichever board asks
        conn = open_kanban_ro(held_on or resolve_kanban_db_path(board), strict=True)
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
    pause / resume row read under the board lock, so a resume that finished meanwhile parks nothing. With the Trail
    missing or unreadable it parks the Card under the hold Card the board still has open, and decides nothing more;
    with no board it parks nothing and never creates one."""
    try:
        if not all_latest_pause_rows():
            return False  # hint only (never paused: never touch the board); the decision is re-read under the lock
    except (sqlite3.Error, OSError):
        pass  # state_unknown: decided under the lock from the board's open holds
    try:
        with board_lock(board), open_board(board) as conn:
            return _park_locked(conn, task_id, run_id)
    except BoardUnavailable:
        return False  # no board, no claim to park; never create it


def _park_locked(conn: sqlite3.Connection, task_id: str, run_id: Any) -> bool:
    from hermes_cli import kanban_db

    workstream = card_workstream(conn, task_id)
    if not workstream:
        return False
    try:
        decision_id = holding_decision(conn, workstream, governing_row(conn, workstream))
        hold_id = _ensure_hold(conn, workstream, decision_id) if decision_id is not None else None
    except (sqlite3.Error, OSError, ValueError):  # state_unknown: park under the hold the board still has
        hold_id = relink_open_hold(conn, workstream)
        decision_id = "state_unknown"
    if hold_id is None:
        return False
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
