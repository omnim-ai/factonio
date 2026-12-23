"""Host resource pools (pure core): owner policy, request validation, strict FIFO admission and slot allocation.

A pool is a named number of slots the host owner declares. A request takes several slots at once. Only the oldest
waiting request of a pool may be admitted, and only when it fits whole, so a large request is never starved by
smaller ones behind it. `runtime_parts/resource_slots.py` is the filesystem shell.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

from ..foundation.validators import no_duplicate_keys

MAX_SLOTS = 4096
RESOURCE_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")
WAIT_CAPACITY, WAIT_FIFO, WAIT_READY = "capacity", "fifo", "ready"


class ResourceError(Exception):
    """A resource request, the host policy or the scheduling state is unusable: the work must not run."""


def valid_resource_name(value: Any) -> bool:
    return isinstance(value, str) and RESOURCE_NAME_RE.fullmatch(value) is not None


def valid_slot_count(value: Any) -> bool:
    return type(value) is int and 1 <= value <= MAX_SLOTS


@dataclass(frozen=True)
class ResourceRequest:
    """``slots`` slots of the pool ``name``; `ResourceError` when either is malformed."""

    name: str
    slots: int

    def __post_init__(self) -> None:
        if not valid_resource_name(self.name):
            raise ResourceError(f"resource name must match {RESOURCE_NAME_RE.pattern}")
        if not valid_slot_count(self.slots):
            raise ResourceError(f"resource slots must be an integer from 1 through {MAX_SLOTS}")


@dataclass(frozen=True)
class Ticket:
    """One live request in its pool's enqueue order ``seq``; ``granted`` holds its slot numbers once admitted."""

    seq: int
    slots: int
    granted: tuple[int, ...] = ()


@dataclass(frozen=True)
class Waiter:
    seq: int
    slots: int
    reason: str


@dataclass(frozen=True)
class PoolState:
    """One pool now: slots in use, waiters in FIFO order and the slot numbers the first waiter would be granted
    (empty when it does not fit or nobody waits)."""

    name: str
    capacity: int
    in_use: int
    waiting: tuple[Waiter, ...]
    head_grant: tuple[int, ...]


def _load_object(raw: bytes, what: str) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicate_keys)
    except (ValueError, RecursionError):
        raise ResourceError(f"{what} is not valid JSON with unique keys") from None
    if not isinstance(value, dict):
        raise ResourceError(f"{what} must be a JSON object")
    return value


def parse_policy(raw: bytes) -> dict[str, int]:
    """``{pool name: capacity}`` of the owner's policy; one bad entry invalidates the whole policy."""
    policy = _load_object(raw, "host resource policy")
    for name, capacity in policy.items():
        if not valid_resource_name(name):
            raise ResourceError(f"host resource policy: every name must match {RESOURCE_NAME_RE.pattern}")
        if not valid_slot_count(capacity):
            raise ResourceError(f"host resource policy: capacity of {name} must be an integer from 1 through "
                                f"{MAX_SLOTS}")
    return policy


def required_capacity(policy: Mapping[str, int], request: ResourceRequest) -> int:
    """The pool's capacity; `ResourceError` when the pool is unknown or could never fit ``request``."""
    capacity = policy.get(request.name)
    if capacity is None:
        raise ResourceError(f"resource {request.name} is not defined in the host resource policy")
    if request.slots > capacity:
        raise ResourceError(f"resource {request.name}: {request.slots} slots requested but this host provides "
                            f"{capacity}")
    return capacity


def encode_ticket(ticket: Ticket) -> bytes:
    return json.dumps({"slots": ticket.slots, "granted": list(ticket.granted)}).encode("ascii")


def decode_ticket(seq: int, raw: bytes) -> Ticket:
    record = _load_object(raw, "resource scheduling record")
    slots, granted = record.get("slots"), record.get("granted")
    if set(record) != {"slots", "granted"} or not valid_slot_count(slots) or not isinstance(granted, list):
        raise ResourceError("resource scheduling record is malformed")
    return Ticket(seq, record["slots"], tuple(granted))


def _used_slots(name: str, capacity: int, granted: Sequence[Ticket]) -> set[int]:
    used: set[int] = set()
    for ticket in granted:
        if len(ticket.granted) != ticket.slots or any(type(n) is not int or n < 0 for n in ticket.granted):
            raise ResourceError(f"resource {name}: scheduling record is malformed")
        if max(ticket.granted) >= capacity:
            raise ResourceError(f"resource {name}: capacity was lowered below slots still in use; let its jobs finish "
                                "or restore the previous host resource policy")
        before = len(used)
        used.update(ticket.granted)
        if len(used) != before + ticket.slots:
            raise ResourceError(f"resource {name}: a slot is recorded as granted twice")
    return used


def pool_state(name: str, capacity: int, tickets: Sequence[Ticket]) -> PoolState:
    """The pool's state from its live ``tickets`` in ``seq`` order; `ResourceError` when they are inconsistent with
    each other or with ``capacity`` (live grants are never renumbered)."""
    granted = [t for t in tickets if t.granted]
    pending = tickets[len(granted):]
    if any(t.granted for t in pending):
        raise ResourceError(f"resource {name}: a request was admitted out of order")
    if any(t.slots > capacity for t in pending):
        raise ResourceError(f"resource {name}: capacity was lowered below a waiting request; let its queue drain or "
                            "restore the previous host resource policy")
    used = _used_slots(name, capacity, granted)
    free = [n for n in range(capacity) if n not in used]
    fits = bool(pending) and pending[0].slots <= len(free)
    head = WAIT_READY if fits else WAIT_CAPACITY
    waiting = tuple(Waiter(t.seq, t.slots, WAIT_FIFO if i else head) for i, t in enumerate(pending))
    return PoolState(name, capacity, len(used), waiting, tuple(free[:pending[0].slots]) if fits else ())


def pool_states(policy: Optional[Mapping[str, int]], tickets: Mapping[str, Sequence[Ticket]]) -> tuple[PoolState, ...]:
    """Every configured pool ordered by name. No policy (None) is an idle host only while nothing is live."""
    pools = policy or {}
    if any(live and name not in pools for name, live in tickets.items()):
        raise ResourceError("live jobs use a resource the host resource policy no longer defines; restore it until "
                            "they finish")
    return tuple(pool_state(name, pools[name], tickets.get(name, ())) for name in sorted(pools))
