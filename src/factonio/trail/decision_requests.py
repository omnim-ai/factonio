"""Decision Request ledger rows on the Decision Trail (Config & Storage).

The four names (`DECISION_REQUEST_DECISIONS`) are reserved system decisions, so no note, agent tool or
``POST /trail/decisions`` can forge or supersede one; reads count only rows under the ledger's phase and actors
(`verification.decision_requests.genuine`, applied by the domain fold). Every write goes through
`log_decision_once`: inside one ``BEGIN IMMEDIATE`` transaction the caller's ``existing`` check re-reads the ledger
(`rows_in`) and either names an existing row, refuses (writes nothing) or lets the row append, so concurrent writers
from any process serialize and at most one claim wins; `decision_claims` enforces the same uniqueness in the schema.
A replayed idempotency key returns the original receipt and writes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ..foundation.store_kanban import StoreChangedError, guarded_ro
from . import IdempotencyConflictError as IdempotencyConflictError
from . import DECISION_REQUEST_DECISIONS, decision_claims_enforced, log_decision_once, new_decision_id
from . import query_trail_ro, read_trail_snapshot, resolve_db_path, trail_db_exists

Existing = Callable[[sqlite3.Connection], Optional[str]]


def rows_in(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every ledger row in append order as ``{id, ts, actor, phase, decision, evidence}``, read on ``conn`` (inside the
    writer's transaction, so the check and the append see the same history). Unreadable evidence is ``None``, kept in
    place: the fold refuses it on one of the ledger's own rows and ignores it on an unrelated note."""
    names = ", ".join("?" * len(DECISION_REQUEST_DECISIONS))
    sql = f"SELECT id, ts, actor, phase, decision, evidence_json FROM decisions WHERE decision IN ({names}) ORDER BY rowid"
    return [{"id": r[0], "ts": r[1], "actor": r[2], "phase": r[3], "decision": r[4], "evidence": _object(r[5])}
            for r in conn.execute(sql, DECISION_REQUEST_DECISIONS).fetchall()]


def _object(text: Any) -> Any:
    try:
        value = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


READ_ATTEMPTS = 3


def read_rows(*, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """Every ledger row in append order (`rows_in`) from one read snapshot (never windowed). Read-only and
    sidecar-free: an idle store is read ``immutable=1`` (`store_kanban.guarded_ro`), and a read the store changed
    under is redone, up to `READ_ATTEMPTS` times, then raises. A missing store is ``[]`` (nothing was ever asked);
    an unreadable one raises."""
    path = resolve_db_path(db_path)
    for _ in range(READ_ATTEMPTS - 1):
        try:
            return _read_once(path)
        except StoreChangedError:
            continue
    return _read_once(path)


def _opener(path: Path, immutable: bool) -> Optional[sqlite3.Connection]:
    return query_trail_ro(path, immutable=immutable) if trail_db_exists(path) else None


def _read_once(path: Path) -> list[dict[str, Any]]:
    with guarded_ro(path, _opener) as conn:
        if conn is None:
            return []
        with read_trail_snapshot(conn):
            rows = rows_in(conn)
    return rows


def append(decision: str, evidence: Mapping[str, Any], *, existing: Existing, actor: str, phase: str, why: str,
           idempotency_key: Optional[str] = None, request_evidence: Optional[Mapping[str, Any]] = None,
           result: Optional[str] = None, late: Optional[Callable[[], Mapping[str, Any]]] = None,
           db_path: Optional[Path] = None) -> tuple[dict[str, Any], str]:
    """Append one ledger row unless ``existing`` (run in the write transaction) names one or raises:
    ``(row, "written" | "existing" | "replayed")``; ``late()`` may supply the written ``evidence`` from what
    ``existing`` observed."""
    if decision not in DECISION_REQUEST_DECISIONS:
        raise ValueError("not a decision request ledger row")

    def checked(conn: sqlite3.Connection) -> Optional[str]:
        if not decision_claims_enforced(conn):
            raise sqlite3.DatabaseError("stored decision requests break a uniqueness rule, so none can be claimed")
        return existing(conn)

    return log_decision_once(decision, existing=checked, actor=actor, phase=phase, why=why, evidence=evidence,
                             idempotency_key=idempotency_key, request_evidence=request_evidence, result=result, late=late,
                             row_id=new_decision_id(), db_path=db_path)
