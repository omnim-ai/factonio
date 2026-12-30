"""`GET /v2/events` change feed: which `/v2` entities changed between a cursor and the current watermark.

Stateless and restart-safe: the cursor *is* a watermark, so the feed is derived from `kanban.db` ``task_events``
(heartbeats ignored), `trail.db` ``decisions`` rowids, the latest ledger event and file fingerprints, all read-only.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Optional

from .. import trail
from ..foundation.store_kanban import KANBAN_WORKSTREAM_COLUMN
from ..foundation.validators import validate_workstream_slug
from .watermark import (
    STORE_UNAVAILABLE,
    StoreUnavailableError,
    Watermark,
    encode_cursor,
    has_table,
    open_kanban,
    open_trail,
    read_watermark,
    same_lineage,
    workstream_versions,
)

# Open enum, in feed order after the per-workstream events.
ENTITIES: tuple[str, ...] = ("workstream", "trail", "repos", "policy", "inbox", "insights", "status")
ALL = "*"
# Global entities invalidated by each source (workstream ids are added separately).
_KANBAN_ENTITIES = frozenset({"inbox", "insights", "status"})
_TRAIL_ENTITIES = frozenset({"trail", "inbox", "insights", "status"})
# Effective policy (config.yaml, repos.json) drives workstream land readiness and `actions[]`, so it invalidates every
# workstream; harness approvals only feed repo-level `approve_harness` items, never a workstream projection.
_FINGERPRINT_ENTITIES: dict[str, frozenset[str]] = {
    "a": frozenset({"repos", "inbox", "status"}),  # harness approvals
    "c": frozenset({"workstream", "repos", "policy", "inbox", "insights", "status"}),  # root config.yaml
    "e": frozenset({"workstream", "inbox", "trail", "status"}),  # ledger questions and answers
    "g": frozenset({"workstream", "inbox", "status"}),  # stored Merge Gate snapshots
    "r": frozenset({"workstream", "repos", "policy", "inbox", "insights", "status"}),  # repos.json
}


def _slugs(values: list[Any]) -> set[str]:
    """The valid workstream slugs among ``values`` (blank, path-like or barrier-tainted names never leave)."""
    out = set()
    for value in values:
        try:
            out.add(validate_workstream_slug(value))
        except ValueError:
            continue
    return out


def _kanban_workstreams(conn: Optional[sqlite3.Connection], since: int, until: int) -> set[str]:
    if conn is None or not has_table(conn, "task_events"):
        return set()
    rows = conn.execute(
        f"SELECT DISTINCT t.{KANBAN_WORKSTREAM_COLUMN} FROM task_events e LEFT JOIN tasks t ON t.id = e.task_id "
        "WHERE e.id > ? AND e.id <= ? AND e.kind != 'heartbeat'",
        (since, until),
    ).fetchall()
    return _slugs([r[0] for r in rows])


def _trail_workstreams(conn: Optional[sqlite3.Connection], since: int, until: int) -> set[str]:
    if conn is None or not has_table(conn, "decisions"):
        return set()
    col = trail.workstream_column(conn, "decisions")
    # A correction also changes the workstream of the row it supersedes (that row now reads as superseded).
    rows = conn.execute(
        f"SELECT {col} FROM decisions WHERE rowid > ? AND rowid <= ? UNION SELECT d.{col} FROM decisions c "
        "JOIN decisions d ON d.id = c.supersedes_id WHERE c.rowid > ? AND c.rowid <= ?",
        (since, until, since, until),
    )
    return _slugs([r[0] for r in rows.fetchall()])


def fold_events(changed: set[str], workstreams: dict[str, str], version: str) -> list[dict[str, Any]]:
    """Feed order: one event per changed workstream (by slug), then ``*`` events in `ENTITIES` order; ``seq`` 1..n."""
    rows = [("workstream", ws, workstreams[ws]) for ws in sorted(workstreams)]
    rows += [(entity, ALL, version) for entity in ENTITIES if entity in changed]
    return [{"seq": i, "entity": e, "id": ident, "version": v} for i, (e, ident, v) in enumerate(rows, start=1)]


def changes_since(since: Optional[Watermark], current: Optional[Watermark] = None
                  ) -> tuple[list[dict[str, Any]], str, bool]:
    """``(events, new_cursor, reset)`` from ``since`` to ``current`` (read now when omitted).

    No ``since``: no events. A ``since`` from another store lineage (`same_lineage`: a store recreated or replaced,
    whatever its maxima) is a ``reset`` with no events. Reads are bounded by ``current`` so a concurrent append is
    reported by the next call, never skipped.
    """
    mark = current if current is not None else read_watermark()
    cursor = encode_cursor(mark)
    if since is None:
        return [], cursor, False
    changed: set[str] = set()
    before, after = since.fingerprints(), mark.fingerprints()
    for key, entities in _FINGERPRINT_ENTITIES.items():
        if before.get(key) != after.get(key):
            changed |= entities
    try:
        with open_kanban() as kconn, open_trail() as tconn:
            if not same_lineage(since, mark, kconn, tconn):
                return [], cursor, True
            names: set[str] = set()
            if since.k < mark.k:
                changed |= _KANBAN_ENTITIES
                names |= _kanban_workstreams(kconn, since.k, mark.k)
            if since.t < mark.t:
                changed |= _TRAIL_ENTITIES
                names |= _trail_workstreams(tconn, since.t, mark.t)
            versions = workstream_versions(kconn, names, until_k=mark.k, until_t=mark.t, trail_conn=tconn)
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc
    return fold_events(changed, versions, mark.token()), cursor, False
