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
from typing import Optional, TypeVar

from .store_kanban import StoreChangedError, board_file, file_token, open_kanban_ro, sqlite_idle

COPY_TRIES = 3
MEMORY_MAX_BYTES = 256 << 20  # a larger copy lives in SQLite's own unnamed temporary file, removed on close
_TICK_S = 0.012  # file timestamps may be this coarse: two writes inside one tick can look like one
_TICKS = 8
_WATCH_S, _WATCH_STEP_S = 0.25, 0.002

Opener = Callable[[Path, bool], Optional[sqlite3.Connection]]
_T = TypeVar("_T")


class Tries:
    """The captures one read may lose to writers before it fails: one budget for every store it pins."""

    def __init__(self, count: int = COPY_TRIES) -> None:
        self.left = count

    def lost(self, path: Path) -> None:
        self.left -= 1
        if self.left <= 0:
            raise StoreChangedError(f"{path.name} changed during every copy")

    def run(self, read: Callable[[], _T]) -> _T:
        """``read()``, repeated while it raises `StoreChangedError` and captures are left (each repeat costs one)."""
        while True:
            left = self.left
            try:
                return read()
            except StoreChangedError:
                self.left = min(self.left, left - 1)
                if self.left <= 0:
                    raise


@contextmanager
def snapshot_ro(path: Path, opener: Opener, tries: Optional[Tries] = None) -> Iterator[Optional[sqlite3.Connection]]:
    """``opener(path, immutable)``'s store (``None``: absent) as one committed state no later commit changes.
    `StoreChangedError` once ``tries`` are spent with no such state proven, always before the caller's first read."""
    conn = _acquire(path, opener, tries or Tries())
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


@contextmanager
def healthy_ro(path: Path, opener: Opener, tries: Tries, check: Callable[[Optional[sqlite3.Connection]], None]
               ) -> Iterator[Optional[sqlite3.Connection]]:
    """`snapshot_ro` of a store that also passes ``check(pinned)`` (`store_kanban.store_health`; its error is raised).
    ``pinned`` is the snapshot of a WAL store no connection had in use: nothing held its write lock, and the check's own
    connection would create sidecars that stay behind when a read-only one joins them and closes last. Any other store
    is checked as an owner's action checks it, once the snapshot is closed."""
    with snapshot_ro(path, opener, tries) as conn:
        pinned = conn if conn is not None and board_file(conn) is None and _wal_format(path) else None
        if pinned is not None:
            check(pinned)
        yield conn
    if pinned is None:
        check(None)


def _wal_format(path: Path) -> bool:
    """Whether the store at ``path`` is in WAL mode, without joining or creating a WAL."""
    try:
        if (conn := open_kanban_ro(path, strict=True, nolock=True)) is not None:
            with closing(conn):
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error as exc:  # without locks SQLite refuses that format before it creates anything
        return getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_CANTOPEN
    return False


def _acquire(path: Path, opener: Opener, tries: Tries) -> Optional[sqlite3.Connection]:
    while True:
        proven, conn = _capture(path, opener)
        if proven:
            return conn
        tries.lost(path)
        _await_writer(path)


def _capture(path: Path, opener: Opener) -> tuple[bool, Optional[sqlite3.Connection]]:
    """``(True, the store)``, or ``(False, None)`` when a writer interfered."""
    if not _settled(path):
        return False, None
    before = file_token(path)
    if before is not None and _writer_present(path):
        return True, _live(opener(path, False))
    try:
        conn = opener(path, before is not None)
        found = _copy(conn) if conn is not None else None
    except sqlite3.Error:
        if file_token(path) == before:
            raise
        return False, None  # what failed was a file being rewritten, not a damaged store
    if file_token(path) == before:
        return True, found
    if found is not None:
        found.close()
    return False, None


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
