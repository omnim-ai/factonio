"""Every active Mechanical Verification receipt of each Workstream its caller may attribute, oldest first (read-only).

`decisions.mechanical_verify_from_trail` keeps only the newest receipt per repository and target; the `/v2` Unit rail
also needs the receipts each one replaced, so this reader keeps them all (its ``keep`` read: the same supersession,
barrier, public summary and earned fast-path rules) on the request's lent connection, summarizing only those ``keep``
admits.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Optional

from .decisions import mechanical_verify_from_trail


def receipt_history_from_trail(workstreams: Iterable[str], *, conn: Optional[sqlite3.Connection],
                               keep: Callable[[str, Mapping[str, Any], Any], bool]) -> dict[str, list[dict[str, Any]]]:
    """``{workstream: [public receipt summary, ...]}`` of every active (unsuperseded) well-formed receipt that
    ``keep(workstream, evidence, ts)`` admits on the lent ``conn`` (its read snapshot; an ``sqlite3.Error``
    propagates), oldest first by ``ts`` then trail order. Without a connection, or a barrier-tainted workstream,
    nothing is read for it."""
    if conn is None or conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'decisions'").fetchone() is None:
        return {}
    return mechanical_verify_from_trail(workstreams, conn=conn, keep=keep)
