"""`summaries.db` I/O shell: a WAL SQLite cache + durable queue of opt-in `factonio_summary` results.

Lives at `<root HERMES_HOME>/plugin-data/factonio/summaries.db`, separate from the append-only `trail.db`.
Readers open it `?mode=ro` (never creating it) and fail closed to empty results on a missing, unreadable,
directory or corrupt file; writers serialize schema init on a `summaries.db.lock` sidecar `flock`. Rows are
keyed by `PRIMARY KEY (kind, entity_key, input_digest)` so enqueues are idempotent `INSERT OR IGNORE`s.
The DB path is looked up through the `summaries` facade at call time (`summaries.summaries_db_path`).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import sys
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, Iterable, Iterator, Mapping, Optional

try:
    import fcntl
except ImportError:  # non-POSIX: the in-process lock alone serializes init
    fcntl = None  # type: ignore[assignment]

from ..config import PLUGIN_ID, get_root_hermes_home_path
from . import core

logger = logging.getLogger(__name__)

DB_NAME = "summaries.db"
BUSY_TIMEOUT_MS = 5000
CLAIM_LEASE_S = 60.0
_INIT_LOCK = threading.Lock()

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS summaries (
    kind TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    repo_slug TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'ready', 'failed')),
    input_json TEXT NOT NULL,
    output_json TEXT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    claimed_until REAL NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (kind, entity_key, input_digest)
);
CREATE INDEX IF NOT EXISTS idx_summaries_due ON summaries(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_summaries_entity ON summaries(kind, entity_key, updated_at);
"""


def facade() -> ModuleType:
    """The `summaries` package module, where the patchable `summaries_db_path` seam is looked up."""
    return sys.modules[__name__.rpartition(".")[0]]


def summaries_db_path() -> Path:
    """Location of the summary cache (always under the root HERMES_HOME)."""
    return get_root_hermes_home_path() / "plugin-data" / PLUGIN_ID / DB_NAME


def resolve_db_path(db_path: Optional[Path]) -> Path:
    return Path(db_path) if db_path is not None else Path(facade().summaries_db_path())


def _now(now: Optional[float]) -> float:
    return time.time() if now is None else float(now)


# --- read-only side ---------------------------------------------------------------------------------


def open_summaries_ro(path: Path) -> Optional[sqlite3.Connection]:
    """``mode=ro`` connection, or ``None`` when the file is absent, not a regular file, or will not open."""
    try:
        if not path.is_file():
            return None
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT_MS / 1000)
    except (OSError, sqlite3.Error):
        return None
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _reading(db_path: Optional[Path]) -> Iterator[Optional[sqlite3.Connection]]:
    conn = open_summaries_ro(resolve_db_path(db_path))
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def _decode(kind: str, output_json: Any) -> Any:
    try:
        return core.sanitize_served_entry(kind, json.loads(output_json))
    except (TypeError, ValueError):
        return None


_KEY_CHUNK = 500


def _ready_rows(conn: sqlite3.Connection, kind: str, keys: Optional[list[str]]) -> list[sqlite3.Row]:
    """`ready` rows of ``kind`` (all, or those in ``keys`` in chunks of `_KEY_CHUNK`), oldest first."""
    sql = "SELECT entity_key, output_json, updated_at FROM summaries WHERE kind = ? AND status = 'ready'"
    if keys is None:
        return conn.execute(sql + " ORDER BY updated_at ASC", (kind,)).fetchall()
    rows: list[sqlite3.Row] = []
    for start in range(0, len(keys), _KEY_CHUNK):
        chunk = keys[start:start + _KEY_CHUNK]
        rows += conn.execute(sql + f" AND entity_key IN ({', '.join('?' * len(chunk))})", (kind, *chunk)).fetchall()
    return sorted(rows, key=lambda r: r["updated_at"])


def read_ready(kind: str, entity_keys: Optional[Iterable[str]] = None, *,
               db_path: Optional[Path] = None) -> dict[str, Any]:
    """``{entity_key: barrier-rechecked payload}`` of the latest `ready` row per entity (``{}`` on any failure).

    Name kinds map to the name string, attention kinds to ``{"headline", "detail"}``; rows failing the
    read-time re-check are omitted. Never creates `summaries.db`.
    """
    core.normalize_kind(kind)
    keys = None if entity_keys is None else sorted({k for k in entity_keys if isinstance(k, str)})
    if keys == []:
        return {}
    out: dict[str, Any] = {}
    try:
        with _reading(db_path) as conn:
            for row in [] if conn is None else _ready_rows(conn, kind, keys):
                value = _decode(kind, row["output_json"])
                if value is not None:
                    out[row["entity_key"]] = value
    except sqlite3.Error as exc:
        logger.debug("summaries.db read failed: %s", exc)
        return {}
    return out


