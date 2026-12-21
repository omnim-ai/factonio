"""`POST /v2/inbox/{item_id}/rejection`: the owner's dismissal / undo of one exact rejected round (#639). Thin shell:
it refuses a worker first, validates the strict body, gathers the fresh served item and records the transition through
`trail.rejection_dismissal`, which under the Trail write lock rechecks the round's version and re-reads the fresh item
to confirm it still serves this exact action. Refusals write nothing and raise ``error(status, code, message)`` with a
fixed, path-free message."""

from __future__ import annotations

import importlib
import json
import math
import sqlite3
from typing import Any, Awaitable, Callable, Mapping, Optional

from fastapi import Depends, Request

from . import bootstrap, v2_writes, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_actions = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.actions")
_inbox = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.inbox")
_dismissal = importlib.import_module(f"{bootstrap.PKG_NAME}.trail.rejection_dismissal")
_validators = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.validators")

Error = Callable[[int, str, str], Exception]
Read = Callable[[], tuple[list[dict[str, Any]], frozenset[str]]]  # (served inbox items, ids of unverified ones)
OWNER_ONLY = ("Dismissing or restoring a rejected round is owner-only: it cannot be done from a Factonio worker; the "
              "owner uses the Factonio dashboard.")
KINDS: dict[str, str] = {"review_rejection": "countersign", "specialist_rejection": "countersign_specialists"}
STALE = "This rejection changed since it was read, or this action is no longer offered: refresh and decide again."
NOT_OFFERED = ("This item offers no dismissal: a retry outranks it, or its exact round cannot be identified. Decide "
               "with its other actions.")
NO_QUERY = "This request takes no query parameter."
MALFORMED = "Request body must be one strict UTF-8 JSON object: no repeated member and no NaN or Infinity."
STORE_DOWN = "trail.db is unavailable: the decision was not recorded."
UNVERIFIED = ("This rejection's governing reviews could not be read, so its exact round cannot be confirmed: the "
              "decision was not recorded. Try again.")
VERSION_MAX = 64


class _Unverified(Exception):
    """The fresh read could not establish the item's governing state (`inbox.unverified_items`): never ineligible."""


def refuse_worker(error: Error) -> None:
    """``403 forbidden`` in a worker context (Kanban, profile or ancestor signals); writes nothing."""
    if _config.in_worker_context():
        raise error(403, "forbidden", OWNER_ONLY)


def route_options(error: Error) -> dict[str, Any]:
    """The route's FastAPI options: ``201``, its documented responses and, as dependencies run before the body is
    read, the worker refusal then a ``422`` for any query parameter at all (``profile`` included)."""
    def no_query(request: Request) -> None:
        if request.url.query:
            raise error(422, "invalid_request", NO_QUERY)

    errors = {code: {"model": bootstrap.schemas.V2Error} for code in (403, 404, 409, 422, 503)}
    return {"status_code": 201, "responses": {201: {"model": bootstrap.schemas.RejectionDecisionResponseV2}, **errors},
            "dependencies": [Depends(lambda: refuse_worker(error)), Depends(no_query)]}


def _finite(text: str) -> float:
    if not math.isfinite(value := float(text)):
        raise ValueError("non-finite number")
    return value


def _constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def json_body(error: Error) -> Callable[[Request], Awaitable[Any]]:
    """The route's strict body decoder (it runs after the `route_options` dependencies, so a worker is refused
    first): ``None`` when empty, the raw bytes when not declared JSON (then refused as not an object), else the JSON
    value; a repeated object member, ``NaN`` / ``Infinity`` (or a number overflowing to it), malformed JSON or invalid
    UTF-8 is ``422 invalid_request``, never silently resolved before the exact-pin checks."""
    async def strict_json_body(request: Request) -> Any:
        raw = await request.body()
        if not raw or not v2_writes.is_json_media_type(request.headers.get("content-type")):
            return raw or None
        try:
            return json.loads(raw.decode("utf-8"), object_pairs_hook=_validators.no_duplicate_keys,
                              parse_constant=_constant, parse_float=_finite)
        except (ValueError, RecursionError):
            raise error(422, "invalid_request", MALFORMED) from None

    return strict_json_body


