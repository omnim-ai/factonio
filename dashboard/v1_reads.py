"""Decision detail, audit and the summary drainer used by the explicit refresh action."""

from __future__ import annotations

import importlib
import sqlite3
from typing import Any, Optional

from fastapi import HTTPException

from . import bootstrap, validation

_assignments = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.assignments")
_summaries = importlib.import_module(f"{bootstrap.PKG_NAME}.summaries")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_receipts = importlib.import_module(f"{bootstrap.PKG_NAME}.harness.public_evidence")
_RECEIPT_DECISIONS = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.vocabulary").MECHANICAL_VERIFY_DECISIONS


def kick_summary_drainer() -> bool:
    """Start the summary drainer only when due `pending` rows exist (read-only probe; never creates the DB); whether
    a drainer thread was started."""
    try:
        return _summaries.kick_drainer_if_pending() is not None
    except (OSError, sqlite3.Error, RuntimeError):  # RuntimeError: thread start refused; reads still succeed
        return False


_ledger = importlib.import_module(f"{bootstrap.PKG_NAME}.ledger")
_watermark = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.watermark")


def _public_row(row: dict[str, Any]) -> dict[str, Any]:
    """A trail row without host paths or, on a Mechanical Verification receipt, path-like hook names."""
    if row.get("decision") in _RECEIPT_DECISIONS and isinstance(row.get("evidence"), dict):
        row = {**row, "evidence": _receipts.public_receipt(row["evidence"])}
    return validation.scrub_host_paths(row)


def trail_audit(workstream: Optional[str], repo: Optional[str], phase: Optional[str], card_id: Optional[str],
                tenant: Optional[str]) -> Any:
    validation.reject_retired_tenant(tenant)
    audit = _trail.audit_trail_evidence(workstream=workstream, repo=repo, phase=phase, card_id=card_id)
    if not audit.get("ok"):
        raise HTTPException(status_code=503, detail=_watermark.audit_failure(workstream))
    return validation.scrub_public(audit)


def trail_decision(decision_id: str) -> Any:
    try:
        row = _trail.get_decision(decision_id)
    except (_ledger.LedgerUnavailable, sqlite3.Error, OSError) as exc:
        raise HTTPException(status_code=503, detail=_watermark.read_failure(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail=validation.scrub_public(f"Decision {decision_id!r} not found."))
    return {"decision": validation.scrub_public(_public_row(_assignments.with_assignments([row])[0]))}
