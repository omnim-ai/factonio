"""Ready Cards the dispatcher holds for ``active_pr``: one request to the driving session, and the status finding (Thin Shell).

`observe` runs on every real ``on_kanban_dispatch_tick``, before the watchdog's shared scan throttle. The tick only names
candidates; the board's own events decide (`metrics.ready_guard.look`). A new episode is checked again, with the
Workstream's governing state and the Card's subscriptions, inside the transaction that reserves its one request
(`config.ready_notices`). The request is made after that commit and never repeated, so a crash in between reads
``unknown``. `status_findings` projects the same decision and writes nothing. Neither calls a model or a forge, changes a
Card or emits a watchdog event.

The only supported route is `retry_wake_notice.wake_session_key`'s: the Card's creator stamp with its one unthreaded
``tui`` subscription, whose chat id is that session's own key. A ``local`` subscription (what a gateway-owned CLI, TUI or
Desktop session leaves) names a session id, not a key, and Hermes offers no public way from one to the other. Such a Card,
like one without subscriptions, keeps its status finding only.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..config import ready_notices as store
from ..foundation.host_bindings import honors_session_key
from ..foundation.kanban_subscribe import subscription_reads
from ..foundation.store_kanban import (
    WORKSTREAM_SELECT,
    board_generation,
    chunked_in_query,
    current_board,
    open_kanban_ro,
    read_snapshot,
    resolve_kanban_db_path,
)
from ..metrics import ready_guard as rules
from ..verification.retry_wake_notice import wake_session_key
from .common import facade

ScopeOf = Callable[[str], rules.Scope]
Clock = Callable[[], float]
Marks = Mapping[tuple[str, str], store.Row]
_UNREADABLE = (sqlite3.Error, OSError)
_CARDS_SQL = (f"SELECT t.id, t.status, t.assignee, t.{WORKSTREAM_SELECT}, t.session_id, t.claim_lock, t.worker_pid, "
              "t.current_run_id IS NOT NULL AND r.ended_at IS NULL AS run_live "
              "FROM tasks t LEFT JOIN task_runs r ON r.id = t.current_run_id WHERE t.id IN ({placeholders})")
_PAYLOAD = f"CASE WHEN kind IN ('{rules.GUARD_EVENT}', 'status') THEN substr(payload, 1, 256) END"
_DECIDES = f"kind NOT IN ({', '.join(repr(k) for k in sorted(rules.NEUTRAL))})"
# The latest deciding event of the window (``max(id)`` picks its row; ``+`` keeps the walk on ``idx_events_task``'s range).
_DECISION_SQL = (f"SELECT max(+id), kind, {_PAYLOAD}, created_at FROM task_events WHERE task_id = ? AND created_at >= ? "
                 f"AND created_at <= ? AND {_DECIDES}")
# By event id, on Hermes's ``idx_events_non_heartbeat``: a deciding event written after that one, whatever time it carries,
# and the newest ones before it. A heartbeat alone supersedes nothing here: it needs a claim, which is its own event.
_LATER_SQL = (f"SELECT id, kind, {_PAYLOAD}, created_at FROM task_events WHERE task_id = ? AND id > ? "
              f"AND kind != 'heartbeat' AND {_DECIDES} ORDER BY id LIMIT 1")
_BEFORE_SQL = (f"SELECT id, kind, {_PAYLOAD}, created_at FROM task_events WHERE task_id = ? AND id > ? AND id < ? "
               "AND kind != 'heartbeat' ORDER BY id DESC LIMIT ?")


def _now() -> float:
    return time.time()


class _Board(NamedTuple):
    path: Path
    generation: str
    label: str


class _Held(NamedTuple):
    """A Card held now, with what is remembered of it."""

    card: dict[str, Any]
    mark: Optional[rules.Mark]
    look: rules.Look

    def row(self, receipt: str) -> store.Row:
        return store.Row(self.card["workstream"], self.card["id"], self.look.episode, self.look.guard_id,
                         self.look.guard_at, receipt)


def _open(board: _Board) -> sqlite3.Connection:
    """The board, read-only; raises when it is missing or no longer the generation asked about."""
    conn = open_kanban_ro(board.path, strict=True)
    if conn is None:
        raise sqlite3.OperationalError("the board is missing")
    if board_generation(board.path) != board.generation:
        conn.close()
        raise sqlite3.OperationalError("the board was moved or replaced")
    return conn


def _candidates(conn: sqlite3.Connection, ids: Sequence[str]) -> list[dict[str, Any]]:
    return [card for r in chunked_in_query(conn, _CARDS_SQL, ids) if rules.is_candidate(card := dict(r))]


def _events(conn: sqlite3.Connection, card_id: str, mark: Optional[rules.Mark], now: float) -> list[rules.Event]:
    """The window's latest deciding event with one written after it, if any, else with those before it back to ``mark``."""
    row = conn.execute(_DECISION_SQL, (card_id, int(now) - rules.WINDOW_S, int(now))).fetchone()
    if row[0] is None:
        return []
    others = conn.execute(_LATER_SQL, (card_id, row[0])).fetchall() or conn.execute(
        _BEFORE_SQL, (card_id, 0 if mark is None else mark.guard_id, row[0], rules.MAX_EVENTS)).fetchall()
    return [rules.Event(*r) for r in (row, *others)]


