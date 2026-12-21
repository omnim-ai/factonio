"""`/v2/decision-requests/*` route bodies and the inbox's decision-request read (Thin Shell).

Domain rules live in `runtime.decision_requests` and `verification.decision_requests`; this module only gathers the
caller (`decision_host.caller`, already refused with ``403`` before any body or target is read when it carries
worker, agent or automation markers), the live global inbox items that govern a request (`projections.inbox
.governing`) and maps refusals to the `/v2` error envelope.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable, Mapping, Optional, Sequence

from fastapi import Request

from . import bootstrap, decision_host

_dr = importlib.import_module(f"{bootstrap.PKG_NAME}.runtime.decision_requests")
_dh = importlib.import_module(f"{bootstrap.PKG_NAME}.runtime.decision_host")
_inbox = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.inbox")
_watermark = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.watermark")
_core = importlib.import_module(f"{bootstrap.PKG_NAME}.verification.decision_host")

Error = Callable[[int, str, str], Exception]
Items = Callable[[], Sequence[Mapping[str, Any]]]


def ledger() -> tuple[str, list[Any]]:
    """``(watermark, states)`` of the whole ledger for the inbox; `watermark.StoreUnavailableError` when it is
    unreadable (the inbox is then ``503`` and ``/status`` reports no attention, never a false zero)."""
    try:
        return _dr.ledger()
    except _dr.RequestRefused as exc:
        raise _watermark.StoreUnavailableError(exc.message) from None


def _live(load_items: Items) -> Callable[[], Any]:
    def read() -> Any:
        try:
            return _inbox.governing(load_items())
        except _watermark.StoreUnavailableError:
            raise _dr.RequestRefused("store_unavailable", _dr.UNAVAILABLE) from None
    return read


def _domain(error: Error, call: Callable[[], Any]) -> Any:
    try:
        return call()
    except _dr.RequestRefused as exc:
        raise error(exc.status, exc.code, exc.message) from None


def _surface(query: Mapping[str, str], error: Error) -> str:
    surface = query.get("surface", "dashboard")
    if surface not in _core.HTTP_SURFACES:  # an intent bound to any other audience could never be confirmed
        raise error(422, "invalid_request", "surface must be desktop or dashboard.")
    return surface


def read(request_id: str, query: Mapping[str, str], load_items: Items, error: Error) -> dict[str, Any]:
    """`GET /v2/decision-requests/{id}`: ``{request}`` as the live inbox governs it, with the served intents of
    ``?surface=`` (``dashboard`` default). Read-only."""
    surface = _surface(query, error)
    return _domain(error, lambda: _dr.read_request(request_id, _live(load_items), surface))


def item_detail(body: Optional[dict[str, Any]], load_items: Items, error: Error) -> Optional[dict[str, Any]]:
    """The `GET /v2/inbox/{item_id}` ``body`` plus its item's decision ``request`` in full (no intents: a surface
    reads them from `read`)."""
    summary = (body or {}).get("item", {}).get("request")
    if body is None or summary is None:
        return body
    found = _domain(error, lambda: _dr.read_request(summary["id"], _live(load_items)))
    return {**body, "request": found["request"]}


def prepare(request_id: str, request: Request, query: Mapping[str, str], payload: Any, load_items: Items,
            error: Error) -> dict[str, Any]:
    """`POST /v2/decision-requests/{id}/intents`: the binding intent of one choice with its final inputs."""
    _surface(query, error)
    caller = decision_host.caller(request, query)
    return _domain(error, lambda: _dr.prepare_intent(
        request_id, payload, caller, _dh.support(), _live(load_items)))


def choose(request_id: str, request: Request, query: Mapping[str, str], payload: Any, load_items: Items,
           error: Error) -> tuple[int, dict[str, Any]]:
    """`POST /v2/decision-requests/{id}/choices`: ``(201 | 200 replay, {request, receipt, replayed})``. The body is
    exactly ``{version, choice, inputs, idempotency_key, intent}``."""
    _surface(query, error)
    if not isinstance(payload, dict) or not isinstance(payload.get("intent"), str):
        raise error(422, "invalid_request", "Send one JSON object with version, choice, inputs, idempotency_key and "
                                            "the intent of that choice.")
    body = {k: v for k, v in payload.items() if k != "intent"}
    caller = decision_host.caller(request, query)
    result, status = _domain(error, lambda: _dr.submit_choice(
        request_id, body, caller, _dh.support(), intent=payload["intent"], governing=_live(load_items)))
    return status, result
