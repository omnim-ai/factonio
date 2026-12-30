"""The owner's Plan, Promise and Merge-only decisions: `POST /v2/plan-decision`, `/v2/promise-approval` and
`/v2/merge-only-limit` (Thin Shell, mounted by `dashboard/plugin_api.py`).

The boundary is `POST /retry-decision`'s and Land's: the host authenticated the caller, a worker is refused (``403``)
before the body is read, and the body is exactly the served pins, the declared inputs and ``confirmed: true``. The host's
decision-host report is a separate protocol and grants nothing here. Each write is its gate's one domain operation, which
checks the pins again under the locks and transaction the CLI uses; a refusal records nothing.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable, NoReturn, Optional

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel

from . import bootstrap, validation
from .v2_envelope import as_v2_error, refusal_text, v2_error, v2_public, v2_query
from .v2_writes import DocumentedBodyRoute, documents_body, json_body

_PKG = bootstrap.PKG_NAME
_schemas = bootstrap.schemas
_config = importlib.import_module(f"{_PKG}.config.config")
_host = importlib.import_module(f"{_PKG}.verification.decision_host")
_decisions = importlib.import_module(f"{_PKG}.orchestrator.decisions")
_validators = importlib.import_module(f"{_PKG}.foundation.validators")
_orchestrator = importlib.import_module(f"{_PKG}.orchestrator")
_plan_choice = importlib.import_module(f"{_PKG}.orchestrator.plan_choice")
_plan_feedback = importlib.import_module(f"{_PKG}.orchestrator.plan_feedback")
_gates = importlib.import_module(f"{_PKG}.orchestrator.desktop_gates")
_retry_limit = importlib.import_module(f"{_PKG}.orchestrator.retry_limit")
_plan_rules = importlib.import_module(f"{_PKG}.verification.plan_review")
_merge_rules = importlib.import_module(f"{_PKG}.verification.merge_only")

router = APIRouter(route_class=DocumentedBodyRoute)

OWNER_ONLY = "This decision is owner-only: it cannot be recorded from a Factonio worker."
UNCONFIRMED = ("Factonio's stores could not be read or written, so this decision could not be confirmed as recorded. "
               "Check the Decision Trail before deciding again.")
CHANGED = "What you reviewed changed or was already decided; nothing was recorded. Review it again."
UNKNOWN = "There is no such Repository, Workstream or request."


def refuse_worker() -> Any:
    """The host authenticates direct Desktop actions. Refuse a worker before reading any body."""
    caller = _host.Caller(surface="desktop", worker=_config.in_worker_context(), automation=(), interactive=True)
    if not _host.confirmed_desktop(caller):
        raise v2_error(403, "forbidden", OWNER_ONLY)
    return caller


async def _body(request: Request) -> Any:
    return await json_body(request, v2_error, _validators.no_duplicate_keys)


_OWNER = Depends(refuse_worker)
_BODY = Depends(_body)  # read only after `refuse_worker`, a dependency of each route


def _decision(model: type[BaseModel], payload: Any) -> tuple[dict[str, Any], Optional[str]]:
    """``(the reviewed pins, why)`` of a strictly validated body; ``422`` on anything else, naming fields but never
    values. Nothing is coerced."""
    with as_v2_error():
        body = validation.require_json_object(payload)
        why = validation.validate_action_body(model, body, "the reviewed action's pins, its inputs and confirmed: true")
        try:
            _validators.validate_workstream_slug(body["workstream"])
        except ValueError:
            raise validation.unprocessable("workstream is not a Workstream name.") from None
    return {k: v for k, v in body.items() if k not in ("why", "confirmed")}, why


def _repo(slug: str) -> dict[str, Any]:
    with as_v2_error():
        entry = validation.registered_repos().get(slug)
    if entry is None:
        raise v2_error(404, "not_found", UNKNOWN)
    return {**entry, "slug": slug}


def _refused(status: int, exc: Exception, fallback: str) -> NoReturn:
    code = {404: "not_found", 409: "conflict", 422: "invalid_request", 503: "store_unavailable"}[status]
    raise v2_error(status, code, refusal_text(exc, fallback)) from None


_ERRORS: dict[int | str, dict[str, Any]] = {code: {"model": _schemas.V2Error} for code in (403, 404, 409, 422, 503)}


def _responses(model: Any, *codes: int) -> dict[int | str, dict[str, Any]]:
    return {**{code: {"model": model} for code in codes}, **_ERRORS}


def _attempt(write: Callable[[], Any], unknown: tuple[type[Exception], ...], unavailable: tuple[type[Exception], ...],
             refused: tuple[type[Exception], ...], unconfirmed: str = UNCONFIRMED) -> Any:
    """``write()`` with its refusals as ``404``, ``503`` and ``409``. Any other failure is reported as unconfirmed: a
    commit may have happened, so it never claims that nothing was recorded."""
    try:
        return write()
    except PermissionError:
        raise v2_error(403, "forbidden", OWNER_ONLY) from None
    except unknown as exc:
        _refused(404, exc, UNKNOWN)
    except unavailable as exc:
        _refused(503, exc, unconfirmed)
    except refused as exc:
        _refused(409, exc, CHANGED)
    except Exception:  # its own text can name host paths or stores
        raise v2_error(503, "store_unavailable", unconfirmed) from None


def _answer(model: Any, response: Response, result: dict[str, Any]) -> dict[str, Any]:
    response.status_code = 200 if result["replayed"] else 201
    return v2_public(model, {"ok": True, **result}, omit_unset=True)


def read_question(question_id: str) -> dict[str, Any]:
    try:
        data = _decisions.read_question(question_id)
    except Exception:
        raise v2_error(503, "store_unavailable", "The question could not be checked.") from None
    if data is None:
        raise v2_error(404, "not_found", "This question is not available here.")
    return dict(data)


_RECORDED = {False: "Decision recorded.", True: "This decision was already recorded; nothing new was written."}


@router.post("/v2/decide", status_code=201, responses=_responses(_schemas.DecideResponse, 200, 201))
@documents_body(_schemas.DecideRequest)
def decide(request: Request, response: Response, caller: Any = _OWNER, payload: Any = _BODY) -> dict[str, Any]:
    """Record one offered option, or return the original receipt on an identical press."""
    v2_query(request, ())
    with as_v2_error():
        body = validation.require_json_object(payload)
        validation.validate_action_body(_schemas.DecideRequest, body, "stream, question, option, digest, optional note and confirmed: true")
        stream = validation.validate_workstream_slug(body["stream"], "stream")
        note = body.get("note", "")
        if "\0" in note:
            raise validation.unprocessable("A note cannot contain NUL.")
    result = _attempt(lambda: _decisions.decide(stream, body["question"], body["option"], note, body["digest"], caller),
                      (), (), (_decisions.Conflict,))
    return _answer(_schemas.DecideResponse, response, {**result, "message": _RECORDED[result["replayed"]]})


@router.post("/v2/plan-decision", status_code=201, responses=_responses(_schemas.PlanDecisionResponse, 200, 201),
             dependencies=[_OWNER])
@documents_body(_schemas.PlanDecisionRequest)
def plan_decision(request: Request, response: Response, payload: Any = _BODY) -> dict[str, Any]:
    """The owner's choice on one exact plan, and the delivery of a request for changes: ``201`` new, ``200`` the same
    choice again."""
    v2_query(request, ())
    pins, why = _decision(_schemas.PlanDecisionRequest, payload)
    repo, workstream = _repo(pins.pop("repo")), pins.pop("workstream")
    if why is not None:
        try:
            _plan_feedback.require_feedback(workstream, why)
        except _plan_rules.PlanUnavailable as exc:
            _refused(503, exc, UNCONFIRMED)
        except _plan_rules.PlanRefused as exc:
            _refused(422, Exception(str(exc).replace("--why", "why")), "why cannot be sent to Define as written.")
    result = _attempt(lambda: _gates.record_desktop_choice(repo["slug"], workstream, pins, why),
                      (_plan_rules.PlanNotFound,), (_plan_rules.PlanUnavailable,), (_plan_rules.PlanRefused,),
                      _plan_choice.DESKTOP_UNCONFIRMED)
    message, reason = _RECORDED[result["replayed"]], result.pop("pending_reason", None)
    if "revision_card_id" in result:
        card_id = result["revision_card_id"]
        result["delivery"] = "pending" if card_id is None else "delivered"
        message = f"{message} Define Card {card_id} delivers your request." if card_id is not None else (
            f"No Define Card delivers your request yet. {reason} Confirm the same request again to deliver it.")
    return _answer(_schemas.PlanDecisionResponse, response, {**result, "message": message})


@router.post("/v2/promise-approval", status_code=201, responses=_responses(_schemas.PromiseApprovalResponse, 201),
             dependencies=[_OWNER])
@documents_body(_schemas.PromiseApprovalRequest)
def promise_approval(request: Request, response: Response, payload: Any = _BODY) -> dict[str, Any]:
    """The owner's one approval of an amendment Card's promise change in the wait they reviewed: ``201``; ``409`` once
    approved."""
    v2_query(request, ())
    pins, why = _decision(_schemas.PromiseApprovalRequest, payload)
    repo = _repo(pins["repo"])
    decision_id = _attempt(lambda: _gates.record_desktop_promise(repo, pins, why), (_gates.PromiseCardUnknown,),
                           (_retry_limit.RetryStoreUnavailable,), (_retry_limit.RetryDecisionConflict,))
    return _answer(_schemas.PromiseApprovalResponse, response, {
        "decision_id": decision_id, "workstream": pins["workstream"], "replayed": False,
        "message": f"{_RECORDED[False]} The Card's question is still open: answer it so the worker can continue."})


@router.post("/v2/merge-only-limit", status_code=201, responses=_responses(_schemas.MergeOnlyLimitResponse, 200, 201),
             dependencies=[_OWNER])
@documents_body(_schemas.MergeOnlyLimitRequest)
def merge_only_limit(request: Request, response: Response, payload: Any = _BODY) -> dict[str, Any]:
    """The owner's one answer to a merge-only question: ``201`` new, ``200`` the same answer again. It starts nothing."""
    v2_query(request, ())
    pins, why = _decision(_schemas.MergeOnlyLimitRequest, payload)
    if not all(_validators.is_full_sha(pins[name]) for name in ("head_sha", "base_sha")):
        raise v2_error(422, "invalid_request", "head_sha and base_sha must be full commit SHAs.")
    _repo(pins["repo"])
    decision_id, replayed = _attempt(
        lambda: _orchestrator.record_desktop_limit_choice(pins, why), (_merge_rules.MergeOnlyNotFound,),
        (_merge_rules.MergeOnlyUnavailable,), (_merge_rules.MergeOnlyRefused,))
    return _answer(_schemas.MergeOnlyLimitResponse, response, {
        "decision_id": decision_id, "workstream": pins["workstream"], "replayed": replayed,
        "message": _RECORDED[replayed]})
