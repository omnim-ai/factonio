"""Every active Mechanical Verification receipt of each Workstream, oldest first (read-only).

`decisions.mechanical_verify_from_trail` keeps only the newest receipt per repository and target; the `/v2` Unit rail
also needs the receipts each one replaced, so this reader keeps them all, through the same public summary
(`live_progress.public_gate`), supersession (`audit.ACTIVE_DV_SQL`) and barrier rules.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from typing import Any, Optional

from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS, contains_holdout_reference
from .audit import ACTIVE_DV_SQL, RECEIPT_DECISIONS, wanted_workstreams
from .live_progress import public_gate
from .store import row_to_dict, row_workstream, workstream_column


def receipt_history_from_trail(workstreams: Iterable[str], *, conn: Optional[sqlite3.Connection]
                               ) -> dict[str, list[dict[str, Any]]]:
    """``{workstream: [public receipt summary, ...]}`` of every active (unsuperseded) well-formed receipt on the lent
    ``conn`` (its read snapshot; an ``sqlite3.Error`` propagates), oldest first by ``ts`` then trail order. Without a
    connection, or a barrier-tainted workstream, nothing is read for it."""
    wanted = [t for t in wanted_workstreams(workstreams) if not contains_holdout_reference(t)]
    if conn is None or not wanted or conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'decisions'").fetchone() is None:
        return {}
    sql = ACTIVE_DV_SQL.format(decisions=RECEIPT_DECISIONS, where=f"AND d.{{ws}} IN ({','.join('?' for _ in wanted)})")
    rows = conn.execute(sql.format(ws=workstream_column(conn, "decisions")),
                        [*MECHANICAL_VERIFY_DECISIONS, *wanted]).fetchall()
    out: dict[str, list[dict[str, Any]]] = {t: [] for t in wanted}
    for row in reversed(rows):  # newest first -> oldest first
        workstream = str(row_workstream(row))
        gate = public_gate(row, row_to_dict(row)["evidence"]) if workstream in out else None
        if gate is not None:
            out[workstream].append(gate[1])
    return out
