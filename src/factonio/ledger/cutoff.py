"""The first event says where every board stood at the switch. What was there before is not Factonio's any more."""

from __future__ import annotations

import hashlib
import os
import sqlite3

from ..foundation.store_kanban import board_file
from .store import LedgerUnavailable, current_era

_LAST_ROW = 2 ** 63 - 1


def cards_mark(conn: sqlite3.Connection) -> list[int]:
    """Where the Cards of a board stand: the highest row and the latest creation."""
    return list(conn.execute("SELECT COALESCE(max(rowid), 0), COALESCE(max(created_at), 0) FROM tasks").fetchone())


def _later(mark: list[int]) -> str:
    """The SQL condition for a Card created after ``mark``. Not by its events: Hermes prunes those of finished Cards. Neither half
    is enough: a row number is used again once the newest Card is deleted, and two Cards can share a second. An earlier Card never
    passes, not even after a VACUUM, which only lowers row numbers."""
    row, second = mark
    return f"(rowid > {int(row)} OR created_at > {int(second)})"


def scope_board(conn: sqlite3.Connection, writable: bool) -> None:
    """Show this connection only the Cards created after the switch. No later edit brings an earlier one back. On a board the
    switch did not see, such as one that was moved, only the time can tell."""
    try:
        first = current_era()
    except LedgerUnavailable:
        # If both stores failed, report an unreadable board before its missing cutoff.
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        raise
    if not first:
        return
    marks = first.data["boards"]
    identity = hashlib.sha256(os.fsencode(board_file(conn) or "")).hexdigest()
    mark = marks.get(identity) or [_LAST_ROW, max((latest for _, latest in marks.values()), default=0)]
    # A TEMP view is private to this connection. Hermes writes its own table, so a writable one keeps that name free.
    conn.execute(f"CREATE TEMP VIEW {'factonio_tasks' if writable else 'tasks'} AS "
                 f"SELECT rowid AS rowid, * FROM main.tasks WHERE {_later(mark)}")
