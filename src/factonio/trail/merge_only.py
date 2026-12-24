"""Merge-only Build records on the Decision Trail (Config & Storage): the admitted ``spawn_build`` rows, the owner
questions asked past the cap and their answers. All three are reserved system decisions, so no note can forge or
supersede one. The rules are `verification.merge_only`'s."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

from ..foundation.vocabulary import MERGE_ONLY_CHOICE, MERGE_ONLY_REQUEST
from .audit import evidence_object
from .store import enrich, query_trail_ro, resolve_db_path, trail_db_exists

_DECISIONS = ("spawn_build", MERGE_ONLY_REQUEST, MERGE_ONLY_CHOICE)


def merge_only_rows_on(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every merge-only record of every Workstream in append order, each with its place ``seq``, superseded ones too.
    ``ValueError`` when the evidence of a row that may be one cannot be read."""
    stored = conn.execute(
        f"SELECT rowid AS seq, * FROM decisions WHERE decision IN ({', '.join('?' for _ in _DECISIONS)}) "
        "AND (decision != 'spawn_build' OR instr(CAST(evidence_json AS TEXT), '\"merge_only\"') > 0) ORDER BY rowid",
        _DECISIONS).fetchall()
    if any(evidence_object(row["evidence_json"]) is None for row in stored):
        raise ValueError("a merge-only record on the Decision Trail is unreadable")
    return [{**row, "seq": raw["seq"]} for row, raw in zip(enrich(conn, stored), stored, strict=True)]


def _is_new_store(exc: sqlite3.Error) -> bool:
    return str(exc).startswith("no such table")


def merge_only_rows(*, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """`merge_only_rows_on` the Trail, read-only: ``[]`` without a store; ``sqlite3.Error``, ``OSError`` or ``ValueError``
    when it cannot be read."""
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn:
        try:
            return merge_only_rows_on(conn)
        except sqlite3.OperationalError as exc:
            if _is_new_store(exc):
                return []
            raise


def merge_only_card_ids(*, conn: Optional[sqlite3.Connection] = None, db_path: Optional[Path] = None) -> frozenset[str]:
    """The Cards admitted as merge-only Builds, read on ``conn`` when lent. A store that cannot be read exempts none, so
    its Cards are charged as ordinary Builds."""
    try:
        rows = merge_only_rows(db_path=db_path) if conn is None else merge_only_rows_on(conn)
    except (sqlite3.Error, OSError, ValueError):
        return frozenset()
    return frozenset(str(r["card_id"]) for r in rows
                     if r["decision"] == "spawn_build" and r["evidence"].get("merge_only") is True)


def decision_seq(decision_id: str, *, db_path: Optional[Path] = None) -> Optional[int]:
    """The place of row ``decision_id`` in the Trail's append order, ``None`` when there is no such row."""
    with closing(query_trail_ro(resolve_db_path(db_path))) as conn:
        row = conn.execute("SELECT rowid FROM decisions WHERE id = ?", (decision_id,)).fetchone()
    return None if row is None else int(row[0])
