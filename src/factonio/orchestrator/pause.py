"""Workstream pause on the board: the one state read, the Card creation gate, the hold Card and the status snapshot.

The Decision Trail decides whether a Workstream is paused (`verification.pause.pause_state`), with the pause's hold
Card marking a resume that recorded its row but has not finished. `read_state` is the single state read: it fails
closed (`StateUnknown`) when the Trail or the board is missing, unreadable or corrupt, when the Workstream has Cards
but no Trail row, or when an open hold Card has no pause behind it. `card_refusal` is the
pause check of the single Card creation point (`store_kanban.create_workstream_task`, under `kanban_spawn_lock`).
One unassigned, ``blocked`` hold Card per pause (``[pause] <workstream>``), on the board the pause entry records,
parents the queued Cards the owner's pause linked, so Hermes's dependency gate keeps them unstarted until the owner's
resume completes it. No hook runs any of this: only the owner's `pause` / `resume` (`orchestrator.pause_actions`)
write the board, through public `hermes_cli.kanban_db` functions.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional

from ..config.config import PLUGIN_ID, WORKER_PROFILE, kanban_spawn_lock
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    BoardUnavailable,
    CardOnOtherBoard,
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
from ..foundation.vocabulary import RESUME_CARD_KEY_PREFIX, StateUnknown
from ..trail.pause import decision_row, pause_row, require_writable
from ..trail.store import (
    bootstrap_store,
    discard_bootstrap,
    parse_iso,
    resolve_db_path,
    store_errors,
    store_problem,
    trail_db_exists,
)
from ..verification.panel import classify_phase
from ..verification.pause import (
    PAUSE_WORKSTREAM_DECISION,
    TERMINAL_STATUSES,
    VERIFY_CARD_PHASES,
    pause_refusal,
    pause_state,
    resumed_pause_id,
)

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


def _every_card_id(conn: sqlite3.Connection, workstream: str) -> list[str]:
    """Every Card of ``workstream`` in any status, archived ones included: the Workstream's history exists on the
    board whether or not its Cards are still live."""
    with board_errors(workstream):
        rows = conn.execute(f"SELECT id FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ?", (workstream,)).fetchall()
    return [str(r[0]) for r in rows]


def _is_hold(task: Mapping[str, Any]) -> bool:
    return str(task.get("idempotency_key") or "").startswith(HOLD_KEY_PREFIX) and not task.get("assignee")


def work_cards(tasks: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [t for t in tasks if not _is_hold(t)]


def holdable(tasks: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [t for t in work_cards(tasks) if t["status"] not in TERMINAL_STATUSES and t["status"] != "running"]


def open_holds(tasks: Iterable[Mapping[str, Any]]) -> list[str]:
    return [str(t["id"]) for t in tasks if _is_hold(t) and t["status"] not in TERMINAL_STATUSES]


def open_hold_pauses(tasks: Iterable[Mapping[str, Any]]) -> set[str]:
    """The pause decision id of every open hold Card (its key is `_hold_key`: the prefix, the id, maybe ``:<n>``)."""
    return {str(t["idempotency_key"])[len(HOLD_KEY_PREFIX):].split(":", 1)[0]
            for t in tasks if _is_hold(t) and t["status"] not in TERMINAL_STATUSES}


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


@contextmanager
def board_errors(workstream: str) -> Iterator[None]:
    """A board (`kanban.db`) failure inside as ``state_unknown``; the Trail store raises its own (`TrailUnavailable`)."""
    try:
        yield
    except StateUnknown as exc:
        if exc.workstream is None:
            exc.workstream = workstream
        raise
    except (sqlite3.Error, OSError) as exc:
        raise CardStateUnknown(f"the board kanban.db is {store_problem(exc)} ({exc})", workstream) from None


def _read_board(conn: sqlite3.Connection, workstream: str) -> list[dict[str, Any]]:
    with board_errors(workstream):
        return workstream_tasks(conn, workstream)


def read_state(conn: sqlite3.Connection, workstream: str) -> dict[str, Any]:
    """``{paused, decision, board}`` of ``workstream`` from its newest pause / resume row, checked against board
    ``conn``; `StateUnknown` when it cannot be established. Cards this very spawn created under its lock hold are not
    the Workstream's history. While a resume that recorded its row has not finished (`pause_state`), ``decision`` is
    the pause it resumes and ``resuming`` its resume row. ``board`` is the board the Workstream lives on
    (`recorded_board`), ``None`` for a Workstream the Trail has never seen."""
    tasks = _read_board(conn, workstream)
    row, known, start_board = pause_row(workstream)
    if not known and set(_every_card_id(conn, workstream)) - created_in_this_hold():
        raise CardStateUnknown(f"workstream {workstream!r} has Cards but no Decision Trail entries", workstream)
    board = recorded_board(row, start_board, known)
    resumed = resumed_pause_id(row) if row is not None else None
    state = pause_state([row] if row is not None else [], _holds_of(conn, row, tasks) if row and resumed else ())
    if state.get("resuming") and row is not None:
        pause = decision_row(str(resumed), workstream)
        if pause is None or pause["decision"] != PAUSE_WORKSTREAM_DECISION:
            raise CardStateUnknown(f"the resume {row['id']} of workstream {workstream!r} names pause {resumed}, which "
                                   "the Decision Trail does not hold", workstream)
        return {"paused": True, "decision": pause, "resuming": row, "board": board}
    if not state["paused"] and open_holds(tasks):
        raise CardStateUnknown(f"workstream {workstream!r} has an open pause hold Card but the Decision Trail records "
                               "no pause for it", workstream)
    return {**state, "board": board}


def recorded_board(row: Optional[Mapping[str, Any]], start_board: Optional[str], known: bool) -> Optional[str]:
    """The board a Workstream's Cards live on (owner decision d_26a3bed82418): the one its newest pause / resume row
    recorded, else its start entry's. shortcut: a Workstream whose entries predate recorded boards lives on the board
    Factonio uses when none is named; upgrade when every live Workstream's start entry records its board."""
    board = row_board(row) or start_board
    if board is None and known:
        board = os.path.realpath(resolve_kanban_db_path(None))
    return board


