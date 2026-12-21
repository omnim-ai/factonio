"""The `/v2` HTTP envelope shared by the dashboard routes (Thin Shell): strict query parameters, the error envelope,
public (scrubbed, re-validated) bodies and the OpenAPI error responses."""

from __future__ import annotations

import contextlib
from typing import Any, Iterator, Optional

from fastapi import HTTPException, Request

from . import bootstrap, validation

_schemas = bootstrap.schemas
IGNORED_PARAMS = ("profile",)


def error(status: int, code: str, message: str, headers: Optional[dict[str, str]] = None) -> HTTPException:
    """The `/v2` error envelope ``{"detail": {"code", "message"}}`` (validated through `schemas.V2Error`)."""
    body = _schemas.V2Error.model_validate({"detail": {"code": code, "message": validation.scrub_public(message)}})
    return HTTPException(status_code=status, detail=body.model_dump(mode="json")["detail"], headers=headers)


def query(request: Request, allowed: tuple[str, ...]) -> dict[str, str]:
    """The single-valued ``allowed`` query parameters; any other (or repeated) parameter is a ``422``. Raw names and
    values are never echoed back."""
    params = request.query_params
    known = (*allowed, *IGNORED_PARAMS)
    if any(key not in known for key in params.keys()):
        raise error(422, "invalid_request", f"Unknown query parameter; allowed: {', '.join(allowed) or 'none'}.")
    if any(len(params.getlist(key)) > 1 for key in params.keys()):
        raise error(422, "invalid_request", "Each query parameter may be sent at most once.")
    return {key: params[key] for key in params.keys() if key in allowed}


def public(model: Any, payload: Any) -> dict[str, Any]:
    """``payload`` validated through ``model``, barrier-scrubbed, then re-validated (a redaction never breaks shape)."""
    scrubbed = validation.scrub_public(model.model_validate(payload).model_dump(mode="json"))
    return dict(model.model_validate(scrubbed).model_dump(mode="json"))


ERROR_CODES = {403: "forbidden", 404: "not_found", 409: "conflict", 422: "invalid_request", 503: "store_unavailable"}


@contextlib.contextmanager
def as_v2_error() -> Iterator[None]:
    """Re-raise a shared (v1) request validator's `HTTPException` in the `/v2` error envelope."""
    try:
        yield
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            raise
        status = exc.status_code if exc.status_code in ERROR_CODES else 422
        raise error(status, ERROR_CODES[status], str(exc.detail)) from None


def openapi(model: Any) -> dict[int | str, dict[str, Any]]:
    """OpenAPI ``responses`` of a `/v2` read: ``model`` on 200 and the `V2Error` envelope (documentation only: the
    route still validates its own body through `public`)."""
    return {200: {"model": model}, **{code: {"model": _schemas.V2Error} for code in (404, 422, 503)}}
