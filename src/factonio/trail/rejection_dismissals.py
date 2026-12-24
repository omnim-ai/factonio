"""The owner's dismissal of one rejected review round, and its undo, on the Decision Trail (Config & Storage, #639).

``dismiss_rejection`` and ``undo_rejection_dismissal`` are reserved system decisions, written only here for a confirmed
owner choice on the signed-in Dashboard. They change what asks for the owner's attention and nothing else: no Verdict,
countersign, Retry, publication or landing gate reads them. What a row means is decided by
`projections.rejection_dismissal`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from . import log_decision_once
from .store import row_to_dict, workstream_column

DISMISS_DECISION = "dismiss_rejection"
UNDO_DECISION = "undo_rejection_dismissal"
DECISIONS: Mapping[str, str] = {"dismiss": DISMISS_DECISION, "undo": UNDO_DECISION}  # served choice -> Trail name
PHASE, ACTOR = "verify", "human"
_OUTCOMES: Mapping[str, str] = {"dismiss": "dismissed", "undo": "restored"}
_WHY: Mapping[str, str] = {
    "dismiss": "The owner does not accept this rejected round and dismissed its prompt.",
    "undo": "The owner undid the dismissal of this rejected round.",
}
_CHUNK = 400  # well under SQLite's bound-variable limit


def rows_on(conn: Optional[sqlite3.Connection], workstreams: Iterable[str]) -> dict[str, list[dict[str, Any]]]:
    """``{workstream: its dismissal and undo rows}`` in append order (``rowid``, never windowed) on the caller's
    ``conn``; empty without a ``decisions`` table. ``sqlite3.Error`` propagates (an unreadable store is unknown)."""
    names, out = sorted(set(workstreams)), dict[str, list[dict[str, Any]]]()
    if conn is None or conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'decisions'").fetchone() is None:
        return out
    col = workstream_column(conn, "decisions")
    for start in range(0, len(names), _CHUNK):
        chunk = names[start:start + _CHUNK]
        for row in conn.execute(f"SELECT * FROM decisions WHERE decision IN (?, ?) AND {col} IN "
                                f"({', '.join('?' for _ in chunk)}) ORDER BY rowid",
                                (DISMISS_DECISION, UNDO_DECISION, *chunk)):
            item = row_to_dict(row)
            out.setdefault(str(item["workstream"]), []).append(item)
    return out


def record(choice: str, workstream: str, *, request: Mapping[str, Any], current: Callable[[], Mapping[str, Any]],
           idempotency_key: str, db_path: Optional[Path] = None) -> tuple[dict[str, Any], bool]:
    """Append the one row of a confirmed ``choice``: ``(row, replayed)``.

    Under the Trail write lock: a committed ``idempotency_key`` with the same ``request`` returns its original row
    before anything current is read (another request: `IdempotencyConflictError`); else ``current()`` re-reads the
    review and returns the ``{repo_slug, evidence}`` to record, or raises, which writes nothing. No other choice can
    commit between that read and this append."""
    late: dict[str, Any] = {}

    def existing(_conn: sqlite3.Connection) -> None:
        late.update(current())

    row, status = log_decision_once(
        DECISIONS[choice], existing=existing, late=lambda: late, request_evidence=request, workstream=workstream,
        phase=PHASE, actor=ACTOR, why=_WHY[choice], result=_OUTCOMES[choice], idempotency_key=idempotency_key,
        db_path=db_path)
    return row, status == "replayed"
