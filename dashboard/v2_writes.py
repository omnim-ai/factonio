"""Strict `POST /v2/trail/decisions` body validation (v1 `HTTPException`s; the route maps them to the `/v2` envelope)."""

from __future__ import annotations

import importlib
from typing import Any, Optional

from fastapi import Request

from . import bootstrap, validation

_projection_ledger = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.ledger")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")


V2_DECISION_FIELDS = (
    "kind", "decision", "phase", "why", "confirmed", "workstream", "repo", "card_id", "result", "supersedes_id",
    "evidence", "idempotency_key",
)


def _v2_decision_code(body: dict[str, Any], kind: str) -> str:
    """The stored code of ``kind``: the client's ``override_*`` / ``accept_risk`` for an override, else the kind
    itself. A correction must carry ``supersedes_id``; a note never does."""
    if kind != "override" and "decision" in body:
        raise validation.unprocessable(
            "decision is set by the server for a note or correction and must not be supplied.")
    if kind == "correction" and "supersedes_id" not in body:
        raise validation.unprocessable("A correction requires supersedes_id (the decision it corrects).")
    if kind == "note" and "supersedes_id" in body:
        raise validation.unprocessable("A note supersedes nothing: send kind 'correction' with supersedes_id.")
    if kind != "override":
        return kind
    decision = str(validation.require_clean_str(body, "decision", required=True))
    if not _projection_ledger.is_override_code(decision) or _trail.contains_holdout_reference(decision):
        raise validation.unprocessable("An override decision must be 'accept_risk' or 'override_<name>' (lowercase, "
                                       "no barrier terms).")
    return decision


def v2_decision_request(request: Request, body: dict[str, Any]) -> tuple[str, dict[str, Any], Optional[str]]:
    """``(decision code, log_decision fields, idempotency key)`` of a strictly validated `POST /v2/trail/decisions`
    body (``HTTPException`` 422 on anything else; nothing is coerced)."""
    if "actor" in body:
        raise validation.unprocessable("actor is set by the server (always 'human') and must not be supplied.")
    if any(k not in V2_DECISION_FIELDS for k in body):
        raise validation.unprocessable(f"Unknown field; allowed: {', '.join(V2_DECISION_FIELDS)}.")
    kind = body.get("kind")
    if not isinstance(kind, str) or kind not in _projection_ledger.DECISION_KINDS:
        raise validation.unprocessable(f"kind must be one of {', '.join(_projection_ledger.DECISION_KINDS)}.")
    validation.require_confirmed(body)
    why = validation.require_clean_str(body, "why", required=True, max_len=4000, multiline=True)
    phase = validation.require_clean_str(body, "phase", required=True)
    if phase not in validation.HUMAN_DECISION_PHASES:
        raise validation.unprocessable(f"phase must be one of {', '.join(validation.HUMAN_DECISION_PHASES)}.")
    decision = _v2_decision_code(body, kind)
    workstream = validation.validate_workstream_slug(body["workstream"]) if "workstream" in body else None
    fields = {name: validation.require_clean_str(body, name) for name in ("repo", "card_id", "result", "supersedes_id")}
    evidence = validation.human_decision_evidence(body)
    if "decision_kind" in evidence:
        raise validation.unprocessable("evidence.decision_kind is recorded by the server and must not be supplied.")
    if kind == "override" and not _projection_ledger.has_evidence(validation.scrub_public(evidence)):
        raise validation.unprocessable("An override requires non-empty evidence (after barrier scrubbing).")
    key = validation.human_decision_idempotency_key(request, body)
    return decision, {
        "workstream": workstream, "repo_slug": fields["repo"], "phase": phase, "card_id": fields["card_id"],
        "why": why, "evidence": {**evidence, "decision_kind": kind}, "result": fields["result"],
        "supersedes_id": fields["supersedes_id"],
    }, key


EVIDENCE_DRAFT_FIELDS = ("decision_id",)


def evidence_draft_decision_id(body: dict[str, Any]) -> str:
    """The ``decision_id`` of a strictly validated `POST /v2/trail/evidence-draft` body (``HTTPException`` 422 on an
    unknown key or a missing, non-string, blank or control-character id; nothing is coerced)."""
    if any(k not in EVIDENCE_DRAFT_FIELDS for k in body):
        raise validation.unprocessable(f"Unknown field; allowed: {', '.join(EVIDENCE_DRAFT_FIELDS)}.")
    return str(validation.require_clean_str(body, "decision_id", required=True))


def is_json_media_type(content_type: Optional[str]) -> bool:
    """FastAPI's JSON body rule: no ``Content-Type``, ``application/json`` or ``application/*+json``."""
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return not media or media == "application/json" or (media.startswith("application/") and media.endswith("+json"))
