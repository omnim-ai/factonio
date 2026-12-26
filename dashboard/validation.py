"""Fail-closed request validators, registry lookups and the public serializer shared by the dashboard routes."""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException, Request
from pydantic import BaseModel, ValidationError

from . import bootstrap

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_store_kanban = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.store_kanban")
_trail = importlib.import_module(f"{bootstrap.PKG_NAME}.trail")
_validators = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.validators")
_vocabulary = importlib.import_module(f"{bootstrap.PKG_NAME}.foundation.vocabulary")


def kanban_db() -> Path:
    return _store_kanban.resolve_kanban_db_path()


_MULTILINE_OK = frozenset("\n\r\t")


def unprocessable(detail: Any) -> HTTPException:
    return HTTPException(status_code=422, detail=detail)


def forbidden(detail: Any) -> HTTPException:
    return HTTPException(status_code=403, detail=detail)


def require_json_object(payload: Any, *, optional: bool = False) -> dict[str, Any]:
    """The request body must be a JSON object (an omitted body is ``{}`` only when ``optional``)."""
    if payload is None and optional:
        return {}
    if not isinstance(payload, dict):
        raise unprocessable("Request body must be a JSON object.")
    return payload


def reject_retired_tenant(tenant: Optional[str]) -> None:
    """Fail closed (422) on the retired ``?tenant=`` query parameter instead of silently ignoring it."""
    if tenant is not None:
        raise unprocessable("Query parameter 'tenant' is no longer accepted: pass 'workstream'.")


def reject_unknown_keys(payload: dict[str, Any], allowed: tuple[str, ...]) -> None:
    unknown = sorted(str(k) for k in payload if k not in allowed)
    if unknown:
        raise unprocessable(f"Unknown field(s): {', '.join(unknown)}. Allowed fields: {', '.join(allowed)}")


def optional_confirmed(payload: dict[str, Any]) -> None:
    """A ``confirmed`` key (what the generic `ActionV2` executor always sends) may only be the JSON boolean true."""
    if "confirmed" in payload and payload["confirmed"] is not True:
        raise unprocessable("confirmed, when sent, must be the JSON boolean true.")


def require_clean_str(
    payload: dict[str, Any],
    key: str,
    *,
    required: bool = False,
    max_len: int = 200,
    multiline: bool = False,
) -> Optional[str]:
    """A present field must be a real ``str``: UTF-8 encodable, no NUL/control characters, non-blank.

    ``multiline`` fields may also carry newlines and tabs. Absent optional fields are ``None``; an
    explicit JSON ``null`` is rejected like any other non-string.
    """
    if key not in payload:
        if required:
            raise unprocessable(f"{key} is required.")
        return None
    value = payload[key]
    if not isinstance(value, str):
        raise unprocessable(f"{key} must be a string; got {type(value).__name__}.")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise unprocessable(f"{key} is not valid UTF-8.") from None
    if any((ord(ch) < 32 or 0x7F <= ord(ch) < 0xA0) and not (multiline and ch in _MULTILINE_OK) for ch in value):
        raise unprocessable(f"{key} must not contain NUL or control characters.")
    if not value.strip():
        raise unprocessable(f"{key} must be a non-empty string.")
    if len(value) > max_len:
        raise unprocessable(f"{key} must be at most {max_len} characters.")
    return value


def require_strict_bool(payload: dict[str, Any], key: str, *, default: Optional[bool] = None) -> Optional[bool]:
    if key not in payload:
        return default
    value = payload[key]
    if not isinstance(value, bool):
        raise unprocessable(f"{key} must be a JSON boolean; got {type(value).__name__}.")
    return value


def require_strict_pos_int(payload: dict[str, Any], key: str) -> Optional[int]:
    if key not in payload:
        return None
    value = payload[key]
    if type(value) is not int or value <= 0:
        raise unprocessable(f"{key} must be a positive JSON integer; got {value!r}.")
    return value


def validate_workstream_slug(value: Any, field: str = "workstream") -> str:
    """A workstream usable as one path component: no separators, ``..``, controls or holdout."""
    try:
        return _validators.validate_workstream_slug(value, field)
    except ValueError as exc:
        raise unprocessable(str(exc)) from None


def require_confirmed(payload: dict[str, Any]) -> None:
    if payload.get("confirmed") is not True:
        raise unprocessable("confirmed must be the JSON boolean true for this action.")


def validate_action_body(model: type[BaseModel], body: dict[str, Any], takes: str, *, why_max: int = 4000) -> Optional[str]:
    """The ``why`` of a confirmed action's ``body``, strictly validated by its wire ``model``; ``422`` says what the body
    ``takes`` and names fields, never values. Nothing is coerced."""
    try:
        model.model_validate(body)
    except ValidationError as exc:
        known = dict.fromkeys(str(e["loc"][0]) for e in exc.errors() if e["loc"] and e["loc"][0] in model.model_fields)
        fields = f" Check: {', '.join(known)}." if known else ""
        raise unprocessable(f"The body takes exactly {takes}.{fields}") from None
    require_confirmed(body)  # the wire model's ``Literal[True]`` also equals the number 1
    return require_clean_str(body, "why", max_len=why_max, multiline=True)


