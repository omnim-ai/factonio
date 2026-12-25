"""The integration branch rows of `trail.db`: which decision governs a Workstream's binding, in append order, and
which of two decisions came first. Read-only; `verification.delivery_target.recorded_binding` decides
what the rows mean."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime
from typing import Any

from ..foundation.vocabulary import BINDING_DECISIONS, BINDING_KEY
from .audit import evidence_object
from .store import query_trail_ro, read_trail_snapshot, resolve_db_path, trail_db_exists, workstream_column

_MARKS = ", ".join("?" for _ in BINDING_DECISIONS)


def binding_rows_on(conn: sqlite3.Connection, workstream: str) -> list[dict[str, Any]]:
    """Every row of ``workstream`` that may bind it (``id``, ``repo_slug``, ``evidence``), oldest first in append order;
    ``evidence`` is ``None`` when the stored value is not a JSON object."""
    col = workstream_column(conn, "decisions")
    rows = conn.execute(f"SELECT id, repo_slug, evidence_json FROM decisions WHERE {col} = ? AND decision IN ({_MARKS}) "
                        "ORDER BY rowid", (workstream, *BINDING_DECISIONS)).fetchall()
    return [{"id": str(r["id"]), "repo_slug": str(r["repo_slug"] or ""), "evidence": evidence_object(r["evidence_json"])}
            for r in rows]


def workstreams_naming_branch(repo_slug: str, branch: str) -> dict[str, list[dict[str, Any]]]:
    """Every Workstream of ``repo_slug`` that any row ever bound to ``branch``, sorted, with the evidence of those rows."""
    path = resolve_db_path(None)
    if not repo_slug or not trail_db_exists(path):
        return {}
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        col = workstream_column(conn, "decisions")
        rows = conn.execute(f"SELECT {col} AS workstream, evidence_json FROM decisions WHERE repo_slug = ? AND decision "
                            f"IN ({_MARKS})", (repo_slug, *BINDING_DECISIONS)).fetchall()
    found: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        evidence = evidence_object(row["evidence_json"]) or {}
        if row["workstream"] and evidence.get(BINDING_KEY) == branch:
            found.setdefault(str(row["workstream"]), []).append(evidence)
    return dict(sorted(found.items()))


def recorded_before(earlier: str, later: str) -> bool:
    """Whether decision ``earlier`` was appended to `trail.db` before decision ``later``, whatever their ``ts``."""
    with closing(query_trail_ro(resolve_db_path(None))) as conn:
        return conn.execute("SELECT 1 FROM decisions a JOIN decisions b ON a.rowid < b.rowid WHERE a.id = ? AND b.id = ?",
                            (earlier, later)).fetchone() is not None


def recorded_at(decision: str) -> float:
    """The Unix time decision ``decision`` was recorded; ``ValueError`` when its row or ``ts`` is unusable."""
    with closing(query_trail_ro(resolve_db_path(None))) as conn:
        row = conn.execute("SELECT ts FROM decisions WHERE id = ?", (decision,)).fetchone()
    if row is None:
        raise ValueError("an integration branch decision is missing")
    return datetime.fromisoformat(str(row["ts"])).timestamp()
