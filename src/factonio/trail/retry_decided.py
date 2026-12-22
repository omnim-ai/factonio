"""The Retry reads of the Decision Trail: the once-only key of a Retry-limit decision
(`orchestrator.retry_limit._not_yet_decided`) and the evidence that charges a Retry
(`verification.panel.summarize_unit_retries`), and the one revision a response reads both from (`one_trail_revision`)."""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional, Sequence, cast

from ..foundation.kanban_links import chunked_in_query
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS
from .audit import wanted_workstreams
from .store import (
    LENT, facade, query_trail_ro, read_by_workstream, read_trail_snapshot, resolve_db_path, row_to_dict, trail_db_exists,
    with_retry, workstream_column,
)

VerifyRows = dict[str, list[dict[str, Any]]]


def retry_decided_id(conn: sqlite3.Connection, card_id: str) -> Optional[str]:
    """The id of the ``retry_limit_decision`` row on assessment Card ``card_id`` (its once-only key) read on
    ``conn``, else ``None``."""
    row = conn.execute("SELECT id FROM decisions WHERE decision = 'retry_limit_decision' AND card_id = ? LIMIT 1",
                       (card_id,)).fetchone()
    return None if row is None else str(row[0])


def retry_decided_locked(card_id: str, *, db_path: Optional[Path] = None) -> Optional[str]:
    """`retry_decided_id` read under the `trail.db` write lock: ``BEGIN IMMEDIATE`` waits out (busy timeout,
    `with_retry`) an append in flight, so a concurrent decision is seen once committed. Writes nothing; a missing,
    unreadable or corrupt store raises (`TrailUnavailable`, ``OSError``, ``sqlite3.Error``)."""
    def read() -> Optional[str]:
        with closing(facade()._connect(db_path, retry=False)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                return retry_decided_id(conn, card_id)
            finally:
                conn.rollback()
    return with_retry(read)


def rows_in_append_order(conn: sqlite3.Connection, workstreams: Iterable[str], decisions: Sequence[str]) -> list[sqlite3.Row]:
    """The raw rows of these ``decisions`` codes (superseded ones too) of ``workstreams``, oldest appended first."""
    sql = (f"SELECT * FROM decisions WHERE {workstream_column(conn, 'decisions')} IN ({{placeholders}}) "
           f"AND decision IN ({', '.join('?' for _ in decisions)}) ORDER BY rowid")
    return chunked_in_query(conn, sql, workstreams, suffix_params=decisions)


def _verify_rows(conn: sqlite3.Connection, wanted: list[str]) -> list[dict[str, Any]]:
    """``evidence`` is the recorded JSON object, else ``{}``: the public wrapper of a non-object would read as one."""
    names = ("spawn_verify", "verify_panel_consensus", *MECHANICAL_VERIFY_DECISIONS)
    return [{**row_to_dict(r), **({} if str(r["evidence_json"]).lstrip().startswith("{") else {"evidence": {}})}
            for r in rows_in_append_order(conn, wanted, names)]


def verify_rows_from_trail(workstreams: Iterable[str], *, db_path: Optional[Path] = None,
                           conn: Optional[sqlite3.Connection] = None) -> VerifyRows:
    """``{workstream: rows}``: every ``spawn_verify``, Panel consensus and Mechanical Verification row (superseded ones
    too) of each workstream in append order (`read_by_workstream`). An unreadable or missing `trail.db` yields ``{}``: a
    missing key is an unknown Trail."""
    return read_by_workstream(wanted_workstreams(workstreams), _verify_rows, db_path=db_path, conn=conn,
                              missing_ok=False) or {}


class _Lent:
    """An open connection its borrowers may `closing()` without ending the revision they share."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def close(self) -> None:
        """The lender (`one_trail_revision`) closes it."""


@contextmanager
def one_trail_revision(db_path: Optional[Path] = None) -> Iterator[None]:
    """Every read-only query of this `trail.db` inside sees one committed revision (`query_trail_ro` lends each the same
    connection and read transaction), so a commit cannot split a response made of several trail readers. Without a
    `trail.db` that opens nothing is lent: each reader then degrades on its own."""
    conn: Optional[sqlite3.Connection] = None
    try:
        path = resolve_db_path(db_path)
        conn = query_trail_ro(path) if trail_db_exists(path) else None
    except (sqlite3.Error, OSError):
        pass
    if conn is None:
        yield
        return
    with closing(conn), read_trail_snapshot(conn):
        token = LENT.set((path, cast(sqlite3.Connection, _Lent(conn))))
        try:
            yield
        finally:
            LENT.reset(token)
