"""Decision Request ledger rows on the Decision Trail (Config & Storage).

The four names (`DECISION_REQUEST_DECISIONS`) are reserved system decisions, so no note, agent tool or
``POST /trail/decisions`` can forge or supersede one; reads count only rows under the ledger's phase and actors
(`verification.decision_requests.genuine`, applied by the domain fold). Every write goes through
`log_decision_once`: inside one ``BEGIN IMMEDIATE`` transaction the caller's ``existing`` check re-reads this
request's rows (`rows_in`) and either names an existing row, refuses (writes nothing) or lets the row append, so
concurrent writers from any process serialize and at most one claim wins. A replayed idempotency key returns the
original receipt and writes nothing.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ..foundation.vocabulary import DECISION_REQUEST_DECISIONS
from . import IdempotencyConflictError as IdempotencyConflictError
from . import log_decision_once, new_decision_id, query_decisions_in_append_order

Existing = Callable[[sqlite3.Connection], Optional[str]]


def rows_in(conn: sqlite3.Connection, request_id: Optional[str] = None) -> list[dict[str, Any]]:
    """Every ledger row (of ``request_id`` when given) in append order as ``{id, ts, actor, phase, decision,
    evidence}``, read on ``conn`` (inside the writer's transaction, so the check and the append see the same
    history); unparseable evidence is ``None`` (never `genuine`)."""
    names = ", ".join("?" * len(DECISION_REQUEST_DECISIONS))
    sql = f"SELECT id, ts, actor, phase, decision, evidence_json FROM decisions WHERE decision IN ({names})"
    params: list[Any] = list(DECISION_REQUEST_DECISIONS)
    if request_id is not None:
        sql += " AND json_extract(evidence_json, '$.request_id') = ?"
        params.append(request_id)
    return [{"id": r[0], "ts": r[1], "actor": r[2], "phase": r[3], "decision": r[4], "evidence": _object(r[5])}
            for r in conn.execute(sql + " ORDER BY rowid", params).fetchall()]


def _object(text: Any) -> Any:
    try:
        value = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def read_rows(*, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """Every ledger row in append order from one read snapshot (never windowed). Read-only: a missing store is
    ``[]`` (nothing was ever asked); an unreadable one raises."""
    return query_decisions_in_append_order(DECISION_REQUEST_DECISIONS, workstream="", db_path=db_path)


def append(decision: str, evidence: Mapping[str, Any], *, existing: Existing, actor: str, phase: str, why: str,
           idempotency_key: Optional[str] = None, request_evidence: Optional[Mapping[str, Any]] = None,
           result: Optional[str] = None, late: Optional[Callable[[], Mapping[str, Any]]] = None,
           db_path: Optional[Path] = None) -> tuple[dict[str, Any], str]:
    """Append one ledger row unless ``existing`` (run in the write transaction) names one or raises:
    ``(row, "written" | "existing" | "replayed")``; ``late()`` may supply the written ``evidence`` from what
    ``existing`` observed."""
    if decision not in DECISION_REQUEST_DECISIONS:
        raise ValueError("not a decision request ledger row")
    return log_decision_once(decision, existing=existing, actor=actor, phase=phase, why=why, evidence=evidence,
                             idempotency_key=idempotency_key, request_evidence=request_evidence, result=result, late=late,
                             row_id=new_decision_id(), db_path=db_path)
