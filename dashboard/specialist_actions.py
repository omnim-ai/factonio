"""`POST /specialists/rerun` (Thin Shell; the route is declared in `dashboard/plugin_api.py`): the owner's one fresh attempt
of one specialist reviewer, from the served ``rerun_specialist`` action.

The body is exactly the served pins, the reason, ``confirmed: true`` and an idempotency key. `orchestrator.rerun_specialist`
is the one admission, shared with the CLI and the tool: it proves every pin again, live, and charges the Retry. This module
validates the body, names the actor and maps each refusal to its status.
"""

from __future__ import annotations

import importlib
from typing import Any, NoReturn, Optional

from fastapi import HTTPException, Request
from pydantic import ValidationError

from . import bootstrap, validation
from .v2_envelope import as_v2_error, refusal_text

_PKG = bootstrap.PKG_NAME
_schemas = bootstrap.schemas
_config = importlib.import_module(f"{_PKG}.config.config")
_validators = importlib.import_module(f"{_PKG}.foundation.validators")
_vocabulary = importlib.import_module(f"{_PKG}.foundation.vocabulary")
_orchestrator = importlib.import_module(f"{_PKG}.orchestrator")
_rules = importlib.import_module(f"{_PKG}.verification.specialist_rerun")

UNKNOWN = "There is no such Repository or Workstream."
CHANGED = "What you reviewed changed; no rerun was started. Review it again."
UNPROVEN = "The forge could not prove the reviewed target; no rerun was started. Try again."
UNCONFIRMED = ("Factonio's stores could not be read or written, so this rerun could not be confirmed. Repeat the same "
               "request with the same idempotency key.")
# The request fields of the shared admission; the other pins are what the owner confirmed of the round.
_REQUEST = ("repo", "workstream", "unit", "change_id", "reviewer_id", "round_id", "expected_attempt")


def _error(status: int, code: str, message: str, **wait: Any) -> HTTPException:
    body = _schemas.SpecialistRerunError.model_validate(
        {"detail": {"code": code, "message": validation.scrub_public(message), **wait}})
    return HTTPException(status_code=status, detail=body.model_dump(mode="json", exclude_unset=True)["detail"])


def refuse_worker() -> None:
    """The ``403`` of the route, before its body or any store is read."""
    if _config.in_worker_context():
        raise _error(403, "forbidden", _vocabulary.RERUN_OWNER_ONLY_ERROR)


def _body(payload: Any) -> dict[str, Any]:
    """The strictly validated body with its reason trimmed; ``422`` names fields, never values, and coerces nothing."""
    body = dict(validation.require_json_object(payload))
    if isinstance(body.get("why"), str):
        body["why"] = body["why"].strip()
    try:
        _schemas.SpecialistRerunRequest.model_validate(body)
    except ValidationError as exc:
        fields = _schemas.SpecialistRerunRequest.model_fields
        known = dict.fromkeys(str(e["loc"][0]) for e in exc.errors() if e["loc"] and e["loc"][0] in fields)
        raise validation.unprocessable("The body takes exactly the served action's pins, why, confirmed: true and "
                                       f"idempotency_key.{' Check: ' + ', '.join(known) + '.' if known else ''}") from None
    validation.require_confirmed(body)  # the wire model's ``Literal[True]`` also equals the number 1
    validation.require_clean_str(body, "why", max_len=_rules.MAX_RERUN_WHY_CHARS, multiline=True)
    if not _validators.is_full_sha(body["expected_head_sha"]):
        raise validation.unprocessable("expected_head_sha must be a full commit SHA.")
    return body


def _request(request: Request, payload: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(the admission's arguments, the round's pins the owner confirmed)``."""
    with as_v2_error():
        body = _body(payload)
        key = validation.human_decision_idempotency_key(request, body)
        if key is None:
            raise validation.unprocessable("idempotency_key is required, in the body or the Idempotency-Key header.")
        args = {**{k: body[k] for k in _REQUEST}, "why": body["why"], "idempotency_key": key}
        try:
            _rules.parse_request(args)
        except ValueError as exc:
            raise validation.unprocessable(refusal_text(exc, "A field of the request is not valid.")) from None
    return args, {"unit": body["unit"], "head_sha": body["expected_head_sha"], "base_branch": body["base_branch"],
                  "policy_revision": body["policy_revision"]}


def _limit(exc: Any) -> NoReturn:
    wait = exc.retry_limit
    raise _error(409, "conflict", refusal_text(exc, CHANGED), awaiting=wait["awaiting"],
                 assessment_task_id=wait["assessment_task_id"], retries_used=wait["retries_used"],
                 max_retries=wait["max_retries"], retry_decision_id=wait["decision_id"]) from None


def rerun(request: Request, payload: Any) -> tuple[int, dict[str, Any]]:
    """``(201, receipt)`` of a new attempt, ``(200, receipt)`` of a replayed request; every refusal starts and charges
    nothing. An unexpected failure is ``503`` unconfirmed: it never claims that nothing was recorded."""
    args, offered = _request(request, payload)
    receipt: Optional[dict[str, Any]] = None
    try:
        receipt = dict(_orchestrator.rerun_specialist(args, actor="human", offered=offered))
    except PermissionError:
        raise _error(403, "forbidden", _vocabulary.RERUN_OWNER_ONLY_ERROR) from None
    except _orchestrator.RerunTargetUnknown:
        raise _error(404, "not_found", UNKNOWN) from None
    except _orchestrator.ForgeUnproven as exc:
        raise _error(502, "forge_unavailable", refusal_text(exc, UNPROVEN)) from None
    except _orchestrator.RetryLimitReached as exc:
        _limit(exc)
    except ValueError as exc:
        raise _error(409, "conflict", refusal_text(exc, CHANGED)) from None
    except Exception:  # its own text can name host paths or stores
        raise _error(503, "store_unavailable", UNCONFIRMED) from None
    return 200 if receipt.get("replayed") else 201, receipt
