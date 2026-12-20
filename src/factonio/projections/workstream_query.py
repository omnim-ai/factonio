"""`GET /v2/workstreams` list query and keyset paging (pure, zero I/O): the strict query parser (`parse_list_query`,
`parse_scope`, `parse_focus`), the opaque page cursor and `page_summaries` over already-projected summaries."""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from ..foundation.validators import validate_workstream_slug
from . import taxonomy

STATUSES: tuple[str, ...] = tuple(code for code, _ in taxonomy.WORKSTREAM_STATUSES)
SCOPES: tuple[str, ...] = ("global", "session")
LIST_PARAMS: tuple[str, ...] = ("scope", "session_id", "limit", "before", "status", "repo", "focus_session")
LIMIT_DEFAULT, LIMIT_MAX = 50, 200
_CURSOR_MAX_CHARS = 512
_LIMIT_RE = re.compile(r"[1-9][0-9]{0,2}")


@dataclass(frozen=True)
class ListQuery:
    scope: str = "global"
    session_id: Optional[str] = None
    limit: int = LIMIT_DEFAULT
    before: Optional[tuple[int, str]] = None
    status: Optional[str] = None
    repo: Optional[str] = None  # registered repository full name (``owner/name``), lowercase
    focus_session: Optional[str] = None  # chat session whose workstreams are marked ``in_session`` (global only)


def _clean_param(value: str, name: str) -> str:
    if not value.strip() or len(value) > 200 or any(ord(ch) < 32 or ord(ch) == 0x7F for ch in value):
        raise ValueError(f"{name} must be a non-blank string of at most 200 characters without control characters.")
    return value


def encode_page_cursor(created_ms: Optional[int], workstream: str) -> str:
    raw = json.dumps({"c": created_ms or 0, "v": 1, "w": workstream}, sort_keys=True, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def decode_page_cursor(text: str) -> tuple[int, str]:
    """Strict inverse of `encode_page_cursor`: ``(created_ms, workstream)``; anything else raises ``ValueError``."""
    if not 0 < len(text) <= _CURSOR_MAX_CHARS or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise ValueError("before must be a cursor returned by GET /v2/workstreams.")
    try:
        body = json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError):
        raise ValueError("before must be a cursor returned by GET /v2/workstreams.") from None
    if not isinstance(body, dict) or sorted(body) != ["c", "v", "w"] or body["v"] != 1 or type(body["c"]) is not int \
            or body["c"] < 0 or not isinstance(body["w"], str) or encode_page_cursor(body["c"], body["w"]) != text:
        raise ValueError("before must be a cursor returned by GET /v2/workstreams.")
    return body["c"], validate_workstream_slug(body["w"], "before")


def parse_scope(params: Mapping[str, str]) -> tuple[str, Optional[str]]:
    """``(scope, session_id)``: ``scope`` defaults to ``global``; ``session`` requires a non-blank ``session_id``, which
    ``global`` never takes (``ValueError`` names the bad parameter)."""
    scope = params.get("scope", "global")
    if scope not in SCOPES:
        raise ValueError("scope must be global or session.")
    session = _clean_param(params["session_id"], "session_id") if "session_id" in params else None
    if (scope == "session") != (session is not None):
        raise ValueError("session_id is required with scope=session and not allowed with scope=global.")
    return scope, session


def parse_focus(params: Mapping[str, str], scope: str) -> Optional[str]:
    """The optional ``focus_session``: a non-blank chat session id, allowed only with ``scope=global``."""
    if "focus_session" not in params:
        return None
    if scope != "global":
        raise ValueError("focus_session is allowed only with scope=global.")
    return _clean_param(params["focus_session"], "focus_session")


def parse_list_query(params: Mapping[str, str], registry: Mapping[str, Any]) -> ListQuery:
    """`GET /v2/workstreams` query (already restricted to `LIST_PARAMS`); ``ValueError`` names the bad parameter."""
    scope, session = parse_scope(params)
    limit = params.get("limit", str(LIMIT_DEFAULT))
    if not _LIMIT_RE.fullmatch(limit) or int(limit) > LIMIT_MAX:
        raise ValueError(f"limit must be an integer 1..{LIMIT_MAX}.")
    status = params.get("status")
    if status is not None and status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(STATUSES)}.")
    return ListQuery(scope, session, int(limit), decode_page_cursor(params["before"]) if "before" in params else None,
                     status, _registered_full_name(params["repo"], registry) if "repo" in params else None,
                     parse_focus(params, scope))


def _registered_full_name(slug: str, registry: Mapping[str, Any]) -> str:
    entry = registry.get(slug)
    full = entry.get("repo") if isinstance(entry, Mapping) else None
    if not isinstance(full, str) or not full.strip():
        raise ValueError("repo must be a registered repository slug.")
    return full.strip().lower()


def _order_key(summary: Mapping[str, Any]) -> tuple[int, str]:
    return -(summary["created_ms"] or 0), str(summary["workstream"])


def page_summaries(summaries_: Sequence[Mapping[str, Any]], query: ListQuery) -> dict[str, Any]:
    """Newest first by creation time (slug ASC on ties) keyset page after ``query.before``; ``total_count`` and the
    per 5-state status ``counts`` both cover the fully filtered (scope, repo and status) set, so they always agree."""
    matched = sorted((s for s in summaries_ if (query.repo is None or str(s["repo"] or "").lower() == query.repo)
                      and (query.status is None or s["status"] == query.status)), key=_order_key)
    counts = {status: sum(1 for s in matched if s["status"] == status) for status in STATUSES}
    after = [s for s in matched if query.before is None or _order_key(s) > (-query.before[0], query.before[1])]
    page = after[:query.limit]
    more = len(after) > len(page)
    cursor = encode_page_cursor(page[-1]["created_ms"], page[-1]["workstream"]) if more else None
    return {"scope": query.scope, "workstreams": list(page), "next_cursor": cursor, "has_more": more,
            "total_count": len(matched), "counts": counts}
