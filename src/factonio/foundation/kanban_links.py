"""Kanban Card links: the parent Cards each Card depends on (`task_links`, else legacy `task_deps`), read-only."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

from .store_kanban import (
    RoOpener, RunsByTask, chunked_in_query, open_strict, query_workstream_cards, query_workstreams_cards, read_snapshot,
)
from .vocabulary import WORKER_PROFILE

ParentLoader = Callable[[sqlite3.Connection, list[Any]], dict[str, list[str]]]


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


def attach_card_parents(conn: sqlite3.Connection, groups: Mapping[str, Sequence[Mapping[str, Any]]],
                        loader: ParentLoader = board_card_parents) -> dict[str, list[dict[str, Any]]]:
    """Each group's rows, each copied with its Kanban ``parents`` (``[]`` when none) from ONE batched ``loader`` read
    on ``conn`` over every group's Card ids (no read for none). The one Card-parent join; read errors propagate."""
    ids = [row["id"] for rows in groups.values() for row in rows]
    parents = loader(conn, ids) if ids else {}
    return {key: [{**row, "parents": parents.get(str(row["id"]), [])} for row in rows] for key, rows in groups.items()}


def known_parents(known: Mapping[str, list[str]]) -> ParentLoader:
    """A loader for `attach_card_parents` that reads only the Cards missing from ``known`` (Card id -> parents), which
    was read in the same transaction."""
    def load(conn: sqlite3.Connection, ids: list[Any]) -> dict[str, list[str]]:
        missing = [i for i in ids if str(i) not in known]
        return {**known, **(board_card_parents(conn, missing) if missing else {})}
    return load


def with_board_parents(conn: sqlite3.Connection, snapshots: dict[str, Any], loader: ParentLoader = board_card_parents
                       ) -> dict[str, Any]:
    """Each ``(rows, runs)`` snapshot (``None``: unreadable) with every row's Kanban ``parents`` from ONE batched
    `attach_card_parents` read on ``conn`` (its transaction); an unreadable link read fails every snapshot (``None``)."""
    try:
        linked = attach_card_parents(conn, {t: snap[0] for t, snap in snapshots.items() if snap is not None}, loader)
    except sqlite3.Error:
        return {t: None for t in snapshots}
    return {t: None if snap is None else (linked[t], snap[1]) for t, snap in snapshots.items()}


def read_linked_workstreams(db_path: Path, workstreams: Sequence[str], *, assignee: str = WORKER_PROFILE,
                            conn: Optional[sqlite3.Connection] = None, open_ro: Optional[RoOpener] = None,
                            include_card_fields: bool = False, loader: ParentLoader = board_card_parents
                            ) -> tuple[str, dict[str, list[dict[str, Any]]], RunsByTask]:
    """`query_workstreams_cards` with every Card's Kanban ``parents`` (`attach_card_parents`) in ONE read transaction
    on one connection (a lent ``conn`` is reused, never closed): the linked history the Retry charges read. An
    unreadable link relation is ``"unreadable"`` like an unreadable board (never unlinked)."""
    if conn is None:
        status, own = open_strict(db_path, open_ro)
        if own is None:
            return status, {}, {}
        with closing(own):
            return read_linked_workstreams(db_path, workstreams, assignee=assignee, conn=own,
                                           include_card_fields=include_card_fields, loader=loader)
    try:
        with read_snapshot(conn):
            status, by_ws, runs = query_workstreams_cards(db_path, workstreams=workstreams, assignee=assignee,
                                                          conn=conn, include_card_fields=include_card_fields)
            return (status, attach_card_parents(conn, by_ws, loader), runs) if status == "ok" else (status, {}, {})
    except sqlite3.Error:
        return "unreadable", {}, {}


def query_linked_cards(db_path: Path, workstream: str) -> tuple[str, list[dict[str, Any]], RunsByTask]:
    """`query_workstream_cards` with every Card's Kanban ``parents``, in one read transaction on one connection. An
    unreadable link relation leaves the Cards without ``parents``, so a caller that needs them reads and names it."""
    status, conn = open_strict(db_path, None)
    if conn is None:
        return status, [], {}
    with closing(conn), read_snapshot(conn):
        status, tasks, runs = query_workstream_cards(db_path, workstream=workstream, conn=conn)
        try:
            return status, attach_card_parents(conn, {workstream: tasks})[workstream], runs
        except sqlite3.Error:
            return status, tasks, runs