def lookup_digest(kind: str, entity_key: str, input_digest: str, *,
                  db_path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """``{"status", "payload"}`` of one row (payload re-checked; ``None`` unless ready), else ``None``."""
    try:
        with _reading(db_path) as conn:
            row = None if conn is None else conn.execute(
                "SELECT status, output_json FROM summaries WHERE kind = ? AND entity_key = ? AND input_digest = ?",
                (kind, entity_key, input_digest),
            ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    payload = _decode(kind, row["output_json"]) if row["status"] == "ready" else None
    return {"status": row["status"], "payload": payload}


def has_due_pending(*, now: Optional[float] = None, db_path: Optional[Path] = None) -> bool:
    """True when an unclaimed `pending` row is due; ``False`` on a missing or unreadable DB."""
    at = _now(now)
    try:
        with _reading(db_path) as conn:
            row = None if conn is None else conn.execute(
                "SELECT 1 FROM summaries WHERE status = 'pending' AND next_attempt_at <= ? AND claimed_until <= ? "
                "LIMIT 1", (at, at),
            ).fetchone()
    except sqlite3.Error:
        return False
    return row is not None


# --- write side -------------------------------------------------------------------------------------


@contextmanager
def _init_guard(path: Path) -> Iterator[None]:
    with _INIT_LOCK, open(path.with_name(path.name + ".lock"), "a") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def open_summaries_rw(path: Optional[Path] = None) -> sqlite3.Connection:
    """Writable WAL connection (``busy_timeout=5000``), creating the schema under the sidecar lock."""
    target = resolve_db_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with _init_guard(target):
        conn = sqlite3.connect(str(target), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
        try:
            conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA_SQL)
        except sqlite3.Error:
            conn.close()
            raise
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _writing(db_path: Optional[Path]) -> Iterator[sqlite3.Connection]:
    """One ``BEGIN IMMEDIATE`` transaction, committed on success and rolled back on error."""
    with closing(open_summaries_rw(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")


def prepared_key(kind: str, entity_key: str, fields: Mapping[str, Any]) -> tuple[dict[str, Any], str]:
    """``(prepared input, digest)`` after validating ``kind`` and ``entity_key``."""
    core.validate_entity_key(entity_key)
    prepared = core.prepare_summary_input(kind, fields)
    return prepared, core.compute_input_digest(prepared)


def enqueue_summary(kind: str, entity_key: str, fields: Mapping[str, Any], *, repo_slug: Optional[str] = None,
                    now: Optional[float] = None, db_path: Optional[Path] = None) -> Optional[str]:
    """Idempotently queue a `pending` row; returns its digest, or ``None`` when the store is unwritable.

    Callers must only enqueue when the opt-in `summary` model is configured (`worker.enqueue_if_enabled`).
    Invalid ``kind`` / ``entity_key`` / ``fields`` raise ``ValueError``.
    """
    prepared, digest = prepared_key(kind, entity_key, fields)
    at = _now(now)
    try:
        with _writing(db_path) as conn:
            conn.execute(
                "INSERT OR IGNORE INTO summaries (kind, entity_key, input_digest, repo_slug, status, input_json, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
                (kind, entity_key, digest, str(repo_slug or ""), core.canonical_json(prepared), at, at),
            )
    except (OSError, sqlite3.Error) as exc:
        logger.debug("summaries.db enqueue failed: %s", exc)
        return None
    return digest


def _claimed(row: sqlite3.Row) -> dict[str, Any]:
    return {"kind": row["kind"], "entity_key": row["entity_key"], "input_digest": row["input_digest"],
            "repo_slug": row["repo_slug"], "input": json.loads(row["input_json"]), "attempts": row["attempts"]}


def claim_due_pending(*, limit: int = 8, now: Optional[float] = None, lease_s: float = CLAIM_LEASE_S,
                      db_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """Lease up to ``limit`` due `pending` rows (oldest first); ``[]`` when `summaries.db` does not exist."""
    target = resolve_db_path(db_path)
    if not target.is_file():
        return []
    at = _now(now)
    with _writing(target) as conn:
        rows = conn.execute(
            "SELECT * FROM summaries WHERE status = 'pending' AND next_attempt_at <= ? AND claimed_until <= ? "
            "ORDER BY next_attempt_at ASC, created_at ASC LIMIT ?", (at, at, max(0, int(limit))),
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE summaries SET claimed_until = ? WHERE kind = ? AND entity_key = ? AND input_digest = ?",
                (at + lease_s, row["kind"], row["entity_key"], row["input_digest"]),
            )
    return [_claimed(row) for row in rows]


def release_claim(kind: str, entity_key: str, input_digest: str, *, db_path: Optional[Path] = None) -> bool:
    """Drop the lease on a `pending` row without counting an attempt (due again immediately)."""
    with _writing(db_path) as conn:
        cur = conn.execute(
            "UPDATE summaries SET claimed_until = 0 WHERE kind = ? AND entity_key = ? AND input_digest = ? "
            "AND status = 'pending'", (kind, entity_key, input_digest),
        )
        return cur.rowcount == 1


def _checked_payload(kind: str, payload: Any) -> str:
    """Canonical JSON of a payload that passes the served-entry re-check, else ``ValueError``."""
    if core.sanitize_served_entry(kind, payload) is None:
        raise ValueError(f"{kind} payload fails the summary output contract")
    return core.canonical_json(dict(payload))


def mark_ready(kind: str, entity_key: str, input_digest: str, payload: Mapping[str, Any], *,
               now: Optional[float] = None, db_path: Optional[Path] = None) -> bool:
    """Store a validated payload on a `pending` row (one more attempt); ``False`` if no pending row matched."""
    output = _checked_payload(kind, payload)
    with _writing(db_path) as conn:
        cur = conn.execute(
            "UPDATE summaries SET status = 'ready', output_json = ?, attempts = attempts + 1, claimed_until = 0, "
            "last_error = '', updated_at = ? WHERE kind = ? AND entity_key = ? AND input_digest = ? "
            "AND status = 'pending'", (output, _now(now), kind, entity_key, input_digest),
        )
        return cur.rowcount == 1


def mark_retry_or_failed(kind: str, entity_key: str, input_digest: str, error: Any, *,
                         now: Optional[float] = None, db_path: Optional[Path] = None) -> Optional[str]:
    """Count a failed attempt: back to `pending` with backoff, or `failed` after `MAX_SUMMARY_ATTEMPTS`.

    Returns the new status, or ``None`` when no `pending` row matched.
    """
    at = _now(now)
    key = (kind, entity_key, input_digest)
    with _writing(db_path) as conn:
        row = conn.execute(
            "SELECT attempts FROM summaries WHERE kind = ? AND entity_key = ? AND input_digest = ? "
            "AND status = 'pending'", key,
        ).fetchone()
        if row is None:
            return None
        attempts = int(row["attempts"]) + 1
        status = core.status_after_failure(attempts)
        conn.execute(
            "UPDATE summaries SET status = ?, attempts = ?, next_attempt_at = ?, claimed_until = 0, last_error = ?, "
            "updated_at = ? WHERE kind = ? AND entity_key = ? AND input_digest = ?",
            (status, attempts, at + core.retry_backoff_seconds(attempts), core.clip_error(error), at, *key),
        )
    return status


def put_ready_sync(kind: str, entity_key: str, fields: Mapping[str, Any], payload: Mapping[str, Any], *,
                   repo_slug: Optional[str] = None, now: Optional[float] = None,
                   db_path: Optional[Path] = None) -> str:
    """Cache a synchronously produced payload as `ready` (new row, or upgrading a `pending` one); its digest.

    Existing `ready` and `failed` rows are never overwritten.
    """
    prepared, digest = prepared_key(kind, entity_key, fields)
    output = _checked_payload(kind, payload)
    at = _now(now)
    with _writing(db_path) as conn:
        conn.execute(
            "INSERT INTO summaries (kind, entity_key, input_digest, repo_slug, status, input_json, output_json, "
            "attempts, created_at, updated_at) VALUES (?, ?, ?, ?, 'ready', ?, ?, 1, ?, ?) "
            "ON CONFLICT (kind, entity_key, input_digest) DO UPDATE SET status = 'ready', "
            "output_json = excluded.output_json, attempts = summaries.attempts + 1, claimed_until = 0, "
            "updated_at = excluded.updated_at WHERE summaries.status = 'pending'",
            (kind, entity_key, digest, str(repo_slug or ""), core.canonical_json(prepared), output, at, at),
        )
    return digest
