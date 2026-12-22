"""One committed state of a SQLite store that stays readable however long the caller works and whoever commits meanwhile.

`store_kanban.guarded_ro` reads an idle store in place and can only discard what it read once a writer changed the file.
`snapshot_ro` settles that before the caller pays for anything: an idle store is copied into a private SQLite database
(checked unchanged across the copy), a store with a live WAL is read through SQLite's own read transaction. The source is
never created or written, an idle one gets no sidecar, and only SQLite opens it."""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Optional

from .store_kanban import StoreChangedError, file_token, sqlite_idle

COPY_TRIES = 3
MEMORY_MAX_BYTES = 256 << 20  # a larger copy lives in SQLite's own unnamed temporary file, removed on close
_TICK_S = 0.012  # file timestamps may be this coarse: two writes inside one tick can look like one
_TICKS = 8
_WATCH_S, _WATCH_STEP_S = 0.25, 0.002

Opener = Callable[[Path, bool], Optional[sqlite3.Connection]]


@contextmanager
def snapshot_ro(path: Path, opener: Opener) -> Iterator[Optional[sqlite3.Connection]]:
    """``opener(path, immutable)``'s store (``None``: absent) as one committed state no later commit changes.
    `StoreChangedError` when no such state could be proven, always before the caller's first read."""
    conn = _acquire(path, opener)
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def _acquire(path: Path, opener: Opener) -> Optional[sqlite3.Connection]:
    for attempt in range(COPY_TRIES):
        if attempt:
            _await_writer(path)
        if not _settled(path):
            continue
        before = file_token(path)
        if before is not None and _writer_present(path):
            return _live(opener(path, False))
        try:
            conn = opener(path, before is not None)
            found = _copy(conn) if conn is not None else None
        except sqlite3.Error:
            if file_token(path) == before:
                raise
            continue  # what failed was a file being rewritten, not a damaged store
        if file_token(path) == before:
            return found
        if found is not None:
            found.close()
    raise StoreChangedError(f"{path.name} changed during every copy")


def _writer_present(path: Path) -> bool:
    """A ``-wal`` / ``-shm`` or a rollback ``-journal``: the file alone may not be a committed state."""
    return not sqlite_idle(path) or os.path.lexists(f"{path.resolve()}-journal")


def _settled(path: Path) -> bool:
    """Wait out the clock tick of the last write, so that any later write moves `file_token`; ``False`` while writes
    keep coming with no writer to join."""
    for _ in range(_TICKS):
        try:
            age = time.time() - os.stat(path).st_mtime
        except OSError:
            return True
        if not 0 <= age < _TICK_S or _writer_present(path):
            return True
        time.sleep(_TICK_S)
    return False


def _await_writer(path: Path) -> None:
    """After a copy lost to a writer: until it is back (its transaction can then be joined) or has paused."""
    for _ in range(int(_WATCH_S / _WATCH_STEP_S)):
        if _writer_present(path):
            return
        time.sleep(_WATCH_STEP_S)


def _live(conn: Optional[sqlite3.Connection]) -> Optional[sqlite3.Connection]:
    """``conn`` inside a started read transaction. Without a WAL that transaction blocks commits, so it only lasts for
    the copy."""
    if conn is None:
        return None
    try:
        conn.execute("BEGIN")
        conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()  # a deferred transaction starts here
        if conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
            return conn
    except BaseException:
        conn.close()
        raise
    return _copy(conn)


def _copy(conn: sqlite3.Connection) -> sqlite3.Connection:
    """A private read-only copy of ``conn``'s database with its schema cookie; ``conn`` is closed."""
    with closing(conn):
        size, cookie = (int(conn.execute(sql).fetchone()[0]) for sql in (
            "SELECT page_count * page_size FROM pragma_page_count, pragma_page_size", "PRAGMA schema_version"))
        copy = sqlite3.connect(":memory:" if size <= MEMORY_MAX_BYTES else "")
        try:
            conn.backup(copy)
            copy.execute(f"PRAGMA schema_version = {cookie}")  # the backup bumps it
            copy.execute("PRAGMA query_only = ON")
            copy.row_factory = conn.row_factory
        except BaseException:
            copy.close()
            raise
    return copy
