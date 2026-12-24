"""The integration branch rows of `trail.db`: which decision governs a Workstream's binding, in append order, and whether
a Change's newest Verification round is older than it. Read-only; `verification.delivery_target.recorded_binding` decides
what the rows mean."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Any, Sequence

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


def workstreams_naming_branch(repo_slug: str, branch: str) -> list[str]:
    """Every Workstream of ``repo_slug`` that any row ever bound to ``branch``, sorted."""
    path = resolve_db_path(None)
    if not repo_slug or not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        col = workstream_column(conn, "decisions")
        rows = conn.execute(f"SELECT {col} AS workstream, evidence_json FROM decisions WHERE repo_slug = ? AND decision "
                            f"IN ({_MARKS})", (repo_slug, *BINDING_DECISIONS)).fetchall()
    return sorted({str(r["workstream"]) for r in rows if r["workstream"]
                   and (evidence_object(r["evidence_json"]) or {}).get(BINDING_KEY) == branch})


def verified_before_binding(workstream: str, targets: Sequence[Any]) -> bool:
    """Whether the newest ``spawn_verify`` round of ``workstream`` for any of ``targets`` (a Change number or a branch)
    was recorded before the decision that now governs its integration branch: that proof was for another destination."""
    path = resolve_db_path(None)
    if not trail_db_exists(path):
        return False
    with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
        col = workstream_column(conn, "decisions")
        rows = conn.execute(f"SELECT decision, evidence_json FROM decisions WHERE {col} = ? AND decision IN "
                            f"('spawn_verify', {_MARKS}) ORDER BY rowid DESC", (workstream, *BINDING_DECISIONS)).fetchall()
    changed = False
    for row in rows:
        evidence = evidence_object(row["evidence_json"]) or {}
        if row["decision"] != "spawn_verify":
            changed = changed or BINDING_KEY in evidence
        elif evidence.get("pr_number") in targets or evidence.get("branch") in targets:
            return changed
    return False
