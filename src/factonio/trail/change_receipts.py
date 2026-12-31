"""Read Change closures and mechanical receipts on their original Trail snapshot."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ..config.config import resolve_repo_slug
from ..foundation.validators import (
    validate_change_id,
    validate_full_sha,
    validate_repo_path,
)
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISIONS
from .audit import evidence_object, evidence_rowids
from .store import enrich, query_trail_ro, read_trail_snapshot, resolve_db_path, trail_db_exists

def _same_change(stored: Any, wanted: Any) -> bool:
    """Same Change id and type: a positive number (never a bool) or an exact local branch name."""
    if isinstance(stored, bool) or isinstance(wanted, bool) or type(stored) is not type(wanted):
        return False
    return isinstance(stored, (int, str)) and bool(stored) and stored == wanted


def _same_repo(stored: Any, wanted: Any) -> bool:
    """Case-insensitive equality of two valid ``group/.../repo`` paths (never a lossy slug comparison)."""
    try:
        return validate_repo_path(stored).lower() == validate_repo_path(wanted).lower()
    except ValueError:
        return False


_FIND_SQL = "SELECT * FROM decisions WHERE decision = ? ORDER BY ts DESC, rowid DESC"
_MERGED_LANDINGS_SQL = (
    "SELECT * FROM decisions WHERE decision = 'land_change' AND result = 'merged' ORDER BY ts DESC, rowid DESC"
)


def _change_rows(
    conn: sqlite3.Connection, sql: str, params: tuple[Any, ...], repo: Any, change_id: Any
) -> list[dict[str, Any]]:
    """Enriched rows of ``sql`` on ``conn`` whose evidence names ``repo`` (case-insensitive) and ``change_id``."""
    rows = enrich(conn, conn.execute(sql, params).fetchall())
    return [r for r in rows
            if _same_repo(r["evidence"].get("repo"), repo) and _same_change(r["evidence"].get("change_id"), change_id)]


def merged_landing(conn: sqlite3.Connection, repo: Any, change_id: Any) -> Optional[dict[str, Any]]:
    """The newest unsuperseded merged ``land_change`` row of (``repo``, ``change_id``) on the caller's ``conn``."""
    rows = _change_rows(conn, _MERGED_LANDINGS_SQL, (), repo, change_id)
    return next((r for r in rows if r.get("is_superseded") is False), None)


_CLOSINGS_SQL = (
    "SELECT * FROM decisions WHERE decision IN ('close_change', 'close_pr') ORDER BY ts DESC, rowid DESC"
)
_CLOSED_FLAGS = ("closed", "change_closed", "change_already_closed")


def closed_record(conn: sqlite3.Connection, repo: Any, change_id: Any) -> Optional[dict[str, Any]]:
    """The newest unsuperseded ``close_change`` (or historical ``close_pr``) row of (``repo``, numbered ``change_id``)
    on the caller's ``conn`` that recorded the Change closed: any result but ``refused`` / ``error``, or one whose
    evidence says it was (e.g. a partial close)."""
    for row in enrich(conn, conn.execute(_CLOSINGS_SQL).fetchall()):
        ev = row["evidence"] if isinstance(row["evidence"], dict) else {}
        number = ev.get("change_id", ev.get("pr_number"))  # historical ``close_pr`` rows named ``pr_number``
        if row.get("is_superseded") is False and _same_repo(ev.get("repo"), repo) and _same_change(number, change_id) \
                and (row.get("result") not in ("refused", "error") or any(ev.get(k) is True for k in _CLOSED_FLAGS)):
            return row
    return None


_RECEIPT_DECISIONS_SQL = f"decision IN ({','.join('?' for _ in MECHANICAL_VERIFY_DECISIONS)})"
_RECEIPTS_SQL = f"SELECT * FROM decisions WHERE {_RECEIPT_DECISIONS_SQL} ORDER BY ts DESC, rowid DESC"
_RECEIPT_EVIDENCE_SQL = f"SELECT rowid, evidence_json FROM decisions WHERE {_RECEIPT_DECISIONS_SQL}"
_ROWS_BY_ROWID_SQL = ("SELECT * FROM decisions WHERE rowid IN (SELECT value FROM json_each(?)) "
                      "ORDER BY ts DESC, rowid DESC")


