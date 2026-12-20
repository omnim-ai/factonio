"""The once-only key of a Design decision on the Decision Trail (`orchestrator.design_decision`, #635)."""

from __future__ import annotations

import sqlite3
from typing import Optional

from ..foundation.vocabulary import DESIGN_DECISION_CHOICES, stored_text

_NAMES = tuple(DESIGN_DECISION_CHOICES)


def design_decided(conn: sqlite3.Connection, workstream: str, card_id: str) -> Optional[tuple[str, str]]:
    """``(id, decision)`` of the newest unsuperseded Design decision (either choice, any spelling, phase ``design``)
    of Workstream ``workstream`` on Card ``card_id`` read on ``conn``, else ``None``. Both are compared as a row
    stores them (`stored_text`); a row of another Workstream or phase, or without one, never matches. Run inside the
    append transaction, it is the state-based once-only key."""
    row = conn.execute(
        f"SELECT id, decision FROM decisions d WHERE workstream = ? AND card_id = ? AND lower(trim(phase)) = 'design' "
        f"AND lower(trim(decision)) IN ({', '.join('?' for _ in _NAMES)}) AND NOT EXISTS (SELECT 1 FROM decisions s "
        "WHERE s.supersedes_id = d.id) ORDER BY ts DESC, rowid DESC LIMIT 1",
        (stored_text(workstream), stored_text(card_id), *_NAMES)).fetchone()
    return None if row is None else (str(row[0]), str(row[1]))
