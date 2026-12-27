"""`ready_notices.db`: what became of the one request a held Ready Card gets per episode (Config & Storage).

`<root HERMES_HOME>/plugin-data/factonio/ready_notices.db` (``0600``) holds one ``(episode, guard_id, receipt)`` row per board
generation, Workstream and Card, and one per Workstream (Card ``""``) for the release of its last pause; its reader validates
them. The store appears whole, so one without its table is damaged, never a first use. Every failure raises.

shortcut: a row outlives its Card. Prune by finished Card when that matters, never by age: a long episode would be asked twice.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Optional

from ..foundation.store_kanban import get_root_hermes_home_path, open_kanban_ro
from ..foundation.vocabulary import PLUGIN_ID

_SCHEMA = """CREATE TABLE notices (board TEXT NOT NULL, workstream TEXT NOT NULL, card TEXT NOT NULL,
    episode INTEGER NOT NULL, guard_id INTEGER NOT NULL, receipt TEXT NOT NULL,
    PRIMARY KEY (board, card, workstream)) WITHOUT ROWID"""
_ROW = "board = ? AND card = ? AND workstream = ?"


def notices_db_path() -> Path:
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / "ready_notices.db"


def _create(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, staged = tempfile.mkstemp(prefix=".ready_notices-", dir=path.parent)  # owner-private
    os.close(fd)
    try:
        with closing(sqlite3.connect(staged)) as conn, conn:
            conn.execute(_SCHEMA)
        os.link(staged, path)
    except FileExistsError:  # another process was first
        pass
    finally:
        os.unlink(staged)


@contextmanager
def writing() -> Iterator[sqlite3.Connection]:
    """One durable ``BEGIN IMMEDIATE`` transaction, committed when the block ends and rolled back when it raises."""
    path = notices_db_path()
    if not os.path.lexists(path):
        _create(path)
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise OSError("the store of requests is not a regular file")
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=rw", uri=True, isolation_level=None)) as conn:
        conn.execute("PRAGMA synchronous = FULL")
        conn.execute("BEGIN IMMEDIATE")  # closing without the commit rolls back
        yield conn
        conn.execute("COMMIT")


@contextmanager
def reading() -> Iterator[Optional[sqlite3.Connection]]:
    """The store read-only, ``None`` before the first request."""
    conn = open_kanban_ro(notices_db_path(), timeout=1.0, strict=True)
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def row(conn: Optional[sqlite3.Connection], board: str, card: str, workstream: str) -> Optional[tuple[Any, ...]]:
    found = conn and conn.execute(f"SELECT episode, guard_id, receipt FROM notices WHERE {_ROW}", (board, card, workstream)).fetchone()
    return tuple(found) if found else None


def put(conn: sqlite3.Connection, board: str, card: str, workstream: str, values: tuple[int, int, str]) -> None:
    conn.execute("INSERT OR REPLACE INTO notices (board, card, workstream, episode, guard_id, receipt) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (board, card, workstream, *values))


def settle(board: str, card: str, workstream: str, episode: int, receipt: str) -> None:
    """Record the outcome of the request reserved for ``episode``, unless another episode has begun since."""
    with writing() as conn:
        conn.execute(f"UPDATE notices SET receipt = ? WHERE {_ROW} AND episode = ? AND receipt = 'reserved'",
                     (receipt, board, card, workstream, episode))
