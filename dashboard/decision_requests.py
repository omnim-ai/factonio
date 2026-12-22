"""`/v2/decision-requests/*` route bodies and the inbox's decision-request read (Thin Shell).

Domain rules live in `runtime.decision_requests` and `verification.decision_requests`; this module gathers one coherent
`Reading` (the governing records and the ledger, unchanged while both were read), the request's standing
(`runtime.decision_host.request_access`) and maps refusals to the `/v2` error envelope.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable, Mapping, Optional

from fastapi import Request

from . import bootstrap

_dr = importlib.import_module(f"{bootstrap.PKG_NAME}.runtime.decision_requests")
_dh = importlib.import_module(f"{bootstrap.PKG_NAME}.runtime.decision_host")
_records = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.decision_records")
_watermark = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.watermark")

Error = Callable[[int, str, str], Exception]
LoadScope = Callable[..., Any]  # `workstreams.load_scope`
READ_ATTEMPTS = 3
_INCONSISTENT = "Decision requests changed while they were read; try again."


def ledger() -> tuple[str, list[Any]]:
    """``(watermark, states)`` of the whole ledger; `watermark.StoreUnavailableError` when it is unreadable (the
    inbox is then ``503`` and ``/status`` reports no attention, never a false zero)."""
    try:
        return _dr.ledger()
    except _dr.RequestRefused as exc:
        raise _watermark.StoreUnavailableError(exc.message) from None


def read_inputs(load_scope: LoadScope, focus_session: Optional[str] = None) -> tuple[Any, str, list[Any]]:
    """``(reading, ledger watermark, states)`` where neither the ledger nor a governing record moved while they were read,
    so both describe one state; redone up to `READ_ATTEMPTS` times, then unavailable. An empty ledger has no request
    that a moved record could contradict."""
    version, states = ledger()
    for _ in range(READ_ATTEMPTS):
        reading = _records.read_live(load_scope, focus_session)
        after, states = ledger()
        if not states or (after == version and _records.read_mark() == reading.mark):
            return reading, after, states
        version = after
    raise _watermark.StoreUnavailableError(_INCONSISTENT)


def snapshot(reading: Any, version: str, states: list[Any], live: Mapping[str, Any]) -> Any:
    return _dr.Snapshot(version, states, live, reading.mark)


def _current(load_scope: LoadScope) -> Any:
    reading, version, states = read_inputs(load_scope)
    return snapshot(reading, version, states, reading.live())


def _live(load_scope: LoadScope) -> Callable[[], Mapping[str, Any]]:
    """Reads the governing records alone, for a claim that reads the ledger inside its own transaction."""
    def read_records() -> Mapping[str, Any]:
        try:
            live: Mapping[str, Any] = _records.read_live(load_scope).live()
            return live
        except _watermark.StoreUnavailableError:
            raise _dr.RequestRefused("store_unavailable", _dr.UNAVAILABLE) from None
    return read_records


def _domain(error: Error, call: Callable[[], Any]) -> Any:
    try:
        return call()
    except _dr.RequestRefused as exc:
        raise error(exc.status, exc.code, exc.message) from None


def access(request: Request) -> Any:
    return _dh.request_access(request, user_agent=request.headers.get("user-agent"),
                              fetch_site=request.headers.get("sec-fetch-site"))


def refuse_unproven(request: Request, error: Error) -> None:
    """The ``403`` before any body or target is read."""
    standing = access(request)
    _domain(error, lambda: _dr.refuse_unproven(standing.caller, _dh.support(), standing.proof))


def read(request_id: str, request: Request, load_scope: LoadScope, error: Error) -> dict[str, Any]:
    """`GET /v2/decision-requests/{id}`: ``{request}`` as the current records govern it. Read-only."""
    return {"request": _domain(error, lambda: _dr.read_request(
        request_id, _current(load_scope), access(request).unready))}


def item_detail(load: Callable[[Callable[[], Any]], Optional[dict[str, Any]]], inbox: Callable[[], Any],
                request: Request, error: Error) -> Optional[dict[str, Any]]:
    """The `GET /v2/inbox/{item_id}` body (``load`` over one item loader) plus its item's decision ``request`` in full,
    built from the very snapshot ``inbox`` (``(items, snapshot)``) the served item came from and served only while the
    ledger and those records still stand there; otherwise the whole read is redone, then unavailable."""
    unready = access(request).unready

    def attempt() -> tuple[bool, Optional[dict[str, Any]]]:
        taken: list[Any] = []

        def items() -> Any:
            served, seen = inbox()
            taken[:] = [seen]
            return served

        body = load(items)
        summary = (body or {}).get("item", {}).get("request")
        if body is None or summary is None:
            return True, body
        full = _domain(error, lambda: _dr.read_request(summary["id"], taken[0], unready))
        still = ledger()[0] == taken[0].version and _records.read_mark() == taken[0].mark
        return still, {**body, "request": full}

    for _ in range(READ_ATTEMPTS):
        coherent, body = attempt()
        if coherent:
            return body
    raise _watermark.StoreUnavailableError(_INCONSISTENT)


def choose(request_id: str, request: Request, payload: Any, load_scope: LoadScope,
           error: Error) -> tuple[int, dict[str, Any]]:
    """`POST /v2/decision-requests/{id}/choices`: ``(201 | 200 replay, {request, receipt, replayed})``. The body is
    exactly ``{version, choice, inputs, idempotency_key}``; the host's confirmation never travels in it."""
    standing = access(request)
    result, status = _domain(error, lambda: _dr.submit_choice(
        request_id, payload, standing.caller, _dh.support(), principal=standing.principal, proof=standing.proof,
        governing=_live(load_scope)))
    return status, result
