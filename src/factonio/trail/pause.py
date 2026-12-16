"""Workstream pause / resume rows in `trail.db`: the newest one per Workstream, read-only.

`latest_pause_rows` reads, in one chunked query, each Workstream's newest ``pause_workstream`` /
``resume_workstream`` row; `verification.pause.pause_state` decides what it means. `latest_on` reads the same on a
caller's connection (the owner writers check it inside their append transaction). `pause_row` adds whether the
Workstream has any Trail row at all. `require_writable` proves the store takes a write now, appending nothing. None
ever creates `trail.db`: a missing, unreadable, read-only, locked or corrupt one raises `TrailUnavailable`
(``state_unknown``), so every caller fails closed.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Optional

from ..foundation.vocabulary import WORKSTREAM_PAUSE_DECISIONS
from .store import (
    busy_timeout_ms,
    query_trail_ro,
    read_trail_snapshot,
    resolve_db_path,
    row_to_dict,
    store_errors,
    trail_db_exists,
    workstream_column,
)

_LATEST_SQL = "SELECT * FROM decisions WHERE decision IN ({decisions}) AND {ws} IN ({names}) ORDER BY ts DESC, rowid DESC"
_CHUNK = 400  # well under SQLite's bound-variable limit


def _require_store(path: Path) -> None:
    if not trail_db_exists(path):
        raise FileNotFoundError(f"no such file: {path.name}")


def _decision_params() -> tuple[str, list[str]]:
    return ", ".join("?" for _ in WORKSTREAM_PAUSE_DECISIONS), list(WORKSTREAM_PAUSE_DECISIONS)


def latest_on(conn: sqlite3.Connection, names: list[str]) -> dict[str, dict[str, Any]]:
    """`latest_pause_rows` on an open ``conn`` holding a ``decisions`` table."""
    marks, params = _decision_params()
    col = workstream_column(conn, "decisions")
    out: dict[str, dict[str, Any]] = {}
    for start in range(0, len(names), _CHUNK):
        chunk = names[start:start + _CHUNK]
        sql = _LATEST_SQL.format(decisions=marks, ws=col, names=", ".join("?" for _ in chunk))
        for row in conn.execute(sql, [*params, *chunk]).fetchall():
            item = row_to_dict(row)
            out.setdefault(str(item["workstream"]), item)
    return out


def latest_pause_rows(workstreams: Iterable[Any], *, db_path: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """``{workstream: newest pause / resume row}`` (rows shaped like `query_decisions`, without supersession); a
    Workstream never paused is absent."""
    names = sorted({w for w in workstreams if isinstance(w, str) and w})
    if not names:
        return {}
    path = resolve_db_path(db_path)
    with store_errors():
        _require_store(path)
        with closing(query_trail_ro(path)) as own, read_trail_snapshot(own):
            return latest_on(own, names)


def pause_row(workstream: str, *, db_path: Optional[Path] = None) -> tuple[Optional[dict[str, Any]], bool]:
    """``(newest pause / resume row or None, whether the Trail has any row of workstream)`` from one snapshot."""
    path = resolve_db_path(db_path)
    with store_errors(workstream):
        _require_store(path)
        with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
            col = workstream_column(conn, "decisions")
            known = conn.execute(f"SELECT 1 FROM decisions WHERE {col} = ? LIMIT 1", (workstream,)).fetchone()
            return latest_on(conn, [workstream]).get(workstream), known is not None


def decision_row(decision_id: str, workstream: str, *, db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """One row by id (shaped like `latest_on`'s), ``None`` when absent; read-only, never creates the store."""
    path = resolve_db_path(db_path)
    with store_errors(workstream):
        _require_store(path)
        with closing(query_trail_ro(path)) as conn:
            row = conn.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,)).fetchone()
            return row_to_dict(row) if row is not None else None


def require_writable(workstream: Optional[str] = None, *, db_path: Optional[Path] = None) -> None:
    """`TrailUnavailable` unless `trail.db` exists and takes a write within the busy timeout: a no-op ``DELETE`` in a
    write transaction that is rolled back. Opens ``mode=rw``, so it never creates the store."""
    path = resolve_db_path(db_path)
    with store_errors(workstream):
        _require_store(path)
        uri = f"{path.resolve().as_uri()}?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=busy_timeout_ms() / 1000)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM decisions WHERE 0")
            finally:
                conn.rollback()
