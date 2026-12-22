"""The once-only key of a Retry-limit decision on the Decision Trail (`orchestrator.retry_limit._not_yet_decided`)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from .store import facade, row_to_dict, with_retry

Mine = Callable[[Mapping[str, Any]], bool]


def retry_decided_id(conn: sqlite3.Connection, card_id: str, mine: Mine) -> Optional[str]:
    """The id of the first ``retry_limit_decision`` row on assessment Card ``card_id`` that ``mine`` accepts (this
    Repository, Workstream and Unit: the once-only key; a foreign row never takes the answer) read on ``conn``, else
    ``None``."""
    rows = conn.execute("SELECT * FROM decisions WHERE decision = 'retry_limit_decision' AND card_id = ? ORDER BY rowid",
                        (card_id,))
    return next((str(row["id"]) for row in rows if mine(row_to_dict(row))), None)


def retry_decided_locked(card_id: str, mine: Mine, *, db_path: Optional[Path] = None) -> Optional[str]:
    """`retry_decided_id` read under the `trail.db` write lock: ``BEGIN IMMEDIATE`` waits out (busy timeout,
    `with_retry`) an append in flight, so a concurrent decision is seen once committed. Writes nothing; a missing,
    unreadable or corrupt store raises (`TrailUnavailable`, ``OSError``, ``sqlite3.Error``)."""
    def read() -> Optional[str]:
        with closing(facade()._connect(db_path, retry=False)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                return retry_decided_id(conn, card_id, mine)
            finally:
                conn.rollback()
    return with_retry(read)
