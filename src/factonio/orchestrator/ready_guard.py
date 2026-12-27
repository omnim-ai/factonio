"""Ready Cards the dispatcher holds for ``active_pr``: one request to the driving session, and the status finding (Thin Shell).

`observe` runs on every real ``on_kanban_dispatch_tick``, before the watchdog's shared scan throttle. The tick only names
candidates; the board's own events decide (`metrics.ready_guard.look`), and `status_findings` projects the same decision and
writes nothing. A request is reserved in `config.ready_notices` first. Once that is committed every fact is read again: a
change withdraws it unsent, otherwise it is made and never repeated, so a crash in between reads ``unknown``. The one route
is `retry_wake_notice.wake_session_key`'s; a ``local`` subscription names a session id, which Hermes maps to no key.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..config import ready_notices as store
from ..foundation.host_bindings import honors_session_key
from ..foundation.kanban_subscribe import subscription_reads
from ..foundation.store_kanban import (
    WORKSTREAM_SELECT, board_generation, current_board, open_kanban_ro, read_snapshot, resolve_kanban_db_path,
)
from ..foundation.vocabulary import WORKER_PROFILE
from ..metrics import ready_guard as rules
from ..verification.retry_wake_notice import wake_session_key
from .common import facade

ScopeOf = Callable[[str], rules.Scope]
_UNREADABLE = (sqlite3.Error, OSError, ValueError)
# An unclaimed Ready Factonio Card of a Workstream; a run that is not known to have ended is a claim.
_CARD_SQL = (f"SELECT t.id, t.{WORKSTREAM_SELECT}, t.session_id FROM tasks t LEFT JOIN task_runs r ON r.id = t.current_run_id "
             f"AND r.task_id = t.id WHERE t.id = ? AND t.status = 'ready' AND t.assignee = '{WORKER_PROFILE}' AND t.claim_lock "
             "IS NULL AND t.worker_pid IS NULL AND (t.current_run_id IS NULL OR r.ended_at IS NOT NULL) AND workstream > ''")
_EVENTS_SQL = (f"SELECT id, kind, CASE WHEN kind IN ('{rules.GUARD_EVENT}', 'status') THEN substr(CAST(payload AS BLOB), 1, "
               f"{rules.MAX_PAYLOAD + 1}) END, created_at FROM task_events WHERE task_id = ? AND ")
# The deciding events of the window or later, on ``idx_events_task``'s range (``+``), and the newest events stamped before it,
# by id on Hermes's ``idx_events_non_heartbeat``: together all since the remembered refusal, unless one read was cut.
_READS = (f"+id >= ? AND created_at >= ? AND kind NOT IN {rules.NEUTRAL} ORDER BY +id DESC LIMIT ?",
          "id >= ? AND +created_at < ? AND kind != 'heartbeat' ORDER BY id DESC LIMIT ?")


class _Board(NamedTuple):
    path: Path
    generation: str


def _open(board: _Board) -> sqlite3.Connection:
    """The board, read-only; raises when it is missing or no longer the generation asked about."""
    conn = open_kanban_ro(board.path, strict=True)
    if conn is None or board_generation(board.path) != board.generation:
        if conn:
            conn.close()
        raise sqlite3.OperationalError("the board is missing, moved or replaced")
    return conn


def _mark(notices: Optional[sqlite3.Connection], conn: sqlite3.Connection, board: _Board, card_id: str, workstream: str
          ) -> Optional[rules.Mark]:
    """What is remembered of the Card; ``ValueError`` when it is damaged, a refusal the board has not reached included."""
    mark = rules.mark_of(store.row(notices, board.generation, card_id, workstream))
    if mark and not conn.execute("SELECT 1 FROM task_events WHERE task_id = ? AND id >= ? AND kind != 'heartbeat' LIMIT 1",
                                 (card_id, mark.guard_id)).fetchone():
        raise ValueError("a remembered refusal is not on the board")
    return mark


def _look(conn: sqlite3.Connection, card_id: str, workstream: str, mark: Optional[rules.Mark]) -> Optional[rules.Look]:
    """The current refusal of a Card that is still a candidate of ``workstream``, from one board snapshot."""
    with read_snapshot(conn):
        card, now = conn.execute(_CARD_SQL, (card_id,)).fetchone(), time.time()
        if card is None or card["workstream"] != workstream:
            return None
        since = (card_id, mark.guard_id if mark else 0, int(now) - rules.WINDOW_S, rules.MAX_EVENTS + 1)
        reads = [[rules.Event(*r) for r in conn.execute(_EVENTS_SQL + read, since)] for read in _READS]
        kept = mark is None or conn.execute("SELECT 1 FROM task_events WHERE id = ? AND task_id = ? AND kind = ?",
                                            (mark.guard_id, card_id, rules.GUARD_EVENT)).fetchone() is not None
    unread = max(rows[-1].id if len(rows) > rules.MAX_EVENTS else 0 for rows in reads)
    return rules.look(sorted(reads[0] + reads[1], key=lambda e: e.id, reverse=True), unread, mark, now, kept=kept)


def _placed(notices: Optional[sqlite3.Connection], board: _Board, workstream: str, scope: rules.Scope,
            remember: Optional[sqlite3.Connection] = None) -> rules.Scope:
    """``scope``, with the board event remembered for its release when Hermes pruned that. ``remember`` (the board) keeps it
    for then; a release first seen pruned came before whatever the board holds by now, so only a later refusal counts."""
    if scope.state == "closed" or scope.release is None:
        return scope
    event, at = scope.release
    kept = store.row(notices, board.generation, "", workstream)
    if event is None and kept and kept[0] == at and type(kept[1]) is int:
        event = kept[1]
    if remember and notices and scope.state == "open":
        event = event or int(remember.execute("SELECT max(id) FROM task_events").fetchone()[0])
        store.put(notices, board.generation, "", workstream, (at, event, "released"))
    return scope._replace(release=(event, at))


def _route(ctx: Any, conn: sqlite3.Connection, card: sqlite3.Row) -> Optional[str]:
    """The session key of the Card's one driver, when it has one and this process can address it."""
    try:
        subscriptions, notifier_profile = subscription_reads()
        subs, profile = subscriptions(conn, card["id"]), notifier_profile()
    except (ImportError, AttributeError):  # a host without these public reads
        return None
    owner = next((s.get("notifier_profile") for s in subs if s.get("platform") == "tui"), None)
    key = wake_session_key(card["session_id"], subs, owner)
    able = owner == profile and callable(getattr(ctx, "inject_message", None)) and honors_session_key(ctx)
    return key if able else None


