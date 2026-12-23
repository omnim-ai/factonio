"""Which of this process's overlapping reads of one SQLite store closes it (stdlib only)."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path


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

    shortcut: only this process's reads are counted; a ``mode=ro`` reader in another process that closes last still
    leaves both files until the next `/v2` scope read. Upgrade if a second long-lived reader process appears."""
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
