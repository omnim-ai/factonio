"""The once-only keys of the Decision Trail's Retry-limit rows: the owner's decision on an assessment Card
(`orchestrator.retry_limit._not_yet_decided`) and the completion of one of its runs
(`orchestrator.assessment_completion`)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Optional

from .store import (
    enrich, facade, query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists, with_retry,
    workstream_column,
)

Mine = Callable[[Mapping[str, Any]], bool]


def completion_recorded_id(conn: sqlite3.Connection, decision: str, card_id: str, run_id: int) -> Optional[str]:
    """The id of the first ``decision`` row of Card ``card_id`` that names its run ``run_id``, read on ``conn``, else
    ``None``: a run completes once, so what was recorded for it first is never replaced."""
    rows = conn.execute("SELECT * FROM decisions WHERE decision = ? AND card_id = ? ORDER BY rowid", (decision, card_id))
    stated = ((str(r["id"]), r["evidence"]) for r in map(row_to_dict, rows.fetchall()))
    return next((i for i, e in stated if isinstance(e, Mapping) and e.get("assessment_run_id") == run_id), None)


def retry_decided_id(conn: sqlite3.Connection, card_id: str, mine: Mine) -> Optional[str]:
    """The id of the first ``retry_limit_decision`` row that mentions assessment Card ``card_id``, in its column or its
    evidence, and that ``mine`` accepts (an answer to that Card for this Repository, Workstream and Unit: the once-only
    key; a foreign row never takes the answer) read on ``conn``, else ``None``."""
    rows = [row_to_dict(r) for r in conn.execute(
        "SELECT * FROM decisions WHERE decision = 'retry_limit_decision' AND (card_id = ? OR instr(evidence_json, "
        "json_quote(?))) ORDER BY rowid", (card_id, card_id))]
    return next((str(r["id"]) for r in rows if mine(r)), None)


def query_retry_decisions(workstream: str, card_ids: Collection[str], *, db_path: Optional[Path] = None
                          ) -> list[dict[str, Any]]:
    """Every ``retry_limit_decision`` row of ``workstream`` or on one of its assessment Cards ``card_ids`` (whatever
    Workstream such a row states: the locked once-only check sees it too), read-only in append order."""
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        col = workstream_column(conn, "decisions")
        return enrich(conn, conn.execute(
            f"SELECT * FROM decisions WHERE decision = 'retry_limit_decision' AND ({col} = ? OR card_id IN "
            "(SELECT value FROM json_each(?))) ORDER BY rowid", (workstream, json.dumps(sorted(card_ids)))).fetchall())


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