def confirmed_workstream_request(workstream: Any, payload: Any, allowed: tuple[str, ...]) -> tuple[str, dict[str, Any]]:
    """``(slug, body)`` of a confirmed action on one Workstream whose body holds only ``allowed`` keys."""
    slug = validate_workstream_slug(workstream)
    body = require_json_object(payload)
    reject_unknown_keys(body, allowed)
    require_confirmed(body)
    return slug, body


REGISTRY_UNAVAILABLE = "repository registry (repos.json) is unreadable or corrupt"


def registered_repos() -> dict[str, dict[str, Any]]:
    """`config.list_repos`, or HTTP 503 when ``repos.json`` is corrupt (never shown as an empty registry)."""
    try:
        return _config.list_repos()
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=REGISTRY_UNAVAILABLE) from exc


def registered_repo(slug: str) -> Optional[dict[str, Any]]:
    """`config.get_repo`, or HTTP 503 when ``repos.json`` is corrupt (never a 500 or a false 404)."""
    try:
        return _config.get_repo(slug)
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=REGISTRY_UNAVAILABLE) from exc


def barrier_clean(value: Any) -> bool:
    """True when the public serializer would leave ``value`` unchanged (no holdout text, no non-finite floats)."""
    return bool(scrub_public(value) == value)


def scrub_public(value: Any) -> Any:
    """Public serializer (`trail.scrub_public`): drop holdout-named keys, redact holdout strings, and null
    non-finite floats so every payload stays JSON-safe. Other strings pass through byte-for-byte.
    """
    return _trail.scrub_public(value)


def scrub_host_paths(row: Any) -> Any:
    """A trail row with every host filesystem path omitted from its ``evidence`` (`vocabulary.scrub_host_paths`)."""
    if not isinstance(row, dict) or "evidence" not in row:
        return row
    return {**row, "evidence": _vocabulary.scrub_host_paths(row["evidence"])}


HUMAN_DECISION_PHASES = _vocabulary.TRAIL_PHASES


_EVIDENCE_MAX_BYTES = 16 * 1024


def human_decision_idempotency_key(request: Request, body: dict[str, Any]) -> Optional[str]:
    """The request's optional idempotency key (``Idempotency-Key`` header and/or body ``idempotency_key``)."""
    headers = request.headers.getlist("idempotency-key")
    if len(headers) > 1:
        raise unprocessable("Idempotency-Key must be sent at most once.")
    try:
        header = _validators.validate_idempotency_key(headers[0], "Idempotency-Key") if headers else None
        field = _validators.validate_idempotency_key(body["idempotency_key"]) if "idempotency_key" in body else None
    except ValueError as exc:
        raise unprocessable(scrub_public(str(exc))) from None
    if header is not None and field is not None and header != field:
        raise unprocessable("Idempotency-Key header and body idempotency_key must match.")
    return header if header is not None else field


def human_decision_evidence(body: dict[str, Any]) -> dict[str, Any]:
    evidence = body.get("evidence", {})
    if not isinstance(evidence, dict):
        raise unprocessable("evidence must be a JSON object.")
    try:
        encoded = json.dumps(evidence, allow_nan=False, sort_keys=True)
    except (TypeError, ValueError):
        raise unprocessable("evidence must be finite, JSON-serializable data.") from None
    if len(encoded.encode("utf-8")) > _EVIDENCE_MAX_BYTES:
        raise unprocessable(f"evidence must be at most {_EVIDENCE_MAX_BYTES} bytes of JSON.")
    return evidence


# One list member: unquoted text and whole quoted strings, so a comma inside a quoted entity tag never splits it.
_ETAG_MEMBER_RE = re.compile(r'(?:[^,"]|"[^"]*"?)+')


def if_none_match(request: Request) -> tuple[set[str], bool]:
    """``(entity tags, wildcard)`` of ``If-None-Match``: tags (weak or strong) unquoted; ``wildcard`` iff a member is
    the bare ``*`` (RFC 9110 13.1.2), never a quoted ``"*"``."""
    tags, wildcard = set(), False
    for raw in request.headers.getlist("if-none-match"):
        for part in _ETAG_MEMBER_RE.findall(raw):
            tag = part.strip()
            wildcard |= tag == "*"
            tag = tag.removeprefix("W/")
            tags.add(tag[1:-1] if len(tag) >= 2 and tag[0] == tag[-1] == '"' else tag)
    return tags, wildcard
