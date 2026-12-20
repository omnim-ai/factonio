"""`/v2/decision-host/*` route bodies: the disposable owner-decision probe over HTTP (Thin Shell).

The host authenticates every plugin route. Here the caller is refused (``403``) before the body or the probe is read
when the serving process or the request carries worker, agent or automation markers. A choice must then carry the
served ``intent`` of exactly that choice on these terms (a binding, not a credential: a Desktop ``ctx.rest`` call
can send no custom header). Domain rules live in `runtime.decision_host`; this module only gathers request facts and
maps refusals to the `/v2` envelope.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable, Mapping

from fastapi import Request
from fastapi.responses import HTMLResponse

from . import bootstrap, decision_host_sheet

_dh = importlib.import_module(f"{bootstrap.PKG_NAME}.runtime.decision_host")
_core = importlib.import_module(f"{bootstrap.PKG_NAME}.verification.decision_host")

CHOICE_FIELDS = frozenset({"version", "choice", "inputs", "idempotency_key", "intent"})
Error = Callable[[int, str, str], Exception]


def _surface(query: Mapping[str, str]) -> str:
    """The ``surface`` query parameter (``dashboard`` when absent): it only selects which support row and intent
    audience apply, never authority."""
    return query.get("surface", "dashboard")


def caller(request: Request, query: Mapping[str, str]) -> Any:
    return _dh.http_caller(_surface(query), user_agent=request.headers.get("user-agent"),
                           fetch_site=request.headers.get("sec-fetch-site"))


def refuse_caller(request: Request, query: Mapping[str, str], error: Error) -> None:
    """The ``403`` before any body or probe read."""
    verdict = _core.caller_verdict(caller(request, query), _dh.support())
    if not verdict.allowed:
        raise error(403, "forbidden", verdict.reason)


def _domain(error: Error, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return call()
    except _dh.DecisionRefused as exc:
        raise error(exc.status, exc.code, exc.message) from None


def view(probe_id: str, query: Mapping[str, str], error: Error) -> Any:
    """`GET /v2/decision-host/probes/{probe_id}`: ``{request}``, or with ``format=sheet`` the static phone review page
    (`decision_host_sheet`; any other format is a ``422``)."""
    if "format" not in query:
        surface = _surface(query)
        if surface not in _core.HTTP_SURFACES:  # an intent bound to any other audience could never be confirmed
            raise error(422, "invalid_request", "surface must be desktop, dashboard or mobile.")
        return {"request": _domain(error, lambda: _dh.probe_view(probe_id, surface))}
    if query["format"] != "sheet":
        raise error(422, "invalid_request", "format must be sheet.")
    return HTMLResponse(decision_host_sheet.SHEET_HTML, headers=decision_host_sheet.SHEET_HEADERS)


def _choice_body(payload: Any, error: Error) -> dict[str, Any]:
    """Exactly one JSON object with exactly `CHOICE_FIELDS`, empty ``inputs`` and string ``choice`` / ``intent``."""
    if not isinstance(payload, dict) or set(payload) != CHOICE_FIELDS:
        raise error(422, "invalid_request", "Send exactly version, choice, inputs, idempotency_key and intent.")
    if payload["inputs"] != {} or not isinstance(payload["inputs"], dict) or not isinstance(payload["choice"], str):
        raise error(422, "invalid_request", "This choice takes no inputs; choice must be a served choice id.")
    if not isinstance(payload["intent"], str) or not payload["intent"]:
        raise error(422, "invalid_request", "intent must be the served intent of the chosen choice.")
    return payload


def choose(probe_id: str, request: Request, query: Mapping[str, str], payload: Any,
           error: Error) -> tuple[int, dict[str, Any]]:
    """`POST /v2/decision-host/probes/{probe_id}/choices`: ``(201 | 200 replay, {request, receipt, replayed})``."""
    body = _choice_body(payload, error)
    result = _domain(error, lambda: _dh.decide(
        probe_id, caller(request, query), choice=body["choice"], version=body["version"],
        idempotency_key=body["idempotency_key"], confirm=lambda terms: _core.intent_verdict(body["intent"], terms)))
    return (200 if result["replayed"] else 201), result