def _names_target(ev: Any, repo: str, change_id: Any, head_sha: str) -> bool:
    """Whether receipt evidence names (repo, Change, head): a numbered Change by ``pr_number``, a branch by name."""
    if not isinstance(ev, Mapping) or not _same_repo(ev.get("repo"), repo) \
            or str(ev.get("head_sha") or "").lower() != head_sha:
        return False
    return _same_change(ev.get("branch" if isinstance(change_id, str) else "pr_number"), change_id)


def latest_mechanical_verify_receipts(
    repo: Any, change_id: Any, head_sha: Any, *, db_path: Optional[Path] = None,
    only: Optional[Callable[[Mapping[str, Any]], bool]] = None,
) -> Optional[list[dict[str, Any]]]:
    """The newest Mechanical Verification receipt row (active or superseded, enriched) per (workstream, unit) whose
    evidence names exactly ``repo`` (case-insensitive), ``change_id`` and ``head_sha``; whether each passes is for
    `formal.validate_mechanical_verify_receipt`. A row whose ``evidence_json`` is not a strict UTF-8 JSON object
    names no Change: it is skipped, so it neither counts nor hides an older readable receipt nor blocks another
    Change. ``only`` restricts the candidates first (a newer row it rejects never hides an older one it keeps).
    Strictly read-only: an absent `trail.db` or one without its ``decisions`` table yet yields ``[]``, an
    unreadable one ``None`` (callers fail closed). ``ValueError`` on a malformed repo, Change id or head SHA."""
    wanted_repo = validate_repo_path(repo)
    wanted_change = validate_change_id(change_id, forge="local" if isinstance(change_id, str) else "github")
    sha = validate_full_sha(head_sha, "head_sha").lower()
    try:
        path = resolve_db_path(db_path)
        if not trail_db_exists(path):
            return []
        with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
            named = evidence_rowids(conn, _RECEIPT_EVIDENCE_SQL, MECHANICAL_VERIFY_DECISIONS,
                                    lambda ev: _names_target(ev, wanted_repo, wanted_change, sha)
                                    and (only is None or (ev is not None and only(ev))))
            rows = enrich(conn, conn.execute(_ROWS_BY_ROWID_SQL, (json.dumps(named),)).fetchall()) if named else []
    except sqlite3.OperationalError as exc:
        # A `trail.db` whose schema is not created yet holds no receipt; any other error is unreadable.
        return [] if str(exc) == "no such table: decisions" else None
    except (sqlite3.Error, OSError):
        return None
    latest: dict[str, dict[str, Any]] = {}
    for row in rows:
        if _names_target(row["evidence"], wanted_repo, wanted_change, sha):
            latest.setdefault(json.dumps([row.get("workstream"), row["evidence"].get("unit")], default=str), row)
    return list(latest.values())


def mechanical_verify_rows(
    ids: Iterable[str], *, repo: str, workstreams: Iterable[str], db_path: Optional[Path] = None,
) -> Optional[tuple[dict[str, dict[str, Any]], list[str]]]:
    """``(referenced, unreadable)``: the Mechanical Verification receipt rows among ``ids`` (enriched, active or
    superseded; ``evidence`` is ``None`` when ``evidence_json`` is not a JSON object), and the ids of every receipt row
    of ``workstreams`` or of ``repo`` (its registered slug or spelling, case-insensitive) whose ``evidence_json`` is
    not a JSON object. Strictly read-only: an absent `trail.db` yields ``({}, [])``, an unreadable one ``None``."""
    wanted, scope = set(ids), {w for w in workstreams if w}
    slugs = {s.strip().lower() for s in (repo, resolve_repo_slug(repo)) if s and s.strip()}
    try:
        path = resolve_db_path(db_path)
        if not trail_db_exists(path):
            return {}, []
        with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
            raw = conn.execute(_RECEIPTS_SQL, MECHANICAL_VERIFY_DECISIONS).fetchall()
            rows = enrich(conn, raw)
    except (sqlite3.Error, OSError):
        return None
    referenced: dict[str, dict[str, Any]] = {}
    unreadable: list[str] = []
    for stored, row in zip(raw, rows, strict=True):
        evidence = evidence_object(stored["evidence_json"])
        if row["id"] in wanted:
            referenced[str(row["id"])] = {**row, "evidence": evidence}
        if evidence is None and (row.get("workstream") in scope
                                 or str(row.get("repo_slug") or "").strip().lower() in slugs):
            unreadable.append(str(row["id"]))
    return referenced, unreadable
