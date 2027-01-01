"""Reads of the Decision Trail's reserved rows (Config & Storage): the once-only keys of owner decisions,
the merge-only Build records, i.e. the admitted ``spawn_build`` rows, the owner questions asked past the cap and their
answers, whose rules are `verification.merge_only`'s. All are system decisions, so no note can forge or supersede one."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple, Optional, TypeVar

from ..foundation.vocabulary import (
    MERGE_ONLY_REQUEST,
)
from .audit import evidence_object
from .store import enrich, query_trail_ro, resolve_db_path, trail_db_exists, workstream_column

_T = TypeVar("_T")


# --- merge-only Builds --------------------------------------------------------------------------------------------------

_MERGE_ONLY_NAMES = ("spawn_build", MERGE_ONLY_REQUEST)


def merge_only_rows_on(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every merge-only record of every Workstream in append order, each with its place ``seq``, superseded ones too.
    ``ValueError`` when the evidence of a row that may be one cannot be read."""
    stored = conn.execute(
        f"SELECT rowid AS seq, * FROM decisions WHERE decision IN ({', '.join('?' for _ in _MERGE_ONLY_NAMES)}) "
        "AND (decision != 'spawn_build' OR instr(CAST(evidence_json AS TEXT), '\"merge_only\"') > 0) ORDER BY rowid",
        _MERGE_ONLY_NAMES).fetchall()
    if any(evidence_object(row["evidence_json"]) is None for row in stored):
        raise ValueError("a merge-only record on the Decision Trail is unreadable")
    return [{**row, "seq": raw["seq"]} for row, raw in zip(enrich(conn, stored), stored, strict=True)]


def _is_new_store(exc: sqlite3.Error) -> bool:
    return str(exc).startswith("no such table")


def _read_reserved_rows(read: Callable[[sqlite3.Connection], _T], empty: _T, db_path: Optional[Path]) -> _T:
    """``read`` over the Trail opened read-only, ``empty`` without a store or before its schema exists; any other
    ``sqlite3.Error`` or ``OSError`` propagates."""
    path = resolve_db_path(db_path)
    if not trail_db_exists(path):
        return empty
    with closing(query_trail_ro(path)) as conn:
        try:
            return read(conn)
        except sqlite3.OperationalError as exc:
            if _is_new_store(exc):
                return empty
            raise


def merge_only_rows(*, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """`merge_only_rows_on` the Trail, read-only: ``[]`` without a store; ``sqlite3.Error``, ``OSError`` or ``ValueError``
    when it cannot be read."""
    return _read_reserved_rows(merge_only_rows_on, [], db_path)


def merge_only_card_ids(*, conn: Optional[sqlite3.Connection] = None, db_path: Optional[Path] = None,
                        strict: bool = False) -> frozenset[str]:
    """The Cards admitted as merge-only Builds, read on ``conn`` when lent. A store that cannot be read exempts none, so
    its Cards are charged as ordinary Builds; ``strict`` raises its ``sqlite3.Error`` or ``OSError`` instead."""
    try:
        rows = merge_only_rows(db_path=db_path) if conn is None else merge_only_rows_on(conn)
    except (sqlite3.Error, OSError, ValueError) as exc:
        if strict and not isinstance(exc, ValueError):
            raise
        return frozenset()
    return frozenset(str(r["card_id"]) for r in rows
                     if r["decision"] == "spawn_build" and r["evidence"].get("merge_only") is True)


def decision_seq(decision_id: str, *, db_path: Optional[Path] = None) -> Optional[int]:
    """The place of row ``decision_id`` in the Trail's append order, ``None`` when there is no such row."""
    with closing(query_trail_ro(resolve_db_path(db_path))) as conn:
        row = conn.execute("SELECT rowid FROM decisions WHERE id = ?", (decision_id,)).fetchone()
    return None if row is None else int(row[0])


class TrailLinks(NamedTuple):
    """Which evidence belongs together, as the rows that made it say."""

    rounds: Mapping[str, str] = MappingProxyType({})  # Verify round id -> its Build Card, ``""`` when it names none
    started_on: Mapping[str, str] = MappingProxyType({})  # check Card id -> the Mechanical Verification its round was started on
    asked: Mapping[str, str] = MappingProxyType({})  # Build Card id -> when it was asked for; the board keeps the second


NO_LINKS = TrailLinks()
_LINKED = ("spawn_build", "spawn_verify")
_LINKS_SQL = """SELECT {column}, id, decision, ts, COALESCE(card_id, ''), evidence_json
    FROM decisions WHERE decision IN (?, ?) AND {column} IN (SELECT value FROM json_each(?)) ORDER BY rowid"""


def _check_cards(evidence: Mapping[str, Any]) -> list[str]:
    lanes = evidence.get("panel_lanes")
    return [lane[key] for lane in (evidence, *(lanes if isinstance(lanes, list) else ())) if isinstance(lane, Mapping)
            for key in ("verify_code_task_id", "verify_behavior_task_id") if isinstance(lane.get(key), str)]


def round_links_on(conn: Optional[sqlite3.Connection], workstreams: Sequence[str], histories: Mapping[str, list[Any]]) -> TrailLinks:
    """A round names only a receipt of its own Workstream and Unit."""
    from .store import facade
    if conn is None or conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'decisions'").fetchone() is None:
        return NO_LINKS
    rounds, started_on, asked = dict[str, str](), dict[str, str](), dict[str, str]()
    owners = {e.id: (name, e.data["unit"]) for name in workstreams for e in facade()._check_runs(histories.get(name, []))}
    for name, did, decision, ts, card, raw in conn.execute(
            _LINKS_SQL.format(column=workstream_column(conn, "decisions")), (*_LINKED, json.dumps(list(workstreams)))):
        evidence = evidence_object(raw) or {}
        if decision == "spawn_build":
            asked.setdefault(card, str(ts))
        else:
            rounds[did], receipt = card, evidence.get("mechanical_verify_decision_id")
            if isinstance(receipt, str) and owners.get(receipt) == (name, evidence.get("unit")):
                started_on.update(dict.fromkeys(_check_cards(evidence), receipt))
    return TrailLinks(rounds, started_on, asked)


def keyed_decision(idempotency_key: str, *, db_path: Optional[Path] = None) -> Optional[tuple[str, dict[str, Any]]]:
    """``(request fingerprint, row)`` a committed ``idempotency_key`` is bound to (`trail.log_decision_idempotent`),
    ``None`` for an unused key, so a caller can answer a replay before it does anything; read errors propagate."""
    digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()

    def read(conn: sqlite3.Connection) -> Optional[tuple[str, dict[str, Any]]]:
        found = conn.execute("SELECT i.request_hash, d.* FROM decision_idempotency i JOIN decisions d "
                             "ON d.id = i.decision_id WHERE i.key_hash = ?", (digest,)).fetchone()
        return None if found is None else (str(found["request_hash"]), enrich(conn, [found])[0])

    return _read_reserved_rows(read, None, db_path)
