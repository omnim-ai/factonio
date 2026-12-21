"""Kanban Card links: the parent Cards each Card depends on (`task_links`, else legacy `task_deps`), read-only."""

from __future__ import annotations

import sqlite3
from typing import Any

from .store_kanban import chunked_in_query


def load_card_parents(conn: sqlite3.Connection, task_ids: list[Any], *, strict: bool = False) -> dict[str, list[str]]:
    """Parent ids of ``task_ids`` from ``task_links`` (else legacy ``task_deps``); ``{}`` when neither is readable.
    ``strict`` skips only a missing ``task_links`` and raises any other read error: ``{}`` means the read succeeded."""
    for link_table in ("task_links", "task_deps"):
        try:
            parents_by_child: dict[str, list[str]] = {}
            query = f"SELECT parent_id, child_id FROM {link_table} WHERE child_id IN ({{placeholders}})"
            for edge in chunked_in_query(conn, query, task_ids):
                parents_by_child.setdefault(edge["child_id"], []).append(edge["parent_id"])
            return parents_by_child
        except sqlite3.Error as exc:
            if strict and (link_table == "task_deps" or str(exc) != "no such table: task_links"):
                raise
    return {}


def board_card_parents(conn: sqlite3.Connection, task_ids: list[Any]) -> dict[str, list[str]]:
    """`load_card_parents` ``strict`` for a history read: a board with no link table at all never recorded a link
    (a legacy board reads as unlinked, no migration); any other link read error raises (unknown, never unlinked)."""
    try:
        return load_card_parents(conn, task_ids, strict=True)
    except sqlite3.OperationalError as exc:
        if str(exc) == "no such table: task_deps":
            return {}
        raise


def with_board_parents(conn: sqlite3.Connection, snapshots: dict[str, Any]) -> dict[str, Any]:
    """Each ``(rows, runs)`` snapshot (``None``: unreadable) with every row's Kanban ``parents`` from ONE batched
    `board_card_parents` read on ``conn`` (its transaction); an unreadable link read fails every snapshot (``None``)."""
    ids = [r["id"] for snap in snapshots.values() if snap is not None for r in snap[0]]
    try:
        parents = board_card_parents(conn, ids) if ids else {}
    except sqlite3.Error:
        return {t: None for t in snapshots}
    return {t: None if snap is None else ([{**r, "parents": parents.get(str(r["id"]), [])} for r in snap[0]], snap[1])
            for t, snap in snapshots.items()}
