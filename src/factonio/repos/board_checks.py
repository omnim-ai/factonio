"""Verification Cards used by the forge pause gate."""

from __future__ import annotations

from typing import Any

from ..foundation.store_kanban import load_runs_by_task, open_board_ro
from ..verification.pause import VERIFY_PHASES, card_phase


def board_checks() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Every Code and Behavior Check Card that is not archived, with its runs by Card id; `sqlite3.Error` /
    `OSError` when the board cannot be read."""
    with open_board_ro() as conn:
        cards = [c for c in map(dict, conn.execute("SELECT * FROM tasks WHERE status != 'archived'"))
                 if card_phase(c) in VERIFY_PHASES]
        return cards, load_runs_by_task(conn, [c["id"] for c in cards]) if cards else {}
