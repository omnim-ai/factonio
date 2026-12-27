"""`ready_notices.db`: what became of the one request a held Ready Card gets per episode (Config & Storage).

`<root HERMES_HOME>/plugin-data/factonio/ready_notices.db` (``0600``) holds one row per board generation, Workstream and
Card, never one per refusal. `writing` is one durable ``BEGIN IMMEDIATE`` transaction, so a reservation committed before a
send excludes every other process and survives a crash. Any failure raises: without the store nothing is sent. `read_marks`
never creates it, and its rollback journal leaves no sidecar file after a read.

shortcut: a row is kept after its Card finished (one small row per Card ever refused). Prune by finished Card when that
matters, never by age: a long episode would be asked about twice.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NamedTuple

from ..foundation.store_kanban import chunked_in_query, get_root_hermes_home_path, open_kanban_ro
from ..foundation.vocabulary import PLUGIN_ID

BUSY_S = 5.0
READ_BUSY_S = 1.0
_SCHEMA = """CREATE TABLE IF NOT EXISTS notices (
    board TEXT NOT NULL, workstream TEXT NOT NULL, card TEXT NOT NULL, episode TEXT NOT NULL,
    guard_id INTEGER NOT NULL, guard_at INTEGER NOT NULL, receipt TEXT NOT NULL,
    PRIMARY KEY (board, card, workstream)) WITHOUT ROWID"""
_EPISODE = "board = ? AND workstream = ? AND card = ? AND episode = ?"


class Row(NamedTuple):
    """One stored row; its last four fields are a `metrics.ready_guard.Mark`."""

    workstream: str
    card: str
    episode: str
    guard_id: int
    guard_at: int
    receipt: str


def notices_db_path() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "ready_notices.db"


def _own_file(path: Path) -> None:
    """Create the store owner-private when absent; anything but a regular file (a symlink included) raises."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise OSError("the store of requests is not a regular file") from None


@contextmanager
def writing() -> Iterator[sqlite3.Connection]:
    """One exclusive transaction, committed when the block ends and rolled back when it raises."""
    path = notices_db_path()
    _own_file(path)
    uri = f"{path.absolute().as_uri()}?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=BUSY_S, isolation_level=None)) as conn:
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(_SCHEMA)
            yield conn
            conn.execute("COMMIT")
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")


def marks_on(conn: sqlite3.Connection, board: str, cards: Sequence[str]) -> dict[tuple[str, str], Row]:
    """``{(workstream, card): row}`` of ``cards`` on one board generation; a damaged row raises."""
    rows = [Row(*r) for r in chunked_in_query(
        conn, "SELECT workstream, card, episode, guard_id, guard_at, receipt FROM notices "
        "WHERE board = ? AND card IN ({placeholders})", cards, prefix_params=(board,))]
    if any([type(v) for v in row] != [str, str, str, int, int, str] for row in rows):
        raise sqlite3.DatabaseError("damaged store of requests")
    return {(row.workstream, row.card): row for row in rows}


def read_marks(board: str, cards: Sequence[str]) -> dict[tuple[str, str], Row]:
    """`marks_on` read-only; empty before the first request, raises `sqlite3.Error` / `OSError` when unreadable."""
    conn = open_kanban_ro(notices_db_path(), timeout=READ_BUSY_S, strict=True)
    if conn is None:
        return {}
    with closing(conn):
        return marks_on(conn, board, cards)


def put(conn: sqlite3.Connection, board: str, row: Row) -> None:
    """Remember ``row`` in place of the Card's previous episode."""
    conn.execute("INSERT OR REPLACE INTO notices (board, workstream, card, episode, guard_id, guard_at, receipt) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)", (board, *row))


def advance(conn: sqlite3.Connection, board: str, row: Row) -> None:
    """Remember a later refusal of the same episode; its receipt stays."""
    conn.execute(f"UPDATE notices SET guard_id = ?, guard_at = ? WHERE {_EPISODE} AND guard_id < ?",
                 (row.guard_id, row.guard_at, board, row.workstream, row.card, row.episode, row.guard_id))


def settle(board: str, row: Row, receipt: str) -> None:
    """Record the outcome of the request ``row`` reserved, unless another episode has begun since."""
    with writing() as conn:
        conn.execute(f"UPDATE notices SET receipt = ? WHERE {_EPISODE} AND receipt = 'reserved'",
                     (receipt, board, row.workstream, row.card, row.episode))
