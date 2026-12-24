"""Replacing the host's resource pools (pure core): the strict request, the list revision, the server-issued preview
proof and the refusals. `resource_queue.py` owns pools and tickets; `runtime_parts/resource_slots.py` applies a
replacement under the queue lock.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from ..foundation.vocabulary import contains_holdout_reference
from .resource_queue import Ticket, pool_states
from .schema_parts.resource_request import MAX_SLOTS, ResourceError, valid_resource_name, valid_slot_count

NAME_HINT = "1 to 48 characters: a lowercase letter, then lowercase letters, digits or underscores."
CAPACITY_HINT = f"A whole number of slots from 1 to {MAX_SLOTS}."
STALE = "The host pools changed since they were read. Reload them and review the replacement again."
_UNPROVEN = "This preview does not match the replacement or is no longer valid. Review the replacement again."


class InvalidReplacement(ValueError):
    """A malformed request; the message names the row by position and never repeats a sent value."""


class ReplacementConflict(Exception):
    """A well-formed request that the current pools, their live requests or its preview do not allow."""


@dataclass(frozen=True)
class Replacement:
    """The complete proposed ``pools`` over the list named by ``revision``; ``preview`` is None to ask for one."""

    revision: str
    pools: dict[str, int]
    preview: Optional[str]


def encode_policy(pools: Mapping[str, int]) -> bytes:
    return json.dumps(dict(pools), sort_keys=True, separators=(",", ":")).encode("ascii")


def revision_of(pools: Optional[Mapping[str, int]]) -> str:
    """The configured list's identity: names and capacities only, an absent policy being the empty list."""
    return hashlib.sha256(encode_policy(pools or {})).hexdigest()


def preview_proof(key: bytes, request: Replacement) -> str:
    """The proof, issued under the server's ``key``, that exactly these pools were previewed over this revision."""
    return hmac.new(key, revision_of(request.pools).encode() + request.revision.encode("utf-8", "surrogatepass"),
                    hashlib.sha256).hexdigest()


def _token(body: Mapping[str, Any], name: str) -> str:
    value = body[name]
    if not isinstance(value, str) or not value.strip():
        raise InvalidReplacement(f"{name} must be the non-empty string the server returned.")
    return value


def _pools(rows: Any, limit: int) -> dict[str, int]:
    if not isinstance(rows, list):
        raise InvalidReplacement("resources must be a list of pools.")
    pools: dict[str, int] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"name", "capacity"}:
            raise InvalidReplacement(f"resources[{i}] must have exactly name and capacity.")
        name, capacity = row["name"], row["capacity"]
        if not valid_resource_name(name):
            raise InvalidReplacement(f"resources[{i}].name is invalid. {NAME_HINT}")
        if contains_holdout_reference(name):
            raise InvalidReplacement(f"resources[{i}].name uses a reserved word. Choose another name.")
        if name in pools:
            raise InvalidReplacement(f"resources[{i}].name repeats an earlier row. Each pool needs its own name.")
        if not valid_slot_count(capacity):
            raise InvalidReplacement(f"resources[{i}].capacity is invalid. {CAPACITY_HINT}")
        pools[name] = capacity
    if len(encode_policy(pools)) > limit:
        raise InvalidReplacement("resources is too large to store. Configure fewer pools.")
    return pools


def parse_replacement(body: Any, limit: int) -> Replacement:
    """The strictly validated request (nothing is coerced); ``limit`` is the most bytes a stored policy may take."""
    confirmed = body.get("confirmed") if isinstance(body, dict) else None
    if type(confirmed) is not bool:
        raise InvalidReplacement("Send a JSON object whose confirmed is true or false.")
    fields = ["revision", "resources", "confirmed", *(["preview"] if confirmed else [])]
    if set(body) != set(fields):
        raise InvalidReplacement(f"With confirmed {json.dumps(confirmed)}, send exactly {', '.join(fields)}.")
    return Replacement(_token(body, "revision"), _pools(body["resources"], limit),
                       _token(body, "preview") if confirmed else None)


def require_public_names(pools: Mapping[str, int]) -> None:
    """`ResourceError` when the public API would redact a configured name: a list served without it would drop that
    pool from the next replacement."""
    if any(contains_holdout_reference(name) for name in pools):
        raise ResourceError("host resource policy: a pool name uses a reserved word and cannot be shown; rename it in "
                            "the policy file")


def check_replacement(request: Replacement, current: Optional[Mapping[str, int]],
                      tickets: Mapping[str, Sequence[Ticket]], key: bytes) -> None:
    """Raise unless ``request`` may replace ``current`` while ``tickets`` are live: `ResourceError` for unusable
    state, `ReplacementConflict` for a stale revision, an unproven confirmation, or a live pool lowered or removed."""
    pools = current or {}
    pool_states(current, tickets)
    require_public_names(pools)
    if request.revision != revision_of(pools):
        raise ReplacementConflict(STALE)
    if request.preview is not None and not hmac.compare_digest(
            request.preview.encode("utf-8", "surrogatepass"), preview_proof(key, request).encode()):
        raise ReplacementConflict(_UNPROVEN)
    for name, capacity in sorted(pools.items()):
        if tickets.get(name) and request.pools.get(name, 0) < capacity:
            raise ReplacementConflict(f"Pool {name} has active or waiting requests. Wait for them to finish before "
                                      "lowering or removing it.")