def _reserve(ctx: Any, conn: sqlite3.Connection, board: _Board, card: sqlite3.Row, scope_of: ScopeOf
             ) -> Optional[tuple[rules.Mark, str]]:
    """Remember the Card's refusal and, when its request is due, reserve that or why nobody is asked."""
    receipt: rules.Receipt = "review"
    key: Optional[str] = None
    card_id, workstream = card["id"], card["workstream"]
    with store.writing() as tx:
        mark = _mark(tx, conn, board, card_id, workstream)
        found = _look(conn, card_id, workstream, mark)
        if found is None:
            return None
        if mark and not found.due:
            store.put(tx, board.generation, card_id, workstream, mark._replace(guard_id=found.guard_id))
            return None
        if found.first:  # remembered even where nobody may be asked now: its episode keeps its identity
            scope = _placed(tx, board, workstream, scope_of(workstream), conn)
            allowed = rules.in_scope(found, scope)
            key = _route(ctx, conn, card) if allowed else None
            receipt = "withdrawn" if not allowed else "unroutable" if key is None else "reserved"
        mark = rules.Mark(found.episode, found.guard_id, receipt)
        store.put(tx, board.generation, card_id, workstream, mark)
    return None if key is None else (mark, key)


def _still_due(ctx: Any, board: _Board, card_id: str, workstream: str, mark: rules.Mark, key: str, scope_of: ScopeOf) -> bool:
    """Every fact again, after the commit that may have waited: only what still holds is asked."""
    with closing(_open(board)) as conn, store.reading() as notices:
        card, scope = conn.execute(_CARD_SQL, (card_id,)).fetchone(), _placed(notices, board, workstream, scope_of(workstream))
        if card is None or _route(ctx, conn, card) != key:
            return False
        found = _look(conn, card_id, workstream, mark)
    return bool(found and found.first and found.episode == mark.episode and rules.in_scope(found, scope))


