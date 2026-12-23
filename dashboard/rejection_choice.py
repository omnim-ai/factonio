"""`POST /v2/inbox/{item_id}/rejection`: the owner's dismissal of one rejected review round, or its undo (Thin Shell).

The caller is refused (``403``) before the body or the item is read, by the same Dashboard caller rules as the
decision-host probe (`dashboard.decision_host`). What may be chosen, on which exact terms, is decided by
`projections.rejection_dismissal`; this module validates the request, reads the current Inbox under the Trail write
lock and maps refusals to the `/v2` envelope. A refusal appends nothing.
"""

from __future__ import annotations

import importlib
import sqlite3
from typing import Any, Callable, Mapping

from fastapi import Request

from . import bootstrap, decision_host, validation

_inbox = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.inbox")
_dismissal = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.rejection_dismissal")
_store = importlib.import_module(f"{bootstrap.PKG_NAME}.trail.rejection_dismissals")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_validators = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.validators")

FIELDS = ("workstream", "choice", "version", "intent", "confirmed", "idempotency_key")
Error = Callable[[int, str, str], Exception]
Views = Callable[[], Any]  # every current Workstream view, read afresh on each call
_UNCHECKED = ("Factonio's stores are unavailable, so this choice could not be checked or recorded now; an earlier "
              "submission of it may already be recorded. Check the review again before choosing.")


def refuse_caller(request: Request, error: Error) -> None:
    """The ``403`` before any body or item read; only the signed-in Dashboard page is an owner surface here."""
    decision_host.refuse_caller(request, {}, error)


def _request(payload: Any) -> dict[str, Any]:
    """The strictly validated body (``HTTPException`` 422 on anything else; nothing is coerced or echoed)."""
    body = validation.require_json_object(payload)
    if set(body) != set(FIELDS):
        raise validation.unprocessable(f"The body takes exactly: {', '.join(FIELDS)}.")
    validation.require_confirmed(body)
    validation.validate_workstream_slug(body["workstream"])
    if not isinstance(body["choice"], str) or body["choice"] not in _dismissal.DECISIONS:
        raise validation.unprocessable("choice must be dismiss or undo.")
    if not all(_dismissal.is_binding(body[name]) for name in ("version", "intent")):
        raise validation.unprocessable("version and intent must be the served values.")
    try:
        _validators.validate_idempotency_key(body["idempotency_key"])
    except ValueError as exc:
        raise validation.unprocessable(str(exc)) from None
    return body


def _current(item_id: str, body: Mapping[str, Any], views: Any, error: Error) -> dict[str, Any]:
    """The ``{repo_slug, evidence}`` this confirmation records, from the Inbox as it stands now."""
    fact = _inbox.rejection_of(views, item_id)
    if fact is None:
        raise error(404, "not_found", "No open inbox item has that id.")
    if not fact or not _dismissal.matches(item_id, fact, body):
        raise error(409, "stale_snapshot", "This round changed since it was reviewed. Open the current review from Inbox.")
    return {"repo_slug": fact["target"]["repo"], "evidence": _dismissal.evidence_of(item_id, fact)}


def choose(item_id: str, payload: Any, load_views: Views, unreadable: type[Exception], error: Error
           ) -> tuple[int, dict[str, Any]]:
    """``(201 | 200 replay, {ok, decision_id, choice, replayed})``; ``load_views`` raises ``unreadable`` when a store
    cannot be read."""
    if not _inbox.is_item_id(item_id):
        raise error(422, "invalid_request", "item_id must be an inbox item id returned by GET /v2/inbox.")
    body = _request(payload)
    pins = {name: body[name] for name in ("workstream", "choice", "version", "intent")}
    try:
        load_views()  # warms the views, so the read under the Trail write lock is short
        row, replayed = _store.record(
            body["choice"], body["workstream"], request={"item_id": item_id, **pins},
            current=lambda: _current(item_id, pins, load_views(), error), idempotency_key=body["idempotency_key"])
    except _trail.IdempotencyConflictError:
        raise error(409, "conflict", "idempotency_key was already used for a different request.") from None
    except (unreadable, sqlite3.Error, OSError):
        raise error(503, "store_unavailable", _UNCHECKED) from None
    return (200 if replayed else 201), {"ok": True, "decision_id": str(row["id"]), "choice": body["choice"],
                                        "replayed": replayed}
