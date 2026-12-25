"""A host resource request: the one definition of its name and slot count, shared by the harness schema and the queue
(stdlib-only)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

MAX_SLOTS = 4096
RESOURCE_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,47}")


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


def parse_request(value: Any) -> ResourceRequest:
    """The request a hook declares as exactly ``{"name": ..., "slots": ...}``; `ResourceError` otherwise."""
    if not isinstance(value, dict) or set(value) != {"name", "slots"}:
        raise ResourceError("must be an object with exactly `name` and `slots` (capacity belongs to the host owner)")
    return ResourceRequest(value["name"], value["slots"])
