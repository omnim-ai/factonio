"""The once-only key of a Retry-limit decision on the Decision Trail (`orchestrator.retry_limit._not_yet_decided`)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional

from .store import facade, with_retry


def retry_decided_id(conn: sqlite3.Connection, card_id: str) -> Optional[str]:
    """The id of the ``retry_limit_decision`` row on assessment Card ``card_id`` (its once-only key) read on
    ``conn``, else ``None``."""
    row = conn.execute("SELECT id FROM decisions WHERE decision = 'retry_limit_decision' AND card_id = ? LIMIT 1",
                       (card_id,)).fetchone()
    return None if row is None else str(row[0])


def retry_decided_locked(card_id: str, *, db_path: Optional[Path] = None) -> Optional[str]:
    """`retry_decided_id` read under the `trail.db` write lock: ``BEGIN IMMEDIATE`` waits out (busy timeout,
    `with_retry`) an append in flight, so a concurrent decision is seen once committed. Writes nothing; a missing,
    unreadable or corrupt store raises (`TrailUnavailable`, ``OSError``, ``sqlite3.Error``)."""
    def read() -> Optional[str]:
        with closing(facade()._connect(db_path, retry=False)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                return retry_decided_id(conn, card_id)
            finally:
                conn.rollback()
    return with_retry(read)