def request(item_id: str, payload: Any) -> dict[str, Any]:
    """The strictly validated body: exactly the served pins (``workstream``, ``round_key``, ``operation``,
    ``version``) and ``confirmed: true`` (``HTTPException`` 422 on anything else; nothing is coerced)."""
    if not _inbox.is_item_id(item_id):
        raise validation.unprocessable("item_id must be an inbox item id returned by GET /v2/inbox.")
    body, workstream = validation.require_confirmed_workstream_body(payload, _actions.REJECTION_BODY)
    out = {"workstream": workstream}
    for name in ("round_key", "operation", "version"):
        out[name] = str(validation.require_clean_str(body, name, required=True, max_len=VERSION_MAX))
    if not _dismissal.ROUND_KEY_RE.fullmatch(out["round_key"]):
        raise validation.unprocessable("round_key must be the served round key.")
    if out["operation"] not in _actions.REJECTION_OPERATIONS:
        raise validation.unprocessable(f"operation must be one of {', '.join(_actions.REJECTION_OPERATIONS)}.")
    return out


def _served(item: Mapping[str, Any], args: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The item's countersign (the exact round's evidence) while it serves the requested dismiss / undo enabled with
    exactly these pins, else ``None``."""
    kind = _actions.REJECTION_OPERATIONS[args["operation"]]
    pins = {k: args[k] for k in ("workstream", "round_key", "operation", "version")}
    if item.get("kind") not in KINDS or not any(
            a["kind"] == kind and a["enabled"] and a["pins"] == pins for a in item.get("actions") or ()):
        return None
    return next((a for a in item["actions"] if a["kind"] == KINDS[item["kind"]]), None)


def served(read: Any, inbox: Mapping[str, Any]) -> tuple[list[dict[str, Any]], frozenset[str]]:
    """`Read`'s result from one global inbox read (``plugin_api._inbox_read``): its items and the ids of those whose
    governing state is unreadable (`inbox.unverified_items`)."""
    return inbox["items"], _inbox.unverified_items(read.views)


def _item(load: Read, item_id: str) -> Optional[dict[str, Any]]:
    """The fresh served item ``item_id`` (``None``: absent); `_Unverified` when its governing state is unreadable."""
    items, unverified = load()
    if item_id in unverified:
        raise _Unverified
    return next((i for i in items if i.get("id") == item_id), None)


def decide(item_id: str, payload: Any, load: Read, error: Error) -> dict[str, Any]:
    """The worker refusal (403), the strict body (422), the fresh item (404 absent, 503 when its governing state is
    unreadable, 409 when it no longer serves this exact action, `NOT_OFFERED` when it serves no dismiss / undo at
    all), then the one guarded write (409 stale, 503 store or governing state unavailable): ``{ok, decision_id,
    dismissed}``. The row records the Unit and the rejected Change's Repository (its countersign's registered slug)."""
    refuse_worker(error)
    args = request(item_id, payload)
    try:
        item = _item(load, item_id)
    except _Unverified:
        raise error(503, "store_unavailable", UNVERIFIED) from None
    if item is None:
        raise error(404, "not_found", "No open inbox item has that id.")
    sign = _served(item, args)
    if sign is None:
        offered = any(a["kind"] in _actions.REJECTION_OPERATIONS.values() for a in item.get("actions") or ())
        raise error(409, "conflict", STALE if offered else NOT_OFFERED)
    unit = item.get("unit_key")
    evidence = {"kind": item["kind"], "item_id": item_id, "unit_key": unit, "unit": unit, **sign["pins"]}

    def still_current() -> bool:  # under the write lock: a retry or replacement committed since the read conflicts
        fresh = _item(load, item_id)
        return fresh is not None and fresh.get("kind") == item["kind"] and _served(fresh, args) == sign

    try:
        row = _dismissal.record_transition(args["operation"], workstream=args["workstream"],
                                           repo_slug=sign["pins"].get("repo"), round_key=args["round_key"],
                                           version=args["version"], evidence=evidence, still_current=still_current)
    except _dismissal.DismissalConflict:
        raise error(409, "conflict", STALE) from None
    except _Unverified:
        raise error(503, "store_unavailable", UNVERIFIED) from None
    except (sqlite3.Error, OSError):
        raise error(503, "store_unavailable", STORE_DOWN) from None
    return {"ok": True, "decision_id": str(row["id"]), "dismissed": args["operation"] == "dismiss"}
