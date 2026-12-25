"""`/v2/decision-host/*` route bodies: the disposable owner-decision probe over HTTP (Thin Shell).

The host authenticates every plugin route. Here the caller is refused (``403``) before the body or the probe is read
when the serving process or the request carries worker, agent or automation markers. A choice must then carry the
served ``intent`` of exactly that choice on these terms (a binding, not a credential: a Desktop ``ctx.rest`` call
can send no custom header). Domain rules live in `runtime.decision_host`; this module only gathers request facts and
maps refusals to the `/v2` envelope.
"""

from __future__ import annotations

import importlib
import re
from typing import Any, Callable, Coroutine, Mapping

from fastapi import Request

from . import bootstrap

_dh = importlib.import_module(f"{bootstrap.PKG_NAME}.runtime.decision_host")
_core = importlib.import_module(f"{bootstrap.PKG_NAME}.verification.decision_host")
_validators = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.validators")

CHOICE_FIELDS = frozenset({"version", "choice", "inputs", "idempotency_key", "intent"})
DESKTOP_CHOICE_FIELDS = CHOICE_FIELDS | {"reservation_id"}
RESERVATION_FIELDS = frozenset({"version", "terms_digest", "attempt_id"})
_DIGEST_RE = re.compile(r"[0-9a-f]{64}")
Error = Callable[[int, str, str], Exception]
BodyReader = Callable[[Request], Coroutine[Any, Any, Any]]


def _surface(query: Mapping[str, str]) -> str:
    """The ``surface`` query parameter (``dashboard`` when absent): it only selects which support row and intent
    audience apply, never authority."""
    return query.get("surface", "dashboard")


def caller(request: Request, query: Mapping[str, str]) -> Any:
    return _dh.http_caller(_surface(query), user_agent=request.headers.get("user-agent"),
                           fetch_site=request.headers.get("sec-fetch-site"))


def refuse_caller(request: Request, query: Mapping[str, str], error: Error) -> None:
    """The ``403`` before any body or probe read."""
    verdict = _dh.submission(caller(request, query))
    if not verdict.allowed:
        raise error(403, "forbidden", verdict.reason)


def _domain(error: Error, call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return call()
    except _dh.DecisionRefused as exc:
        raise error(exc.status, exc.code, exc.message) from None


def view(probe_id: str, request: Request, query: Mapping[str, str], error: Error) -> dict[str, Any]:
    """`GET /v2/decision-host/probes/{probe_id}`: ``{request}``. The owner reviews it on the Dashboard's Factonio page
    (`dashboard/review.js`, ``/factonio?probe=<id>``), which reads and submits through the host SDK. A Desktop
    test offers its choices only for ``surface=desktop``, to a request that may reserve its attempt now."""
    surface = _surface(query)
    if surface not in _core.HTTP_SURFACES:  # an intent bound to any other audience could never be confirmed
        raise error(422, "invalid_request", "surface must be desktop or dashboard.")
    return {"request": _domain(error, lambda: _dh.probe_view(probe_id, surface, caller=caller(request, query)))}


def choice_reader(plain: BodyReader, unique: BodyReader) -> BodyReader:
    """The choice route's body dependency. For ``surface=desktop``, the only audience that can answer a Desktop test, a
    repeated field is a ``422`` here: once decoded it is lost. Ordinary choices keep the plain reader."""
    async def read(request: Request) -> Any:
        return await (unique if _surface(request.query_params) == "desktop" else plain)(request)
    return read


def _choice_body(payload: Any, error: Error) -> dict[str, Any]:
    """Exactly one JSON object with exactly `CHOICE_FIELDS` (a Desktop test's also names its reservation, which
    `decide` requires once it knows the target), empty ``inputs`` and string ``choice`` / ``intent``."""
    if not isinstance(payload, dict) or set(payload) not in (CHOICE_FIELDS, DESKTOP_CHOICE_FIELDS):
        raise error(422, "invalid_request", "Send exactly version, choice, inputs, idempotency_key and intent (and "
                                            "reservation_id for a Desktop test).")
    if payload["inputs"] != {} or not isinstance(payload["inputs"], dict) or not isinstance(payload["choice"], str):
        raise error(422, "invalid_request", "This choice takes no inputs; choice must be a served choice id.")
    if not isinstance(payload["intent"], str) or not payload["intent"]:
        raise error(422, "invalid_request", "intent must be the served intent of the chosen choice.")
    if "reservation_id" in payload:
        try:
            _validators.validate_decision_id(payload["reservation_id"], "reservation_id")
        except ValueError as exc:
            raise error(422, "invalid_request", str(exc)) from None
    return payload


def reserve(probe_id: str, request: Request, query: Mapping[str, str], payload: Any, error: Error) -> dict[str, Any]:
    """`POST /v2/decision-host/probes/{probe_id}/reservations`: ``{request, attempt_id, reservation_id}``."""
    if not isinstance(payload, dict) or set(payload) != RESERVATION_FIELDS:
        raise error(422, "invalid_request", "Send exactly version, terms_digest and attempt_id.")
    version, digest = payload["version"], payload["terms_digest"]
    if not isinstance(version, str) or not isinstance(digest, str) or _DIGEST_RE.fullmatch(digest) is None:
        raise error(422, "invalid_request", "version and terms_digest must be the reviewed ones.")
    return _domain(error, lambda: _dh.reserve(probe_id, caller(request, query), version=version, digest=digest,
                                              attempt_id=payload["attempt_id"]))


def choose(probe_id: str, request: Request, query: Mapping[str, str], payload: Any,
           error: Error) -> tuple[int, dict[str, Any]]:
    """`POST /v2/decision-host/probes/{probe_id}/choices`: ``(201 | 200 replay, {request, receipt, replayed})``."""
    body = _choice_body(payload, error)
    result = _domain(error, lambda: _dh.decide(
        probe_id, caller(request, query), choice=body["choice"], version=body["version"],
        idempotency_key=body["idempotency_key"], reservation_id=body.get("reservation_id"), confirm=lambda terms: _core.intent_verdict(body["intent"], terms)))
    return (200 if result["replayed"] else 201), result
