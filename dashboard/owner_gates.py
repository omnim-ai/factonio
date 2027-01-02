"""The host authenticates the owner. All answers go through POST /v2/decide."""

from __future__ import annotations

import importlib
from typing import Any

from fastapi import APIRouter, Depends, Request, Response

from . import bootstrap, validation
from .v2_envelope import as_v2_error, refusal_text, v2_error, v2_query
from .v2_writes import DocumentedBodyRoute, documents_body, json_body

_PKG = bootstrap.PKG_NAME
_schemas = bootstrap.schemas
_decisions = importlib.import_module(f"{_PKG}.orchestrator.decisions")
_actions = importlib.import_module(f"{_PKG}.orchestrator.actions")
_validators = importlib.import_module(f"{_PKG}.foundation.validators")
_config = importlib.import_module(f"{_PKG}.config.config")

router = APIRouter(route_class=DocumentedBodyRoute)

OWNER_ONLY = "This decision is owner-only: it cannot be recorded from a Factonio worker."
UNCONFIRMED = ("Factonio's stores could not be read or written, so this decision could not be confirmed as recorded. "
               "Check the Decision Trail before you try again.")
CHANGED = "What you reviewed changed or was already decided; nothing was recorded. Review it again."


def refuse_worker() -> Any:
    """Refuse a worker before reading any body."""
    caller = _decisions.Caller(surface="desktop", worker=_config.in_worker_context(), automation=(), interactive=True)
    if not _decisions.confirmed_desktop(caller):
        raise v2_error(403, "forbidden", OWNER_ONLY)
    return caller


async def _body(request: Request) -> Any:
    return await json_body(request, v2_error, _validators.no_duplicate_keys)


_OWNER = Depends(refuse_worker)
_BODY = Depends(_body)
_RESPONSES: dict[int | str, dict[str, Any]] = {code: {"model": _schemas.V2Error} for code in (403, 409, 422, 503)}
_RESPONSES[200] = _RESPONSES[201] = {"model": _schemas.DecideResponse}


_plans = importlib.import_module(f"{_PKG}.orchestrator.plan_questions")
plan_offer = _decisions.offered_plan_change


def read_question(question_id: str) -> dict[str, Any]:
    try:
        data = _decisions.read_question(question_id)
    except Exception:
        raise v2_error(503, "store_unavailable", "The question could not be checked. Try again.") from None
    if data is None:
        raise v2_error(404, "not_found", "This question is not available here.")
    return dict(data, worker_context=_config.in_worker_context())


@router.post("/v2/decide", status_code=201, responses=_RESPONSES)
@documents_body(_schemas.DecideRequest)
def decide(request: Request, response: Response, caller: Any = _OWNER, payload: Any = _BODY) -> dict[str, Any]:
    """Record one offered option, or return the original receipt on an identical press."""
    v2_query(request, ())
    with as_v2_error():
        body = validation.require_json_object(payload)
        validation.validate_action_body(_schemas.DecideRequest, body, "stream, question, option, digest, optional note and confirmed: true")
        stream = body["stream"]
        validation.validate_workstream_slug(stream.removeprefix("repo:"), "stream")
        note = body.get("note", "")
        if "\0" in note:
            raise validation.unprocessable("A note cannot contain NUL.")
    return _record(response, caller, stream, body["question"], body["option"], note, body["digest"])


@router.post("/v2/plan/change", status_code=201, responses=_RESPONSES)
@documents_body(_schemas.PlanChangeRequest)
def change_plan(request: Request, response: Response, caller: Any = _OWNER, payload: Any = _BODY) -> dict[str, Any]:
    """Return a governing plan to Define without opening a question."""
    v2_query(request, ())
    with as_v2_error():
        body = validation.require_json_object(payload)
        if not body.get("note") or isinstance(body["note"], str) and not body["note"].strip():
            raise validation.unprocessable(_plans.PLAN_NOTE_NEEDED)
        validation.validate_action_body(_schemas.PlanChangeRequest, body, "workstream, version, note and confirmed: true")
        stream = validation.validate_workstream_slug(body["workstream"])
        if "\0" in body["note"]:
            raise validation.unprocessable("A note cannot contain NUL.")
    return _record(response, caller, stream, "", "change_plan", body["note"], body["version"])


def _record(response: Response, caller: Any, stream: str, question: str, option: str, note: str, digest: str) -> dict[str, Any]:
    try:
        result = _decisions.decide(stream, question, option, note, digest, caller)
    except PermissionError:
        raise v2_error(403, "forbidden", OWNER_ONLY) from None
    except _decisions.NoteNeeded as exc:
        raise v2_error(422, "invalid_request", refusal_text(exc, CHANGED)) from None
    except _decisions.command_questions.CheckUnavailable:
        raise v2_error(503, "store_unavailable", _decisions.command_questions.RETRY) from None
    except _decisions.Conflict as exc:
        raise v2_error(409, "conflict", refusal_text(exc, CHANGED)) from None
    except Exception:
        raise v2_error(503, "store_unavailable", UNCONFIRMED) from None
    response.status_code = 200 if result["replayed"] else 201
    receipt = _actions.receipt(stream, result["decision_id"], result["replayed"])
    # Only the message is prose. A withheld message cannot turn a committed decision into a failed write.
    message = " ".join(filter(None, (receipt["message"], result.get("message"))))
    receipt["message"] = validation.scrub_public(message, workstream=stream)
    return dict(_schemas.DecideResponse.model_validate({"ok": True, **result, **receipt}).model_dump(mode="json", exclude_unset=True))
