"""The Retry reads of the Decision Trail: the once-only key of a Retry-limit decision
(`orchestrator.retry_limit._not_yet_decided`) and the evidence that charges a Retry
(`verification.panel.summarize_unit_retries`)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from ..foundation.kanban_links import chunked_in_query
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS
from .audit import wanted_workstreams
from .store import facade, read_by_workstream, row_to_dict, with_retry, workstream_column

VerifyRows = dict[str, list[dict[str, Any]]]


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


def rows_in_append_order(conn: sqlite3.Connection, workstreams: Iterable[str], decisions: Sequence[str]) -> list[sqlite3.Row]:
    """The raw rows of these ``decisions`` codes (superseded ones too) of ``workstreams``, oldest appended first."""
    sql = (f"SELECT * FROM decisions WHERE {workstream_column(conn, 'decisions')} IN ({{placeholders}}) "
           f"AND decision IN ({', '.join('?' for _ in decisions)}) ORDER BY rowid")
    return chunked_in_query(conn, sql, workstreams, suffix_params=decisions)


def _verify_rows(conn: sqlite3.Connection, wanted: list[str]) -> list[dict[str, Any]]:
    return [row_to_dict(r) for r in rows_in_append_order(conn, wanted, ("spawn_verify", *MECHANICAL_VERIFY_DECISIONS))]


def verify_rows_from_trail(workstreams: Iterable[str], *, db_path: Optional[Path] = None,
                           conn: Optional[sqlite3.Connection] = None) -> VerifyRows:
    """``{workstream: rows}``: every ``spawn_verify`` and Mechanical Verification row (superseded ones too) of each
    workstream in append order (`read_by_workstream`). An unreadable or missing `trail.db` yields ``{}``: a
    missing key is an unknown Trail."""
    return read_by_workstream(wanted_workstreams(workstreams), _verify_rows, db_path=db_path, conn=conn,
                              missing_ok=False) or {}
