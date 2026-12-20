"""`/v2/decision-host/*` route bodies: the disposable owner-decision probe over HTTP (Thin Shell).

The host authenticates every plugin route. Here the caller is refused (``403``) before the body or the probe is
read when the serving process or the request carries worker, agent or automation markers, or the request carries no
explicit owner intent (`INTENT_HEADER`: the served binding digest of exactly one choice on these terms). Domain rules
live in `runtime.decision_host`; this module only gathers request facts and maps refusals to the `/v2` envelope.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable

from fastapi import Request
from fastapi.responses import HTMLResponse

from . import bootstrap, decision_host_sheet

_dh = importlib.import_module(f"{bootstrap.PKG_NAME}.runtime.decision_host")
_core = importlib.import_module(f"{bootstrap.PKG_NAME}.verification.decision_host")

SURFACE_HEADER = "x-factonio-surface"
INTENT_HEADER = "x-factonio-owner-intent"
CHOICE_FIELDS = frozenset({"version", "choice", "inputs", "idempotency_key"})
Error = Callable[[int, str, str], Exception]


def _surface(request: Request) -> str:
    """The requested surface (``dashboard`` when absent): it only selects which support row and intent apply."""
    return (request.headers.get(SURFACE_HEADER) or "dashboard").strip().lower()


def caller(request: Request) -> Any:
    return _dh.http_caller(_surface(request), user_agent=request.headers.get("user-agent"),
                           fetch_site=request.headers.get("sec-fetch-site"))


def refuse_caller(request: Request, error: Error) -> None:
    """The ``403`` before any body or probe read: a refused caller, or no explicit owner intent."""
    verdict = _core.caller_verdict(caller(request), _dh.support())
    if not verdict.allowed:
        raise error(403, "forbidden", verdict.reason)
    if not (request.headers.get(INTENT_HEADER) or "").strip():
        raise error(403, "forbidden", "The owner's explicit choice for these exact terms is missing.")


def _domain(error: Error, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return call()
    except _dh.DecisionRefused as exc:
        raise error(exc.status, exc.code, exc.message) from None


def view(probe_id: str, request: Request, error: Error) -> dict[str, Any]:
    """`GET /v2/decision-host/probes/{probe_id}` ``{request}``."""
    return {"request": _domain(error, lambda: _dh.probe_view(probe_id, _surface(request)))}


def sheet(request: Request, error: Error) -> HTMLResponse:
    """``?format=sheet``: the static phone review page (`decision_host_sheet`); any other format is a ``422``."""
    if request.query_params.get("format") != "sheet":
        raise error(422, "invalid_request", "format must be sheet.")
    return HTMLResponse(decision_host_sheet.SHEET_HTML, headers=decision_host_sheet.SHEET_HEADERS)


def _choice_body(payload: Any, error: Error) -> dict[str, Any]:
    """Exactly one JSON object with exactly `CHOICE_FIELDS` and empty ``inputs``; nothing is coerced."""
    if not isinstance(payload, dict) or set(payload) != CHOICE_FIELDS:
        raise error(422, "invalid_request", "Send exactly version, choice, inputs and idempotency_key.")
    if payload["inputs"] != {} or not isinstance(payload["inputs"], dict) or not isinstance(payload["choice"], str):
        raise error(422, "invalid_request", "This choice takes no inputs; choice must be a served choice id.")
    return payload


def choose(probe_id: str, request: Request, payload: Any, error: Error) -> tuple[int, dict[str, Any]]:
    """`POST /v2/decision-host/probes/{probe_id}/choices`: ``(201 | 200 replay, {request, receipt, replayed})``."""
    body = _choice_body(payload, error)
    presented = (request.headers.get(INTENT_HEADER) or "").strip()
    result = _domain(error, lambda: _dh.decide(
        probe_id, caller(request), choice=body["choice"], version=body["version"],
        idempotency_key=body["idempotency_key"], confirm=lambda terms: _core.intent_verdict(presented, terms)))
    return (200 if result["replayed"] else 201), result
