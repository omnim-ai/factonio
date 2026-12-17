"""Every active Mechanical Verification receipt of each Workstream, oldest first (read-only).

`decisions.mechanical_verify_from_trail` keeps only the newest receipt per repository and target; the `/v2` Unit rail
also needs the receipts each one replaced, so this reader keeps them all, from the same active rows
(`audit.active_receipt_rows`: supersession and barrier rules) and public summary (`live_progress.public_gate`).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Optional

from .audit import active_receipt_rows
from .live_progress import public_gate
from .store import row_to_dict, row_workstream


def receipt_history_from_trail(workstreams: Iterable[str], *, conn: Optional[sqlite3.Connection]
                               ) -> dict[str, list[dict[str, Any]]]:
    """``{workstream: [public receipt summary, ...]}`` of every active (unsuperseded) well-formed receipt on the lent
    ``conn`` (its read snapshot; an ``sqlite3.Error`` propagates), oldest first by ``ts`` then trail order. Without a
    connection, or a barrier-tainted workstream, nothing is read for it."""
    if conn is None or conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'decisions'").fetchone() is None:
        return {}
    wanted, rows = active_receipt_rows(workstreams, Path(), conn)  # the lent conn is read, never the path
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in wanted}
    for row in reversed(rows or []):  # newest first -> oldest first
        workstream = str(row_workstream(row))
        gate = public_gate(row, row_to_dict(row)["evidence"]) if workstream in out else None
        if gate is not None:
            out[workstream].append(gate[1])
    return out
