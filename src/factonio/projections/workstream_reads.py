"""Thin `mode=ro` reads of the `/v2` workstream projection (`workstreams._project_batch`), each one batched query on
the request's lent connection inside its read snapshot: every card's kanban runs and each workstream's
``start_workstream`` reason.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Optional, Sequence

from .. import trail
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN, chunked_in_query, table_columns


def load_runs(conn: sqlite3.Connection, names: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Each card's runs oldest first: times, outcome and only the budget evidence `run_spends_retry` reads (the error
    of a crashed or reclaimed run, a crashed run's metadata); never served."""
    error = "CASE WHEN r.outcome IN ('crashed', 'reclaimed') THEN r.error END" \
        if "error" in table_columns(conn, "task_runs") else "NULL"
    rows = chunked_in_query(conn, f"SELECT r.task_id, r.started_at, r.ended_at, r.outcome, {error}, CASE WHEN "
                            "r.outcome = 'crashed' THEN r.metadata END FROM task_runs r JOIN tasks t ON t.id = r.task_id "
                            f"WHERE t.{KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}}) ORDER BY r.id", list(names))
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(str(row[0]), []).append(dict(zip(("started_at", "ended_at", "outcome", "error", "metadata"),
                                                        row[1:], strict=True)))
    return out


def start_whys(conn: Optional[sqlite3.Connection], names: Sequence[str]) -> dict[str, str]:
    if conn is None or not names or conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = "
                                                 "'decisions'").fetchone() is None:
        return {}
    col = trail.workstream_column(conn, "decisions")
    rows = chunked_in_query(conn, f"SELECT {col}, why FROM decisions WHERE decision = 'start_workstream' AND {col} "
                            "IN ({placeholders}) ORDER BY ts DESC, rowid DESC", list(names))
    return {str(r[0]): r[1] for r in rows if isinstance(r[1], str)}  # newest first, so the earliest row wins
