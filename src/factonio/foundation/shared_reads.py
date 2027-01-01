"""Bounded store locks and read-only access that leaves no SQLite sidecars behind (stdlib only)."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


def lock_store(fd: int, *, exclusive: bool, deadline: float) -> None:
    """Lock a separate guard file until close. Never open SQLite's own files to lock them."""
    import fcntl

    while True:
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise sqlite3.OperationalError("database is locked") from None
            time.sleep(min(0.01, remaining))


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

    shortcut: only this process's reads are counted. A `guarded_ro` reader in another process that joins the WAL of
    a ``mode=rw`` read, and closes last, leaves both files (as after any writer it outlasts) until the store's next
    quiet writer or scope read closes; no commit is lost. Upgrade if that must be clean too."""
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
    """An idle store read ``immutable=1`` changed before its reads finished: the result may mix revisions (retry)."""


def _file_token(path: Path) -> Optional[tuple[int, int, int, int]]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def sqlite_idle(path: Path) -> bool:
    """Neither ``-wal`` nor ``-shm`` sits next to the resolved SQLite ``path`` (idle and fully checkpointed): only then
    may a reader open it ``immutable=1``, which takes no lock and never creates either sidecar, so its caller must fail
    closed when the file changes under the read."""
    real = path.resolve()
    return not any(os.path.lexists(f"{real}{suffix}") for suffix in ("-wal", "-shm"))


@contextmanager
def guarded_ro(path: Path, opener: Callable[[Path, bool], Optional[sqlite3.Connection]]
               ) -> Iterator[Optional[sqlite3.Connection]]:
    """``opener(path, immutable)``: ``mode=ro``, plus ``immutable=1`` while the store is `sqlite_idle` so a GET leaves
    no ``-wal`` / ``-shm`` behind. An immutable reader takes no lock, so when the file changed under it (a
    checkpoint, a recreation) before the reads finished, `StoreChangedError` discards everything read."""
    with overlapping_read(path):
        before = _file_token(path)
        immutable = before is not None and sqlite_idle(path)
        conn = opener(path, immutable)
        try:
            yield conn
        finally:
            if conn is not None:
                conn.close()
        if immutable and conn is not None and _file_token(path) != before:
            raise StoreChangedError(f"{path.name} changed during an immutable read")
