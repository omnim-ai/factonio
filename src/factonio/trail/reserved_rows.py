"""Reads of the Decision Trail's reserved rows (Config & Storage): the once-only keys of owner decisions, a Retry-limit
decision (`orchestrator.retry_limit.not_yet_decided`) and a Design decision (`orchestrator.design_decision`, #635); and
the merge-only Build records, i.e. the admitted ``spawn_build`` rows, the owner questions asked past the cap and their
answers, whose rules are `verification.merge_only`'s; and the specialist attempt records, whose rules are
`verification.rounds`'; and the deliveries through an integration branch, whose rules are `verification.delivery_history`'s
(`record_containment` is the one write). All are system decisions, so no note can forge or supersede one."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple, Optional, TypeVar

from ..foundation.vocabulary import (
    BINDING_DECISIONS, CONTAINMENT_DECISION, DESIGN_DECISION_CHOICES, FORK_BRANCH_DECISIONS, MECHANICAL_VERIFY_DECISION, MERGE_ONLY_CHOICE,
    MERGE_ONLY_REQUEST, PUBLISH_INTENT_DECISION, RERUN_SPECIALIST_DECISION, SPECIALIST_RESULT_DECISION, stored_text,
)
from .audit import evidence_object
from .store import enrich, facade, flock_within_budget, query_trail_ro, resolve_db_path, trail_db_exists, with_retry, workstream_column

_T = TypeVar("_T")


def retry_decided_id(conn: sqlite3.Connection, card_id: str, decision: str = "retry_limit_decision") -> Optional[str]:
    """The id of the ``decision`` row on Card ``card_id`` (by default the Retry-limit decision on that assessment Card),
    its once-only key, read on ``conn``, else ``None``."""
    row = conn.execute("SELECT id FROM decisions WHERE decision = ? AND card_id = ? LIMIT 1",
                       (decision, card_id)).fetchone()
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


_DESIGN_NAMES = tuple(DESIGN_DECISION_CHOICES)


def design_decided(conn: sqlite3.Connection, workstream: str, card_id: str) -> Optional[tuple[str, str]]:
    """``(id, decision)`` of the newest unsuperseded Design decision (either choice, any spelling, phase ``design``)
    of Workstream ``workstream`` on Card ``card_id`` read on ``conn``, else ``None``. Both are compared as a row
    stores them (`stored_text`); a row of another Workstream or phase, or without one, never matches. Run inside the
    append transaction, it is the state-based once-only key."""
    row = conn.execute(
        f"SELECT id, decision FROM decisions d WHERE workstream = ? AND card_id = ? AND lower(trim(phase)) = 'design' "
        f"AND lower(trim(decision)) IN ({', '.join('?' for _ in _DESIGN_NAMES)}) AND NOT EXISTS (SELECT 1 FROM decisions s "
        "WHERE s.supersedes_id = d.id) ORDER BY ts DESC, rowid DESC LIMIT 1",
        (stored_text(workstream), stored_text(card_id), *_DESIGN_NAMES)).fetchone()
    return None if row is None else (str(row[0]), str(row[1]))


# --- merge-only Builds --------------------------------------------------------------------------------------------------

_MERGE_ONLY_NAMES = ("spawn_build", MERGE_ONLY_REQUEST, MERGE_ONLY_CHOICE)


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


def merge_only_card_ids(*, conn: Optional[sqlite3.Connection] = None, db_path: Optional[Path] = None) -> frozenset[str]:
    """The Cards admitted as merge-only Builds, read on ``conn`` when lent. A store that cannot be read exempts none, so
    its Cards are charged as ordinary Builds."""
    try:
        rows = merge_only_rows(db_path=db_path) if conn is None else merge_only_rows_on(conn)
    except (sqlite3.Error, OSError, ValueError):
        return frozenset()
    return frozenset(str(r["card_id"]) for r in rows
                     if r["decision"] == "spawn_build" and r["evidence"].get("merge_only") is True)


def decision_seq(decision_id: str, *, db_path: Optional[Path] = None) -> Optional[int]:
    """The place of row ``decision_id`` in the Trail's append order, ``None`` when there is no such row."""
    with closing(query_trail_ro(resolve_db_path(db_path))) as conn:
        row = conn.execute("SELECT rowid FROM decisions WHERE id = ?", (decision_id,)).fetchone()
    return None if row is None else int(row[0])


