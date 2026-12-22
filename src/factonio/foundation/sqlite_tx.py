"""Connection-level SQLite transaction helpers shared by Factonio's own stores (stdlib only).

Callers keep their connection ownership (open, close) and map `sqlite3.Error` to their own failure types.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator, Optional


@contextmanager
def immediate_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """One ``BEGIN IMMEDIATE`` transaction on ``conn`` (autocommit mode, ``isolation_level=None``): committed when the
    block exits normally, rolled back and re-raised on any exception. SQLite ends the transaction itself on some
    errors (a full disk, an I/O error), so only an open one is rolled back and the original error is the one raised."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


@contextmanager
def read_snapshot(conn: Optional[sqlite3.Connection]) -> Iterator[None]:
    """Hold one deferred read transaction on ``conn`` so every read inside sees one committed WAL revision.

    Always rolled back on exit (reads only); a ``None`` connection or one already inside a transaction is a no-op.
    """
    if conn is None or conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
