"""Confirm an atomic review delivery, both at admission and after interruption."""

from __future__ import annotations

from .. import ledger
from ..foundation.store_kanban import board_id, open_board_ro


def confirm_round(request: ledger.Event, board: str | None) -> bool:
    """Only the admitting process can create Cards. Recovery can only confirm the recorded set or its rollback."""
    if request.data["board"] != board_id(board):
        return False
    cards = request.data["cards"]
    with open_board_ro(board) as conn:
        slots = ",".join("?" for _ in cards)
        count = conn.execute(f"SELECT COUNT(*) FROM tasks WHERE id IN ({slots})", cards).fetchone()[0]
    if count and count != len(cards):
        raise ledger.LedgerUnavailable("Only part of the review could be confirmed.")
    end = ledger.New("action.settled", "system", {"outcome": "done" if count else "refused"}, cause=request.id)
    written = ledger.append(request.stream, lambda events: [end] if request in ledger.outstanding(events) else [])
    return bool(count and written)
