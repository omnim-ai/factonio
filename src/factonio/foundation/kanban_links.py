"""Batched `kanban.db` reads over a lent connection: chunked ``IN`` queries and every Card's Kanban parents."""

from __future__ import annotations

import sqlite3
from typing import Any, Iterable, Sequence

DEFAULT_CHUNK_SIZE = 500  # well under SQLite's historical 999 SQLITE_MAX_VARIABLE_NUMBER


def chunked_in_query(
    conn: sqlite3.Connection,
    sql_template: str,
    ids: Iterable[Any],
    *,
    prefix_params: Sequence[Any] = (),
    suffix_params: Sequence[Any] = (),
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> list[Any]:
    """Run ``sql_template`` (with one ``{placeholders}`` slot) per chunk of ``ids`` and concatenate rows.

    Bound parameters are ``prefix_params + chunk + suffix_params``. Rows for one id never straddle
    chunks, so per-id ``ORDER BY`` ordering inside the template is preserved.
    """
    values = list(ids)
    if chunk_size < 1:
        raise ValueError(f"chunk_size must be >= 1; got {chunk_size!r}")
    rows: list[Any] = []
    for start in range(0, len(values), chunk_size):
        chunk = values[start:start + chunk_size]
        sql = sql_template.format(placeholders=",".join("?" for _ in chunk))
        rows.extend(conn.execute(sql, [*prefix_params, *chunk, *suffix_params]).fetchall())
    return rows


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


def read_card_parents(conn: sqlite3.Connection, task_ids: list[Any]) -> dict[str, list[str]]:
    """`load_card_parents` for a caller that must not mistake a failed read for a card without a parent: any read error
    raises, and only a board without either link table has no edges."""
    linked = conn.execute("SELECT 1 FROM sqlite_master WHERE name IN ('task_links', 'task_deps') LIMIT 1").fetchone()
    return load_card_parents(conn, task_ids, strict=True) if linked else {}