def require_own_board(conn: sqlite3.Connection, workstream: str, state: Mapping[str, Any],
                      action: str = "creating a Card") -> None:
    """`CardOnOtherBoard` unless ``conn`` is the board the Workstream lives on (any board for a new Workstream)."""
    here = board_file(conn)
    if state.get("board") is not None and here != state["board"]:
        raise CardOnOtherBoard(workstream, str(state["board"]), here, action)


def _holds_of(conn: sqlite3.Connection, row: Mapping[str, Any], tasks: list[dict[str, Any]]) -> set[str]:
    """`open_hold_pauses` on the board resume ``row`` recorded (``conn`` itself, or read-only when another)."""
    if on_pause_board(conn, row):
        return open_hold_pauses(tasks)
    with _pause_board(conn, row) as held_on:
        return open_hold_pauses(_read_board(held_on, str(row["workstream"])))


def card_refusal(conn: sqlite3.Connection, workstream: str, resume_of: Optional[str],
                 card: Optional[Mapping[str, Any]] = None) -> Optional[str]:
    """The pause gate of the single Card creation point, run under `kanban_spawn_lock` on every board: refuses while
    the Workstream is paused, except a Verification Card of the owner's running resume of that very pause
    (``resume_of``, `resume_card_refusal`); raises `CardOnOtherBoard` on a board the Workstream does not live on, and
    `StateUnknown` when the state cannot be established or the Trail takes no write."""
    state = read_state(conn, workstream)
    require_writable(workstream)  # the Card's Trail rows must be recordable: a read-only or locked Trail is unknown
    row = state["decision"]
    if state["paused"]:
        if resume_of is not None and str(resume_of) == str(row["id"]):
            return resume_card_refusal(conn, workstream, state, card or {})
        return pause_refusal(workstream, row["id"], "creating a Card")
    if resume_of is not None:
        return f"the resume {resume_of} of workstream {workstream!r} is no longer running: the workstream is not paused"
    require_own_board(conn, workstream, state)
    return None


def resume_card_refusal(conn: sqlite3.Connection, workstream: str, state: Mapping[str, Any],
                        card: Mapping[str, Any]) -> Optional[str]:
    """Why a Card the owner's resume of the paused ``state`` asks for is refused, ``None`` when it may exist: the
    resume must have recorded its row and still hold the pause open, on the pause's own board, and the Card must be a
    Verification Card created under that pause's open hold Card."""
    row = state["decision"]
    if state.get("resuming") is None:
        return f"no resume of pause {row['id']} of workstream {workstream!r} is running"
    if not on_pause_board(conn, row):
        raise CardOnOtherBoard(workstream, str(row_board(row)), board_file(conn), "a resume's Card")
    if classify_phase(dict(card)) not in VERIFY_CARD_PHASES:
        return f"the resume of pause {row['id']} creates only Verification Cards"
    holds = {str(t["id"]) for t in workstream_tasks(conn, workstream)
             if open_hold_pauses([t]) == {str(row["id"])}}
    if not holds & set(card.get("parents") or ()):
        return f"a Card of the resume of pause {row['id']} is created only as a child of that pause's open hold Card"
    return None


