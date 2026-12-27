"""The lines a Change adds and removes, as stored beside what was read with it (pure, zero I/O).

`normalize_diff` (`foundation.validators`) is the one validator of a stored ``diff``: a Merge Gate snapshot's
(`gate_snapshots`) and a local branch's on its Mechanical Verification row (`DIFF_EVIDENCE_KEY`). Display only: it never
feeds a gate or a verdict, so a malformed value reads as unknown and never invalidates the record that carries it.
"""

from __future__ import annotations

from typing import Any, Optional

from ..foundation.validators import normalize_diff


def kept_diff(read: Any, previous: Any) -> Optional[dict[str, Any]]:
    """What a Change stores after a read: the new ``read``, else its ``previous`` value. The generated count is a fact of
    the exact commits, so one already measured for this head and base commit outlives a later lookup that failed; the
    same base branch at another or an unknown commit proves nothing."""
    new, old = normalize_diff(read), normalize_diff(previous)
    if new is None or old is None:
        return new or old
    return old if new["base_sha"] is not None and {**old, "generated": None} == new else new