def _held(conn: sqlite3.Connection, board: _Board, ids: Sequence[str], marks: Callable[[], Marks], clock: Clock) -> list[_Held]:
    """The Cards of ``ids`` held now, from one board snapshot."""
    out = []
    with read_snapshot(conn):
        cards = _candidates(conn, ids)
        rows = marks() if cards else {}
        for card in cards:
            row = rows.get((card["workstream"], card["id"]))
            mark = None if row is None else rules.Mark(*row[2:])
            now = clock()
            found = rules.look(_events(conn, card["id"], mark, now), mark, now, board=board.generation,
                               workstream=card["workstream"], card_id=card["id"])
            if found is not None:
                out.append(_Held(card, mark, found))
    return out


def _unsettled(board: _Board, ids: Sequence[str], clock: Clock) -> list[str]:
    """The candidates whose episode still needs a decision; of the others only the last refusal is remembered."""
    with closing(_open(board)) as conn:
        if not _candidates(conn, ids):  # another plugin's Cards: leave no store behind
            return []
        with store.writing() as tx:
            held = _held(conn, board, ids, lambda: store.marks_on(tx, board.generation, ids), clock)
            for item in held:
                if not item.look.due:
                    store.advance(tx, board.generation, item.row(""))
    return [item.card["id"] for item in held if item.look.due]


def _route(ctx: Any, conn: sqlite3.Connection, card: Mapping[str, Any]) -> Optional[str]:
    """The one session key the host can address for this Card, else ``None``. A board that cannot be read raises."""
    if not callable(getattr(ctx, "inject_message", None)) or not honors_session_key(ctx):
        return None
    try:
        subscriptions, notifier_profile = subscription_reads()
        return wake_session_key(card["session_id"], subscriptions(conn, card["id"]), notifier_profile())
    except (ImportError, AttributeError):  # a host without these public reads
        return None


def _reserve(ctx: Any, board: _Board, card_id: str, scope_of: ScopeOf, clock: Clock) -> Optional[tuple[store.Row, str, str]]:
    """``(reservation, session key, text)`` of the one request to make now. Every fact is read after the store's lock was
    won, the Card last. What may not be asked now writes nothing; what can never be asked is remembered as such."""
    with store.writing() as tx, closing(_open(board)) as conn:
        scopes = {card["workstream"]: scope_of(card["workstream"]) for card in _candidates(conn, [card_id])}
        held = _held(conn, board, [card_id], lambda: store.marks_on(tx, board.generation, [card_id]), clock)
        if not held or not held[0].look.due:
            return None
        item = held[0]
        if not rules.in_scope(item.look, scopes.get(item.card["workstream"], rules.Scope("unknown"))):
            return None
        text = rules.request_text(board.label, item.card["workstream"], card_id)
        first = rules.may_ask(item.look, item.mark)
        key = _route(ctx, conn, item.card) if first and text is not None else None
        row = item.row("unknown" if not first else "unroutable" if key is None else "reserved")
        store.put(tx, board.generation, row)
    return None if key is None or text is None else (row, key, text)


