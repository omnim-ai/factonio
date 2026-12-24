"""`PATCH /workstreams/{workstream}/integration`: the owner's confirmed change of a Workstream's integration branch."""

from __future__ import annotations

import importlib
from typing import Any, Callable

from fastapi import HTTPException

from . import bootstrap, validation

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_integration = importlib.import_module(f"{bootstrap.PKG_NAME}.orchestrator.integration_change")
_mirror = importlib.import_module(f"{bootstrap.PKG_NAME}.repos.integration_mirror")
_vocabulary = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.vocabulary")

_UNAVAILABLE = (503, "store_unavailable")
_STATUS = {"invalid": (422, "invalid_request"), "forbidden": (403, "forbidden"), "not_found": (404, "not_found"),
           "conflict": (409, "conflict"), "forge": (502, "forge_unavailable")}


def _refusal(served: Callable[[Any], Any], status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail=served({"ok": False, "code": code, "error": message, "message": message}))


def patch_integration(workstream: str, payload: Any, served: Callable[[Any], Any]) -> Any:
    """Set (string) or clear (``null``) ``integration_branch`` while ``binding_revision`` is still the current one.
    ``served`` redacts a refusal (`control_actions.served_pause`)."""
    if _config.in_worker_context():
        raise validation.forbidden("The integration branch is owner-only: it cannot be changed from a worker.")
    workstream = validation.validate_workstream_slug(workstream)
    body = validation.require_json_object(payload)
    validation.reject_unknown_keys(body, ("confirmed", "integration_branch", "binding_revision"))
    validation.require_confirmed(body)
    if "integration_branch" not in body:
        raise validation.unprocessable("integration_branch is required: a branch name, or null to clear it.")
    revision = validation.require_clean_str(body, "binding_revision", required=True)
    branch = None if body["integration_branch"] is None else \
        validation.require_clean_str(body, "integration_branch", required=True)
    try:
        res = _integration.change_integration_branch(workstream, branch, actor="human", binding_revision=revision)
    except _mirror.IntegrationRefused as exc:
        raise _refusal(served, *_STATUS.get(exc.kind, _UNAVAILABLE), str(exc)) from None
    except (_vocabulary.StateUnknown, OSError, ValueError):  # their text can name host paths
        raise _refusal(served, *_UNAVAILABLE, "A store that governs this Workstream is unavailable.") from None
    return validation.scrub_public({k: res[k] for k in ("ok", "workstream", "integration_branch", "binding_revision")})
