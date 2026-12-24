"""`/v2/resources` route bodies: the live host pools and their owner-only replacement (Thin Shell).

`harness.resource_policy` validates a replacement and decides what it may change; `harness.runtime_parts.resource_slots`
reads and saves the pools under the queue lock. This module gathers the request facts and maps refusals to the `/v2`
envelope.
"""

from __future__ import annotations

import importlib
from typing import Any, Callable

from . import bootstrap

_config = importlib.import_module(f"{bootstrap.PKG_NAME}.config.config")
_policy = importlib.import_module(f"{bootstrap.PKG_NAME}.harness.resource_policy")
_slots = importlib.import_module(f"{bootstrap.PKG_NAME}.harness.runtime_parts.resource_slots")
_request = importlib.import_module(f"{bootstrap.PKG_NAME}.harness.schema_parts.resource_request")

Error = Callable[[int, str, str], Exception]
_OWNER_ONLY = f"{_slots.OWNER_ONLY} Ask the host owner to change them."


def refuse_worker(error: Error) -> None:
    """The ``403`` before the query, the body or any store is read."""
    if _config.in_worker_context():
        raise error(403, "forbidden", _OWNER_ONLY)


def board(error: Error) -> dict[str, Any]:
    """`GET /v2/resources`: every configured pool from one snapshot."""
    try:
        states = _slots.read_pools()
        pools = {s.name: s.capacity for s in states}
        _policy.require_public_names(pools)
    except _request.ResourceError as exc:
        raise error(503, "store_unavailable", f"The host pools cannot be read: {exc}. Correct this on the host, then try again.") from None
    return {"revision": _policy.revision_of(pools), "can_edit": not _config.in_worker_context(),
            "name_hint": _policy.NAME_HINT, "capacity_hint": _policy.CAPACITY_HINT,
            "resources": [{"name": s.name, "capacity": s.capacity, "in_use": s.in_use,
                           "holders": [{"slots": n} for n in s.holders],
                           "waiting": [{"slots": w.slots, "reason": w.reason} for w in s.waiting]} for s in states]}


def replace(payload: Any, check_settings: Callable[[], None], unreadable: type[Exception],
            error: Error) -> dict[str, Any]:
    """`PUT /v2/resources`: the preview of a whole-list replacement, or the saved list once confirmed.
    ``check_settings`` raises ``unreadable`` when the root settings or the repository registry cannot be read."""
    try:
        request = _policy.parse_replacement(payload, _slots.MAX_STATE_BYTES)
        preview = _slots.replace_policy(request, check_settings)
    except PermissionError:
        raise error(403, "forbidden", _OWNER_ONLY) from None
    except _policy.InvalidReplacement as exc:
        raise error(422, "invalid_request", str(exc)) from None
    except _policy.ReplacementConflict as exc:
        raise error(409, "conflict", str(exc)) from None
    except (_request.ResourceError, unreadable) as exc:
        raise error(503, "store_unavailable", f"The host pools were not changed: {exc}. Correct this on the host, then try again.") from None
    confirmed = preview is None
    return {"confirmed": confirmed, "revision": _policy.revision_of(request.pools) if confirmed else request.revision,
            "resources": [{"name": name, "capacity": request.pools[name]} for name in sorted(request.pools)],
            "preview": preview}