def _ask(ctx: Any, board: _Board, card_id: str, scope_of: ScopeOf, clock: Clock) -> None:
    due = _reserve(ctx, board, card_id, scope_of, clock)
    if due is None:
        return
    row, key, text = due
    try:
        answer = ctx.inject_message(text, role="user", session_key=key)
    except Exception as exc:  # it may have been queued before it failed
        facade().logger.debug("factonio ready guard: the host failed on a request (%s)", type(exc).__name__)
        answer = None
    store.settle(board.generation, row, rules.receipt_of(answer))


def _refused_ids(result: Any) -> list[str]:
    """The Card ids this tick reports as held for ``active_pr``: candidates only."""
    pairs = getattr(result, "respawn_guarded", None)
    if not isinstance(pairs, (tuple, list)):
        return []
    named = [p[0] for p in pairs if isinstance(p, (tuple, list)) and len(p) == 2 and p[1] == rules.GUARD_REASON]
    return list(dict.fromkeys(i for i in named if isinstance(i, str) and i))


def observe(ctx: Any, result: Any, *, board: Optional[str], dry_run: bool, scope_of: ScopeOf, clock: Clock = _now) -> None:
    """One dispatch tick. Never raises; an idle, contended or predicted tick reads nothing."""
    ids = [] if dry_run or getattr(result, "skipped_locked", False) else _refused_ids(result)
    if not ids:
        return
    try:
        path = resolve_kanban_db_path(board, strict=board is not None)
        here = _Board(path, board_generation(path), current_board() if board is None else board)
        due = _unsettled(here, ids, clock)
    except Exception as exc:  # the next tick looks again; status shows the refusal meanwhile
        facade().logger.debug("factonio ready guard: tick skipped (%s)", type(exc).__name__)
        return
    for card_id in due:
        try:
            _ask(ctx, here, card_id, scope_of, clock)
        except Exception as exc:
            facade().logger.debug("factonio ready guard: a Card was skipped (%s)", type(exc).__name__)


def status_findings(db_path: Path, served: Iterable[Mapping[str, Any]], *, scope_of: ScopeOf, clock: Clock = _now
                    ) -> dict[str, dict[str, Any]]:
    """``{card id: finding}`` of the ``served`` Ready Cards held now, each matched to the Workstream it was served under.
    Reads only, and nothing at all without a Ready Card."""
    ready = {str(c["id"]): c.get("workstream") for c in served if c.get("status") == "ready"}
    if not ready:
        return {}
    unread: list[str] = []

    def marks() -> Marks:
        try:
            return store.read_marks(board.generation, list(ready))
        except _UNREADABLE as exc:
            unread.append(type(exc).__name__)
            return {}

    try:
        board = _Board(db_path, board_generation(db_path), "")
        with closing(_open(board)) as conn:
            held = [h for h in _held(conn, board, list(ready), marks, clock) if h.card["workstream"] == ready[h.card["id"]]]
    except _UNREADABLE as exc:
        facade().logger.debug("factonio ready guard: status skipped (%s)", type(exc).__name__)
        return {}
    scopes = {ws: scope_of(ws) for ws in {h.card["workstream"] for h in held}}
    return {h.card["id"]: rules.finding(h.look, rules.notification_of(h.look, h.mark, readable=not unread), scope)
            for h in held if rules.is_shown(h.look, scope := scopes[h.card["workstream"]])}
