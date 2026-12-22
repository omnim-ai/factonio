"""The once-only key of a Retry-limit decision on the Decision Trail (`orchestrator.retry_limit._not_yet_decided`)."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Optional

from .store import (
    enrich, facade, query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists, with_retry,
    workstream_column,
)

Mine = Callable[[Mapping[str, Any]], bool]


_SERVED: dict[tuple[str, str, int], str] = {}
_SERVED_LOCK = threading.Lock()


def served_result_changed(card_id: str, run_id: int, digest: str) -> bool:
    """Does run ``run_id`` of assessment Card ``card_id`` no longer hold the result (``digest``) this process first read
    for it? The dashboard's confirmation pins only the run id, so a completed run's result may not change under it:
    the first one read, before any choice on it is served, stays the only one that can be answered.

    shortcut: process memory, so a dashboard restarted between the read and the answer takes the result it finds then;
    store the digest with the completion once Hermes records one."""
    with _SERVED_LOCK:
        return _SERVED.setdefault((str(resolve_db_path(None)), card_id, run_id), digest) != digest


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
