"""Workstream pause on the board: the one state read, the Card creation gate, the hold Card and the status snapshot.

The Decision Trail decides whether a Workstream is paused (`verification.pause.pause_state`). `read_state` is the
single state read: it fails closed (`CardStateUnknown`) when the Trail or the board is missing, unreadable or corrupt,
when the Workstream has Cards but no Trail row, or when an open hold Card has no pause behind it. `card_refusal` is the
pause check of the single Card creation point (`store_kanban.create_workstream_task`, under `kanban_spawn_lock`).
One unassigned, ``blocked`` hold Card per pause (``[pause] <workstream>``), on the board the pause entry records,
parents the queued Cards the owner's pause linked, so Hermes's dependency gate keeps them unstarted until the owner's
resume completes it. No hook runs any of this: only the owner's `pause` / `resume` (`orchestrator.pause_actions`)
write the board, through public `hermes_cli.kanban_db` functions.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional

from ..config.config import PLUGIN_ID, WORKER_PROFILE, kanban_spawn_lock
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    BoardUnavailable,
    CardStateUnknown,
    board_file,
    check_card_creation,
    create_workstream_task,
    created_in_this_hold,
    open_board_ro,
    open_kanban_ro,
    resolve_kanban_db_path,
)
from ..foundation.vocabulary import PAUSE_HOLD_KEY_PREFIX as HOLD_KEY_PREFIX
from ..foundation.vocabulary import RESUME_CARD_KEY_PREFIX
from ..trail.pause import TrailMissing, pause_row, require_writable
from ..trail.store import parse_iso, resolve_db_path, trail_db_exists, trail_writable
from ..verification.panel import classify_phase
from ..verification.pause import TERMINAL_STATUSES, VERIFY_CARD_PHASES, pause_refusal, pause_state

_COLS = (f"id, title, status, assignee, body, skills, idempotency_key, branch_name, workspace_path, created_at, "
         f"started_at, completed_at, {KANBAN_WORKSTREAM_COLUMN} AS workstream")


def board_lock(board: Optional[str]) -> Any:
    """`kanban_spawn_lock` of ``board``: every pause decision and Card creation reads and writes under it."""
    return kanban_spawn_lock(resolve_kanban_db_path(board))


# --- board reads ---------------------------------------------------------------------------------------------------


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


def open_holds(tasks: Iterable[Mapping[str, Any]]) -> list[str]:
    return [str(t["id"]) for t in tasks if _is_hold(t) and t["status"] not in TERMINAL_STATUSES]


def held_ids(conn: sqlite3.Connection, tasks: list[dict[str, Any]]) -> list[str]:
    """The live work Cards linked under an open hold Card, in creation order."""
    from hermes_cli import kanban_db

    linked = {str(c) for hold in open_holds(tasks) for c in kanban_db.child_ids(conn, hold)}
    return [str(t["id"]) for t in holdable(tasks) if str(t["id"]) in linked]


def is_verify_card(task: Mapping[str, Any]) -> bool:
    return classify_phase(dict(task)) in VERIFY_CARD_PHASES


def unfinished_verify_cards(tasks: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Every Verify Card of the Workstream that is neither ``done`` nor ``archived``, in creation order."""
    return [t for t in work_cards(tasks) if t["status"] not in TERMINAL_STATUSES and is_verify_card(t)]


def started_cards(tasks: Iterable[Mapping[str, Any]], pause_id: str) -> list[dict[str, Any]]:
    """``{card_id, phase}`` of the unfinished Verify Cards keyed to a resume of ``pause_id``. Each resume run archives
    every earlier one before it creates its own, so these are the running resume's Cards."""
    prefix = f"{RESUME_CARD_KEY_PREFIX}{pause_id}:"
    return [{"card_id": str(t["id"]), "phase": classify_phase(dict(t))} for t in unfinished_verify_cards(tasks)
            if str(t.get("idempotency_key") or "").startswith(prefix)]


