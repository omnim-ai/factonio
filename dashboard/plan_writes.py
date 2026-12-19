"""`POST /plan-decision` (#472): the strict body of the owner's plan decision and its one write through
`orchestrator.plan_gate.record_plan_decision` (actor ``human``), mapped to the `/v2` error envelope."""

from __future__ import annotations

import importlib
import sqlite3
from typing import Any, Callable

from fastapi import HTTPException

from . import bootstrap, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_plan_gate = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.plan_gate")
_plan_decision = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.plan_decision")
_plan_review = importlib.import_module(f"{bootstrap.PKG_NAME}.metrics.plan_review")
_store_kanban = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.store_kanban")

PIN_FIELDS = ("repo", "workstream", "card_id", "expected_run_id", "spec_digest", "request_key", "choice")
UNSAFE_FEEDBACK = ("feedback must not name private verification scenarios, host paths or terminal control "
                   "characters.")
STORE_DOWN = "kanban.db, trail.db or config.yaml is unavailable: the decision was not recorded."
Error = Callable[[int, str, str], Exception]


def refuse_worker(error: Error) -> None:
    """``403`` in a worker context, before the body is read; writes nothing."""
    if _config.in_worker_context():
        raise error(403, "forbidden", _plan_gate.OWNER_ONLY)


def _feedback(body: dict[str, Any]) -> Any:
    if (body["choice"] == "request_changes") != ("feedback" in body):
        raise validation.unprocessable("feedback is sent with request_changes only, and always with it.")
    if "feedback" not in body:
        return None
    try:
        text = _plan_review.clean_feedback(body["feedback"])
    except ValueError as exc:
        raise validation.unprocessable(f"{exc}.") from None
    if _plan_gate.feedback_unsafe(text):
        raise validation.unprocessable(UNSAFE_FEEDBACK)
    return text


def plan_decision_request(body: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a strictly validated body: exactly the served pins, ``confirmed: true`` and, for
    ``request_changes`` only, ``feedback`` (``HTTPException`` 422 on anything else; nothing is coerced and no
    submitted value is echoed back)."""
    allowed = {*PIN_FIELDS, "confirmed", "feedback"}
    if not set(body) <= allowed or not {*PIN_FIELDS, "confirmed"} <= set(body):
        raise validation.unprocessable(f"The body takes exactly: {', '.join(PIN_FIELDS)}, confirmed and, for "
                                       "request_changes only, feedback.")
    validation.require_confirmed(body)
    out: dict[str, Any] = {name: validation.require_clean_str(body, name, required=True)
                           for name in ("repo", "card_id", "request_key")}
    out["workstream"] = validation.validate_workstream_slug(body["workstream"])
    if type(body["expected_run_id"]) is not int or body["expected_run_id"] < 1:
        raise validation.unprocessable("expected_run_id must be a positive integer (the reviewed Define run).")
    digest = body["spec_digest"]
    if not isinstance(digest, str) or not _plan_review.DIGEST_RE.match(digest):
        raise validation.unprocessable("spec_digest must be the lowercase SHA-256 the review served.")
    if not isinstance(body["choice"], str) or body["choice"] not in _plan_review.CHOICES:
        raise validation.unprocessable(f"choice must be one of {', '.join(_plan_review.CHOICES)}.")
    return {**out, "expected_run_id": body["expected_run_id"], "spec_digest": digest, "choice": body["choice"],
            "feedback": _feedback(body)}


def _pending(exc: Any) -> HTTPException:
    detail = {"code": "revision_pending", "decision_id": exc.decision_id,
              "message": validation.scrub_public(str(exc))}
    body = bootstrap.schemas.PlanRevisionPendingV2.model_validate({"detail": detail})
    return HTTPException(status_code=503, detail=body.model_dump(mode="json")["detail"])


def plan_decision(payload: Any, error: Error) -> dict[str, Any]:
    """`POST /plan-decision`: the worker refusal first (``403``), the strict body (``422``), then the one decision.
    ``201`` body: ``{ok, choice, workstream, spec_digest, decision_id, revision_card_id, message}``; ``404`` unknown
    Repository or Workstream, ``409`` stale or settled, ``503`` an unreadable store or ``revision_pending`` (the
    recorded ``request_changes`` whose Define revision is not delivered yet: retry the identical submission)."""
    refuse_worker(error)
    args = plan_decision_request(validation.require_json_object(payload))
    validation.registered_repos()  # 503 when repos.json is unreadable, never a "not registered" refusal
    try:
        return dict(_plan_decision.record_plan_decision(args))
    except PermissionError:
        raise error(403, "forbidden", _plan_gate.OWNER_ONLY) from None
    except LookupError as exc:
        raise error(404, "not_found", str(exc)) from None
    except _plan_decision.PlanDecisionConflict as exc:
        raise error(409, "conflict", str(exc)) from None
    except _store_kanban.CardCreationRefused as exc:  # a paused Workstream takes no revision: nothing was recorded
        raise error(409, "conflict", str(exc)) from None
    except _plan_decision.RevisionPending as exc:
        raise _pending(exc) from None
    except (_plan_gate.PlanStoreUnavailable, _store_kanban.StateUnknown, sqlite3.Error, OSError):
        raise error(503, "store_unavailable", STORE_DOWN) from None
    except ValueError as exc:
        raise error(422, "invalid_request", str(exc)) from None
