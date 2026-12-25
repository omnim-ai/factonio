"""Reads of the Decision Trail's reserved rows (Config & Storage): the once-only keys of owner decisions, a Retry-limit
decision (`orchestrator.retry_limit._not_yet_decided`) and a Design decision (`orchestrator.design_decision`, #635); and
the merge-only Build records, i.e. the admitted ``spawn_build`` rows, the owner questions asked past the cap and their
answers, whose rules are `verification.merge_only`'s; and the specialist attempt records, whose rules are
`verification.rounds`'. All are system decisions, so no note can forge or supersede one."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Optional, Sequence

from ..foundation.vocabulary import (
    DESIGN_DECISION_CHOICES, MERGE_ONLY_CHOICE, MERGE_ONLY_REQUEST, RERUN_SPECIALIST_DECISION, SPECIALIST_RESULT_DECISION,
    stored_text,
)
from .audit import evidence_object
from .store import enrich, facade, query_trail_ro, resolve_db_path, trail_db_exists, with_retry


def retry_decided_id(conn: sqlite3.Connection, card_id: str, decision: str = "retry_limit_decision") -> Optional[str]:
    """The id of the ``decision`` row on Card ``card_id`` (by default the Retry-limit decision on that assessment Card),
    its once-only key, read on ``conn``, else ``None``."""
    row = conn.execute("SELECT id FROM decisions WHERE decision = ? AND card_id = ? LIMIT 1",
                       (decision, card_id)).fetchone()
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


_DESIGN_NAMES = tuple(DESIGN_DECISION_CHOICES)


def design_decided(conn: sqlite3.Connection, workstream: str, card_id: str) -> Optional[tuple[str, str]]:
    """``(id, decision)`` of the newest unsuperseded Design decision (either choice, any spelling, phase ``design``)
    of Workstream ``workstream`` on Card ``card_id`` read on ``conn``, else ``None``. Both are compared as a row
    stores them (`stored_text`); a row of another Workstream or phase, or without one, never matches. Run inside the
    append transaction, it is the state-based once-only key."""
    row = conn.execute(
        f"SELECT id, decision FROM decisions d WHERE workstream = ? AND card_id = ? AND lower(trim(phase)) = 'design' "
        f"AND lower(trim(decision)) IN ({', '.join('?' for _ in _DESIGN_NAMES)}) AND NOT EXISTS (SELECT 1 FROM decisions s "
        "WHERE s.supersedes_id = d.id) ORDER BY ts DESC, rowid DESC LIMIT 1",
        (stored_text(workstream), stored_text(card_id), *_DESIGN_NAMES)).fetchone()
    return None if row is None else (str(row[0]), str(row[1]))


# --- merge-only Builds --------------------------------------------------------------------------------------------------

_MERGE_ONLY_NAMES = ("spawn_build", MERGE_ONLY_REQUEST, MERGE_ONLY_CHOICE)


def merge_only_rows_on(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every merge-only record of every Workstream in append order, each with its place ``seq``, superseded ones too.
    ``ValueError`` when the evidence of a row that may be one cannot be read."""
    stored = conn.execute(
        f"SELECT rowid AS seq, * FROM decisions WHERE decision IN ({', '.join('?' for _ in _MERGE_ONLY_NAMES)}) "
        "AND (decision != 'spawn_build' OR instr(CAST(evidence_json AS TEXT), '\"merge_only\"') > 0) ORDER BY rowid",
        _MERGE_ONLY_NAMES).fetchall()
    if any(evidence_object(row["evidence_json"]) is None for row in stored):
        raise ValueError("a merge-only record on the Decision Trail is unreadable")
    return [{**row, "seq": raw["seq"]} for row, raw in zip(enrich(conn, stored), stored, strict=True)]


def rows_in_append_order_on(conn: sqlite3.Connection, decisions: Sequence[str]) -> list[dict[str, Any]]:
    """`trail.query_decisions_in_append_order` of every Workstream on a lent connection, each row with its place ``seq``;
    ``[]`` before the store has its schema."""
    try:
        stored = conn.execute(f"SELECT rowid AS seq, * FROM decisions WHERE decision IN ({', '.join('?' for _ in decisions)}) "
                              "ORDER BY rowid", tuple(decisions)).fetchall()
    except sqlite3.OperationalError as exc:
        if _is_new_store(exc):
            return []
        raise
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


# --- specialist attempts ------------------------------------------------------------------------------------------------


def specialist_reruns_on(conn: sqlite3.Connection, spellings: Optional[tuple[str, ...]] = None) -> list[dict[str, Any]]:
    """Every ``rerun_specialist`` row recorded under one of the ``repo_slug`` ``spellings`` (default: any) in append
    order, superseded ones too, each with its place ``seq``; ``evidence`` is ``None`` when it is not a JSON object."""
    where = "" if spellings is None else f" AND repo_slug IN ({', '.join('?' for _ in spellings)})"
    stored = conn.execute(f"SELECT rowid AS seq, * FROM decisions WHERE decision = ?{where} ORDER BY rowid",
                          (RERUN_SPECIALIST_DECISION, *(spellings or ()))).fetchall()
    return [{**row, "seq": raw["seq"], "evidence": evidence_object(raw["evidence_json"])}
            for row, raw in zip(enrich(conn, stored), stored, strict=True)]


def specialist_reruns(*, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """`specialist_reruns_on` the Trail, read-only: ``[]`` without a store; ``sqlite3.Error`` or ``OSError`` when it
    cannot be read."""
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return []
    with closing(query_trail_ro(path)) as conn:
        try:
            return specialist_reruns_on(conn)
        except sqlite3.OperationalError as exc:
            if _is_new_store(exc):
                return []
            raise


def specialist_result_id(conn: sqlite3.Connection, card_id: str, run_id: Any) -> Optional[str]:
    """The id of the ``specialist_result`` row of run ``run_id`` of Card ``card_id`` (its once-only key), else
    ``None``."""
    rows = conn.execute("SELECT id, evidence_json FROM decisions WHERE decision = ? AND card_id = ? ORDER BY rowid",
                        (SPECIALIST_RESULT_DECISION, card_id)).fetchall()
    return next((str(r["id"]) for r in rows if (evidence_object(r["evidence_json"]) or {}).get("run_id") == run_id), None)