def row_board(row: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The board (real path of its `kanban.db`) a pause row recorded, ``None`` when it names none."""
    evidence = row.get("evidence") if row is not None else None
    board = evidence.get("board") if isinstance(evidence, Mapping) else None
    return board if isinstance(board, str) and board else None


def on_pause_board(conn: sqlite3.Connection, row: Mapping[str, Any]) -> bool:
    """Whether ``conn`` is the board pause ``row`` holds: holds are created and released only there."""
    board = row_board(row)
    return board is None or board == board_file(conn)


def block_reason(conn: sqlite3.Connection, task_id: str) -> str:
    from hermes_cli import kanban_db

    blocks = [e for e in kanban_db.list_events(conn, task_id) if e.kind == "blocked"]
    return str((blocks[-1].payload or {}).get("reason") or "") if blocks else ""


# --- the one state read and the creation gate -----------------------------------------------------------------------


def _problem(exc: BaseException) -> str:
    if isinstance(exc, TrailMissing):
        return "missing"
    text = str(exc).lower()
    return "corrupt" if "not a database" in text or "malformed" in text else "unreadable"


def trail_unknown(exc: BaseException, workstream: str) -> CardStateUnknown:
    """A Decision Trail store error as ``state_unknown``, naming the store and what is wrong with it."""
    name = resolve_db_path(None).name
    return CardStateUnknown(f"the Decision Trail {name} is {_problem(exc)} ({exc})", workstream)


def _read_trail(workstream: str) -> tuple[Optional[dict[str, Any]], bool]:
    try:
        return pause_row(workstream)
    except (sqlite3.Error, OSError) as exc:
        raise trail_unknown(exc, workstream) from None


def require_trail_writable(workstream: str) -> None:
    """`CardStateUnknown` unless the Decision Trail takes a write now (read-only, locked or gone is unknown)."""
    try:
        require_writable()
    except (sqlite3.Error, OSError) as exc:
        raise trail_unknown(exc, workstream) from None


def _read_board(conn: sqlite3.Connection, workstream: str) -> list[dict[str, Any]]:
    try:
        return workstream_tasks(conn, workstream)
    except sqlite3.Error as exc:
        raise CardStateUnknown(f"the board kanban.db is {_problem(exc)} ({exc})", workstream) from None


def read_state(conn: sqlite3.Connection, workstream: str) -> dict[str, Any]:
    """``{paused, decision}`` of ``workstream`` from its newest pause / resume row, checked against board ``conn``;
    `CardStateUnknown` when it cannot be established. Cards this very spawn created under its lock hold are not the
    Workstream's history."""
    tasks = _read_board(conn, workstream)
    row, known = _read_trail(workstream)
    if not known and {str(t["id"]) for t in tasks} - created_in_this_hold():
        raise CardStateUnknown(f"workstream {workstream!r} has Cards but no Decision Trail entries", workstream)
    state = pause_state([row] if row is not None else [])
    if not state["paused"] and open_holds(tasks):
        raise CardStateUnknown(f"workstream {workstream!r} has an open pause hold Card but the Decision Trail records "
                               "no pause for it", workstream)
    return state


def card_refusal(conn: sqlite3.Connection, workstream: str, resume_of: Optional[str]) -> Optional[str]:
    """The pause gate of the single Card creation point, run under `kanban_spawn_lock` on every board: refuses while
    the Workstream is paused, except a Card of the owner's resume of that very pause (``resume_of``); raises
    `CardStateUnknown` when the state cannot be established."""
    state = read_state(conn, workstream)
    row = state["decision"]
    if not state["paused"]:
        return None if resume_of is None else (f"the resume {resume_of} of workstream {workstream!r} is no longer "
                                               "running: the workstream is not paused")
    if resume_of is not None and str(resume_of) == str(row["id"]):
        return None
    return pause_refusal(workstream, row["id"], "creating a Card")


def require_start_state(conn: sqlite3.Connection, workstream: str) -> None:
    """Raise `CardCreationRefused` unless Workstream start may record its Trail entry and then create its first Card
    on ``conn``. With no `trail.db` and no Factonio Card on the board in any status (a fresh install), start first
    creates the empty store; a missing Trail beside Factonio Cards is lost state (``state_unknown``)."""
    try:
        present = trail_db_exists(resolve_db_path(None))
    except OSError as exc:
        raise CardStateUnknown(f"the Decision Trail is unreadable ({exc})", workstream) from None
    if not present:
        if conn.execute("SELECT 1 FROM tasks WHERE created_by = ? OR assignee = ? LIMIT 1",
                        (PLUGIN_ID, WORKER_PROFILE)).fetchone():
            raise CardStateUnknown("the Decision Trail trail.db is missing while the board holds Factonio Cards, so "
                                   "pause state is lost; refusing to start a Workstream", workstream)
        # shortcut: a start whose Card then fails leaves this empty store behind; harmless (no Factonio Card exists,
        # so no pause state is lost), removing it needs a Trail delete under every Trail writer's lock.
        if not trail_writable():  # creates the empty store the start row is written to
            raise CardStateUnknown("the Decision Trail cannot be created, so the start cannot be recorded", workstream)
    check_card_creation(conn, workstream)


# --- the hold Card ---------------------------------------------------------------------------------------------------


def _hold_key(conn: sqlite3.Connection, decision_id: str) -> str:
    """The idempotency key of the next hold Card of one pause: Hermes replays a finished Card for a reused key, so a
    hold someone closed during the pause is replaced under a numbered key."""
    base = f"{HOLD_KEY_PREFIX}{decision_id}"
    used = conn.execute("SELECT COUNT(*) FROM tasks WHERE idempotency_key = ? OR idempotency_key LIKE ?",
                        (base, f"{base}:%")).fetchone()[0]
    return base if not used else f"{base}:{used}"


def ensure_hold(conn: sqlite3.Connection, workstream: str, decision_id: str) -> str:
    """The Workstream's open hold Card on ``conn``, created (blocked, unassigned) when it is missing or closed."""
    existing = open_holds(workstream_tasks(conn, workstream))
    if existing:
        return existing[0]
    return str(create_workstream_task(
        conn, workstream=workstream, title=f"[pause] {workstream}"[:120], created_by=PLUGIN_ID, initial_status="blocked",
        idempotency_key=_hold_key(conn, decision_id), workspace_kind="scratch", pause_hold=True,
        body=(f"Factonio holds the queued Cards of Workstream `{workstream}` while it is paused (decision "
              f"`{decision_id}`). Do not complete or archive this Card: run `hermes factonio resume {workstream}`."),
    ))


def hold_cards(conn: sqlite3.Connection, workstream: str, decision_id: str) -> list[str]:
    """Link every holdable Card (never a running one) under the open hold Card, creating it if needed; returns the
    Cards now held."""
    from hermes_cli import kanban_db

    hold_id = ensure_hold(conn, workstream, decision_id)
    linked = set(kanban_db.child_ids(conn, hold_id))
    for task in holdable(workstream_tasks(conn, workstream)):
        if task["id"] not in linked:
            try:
                kanban_db.link_tasks(conn, hold_id, str(task["id"]))
            except ValueError:  # started meanwhile (a running Card cannot be linked) or a cycle: never held
                continue
    return held_ids(conn, workstream_tasks(conn, workstream))


def release_holds(conn: sqlite3.Connection, workstream: str, unblock: Iterable[str], *, summary: str) -> list[str]:
    """Complete every open hold Card (Hermes's compare-and-set releases its children), then unblock the ``unblock``
    Cards (those `resume_plan` found stopped with a ``workstream_paused:`` reason); returns the unblocked Card ids."""
    from hermes_cli import kanban_db

    for hold_id in open_holds(workstream_tasks(conn, workstream)):
        kanban_db.complete_task(conn, hold_id, result="resumed", summary=summary)
    return [card for card in unblock if kanban_db.unblock_task(conn, card)]


# --- read-only status ------------------------------------------------------------------------------------------------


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


@contextmanager
def _pause_board(conn: sqlite3.Connection, row: Mapping[str, Any]) -> Iterator[sqlite3.Connection]:
    """``conn`` when it is the pause's board, else a read-only connection to the board the pause recorded."""
    if on_pause_board(conn, row):
        yield conn
        return
    try:
        other = open_kanban_ro(str(row_board(row)), strict=True)
    except sqlite3.Error as exc:
        raise BoardUnavailable(f"the board that holds the pause is unreadable ({exc})") from None
    if other is None:
        raise BoardUnavailable("the board that holds the pause is missing")
    with closing(other):
        other.row_factory = sqlite3.Row
        yield other


def pause_snapshot(workstream: str, *, board: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The live pause summary of a paused Workstream, ``None`` when it is not paused: ``decision_id``,
    ``paused_at_ms``, ``actor``, ``why``, ``running``, ``held``, ``forge_operations``, ``review_href`` (no
    ``pending_decisions``). Reads only; `CardStateUnknown` when the state cannot be established."""
    with open_board_ro(board) as conn:
        state = read_state(conn, workstream)
        row = state["decision"]
        if not state["paused"]:
            return None
        with _pause_board(conn, row) as held_on:
            tasks = _read_board(held_on, workstream)
            held = held_ids(held_on, tasks)
    raw = row.get("evidence")
    evidence: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return {"decision_id": row["id"], "paused_at_ms": int(parse_iso(str(row["ts"])).timestamp() * 1000),
            "actor": row.get("actor"), "why": row.get("why"), "running": running_cards(tasks), "held": held,
            "forge_operations": list(evidence.get("forge_operations") or []),
            "review_href": f"/v2/workstreams/{workstream}"}