def _consider(ctx: Any, board: _Board, label: str, card_id: str, scope_of: ScopeOf) -> None:
    """One candidate of the tick, and its one request when that is due."""
    with closing(_open(board)) as conn:
        card = conn.execute(_CARD_SQL, (card_id,)).fetchone()
        text = card and rules.request_text(label, card["workstream"], card_id)
        reserved = _reserve(ctx, conn, board, card, scope_of) if card and text else None  # else leave no store behind
    if card is None or reserved is None:
        return
    outcome: rules.Receipt = "withdrawn"
    try:
        if _still_due(ctx, board, card_id, card["workstream"], *reserved, scope_of):
            outcome = "unknown"  # it may be queued even if the host fails
            outcome = rules.receipt_of(ctx.inject_message(text, role="user", session_key=reserved[1]))
    except Exception as exc:
        facade().logger.debug("factonio ready guard: a request failed (%s)", type(exc).__name__)
    store.settle(board.generation, card_id, card["workstream"], reserved[0].episode, outcome)


def _refused_ids(result: Any) -> list[str]:
    """The Card ids this tick reports as held for ``active_pr``: candidates only."""
    pairs = getattr(result, "respawn_guarded", None)
    named = [p[0] for p in pairs if isinstance(p, (tuple, list)) and len(p) == 2 and p[1] == rules.GUARD_REASON] \
        if isinstance(pairs, (tuple, list)) else []
    return list(dict.fromkeys(i for i in named if isinstance(i, str) and i))


def observe(ctx: Any, result: Any, *, board: Optional[str], dry_run: bool, scope_of: ScopeOf) -> None:
    """One dispatch tick. Never raises; an idle, contended or predicted tick reads nothing. What fails is looked at again on
    the next tick, and status shows the refusal meanwhile."""
    here = None
    for card_id in [] if dry_run or getattr(result, "skipped_locked", False) else _refused_ids(result):
        try:
            if here is None:
                path = resolve_kanban_db_path(board, strict=board is not None)
                here = _Board(path, board_generation(path))
            _consider(ctx, here, current_board() if board is None else board, card_id, scope_of)
        except Exception as exc:  # one Card's damaged evidence is no other Card's
            facade().logger.debug("factonio ready guard: a Card was skipped (%s)", type(exc).__name__)
            if here is None or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:  # nor would the others get further
                return


def _finding(conn: sqlite3.Connection, board: _Board, card_id: str, workstream: str, scope_of: ScopeOf) -> Optional[dict[str, Any]]:
    try:
        with store.reading() as notices:
            mark = _mark(notices, conn, board, card_id, workstream)
            found, readable = _look(conn, card_id, workstream, mark), True
            scope = _placed(notices, board, workstream, scope_of(workstream)) if found else None
    except _UNREADABLE:  # the board's own evidence still counts
        mark, readable = None, False
        found, scope = _look(conn, card_id, workstream, mark), scope_of(workstream)
        if scope.state == "open" and scope.release is not None and scope.release[0] is None:
            scope = scope._replace(state="unknown")
    if found is None or scope is None or rules.excluded(found, scope):
        return None
    return rules.finding(found, mark, scope, readable=readable, identity=(board.generation, workstream, card_id))


def status_findings(db_path: Path, served: Iterable[Mapping[str, Any]], *, scope_of: ScopeOf) -> dict[str, dict[str, Any]]:
    """``{card id: finding}`` of the ``served`` Ready Cards held now, each matched to the Workstream it was served under.
    Reads only, and nothing at all without a Ready Card."""
    out: dict[str, dict[str, Any]] = {}
    scope_of = cache(scope_of)
    for card in served:
        if card.get("status") != "ready":
            continue
        try:
            board, card_id = _Board(db_path, board_generation(db_path)), str(card["id"])
            with closing(_open(board)) as conn:
                found = _finding(conn, board, card_id, str(card.get("workstream") or ""), scope_of)
            if found:
                out[card_id] = found
        except _UNREADABLE as exc:
            facade().logger.debug("factonio ready guard: a Card's status was skipped (%s)", type(exc).__name__)
    return out
