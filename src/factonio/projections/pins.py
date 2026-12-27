"""Digests that pin what an owner reviewed (Pure Core)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("ascii")).hexdigest()


def cards_digest(cards: Sequence[Mapping[str, Any]]) -> str:
    """The Cards one read of a Workstream found, so two reads can be compared whatever revision either was cached under."""
    return digest(sorted([str(c.get("id")), *(c.get(k) for k in ("status", "title", "created_at", "completed_at"))] for c in cards))
