"""The once-only keys of owner decisions on the Decision Trail: a Retry-limit decision
(`orchestrator.retry_limit._not_yet_decided`) and a Design decision (`orchestrator.design_decision`, #635)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Optional

from ..foundation.vocabulary import DESIGN_DECISION_CHOICES, stored_text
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


_DESIGN_NAMES = tuple(DESIGN_DECISION_CHOICES)


def design_decided(conn: sqlite3.Connection, workstream: str, card_id: str) -> Optional[tuple[str, str]]:
    """``(id, decision)`` of the newest unsuperseded Design decision (either choice, any spelling, phase ``design``)
    of Workstream ``workstream`` on Card ``card_id`` read on ``conn``, else ``None``. Both are compared as a row
    stores them (`stored_text`); a row of another Workstream or phase, or without one, never matches. Run inside the
    append transaction, it is the state-based once-only key."""
    row = conn.execute(
        f"SELECT id, decision FROM decisions d WHERE workstream = ? AND card_id = ? AND lower(trim(phase)) = 'design' "
        f"AND lower(trim(decision)) IN ({', '.join('?' for _ in _DESIGN_NAMES)}) AND NOT EXISTS (SELECT 1 FROM decisions s "
        "WHERE s.supersedes_id = d.id) ORDER BY ts DESC, rowid DESC LIMIT 1",
        (stored_text(workstream), stored_text(card_id), *_DESIGN_NAMES)).fetchone()
    return None if row is None else (str(row[0]), str(row[1]))
