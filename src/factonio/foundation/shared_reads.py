"""Read-only access to a SQLite store that leaves no ``-wal`` / ``-shm`` behind (stdlib only)."""

from __future__ import annotations

import os
import sqlite3
import stat
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


@dataclass
class _Overlap:
    reads: int = 0
    finished: list[sqlite3.Connection] = field(default_factory=list)


_LOCK = threading.RLock()  # re-entrant: closing a connection can collect another read
_OVERLAPS: dict[tuple[int, int], _Overlap] = {}  # by store file ``(st_dev, st_ino)``


@contextmanager
def overlapping_read(path: Path) -> Iterator[Callable[[sqlite3.Connection], None]]:
    """One read of the store at ``path``: enter before looking at its files, leave with its own ``mode=ro`` connection
    closed. SQLite removes ``-wal`` / ``-shm`` only when the last connection to close may write, so a ``mode=rw``
    reader hands its finished connection (no open transaction, ``check_same_thread=False``) to the yielded function
    instead of closing it: the last overlapping read closes it. Nobody waits, and one connection at most is kept.

    shortcut: only this process's reads are counted. A `guarded_ro` reader in another process holds nothing while the
    WAL is empty, but one that opened after a commit under a ``mode=rw`` read, and closes last, leaves both files (as
    after any writer it outlasts) until the store's next writer or scope read closes.
    Upgrade if that must be clean too."""
    try:
        st = os.stat(path)
        key = (st.st_dev, st.st_ino)
    except OSError:
        key = (-1, -1)  # absent or unreachable: no store to share
    with _LOCK:
        overlap = _OVERLAPS.setdefault(key, _Overlap())
        overlap.reads += 1
    try:
        yield overlap.finished.append
    finally:
        with _LOCK:  # held while closing: a read that enters now finds the files gone, or a connection that stays
            overlap.reads -= 1
            if not overlap.reads:
                del _OVERLAPS[key]
            while len(overlap.finished) > (1 if overlap.reads else 0):
                overlap.finished.pop().close()


class StoreChangedError(sqlite3.OperationalError):
    """A store read ``immutable=1`` changed before its reads finished: the result may mix revisions (retry)."""


def _file_token(path: Path) -> Optional[tuple[int, int, int, int]]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def _wal_empty(path: Path) -> bool:
    """No ``-wal`` next to the resolved ``path``, or one without a byte (a connection is open, nothing was committed
    since the last checkpoint): the database file alone holds every commit."""
    try:
        st = os.lstat(f"{path.resolve()}-wal")
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == 0


@contextmanager
def guarded_ro(path: Path, opener: Callable[[Path, bool], Optional[sqlite3.Connection]],
               idle: Callable[[Path], bool] = _wal_empty) -> Iterator[Optional[sqlite3.Connection]]:
    """``opener(path, immutable)``: ``mode=ro``, plus ``immutable=1`` while the store is ``idle`` (its WAL is empty; a
    store no scope read opens passes the stricter `sqlite_idle` and joins an empty WAL's snapshot). An immutable reader takes
    no lock and opens neither sidecar, so it creates none and never keeps the connection that did, in whichever process,
    from removing them. When the file changed under it (a checkpoint, a recreation) before the reads finished,
    `StoreChangedError` discards everything read."""
    with overlapping_read(path):
        before = _file_token(path)
        immutable = before is not None and idle(path)
        conn = opener(path, immutable)
        try:
            yield conn
        finally:
            if conn is not None:
                conn.close()
        if immutable and conn is not None and _file_token(path) != before:
            raise StoreChangedError(f"{path.name} changed during an immutable read")
