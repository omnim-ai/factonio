"""The lines a Change adds and removes, as stored beside what was read with it (pure, zero I/O).

`normalize_diff` is the one validator of a stored ``diff``: a Merge Gate snapshot's (`gate_snapshots`) and a local
branch's on its Mechanical Verification row (`DIFF_EVIDENCE_KEY`). Display only: it never feeds a gate or a verdict, so a
malformed value reads as unknown and never invalidates the record that carries it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Optional

from ..foundation.validators import is_full_sha

DIFF_EVIDENCE_KEY = "change_diff"  # its key on a local ``mechanical_verify`` row's evidence
_COUNTS = ("added", "removed", "files")


def _is_count(value: Any) -> bool:
    return type(value) is int and value >= 0


def normalize_diff(raw: Any) -> Optional[dict[str, Any]]:
    """``{added, removed, files, generated, head_sha}``, else ``None`` (unknown, never zeros). ``generated``: the added
    plus removed lines in files the Repository marks generated, ``None`` when that could not be read; ``head_sha``: the
    commit all of it was read at."""
    if not isinstance(raw, Mapping) or not is_full_sha(raw.get("head_sha")) or not all(_is_count(raw.get(k)) for k in _COUNTS):
        return None
    generated = raw.get("generated")
    if not (generated is None or _is_count(generated) and generated <= raw["added"] + raw["removed"]):
        return None
    return {**{k: raw[k] for k in _COUNTS}, "generated": generated, "head_sha": str(raw["head_sha"]).lower()}


def kept_diff(read: Any, previous: Any, *, same_base: bool) -> Optional[dict[str, Any]]:
    """What a Change stores after a read: the new ``read``, else its ``previous`` value. The generated count is a fact of
    the exact commits, so one already measured for this head, base and size outlives a later lookup that failed."""
    new, old = normalize_diff(read), normalize_diff(previous)
    if new is None or old is None:
        return new or old
    return old if new["generated"] is None and same_base and {**old, "generated": None} == new else new
