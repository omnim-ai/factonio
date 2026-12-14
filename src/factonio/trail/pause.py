"""Workstream pause / resume rows in `trail.db`: the newest one per Workstream, read-only.

`latest_pause_rows` reads, in one chunked query, each Workstream's newest ``pause_workstream`` /
``resume_workstream`` row; `verification.pause.pause_state` decides what it means. `latest_on` reads the same on a
caller's connection (the owner writers check it inside their append transaction). Neither ever creates `trail.db`: an
absent one raises `TrailMissing` (Workstream start writes its row before its first Card, so a missing Trail is lost
state, never "never paused") and an unreadable one raises ``sqlite3.Error`` / ``OSError``, so every caller fails closed.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterable, Optional

from ..foundation.vocabulary import WORKSTREAM_PAUSE_DECISIONS
from .store import query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists, workstream_column

_LATEST_SQL = "SELECT * FROM decisions WHERE decision IN ({decisions}) AND {ws} IN ({names}) ORDER BY ts DESC, rowid DESC"
_CHUNK = 400  # well under SQLite's bound-variable limit


class TrailMissing(FileNotFoundError):
    """``state_unknown``: `trail.db` is absent, so no pause or resume decision can be read."""


def _require_store(path: Path) -> None:
    if not trail_db_exists(path):
        raise TrailMissing(f"state_unknown: the Decision Trail {path.name} is missing, so the pause state cannot be "
                           "read")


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


def latest_pause_rows(
    workstreams: Iterable[Any], *, db_path: Optional[Path] = None, conn: Optional[sqlite3.Connection] = None,
) -> dict[str, dict[str, Any]]:
    """``{workstream: newest pause / resume row}`` (rows shaped like `query_decisions`, without supersession); a
    Workstream never paused is absent. A borrowed read-only ``conn`` is read as is."""
    names = sorted({w for w in workstreams if isinstance(w, str) and w})
    if not names:
        return {}
    if conn is not None:
        return latest_on(conn, names)
    path = resolve_db_path(db_path)
    _require_store(path)
    with closing(query_trail_ro(path)) as own, read_trail_snapshot(own):
        return latest_on(own, names)


def all_latest_pause_rows(*, db_path: Optional[Path] = None) -> dict[str, dict[str, Any]]:
    """`latest_pause_rows` of every Workstream that was ever paused (one read; the dispatch-tick reconciliation)."""
    path = resolve_db_path(db_path)
    _require_store(path)
    marks, params = _decision_params()
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        col = workstream_column(conn, "decisions")
        names = [str(r[0]) for r in conn.execute(
            f"SELECT DISTINCT {col} FROM decisions WHERE decision IN ({marks})", params).fetchall() if r[0]]
        return latest_on(conn, names) if names else {}
