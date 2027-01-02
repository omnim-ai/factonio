"""What every `/v2` route answers with: the error envelope, the closed query and the validated, barrier-scrubbed body.
Shared by `dashboard/plugin_api.py` and the sub-routers it mounts."""

from __future__ import annotations

import contextlib
import importlib
from typing import Any, Iterator, Optional

from fastapi import HTTPException, Request

from . import bootstrap, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_served = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.served")
_watermark = importlib.import_module(f"{bootstrap.PKG_NAME}.projections.watermark")

_REFUSAL_MAX = 500
IGNORED_PARAMS = ("profile",)
ERROR_CODES = {403: "forbidden", 404: "not_found", 409: "conflict", 422: "invalid_request", 503: "store_unavailable"}


def v2_error(status: int, code: str, message: str, headers: Optional[dict[str, str]] = None) -> HTTPException:
    """The `/v2` error envelope ``{"detail": {"code", "message"}}`` (validated through `schemas.V2Error`)."""
    body = bootstrap.schemas.V2Error.model_validate({"detail": {"code": code, "message": validation.scrub_public(message)}})
    return HTTPException(status_code=status, detail=body.model_dump(mode="json")["detail"], headers=headers)


def refusal_text(exc: Exception, fallback: str) -> str:
    """The domain's own refusal when every line of it may be served, else ``fallback``."""
    try:
        roots = _watermark.host_roots(_config.list_repos())
    except (ValueError, OSError):
        return fallback
    return _served.served_text(str(exc), _REFUSAL_MAX, roots) or fallback


def v2_query(request: Request, allowed: tuple[str, ...]) -> dict[str, str]:
    """The single-valued ``allowed`` query parameters; any other (or repeated) parameter is a ``422``. Raw names and
    values are never echoed back."""
    params = request.query_params
    known = (*allowed, *IGNORED_PARAMS)
    if any(key not in known for key in params.keys()):
        raise v2_error(422, "invalid_request", f"Unknown query parameter; allowed: {', '.join(allowed) or 'none'}.")
    if any(len(params.getlist(key)) > 1 for key in params.keys()):
        raise v2_error(422, "invalid_request", "Each query parameter may be sent at most once.")
    return {key: params[key] for key in params.keys() if key in allowed}


def v2_public(model: Any, payload: Any, *, omit_unset: bool = False) -> dict[str, Any]:
    """``payload`` validated through ``model``, barrier-scrubbed, then re-validated (a redaction never breaks shape);
    with ``omit_unset``, optional fields the payload omits stay absent."""
    scrubbed = validation.scrub_public(model.model_validate(payload).model_dump(mode="json", exclude_unset=omit_unset))
    try:
        return dict(model.model_validate(scrubbed).model_dump(mode="json", exclude_unset=omit_unset))
    except ValueError:
        # An unreadable listing withholds even dictionary keys. Do not send broken actions or echo input.
        raise v2_error(503, "store_unavailable", "This page cannot be shown safely. Check the scenario directory.") from None


@contextlib.contextmanager
def as_v2_error() -> Iterator[None]:
    """Re-raise a shared (v1) request validator's `HTTPException` in the `/v2` error envelope."""
    try:
        yield
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            raise
        status = exc.status_code if exc.status_code in ERROR_CODES else 422
        raise v2_error(status, ERROR_CODES[status], str(exc.detail)) from None
