"""Strict `POST /v2/trail/decisions` and `POST /retry-decision` body validation (v1 `HTTPException`s; the routes map
them to the `/v2` envelope) and the owner's Retry-limit decision write (`record_retry_decision`)."""

from __future__ import annotations

import importlib
import json
import sqlite3
from typing import Any, Callable, Optional

from fastapi import Request

from . import bootstrap, validation

_projection_ledger = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.ledger")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_retry_limit = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.retry_limit")
_watermark = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.watermark")
_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_retry_wake = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.retry_wake")
STORE_DOWN = "trail.db or kanban.db is unavailable: the decision was not recorded."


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


async def read_json_body(request: Request, error: Callable[[int, str, str], Exception], message: str,
                         decode: Callable[[str], Any] = json.loads) -> Any:
    """A `/v2` request body: ``None`` when empty, the raw bytes when it is not declared JSON (then refused as not an
    object), else ``decode`` of its UTF-8 text; a ``ValueError`` / ``RecursionError`` (malformed JSON, invalid UTF-8,
    or whatever stricter rule ``decode`` enforces) is ``error(422, "invalid_request", message)``, never FastAPI's
    list-shaped 422 or a 400."""
    raw = await request.body()
    if not raw or not is_json_media_type(request.headers.get("content-type")):
        return raw or None
    try:
        return decode(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise error(422, "invalid_request", message) from None


RETRY_DECISION_FIELDS = ("repo", "workstream", "unit", "assessment_card_id", "expected_run_id", "choice", "confirmed")
RETRY_OWNER_ONLY = ("The Retry-limit decision is owner-only: it cannot be recorded from a Factonio worker; the owner "
                    f"uses {_retry_limit.OWNER_SURFACES}.")
RECORDED = "Decision recorded. The Workstream's session was asked to continue with it."
RECORDED_NO_WAKE = ("Decision recorded, but Factonio could not wake the Workstream's session: tell the Workstream's "
                    "session to continue.")
ATTEMPTS = 3


def retry_decision_request(payload: Any) -> dict[str, Any]:
    """The arguments of a strictly validated `POST /retry-decision` body: exactly the served pins (``unit`` ``null``
    for the implicit Unit, ``expected_run_id`` the assessed run, a positive integer) and ``confirmed: true``
    (``HTTPException`` 422 on anything else; nothing is coerced, no why, actor or idempotency key is accepted: the
    why recorded is that run's recommendation)."""
    body, workstream = validation.require_confirmed_workstream_body(payload, RETRY_DECISION_FIELDS)
    out: dict[str, Any] = {name: validation.require_clean_str(body, name, required=True)
                           for name in ("repo", "assessment_card_id")}
    out["workstream"] = workstream
    out["unit"] = None if body["unit"] is None else validation.require_clean_str(body, "unit", required=True)
    run_id = body["expected_run_id"]
    if type(run_id) is not int or run_id < 1:
        raise validation.unprocessable("expected_run_id must be a positive integer (the assessed run).")
    out["expected_run_id"] = run_id
    choice = body["choice"]
    if not isinstance(choice, str) or choice not in _retry_limit.OUTCOMES:
        raise validation.unprocessable(f"choice must be one of {', '.join(_retry_limit.OUTCOMES)}.")
    out["choice"] = choice
    return out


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
    except (sqlite3.Error, OSError):
        raise error(503, "store_unavailable", "trail.db is unavailable: the decision was not recorded.") from None


def recorded_item(decision_id: str, registered: Any, error: Callable[[int, str, str], Exception]) -> dict[str, Any]:
    """The just-recorded row as its `LedgerItemV2` (``503`` when `trail.db` cannot serve it back)."""
    try:
        item = _projection_ledger.load_item(decision_id, registered)
    except _watermark.StoreUnavailableError as exc:
        raise error(503, "store_unavailable", str(exc)) from None
    if item is None:
        raise error(503, "store_unavailable", "trail.db is unavailable: the recorded decision cannot be read.")
    return dict(item)


def refuse_retry_worker(error: Callable[[int, str, str], Exception]) -> None:
    """`POST /retry-decision`'s ``403`` in worker context, naming the owner's surfaces; writes nothing."""
    if _config.in_worker_context():
        raise error(403, "forbidden", RETRY_OWNER_ONLY)


def retry_decision(payload: Any, error: Callable[[int, str, str], Exception]) -> dict[str, Any]:
    """`POST /retry-decision`: the worker refusal first (``403``), then the strict body, then the one write, then the
    wake of the Workstream's driving session (``notified``: the host accepted it; never proof of a Build)."""
    refuse_retry_worker(error)
    row = record_retry_decision(retry_decision_request(payload), error)
    notified = _retry_wake.wake_driving_session(row)
    return {**row, "notified": notified, "message": RECORDED if notified else RECORDED_NO_WAKE}


def record_retry_decision(args: dict[str, Any], error: Callable[[int, str, str], Exception]) -> dict[str, Any]:
    """Record the owner's one decision through `orchestrator.retry_limit.record_dashboard_decision` (actor ``human``,
    why: the assessed run's recommendation; it revalidates the Card, run, binding and choice and writes at most one
    row per assessment Card). Refusals write nothing and raise ``error(status, code, message)``: 403 worker, 409
    already decided / replaced, 422 refused, 503 store unavailable. A store failure on the way (a read torn by a
    concurrent decision's commit) is settled by the once-only key under the Trail write lock: a decision recorded
    meanwhile is 409, none is retried up to `ATTEMPTS` times, an unreadable store is 503."""
    validation.registered_repos()  # 503 when repos.json is unreadable, never a "not registered" refusal
    for attempt in range(ATTEMPTS):
        try:
            return dict(_retry_limit.record_dashboard_decision(
                args["repo"], args["workstream"], args["unit"], args["assessment_card_id"], args["choice"],
                expected_run_id=args["expected_run_id"]))
        except PermissionError:
            raise error(403, "forbidden", RETRY_OWNER_ONLY) from None
        except _retry_limit.RetryDecisionConflict as exc:
            raise error(409, "conflict", str(exc)) from None
        except (_retry_limit.RetryStoreUnavailable, sqlite3.Error, OSError):
            _settle_store_failure(args["assessment_card_id"], attempt, error)
        except ValueError as exc:
            raise error(422, "invalid_request", str(exc)) from None
    raise AssertionError("unreachable")


def _settle_store_failure(card_id: str, attempt: int, error: Callable[[int, str, str], Exception]) -> None:
    """After a store failure: ``409`` when a decision on ``card_id`` is committed (read under the Trail write lock),
    ``503`` when the Trail is unreadable or this was the last attempt, else return (the caller tries again)."""
    try:
        decided = _trail.retry_decided_locked(card_id)
    except (sqlite3.Error, OSError):  # TrailUnavailable is an sqlite3.OperationalError
        raise error(503, "store_unavailable", STORE_DOWN) from None
    if decided is not None:
        raise error(409, "conflict", f"the owner already decided on assessment Card {card_id} ({decided}); it is "
                                     "decided once") from None
    if attempt == ATTEMPTS - 1:
        raise error(503, "store_unavailable", STORE_DOWN) from None