@contextmanager
def start_bootstrap(conn: sqlite3.Connection, workstream: str) -> Iterator[None]:
    """Workstream start's state check around its first Card and Trail entry, and the only creator of `trail.db`:
    raises `CardCreationRefused` (paused) or `StateUnknown` unless start may record its entry and create its Card on
    ``conn``. On a fresh install (no `trail.db`, and no Factonio Card or Card of ``workstream`` on the board in any
    status) it creates the empty store first and, when the start then fails before recording a row, removes it again
    (`discard_bootstrap`): a failed start leaves no store behind. A missing Trail beside such Cards is lost state."""
    with store_errors(workstream):
        present = trail_db_exists(resolve_db_path(None))
    if present:
        check_card_creation(conn, workstream)
        yield
        return
    with board_errors(workstream):
        lost = conn.execute(f"SELECT 1 FROM tasks WHERE created_by = ? OR assignee = ? OR {KANBAN_WORKSTREAM_COLUMN} = ? "
                            "LIMIT 1", (PLUGIN_ID, WORKER_PROFILE, workstream)).fetchone()
    if lost:
        raise CardStateUnknown("the Decision Trail trail.db is missing while the board holds Factonio Cards, so "
                               "pause state is lost; refusing to start a Workstream", workstream)
    with store_errors(workstream):
        try:
            identity = bootstrap_store()
        except FileExistsError:
            raise CardStateUnknown("the Decision Trail trail.db appeared while this start was creating it; run the "
                                   "start again", workstream) from None
    try:
        check_card_creation(conn, workstream)
        yield
    except BaseException:
        discard_bootstrap(identity)
        raise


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


def hold_cards(conn: sqlite3.Connection, workstream: str, decision_id: str) -> dict[str, str]:
    """Link every holdable Card (never a running one) under the open hold Card, creating it if needed; returns each
    Card Hermes refused to link with its error (one the dispatcher started meanwhile cannot be linked). Whether a
    Card may stay unlinked is decided at the re-read (`unheld_cards`), never here."""
    from hermes_cli import kanban_db

    hold_id = ensure_hold(conn, workstream, decision_id)
    linked = set(kanban_db.child_ids(conn, hold_id))
    refused: dict[str, str] = {}
    for task in holdable(workstream_tasks(conn, workstream)):
        if task["id"] not in linked:
            try:
                kanban_db.link_tasks(conn, hold_id, str(task["id"]))
            except ValueError as exc:
                refused[str(task["id"])] = str(exc)
    return refused


def unheld_cards(held: Iterable[str], tasks: list[dict[str, Any]]) -> list[str]:
    """The Cards of ``tasks`` that are neither running nor finished and not among ``held``: after a hold, any such
    Card could start once the pause is recorded."""
    covered = set(held)
    return [str(t["id"]) for t in holdable(tasks) if str(t["id"]) not in covered]


def undo_hold(conn: sqlite3.Connection, holds: Iterable[str]) -> None:
    """Unlink every Card under each of ``holds`` (Hermes re-gates them), then archive the hold Card; raises
    ``RuntimeError`` unless the board then shows each hold archived with no Card under it."""
    from hermes_cli import kanban_db

    for hold_id in holds:
        for child in kanban_db.child_ids(conn, hold_id):
            kanban_db.unlink_tasks(conn, hold_id, child)
        kanban_db.archive_task(conn, hold_id)
        task = kanban_db.get_task(conn, hold_id)
        left = kanban_db.child_ids(conn, hold_id)
        if task is None or task.status != "archived" or left:
            raise RuntimeError(f"hold Card {hold_id} is {task.status if task else 'missing'} with "
                               f"{len(left)} Card(s) still under it")


def undo_first_hold(conn: sqlite3.Connection, workstream: str, decision_id: str, hold: Optional[str],
                     cause: Optional[StateUnknown]) -> None:
    """The one rollback of a first pause that recorded no row: undo its hold Card (``hold``, else the open hold
    Cards keyed to ``decision_id``), check the board shows it undone, then raise ``cause`` (``state_unknown``, naming
    the store that failed). When the undo fails, `StateUnknown` names the hold left open: with no pause row, every
    state read fails closed on it until the owner archives it."""
    holds: list[str] = [hold] if hold else []
    try:
        if not holds:
            holds = [str(t["id"]) for t in workstream_tasks(conn, workstream) if open_hold_pauses([t]) == {decision_id}]
        undo_hold(conn, holds)
    except Exception as exc:
        named = ", ".join(holds) or f"keyed to pause {decision_id}"
        raise CardStateUnknown(f"{cause or 'the pause was not recorded'}, and undoing the hold failed ({exc}): hold "
                               f"Card {named} stays open with no pause recorded; the owner must archive it",
                               workstream) from None
    if cause is not None:
        if cause.workstream is None:
            cause.workstream = workstream
        raise cause


def release_holds(conn: sqlite3.Connection, workstream: str, unblock: Iterable[str], *, summary: str) -> list[str]:
    """Unblock the ``unblock`` Cards (those `resume_plan` found stopped with a ``workstream_paused:`` reason), then
    complete every open hold Card (Hermes's compare-and-set releases its children); returns the unblocked Card ids.
    The hold goes last: while it is open, the resume is unfinished (`read_state`)."""
    from hermes_cli import kanban_db

    unblocked = [card for card in unblock if kanban_db.unblock_task(conn, card)]
    for hold_id in open_holds(workstream_tasks(conn, workstream)):
        kanban_db.complete_task(conn, hold_id, result="resumed", summary=summary)
    return unblocked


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
    ``pending_decisions``). Reads only; `StateUnknown` when the state cannot be established, by the same store checks
    as pause, resume and Card creation (a store that refuses writes is unknown too)."""
    with board_errors(workstream), open_board_ro(board) as conn:
        require_writable(workstream)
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
