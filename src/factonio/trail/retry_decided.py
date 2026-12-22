"""The Retry reads of the Decision Trail: the once-only key of a Retry-limit decision
(`orchestrator.retry_limit._not_yet_decided`) and the evidence that charges a Retry
(`verification.panel.summarize_unit_retries`)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Optional

from ..foundation.kanban_links import chunked_in_query
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS
from .audit import wanted_workstreams
from .store import (
    facade, query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists, with_retry, workstream_column,
)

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


def _rows(conn: sqlite3.Connection, wanted: list[str]) -> list[dict[str, Any]]:
    names = ("spawn_verify", *MECHANICAL_VERIFY_DECISIONS)
    sql = (f"SELECT * FROM decisions WHERE {workstream_column(conn, 'decisions')} IN ({{placeholders}}) "
           f"AND decision IN ({', '.join('?' for _ in names)}) ORDER BY rowid")
    return [row_to_dict(r) for r in chunked_in_query(conn, sql, wanted, suffix_params=names)]


def verify_rows_from_trail(workstreams: Iterable[str], *, db_path: Optional[Path] = None,
                           conn: Optional[sqlite3.Connection] = None) -> VerifyRows:
    """``{workstream: rows}``: every ``spawn_verify`` and Mechanical Verification row (superseded ones too) of each
    workstream in append order, over one read snapshot. An absent `trail.db` yields ``[]`` per workstream and is never
    created; an unreadable one yields ``{}``: a missing key is an unknown Trail. A borrowed ``conn`` is read as is
    (never closed; its ``sqlite3.Error`` propagates)."""
    wanted = wanted_workstreams(workstreams)
    out: VerifyRows = {name: [] for name in wanted}
    if not wanted:
        return out
    if conn is not None:
        rows = _rows(conn, wanted)
    else:
        try:
            path = resolve_db_path(db_path)
            if not trail_db_exists(path):
                return out
            with closing(query_trail_ro(path)) as own, read_trail_snapshot(own):
                rows = _rows(own, wanted)
        except (sqlite3.Error, OSError, ValueError):
            return {}
    for row in rows:
        out[str(row["workstream"])].append(row)
    return out