# --- specialist attempts ------------------------------------------------------------------------------------------------


def specialist_reruns_on(conn: sqlite3.Connection, spellings: Optional[tuple[str, ...]] = None) -> list[dict[str, Any]]:
    """Every ``rerun_specialist`` row recorded under one of the ``repo_slug`` ``spellings`` (default: any) in append
    order, superseded ones too, each with its place ``seq``; ``evidence`` is ``None`` when it is not a JSON object."""
    where = "" if spellings is None else f" AND repo_slug IN ({', '.join('?' for _ in spellings)})"
    stored = conn.execute(f"SELECT rowid AS seq, * FROM decisions WHERE decision = ?{where} ORDER BY rowid",
                          (RERUN_SPECIALIST_DECISION, *(spellings or ()))).fetchall()
    return [{**row, "seq": raw["seq"], "evidence": evidence_object(raw["evidence_json"])}
            for row, raw in zip(enrich(conn, stored), stored, strict=True)]


def specialist_reruns(*, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """`specialist_reruns_on` the Trail, read-only: ``[]`` without a store; ``sqlite3.Error`` or ``OSError`` when it
    cannot be read."""
    return _read_reserved_rows(specialist_reruns_on, [], db_path)


def rerun_rounds(reruns: Sequence[Mapping[str, Any]], *, conn: Optional[sqlite3.Connection] = None,
                 db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """The ``spawn_verify`` rows of the rounds the `specialist_reruns` rows ``reruns`` name, read on ``conn`` when lent;
    ``evidence`` is ``None`` when it is not a JSON object. ``sqlite3.Error`` or ``OSError`` when they cannot be read."""
    named = sorted({str(r["evidence"]["round"].get("round_id")) for r in reruns
                    if r["evidence"] is not None and isinstance(r["evidence"].get("round"), dict)})
    if not named:
        return []

    def read(on: sqlite3.Connection) -> list[dict[str, Any]]:
        stored = on.execute("SELECT * FROM decisions WHERE decision = 'spawn_verify' AND id IN "
                            "(SELECT value FROM json_each(?))", (json.dumps(named),)).fetchall()
        return [{**row, "evidence": evidence_object(raw["evidence_json"])}
                for row, raw in zip(enrich(on, stored), stored, strict=True)]

    return read(conn) if conn is not None else _read_reserved_rows(read, [], db_path)


class TrailLinks(NamedTuple):
    """Which evidence belongs together, as the rows that made it say."""

    rounds: Mapping[str, str] = MappingProxyType({})  # Verify round id -> its Build Card, ``""`` when it names none
    started_on: Mapping[str, str] = MappingProxyType({})  # check Card id -> the Mechanical Verification its round was started on
    asked: Mapping[str, str] = MappingProxyType({})  # Build Card id -> when it was asked for; the board keeps the second


NO_LINKS = TrailLinks()
_LINKED = ("spawn_build", MECHANICAL_VERIFY_DECISION, "spawn_verify")
# The receipts are large and only name their Unit here, so SQLite reads it; an unreadable one names none.
_LINKS_SQL = """SELECT {column}, id, decision, ts, COALESCE(card_id, ''), CASE WHEN decision != ? THEN evidence_json
    WHEN json_valid(evidence_json) THEN json_object('unit', json_extract(evidence_json, '$.unit')) END
    FROM decisions WHERE decision IN (?, ?, ?) AND {column} IN (SELECT value FROM json_each(?)) ORDER BY rowid"""


def _check_cards(evidence: Mapping[str, Any]) -> list[str]:
    lanes = evidence.get("panel_lanes")
    return [lane[key] for lane in (evidence, *(lanes if isinstance(lanes, list) else ())) if isinstance(lane, Mapping)
            for key in ("verify_code_task_id", "verify_behavior_task_id") if isinstance(lane.get(key), str)]


def round_links_on(conn: Optional[sqlite3.Connection], workstreams: Sequence[str]) -> TrailLinks:
    """The `TrailLinks` of ``workstreams``, superseded rows too, on the lent ``conn``. A round names a receipt only of its own
    Workstream and Unit. No gate reads them; ``sqlite3.Error`` propagates."""
    if conn is None or conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'decisions'").fetchone() is None:
        return NO_LINKS
    rounds, started_on, asked = dict[str, str](), dict[str, str](), dict[str, str]()
    owners = dict[str, tuple[str, Any]]()  # Mechanical Verification id -> its Workstream and Unit
    for name, did, decision, ts, card, raw in conn.execute(
            _LINKS_SQL.format(column=workstream_column(conn, "decisions")),
            (MECHANICAL_VERIFY_DECISION, *_LINKED, json.dumps(list(workstreams)))):
        evidence = evidence_object(raw) or {}
        if decision == "spawn_build":
            asked.setdefault(card, str(ts))
        elif decision == MECHANICAL_VERIFY_DECISION:
            owners[did] = name, evidence.get("unit")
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


def specialist_result_id(conn: sqlite3.Connection, card_id: str, run_id: Any) -> Optional[str]:
    """The id of the ``specialist_result`` row of run ``run_id`` of Card ``card_id`` (its once-only key), else
    ``None``."""
    rows = conn.execute("SELECT id, evidence_json FROM decisions WHERE decision = ? AND card_id = ? ORDER BY rowid",
                        (SPECIALIST_RESULT_DECISION, card_id)).fetchall()
    return next((str(r["id"]) for r in rows if (evidence_object(r["evidence_json"]) or {}).get("run_id") == run_id), None)


# --- deliveries through an integration branch ------------------------------------------------------------------------------


def binding_rows_by_workstream(conn: sqlite3.Connection, workstreams: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """`integration.binding_rows_on` of each of ``workstreams``, from one query."""
    found: dict[str, list[dict[str, Any]]] = {name: [] for name in workstreams}
    for row in _rows_of(conn, workstreams, BINDING_DECISIONS):
        found[str(row["workstream"])].append({k: row[k] for k in ("id", "repo_slug", "evidence")})
    return found


def delivery_rows_on(conn: sqlite3.Connection, workstreams: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Every Verify round, publication and landing of ``workstreams`` with readable evidence, in append order, whatever was
    recorded since: ``seq``, ``id``, ``ts``, ``decision``, ``result`` and ``evidence``."""
    return _group_readable_rows(conn, workstreams, ("spawn_verify", "publish_change", "land_change"))


_REGISTRATION = ("publish_change", "land_change", CONTAINMENT_DECISION)


def registration_rows_on(conn: sqlite3.Connection, slugs: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Every publication, landing and proof of what a release contains of the Repositories ``slugs`` with readable evidence, in
    append order and of whatever Workstream, from one query."""
    return _group_readable_rows(conn, slugs, _REGISTRATION, by="repo_slug")


def registration_rows(slug: str, *, db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """`registration_rows_on` of one Repository and its Verify rounds, read-only; ``sqlite3.Error`` or ``OSError`` when it cannot
    be read."""
    return _read_reserved_rows(lambda conn: _group_readable_rows(conn, [slug], ("spawn_verify", *_REGISTRATION), by="repo_slug")[slug],
                               [], db_path)


def newest_delivery_on(conn: sqlite3.Connection, slugs: Sequence[str]) -> dict[str, int]:
    """The place of the newest successful `registration_rows_on` row of each of ``slugs`` that has one, from one query."""
    if not slugs:
        return {}
    marks = ", ".join("?" for _ in slugs), ", ".join("?" for _ in _REGISTRATION)
    rows = conn.execute(f"SELECT repo_slug, MAX(rowid) FROM decisions WHERE repo_slug IN ({marks[0]}) AND decision IN ({marks[1]}) "
                        "AND result IN ('published', 'merged', 'recorded') GROUP BY repo_slug", (*slugs, *_REGISTRATION)).fetchall()
    return {str(r[0]): int(r[1]) for r in rows}


@contextmanager
def deliveries_held() -> Iterator[None]:
    """One at a time, in any process, looks at the kept merges and then keeps its own: so of two that end together, the later
    one sees the earlier. ``OSError`` when the lock cannot be taken, ``sqlite3.OperationalError`` when it is not free within the
    budget of `store.best_effort`."""
    fd = os.open(resolve_db_path(None).with_name("delivery-history.lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        flock_within_budget(fd, "delivery-history.lock timeout")
        yield
    finally:
        os.close(fd)


def record_containment(slug: str, evidence: Mapping[str, Any], why: str) -> None:
    """Keep one proof of what a release of ``slug`` contains, once; ``sqlite3.Error`` or ``OSError`` when the Trail cannot."""
    def kept(conn: sqlite3.Connection) -> Optional[str]:
        rows = conn.execute("SELECT id, evidence_json FROM decisions WHERE decision = ? AND repo_slug = ? ORDER BY rowid",
                            (CONTAINMENT_DECISION, slug)).fetchall()
        return next((str(r["id"]) for r in rows if evidence_object(r["evidence_json"]) == evidence), None)

    facade().log_decision_once(CONTAINMENT_DECISION, existing=kept, repo_slug=slug, phase="merge", result="recorded", why=why,
                               evidence=evidence)


def fork_base_rows_on(conn: sqlite3.Connection, slugs: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
    """Every publication, publication intent and `FORK_BRANCH_DECISIONS` row of the Repositories ``slugs`` with readable
    evidence, in append order, from one query: what says whether an integration branch was ever on its fork."""
    return _group_readable_rows(conn, slugs, ("publish_change", PUBLISH_INTENT_DECISION, *FORK_BRANCH_DECISIONS), by="repo_slug")


def _group_readable_rows(conn: sqlite3.Connection, names: Sequence[str], decisions: Sequence[str], *, by: Optional[str] = None
                         ) -> dict[str, list[dict[str, Any]]]:
    """The `_rows_of` with readable evidence, under each of ``names``."""
    found: dict[str, list[dict[str, Any]]] = {name: [] for name in names}
    for row in _rows_of(conn, names, decisions, by=by):
        if row["evidence"] is not None:
            found[str(row[by or "workstream"])].append(row)
    return found


def _rows_of(conn: sqlite3.Connection, names: Sequence[str], decisions: Sequence[str], *, by: Optional[str] = None
             ) -> list[dict[str, Any]]:
    """The ``decisions`` rows whose Workstream, or column ``by``, is one of ``names``; ``seq`` is their append order."""
    if not names:
        return []
    col, marks = workstream_column(conn, "decisions"), ", ".join("?" for _ in decisions)
    rows = conn.execute(f"SELECT rowid AS seq, id, ts, {col} AS workstream, repo_slug, decision, result, evidence_json FROM decisions "
                        f"WHERE {by or col} IN ({', '.join('?' for _ in names)}) AND decision IN ({marks}) ORDER BY rowid",
                        (*names, *decisions)).fetchall()
    return [{"seq": r["seq"], "id": str(r["id"]), "ts": r["ts"], "workstream": r["workstream"],
             "repo_slug": str(r["repo_slug"] or ""), "decision": r["decision"],
             "result": r["result"], "evidence": evidence_object(r["evidence_json"])} for r in rows]
