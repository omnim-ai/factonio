"""Strict `/v2` JSON body validation and Trail writes."""

from __future__ import annotations

import importlib
import json
import sqlite3
from typing import Annotated, Any, Callable, Coroutine, Optional

from fastapi import Body, Request, Response
from fastapi.routing import APIRoute

from . import bootstrap, validation

_projection_ledger = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.ledger")
_ledger = importlib.import_module(f"{bootstrap.PKG_NAME}.ledger")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_watermark = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.watermark")
_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
STORE_DOWN = "the ledger or kanban.db is unavailable: the decision was not recorded."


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


def reject_override_target(supersedes_id: str, error: Callable[[int, str, str], Exception]) -> None:
    """``409 conflict`` when a correction targets an override row; ``404`` when it targets no row; ``503`` when
    `the ledger` exists but is unreadable."""
    try:
        is_override = _projection_ledger.load_override_target(supersedes_id)
    except _watermark.StoreUnavailableError:
        raise error(503, "store_unavailable", "the ledger is unreadable: the decision was not recorded.") from None
    if is_override is None:
        raise error(404, "not_found", "supersedes_id does not reference an existing decision.")
    if is_override:
        raise error(409, "conflict", "A correction may not supersede an override; record a new override instead.")


REFRESH_FIELDS = ("workstream",)


def refresh_workstream(payload: Any) -> Optional[str]:
    """The optional ``workstream`` of a strictly validated `POST /v2/refresh` JSON object body (an empty body or
    ``null`` is not one)."""
    body = validation.require_json_object(payload)
    if any(k not in REFRESH_FIELDS for k in body):
        raise validation.unprocessable(f"Unknown field; allowed: {', '.join(REFRESH_FIELDS)}.")
    return validation.validate_workstream_slug(body["workstream"]) if "workstream" in body else None


async def json_body(request: Request, error: Callable[[int, str, str], Exception],
                    pairs_hook: Optional[Callable[[list[tuple[str, Any]]], Any]] = None) -> Any:
    """The request body parsed inside the `/v2` error boundary: ``None`` when empty, the raw bytes when it is not
    declared JSON (then rejected as not an object), else the JSON value; malformed JSON, invalid UTF-8 or a
    ``ValueError`` of ``pairs_hook`` is a ``422 invalid_request`` envelope (never FastAPI's list-shaped 422 or a 400)."""
    raw = await request.body()
    if not raw or not is_json_media_type(request.headers.get("content-type")):
        return raw or None
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs_hook)
    except (ValueError, RecursionError):
        unique = " with unique keys" if pairs_hook else ""
        raise error(422, "invalid_request", f"Request body must be valid UTF-8 JSON{unique}.") from None


def documents_body(model: Any) -> Callable[[Any], Any]:
    """Publish ``model`` as the required JSON request body of an endpoint that reads its body through `json_body`."""
    def mark(endpoint: Any) -> Any:
        endpoint.documented_body = model
        return endpoint
    return mark


class DocumentedBodyRoute(APIRoute):
    """A route whose `documents_body` model is in the OpenAPI only. The handler is built before ``body_field`` is set:
    a declared body would make FastAPI parse it ahead of every dependency, so ahead of a route's ``403``."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        model = getattr(self.endpoint, "documented_body", None)
        if model is not None:
            def documented(payload: Any) -> None: ...  # annotated below: ``model`` is a value
            documented.__annotations__ = {"payload": Annotated[model, Body()]}
            self.body_field = APIRoute("/", documented).body_field
        return handler


def is_json_media_type(content_type: Optional[str]) -> bool:
    """FastAPI's JSON body rule: no ``Content-Type``, ``application/json`` or ``application/*+json``."""
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return not media or media == "application/json" or (media.startswith("application/") and media.endswith("+json"))


def log_human_decision(decision: str, fields: dict[str, Any], key: Optional[str],
                       error: Callable[[int, str, str], Exception]) -> tuple[dict[str, Any], bool]:
    """`POST /v2/trail/decisions`' one idempotent human row (``(row, replayed)``); refusals raise ``error``."""
    try:
        return _trail.log_decision_idempotent(decision, actor="human", reject_reserved=True, idempotency_key=key,
                                              **fields)
    except _trail.IdempotencyConflictError:
        raise error(409, "conflict", "idempotency_key was already used for a different decision.") from None
    except _trail.DecisionNotFoundError:
        raise error(404, "not_found", "supersedes_id does not reference an existing decision.") from None
    except ValueError as exc:
        raise error(422, "invalid_request", str(exc)) from None
    except (_ledger.LedgerUnavailable, sqlite3.Error, OSError):
        raise error(503, "store_unavailable", "the ledger is unavailable: the decision was not recorded.") from None


def recorded_item(decision_id: str, registered: Any, error: Callable[[int, str, str], Exception]) -> dict[str, Any]:
    """The just-recorded row as its `LedgerItemV2` (``503`` when `the ledger` cannot serve it back)."""
    try:
        item = _projection_ledger.load_item(decision_id, registered)
    except _watermark.StoreUnavailableError as exc:
        raise error(503, "store_unavailable", str(exc)) from None
    if item is None:
        raise error(503, "store_unavailable", "the ledger is unavailable: the recorded decision cannot be read.")
    return dict(item)
