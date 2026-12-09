"""Read-only store watermark of the `/v2` read models and its opaque change-feed cursor codec.

The watermark is the newest non-heartbeat `kanban.db` ``task_events`` id (``k``), the newest `trail.db` ``decisions``
rowid (``t``) and ``os.stat`` fingerprints (``f``) of `pr-gates/`, `repos.json`, `harness_approvals.json` and the root
`config.yaml`. Every store is opened ``mode=ro``; nothing is created, migrated, locked for writing or spawned.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from .. import trail
from ..config.config import get_root_hermes_home_path, repos_store_path
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN,
    chunked_in_query,
    open_kanban_ro,
    resolve_kanban_db_path,
)
from ..harness.approval import APPROVALS_FILE
from ..trail.gate_snapshots import gate_snapshots_dir
from ..trail.store import query_trail_ro, trail_db_exists

CURSOR_VERSION = 1
CURSOR_MAX_CHARS = 512
# Fingerprinted sources: `harness_approvals.json`, root `config.yaml`, `pr-gates/`, `repos.json`.
FINGERPRINT_KEYS: tuple[str, ...] = ("a", "c", "g", "r")
ABSENT = "0"
_CURSOR_RE = re.compile(r"[A-Za-z0-9_-]+")
_DIGEST_RE = re.compile(r"[0-9a-f]{16}")
_MAX_ID = 2**63 - 1
STORE_UNAVAILABLE = "a Factonio store (kanban.db, trail.db or a plugin-data file) is unreadable or corrupt"


class StoreUnavailableError(RuntimeError):
    """A store exists but cannot be read (never reported as empty); the message never names a host path."""


@dataclass(frozen=True)
class Watermark:
    k: int
    t: int
    f: tuple[tuple[str, str], ...]  # sorted (FINGERPRINT_KEYS, digest-or-ABSENT) pairs

    def fingerprints(self) -> dict[str, str]:
        return dict(self.f)

    def token(self) -> str:
        """A compact version string that changes whenever any watermark component changes."""
        digest = hashlib.sha256(json.dumps(self.f).encode("utf-8")).hexdigest()[:12]
        return f"{self.k}.{self.t}.{digest}"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _stat_line(name: str, st: os.stat_result) -> str:
    return f"{name}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


def _file_fingerprint(path: Path) -> str:
    try:
        return _digest(_stat_line("", os.stat(path)))
    except (FileNotFoundError, NotADirectoryError):
        return ABSENT


def _dir_fingerprint(path: Path) -> str:
    try:
        with os.scandir(path) as it:
            lines = sorted(_stat_line(e.name, e.stat(follow_symlinks=False)) for e in it)
    except (FileNotFoundError, NotADirectoryError):
        return ABSENT
    return _digest("\n".join(lines))


def _plugin_data_dir() -> Path:
    return repos_store_path().parent


def read_fingerprints() -> tuple[tuple[str, str], ...]:
    """``os.stat``-only fingerprints of the file-backed sources (``ABSENT`` when missing; ``OSError`` otherwise)."""
    return (
        ("a", _file_fingerprint(_plugin_data_dir() / APPROVALS_FILE)),
        ("c", _file_fingerprint(get_root_hermes_home_path() / "config.yaml")),
        ("g", _dir_fingerprint(gate_snapshots_dir())),
        ("r", _file_fingerprint(repos_store_path())),
    )


@contextlib.contextmanager
def open_kanban() -> Iterator[Optional[sqlite3.Connection]]:
    """The active `kanban.db` opened ``mode=ro`` (``None`` when absent; ``sqlite3.Error`` when unusable)."""
    conn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


@contextlib.contextmanager
def open_trail() -> Iterator[Optional[sqlite3.Connection]]:
    """`trail.db` opened ``mode=ro`` (``None`` when absent; ``OSError`` / ``sqlite3.Error`` when unusable)."""
    path = trail.trail_db_path()
    conn = query_trail_ro(path) if trail_db_exists(path) else None
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def has_table(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone() is not None


def kanban_max_event_id(conn: Optional[sqlite3.Connection]) -> int:
    """Newest non-heartbeat ``task_events`` id (``0`` for an absent store or table)."""
    if conn is None or not has_table(conn, "task_events"):
        return 0
    row = conn.execute("SELECT id FROM task_events WHERE kind != 'heartbeat' ORDER BY id DESC LIMIT 1").fetchone()
    return int(row[0]) if row is not None else 0


def trail_max_rowid(conn: Optional[sqlite3.Connection]) -> int:
    if conn is None or not has_table(conn, "decisions"):
        return 0
    return int(conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM decisions").fetchone()[0])


def read_watermark() -> Watermark:
    """The current watermark; `StoreUnavailableError` when any store exists but cannot be read."""
    try:
        with open_kanban() as kconn, open_trail() as tconn:
            return Watermark(kanban_max_event_id(kconn), trail_max_rowid(tconn), read_fingerprints())
    except (sqlite3.Error, OSError) as exc:
        raise StoreUnavailableError(STORE_UNAVAILABLE) from exc


def workstream_versions(conn: Optional[sqlite3.Connection], workstreams: Iterable[str], *, until_k: int,
                        until_t: int, trail_conn: Optional[sqlite3.Connection] = None) -> dict[str, str]:
    """``{workstream: version}``: ``k<newest non-heartbeat task_events id of its cards>`` plus, given a `trail.db`
    connection, ``.t<newest decisions rowid of the workstream or superseding one of its rows>``; ``k0`` / ``t0`` when
    none. Ids above ``until_k`` / ``until_t`` (a concurrent commit past the returned cursor) are not counted."""
    names = sorted(set(workstreams))
    kmax: dict[str, int] = {}
    if conn is not None and names and has_table(conn, "task_events"):
        rows = chunked_in_query(
            conn,
            f"SELECT t.{KANBAN_WORKSTREAM_COLUMN} AS ws, MAX(e.id) AS k FROM task_events e JOIN tasks t "
            f"ON t.id = e.task_id WHERE e.kind != 'heartbeat' AND e.id <= ? "
            f"AND t.{KANBAN_WORKSTREAM_COLUMN} IN ({{placeholders}}) GROUP BY t.{KANBAN_WORKSTREAM_COLUMN}",
            names, prefix_params=(until_k,),
        )
        kmax = {str(r[0]): int(r[1]) for r in rows}
    tmax: dict[str, int] = {}
    if trail_conn is not None and names and has_table(trail_conn, "decisions"):
        col = trail.workstream_column(trail_conn, "decisions")
        own = (f"SELECT {col} AS ws, MAX(rowid) AS t FROM decisions WHERE rowid <= ? AND {col} IN ({{placeholders}}) "
               f"GROUP BY {col}")
        superseding = (f"SELECT d.{col} AS ws, MAX(c.rowid) AS t FROM decisions c JOIN decisions d "
                       f"ON d.id = c.supersedes_id WHERE c.rowid <= ? AND d.{col} IN ({{placeholders}}) GROUP BY d.{col}")
        for sql in (own, superseding):
            for r in chunked_in_query(trail_conn, sql, names, prefix_params=(until_t,)):
                tmax[str(r[0])] = max(tmax.get(str(r[0]), 0), int(r[1]))
    suffix = trail_conn is not None
    return {n: f"k{kmax.get(n, 0)}" + (f".t{tmax.get(n, 0)}" if suffix else "") for n in names}


# --- cursor codec ---------------------------------------------------------------------------------------------


def encode_cursor(mark: Watermark) -> str:
    """Base64url (unpadded) compact JSON ``{"f", "k", "t", "v"}``."""
    body = {"f": dict(mark.f), "k": mark.k, "t": mark.t, "v": CURSOR_VERSION}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("cursor JSON has duplicate keys")
    return dict(pairs)


def _strict_id(value: Any) -> int:
    if type(value) is not int or not 0 <= value <= _MAX_ID:
        raise ValueError("cursor ids must be non-negative integers")
    return value


def _fingerprint_pairs(value: Any) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, dict) or sorted(value) != list(FINGERPRINT_KEYS):
        raise ValueError("cursor fingerprint has the wrong keys")
    for digest in value.values():
        if not isinstance(digest, str) or not (digest == ABSENT or _DIGEST_RE.fullmatch(digest)):
            raise ValueError("cursor fingerprint values must be 16 hex digits or '0'")
    return tuple(sorted(value.items()))


def decode_cursor(text: Any) -> Watermark:
    """Strict inverse of `encode_cursor`: anything that is not exactly a canonical cursor raises ``ValueError``."""
    if not isinstance(text, str) or not 0 < len(text) <= CURSOR_MAX_CHARS or not _CURSOR_RE.fullmatch(text):
        raise ValueError("cursor must be a non-empty base64url string")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (binascii.Error, UnicodeDecodeError, RecursionError, ValueError):
        raise ValueError("cursor is not base64url JSON") from None
    if not isinstance(body, dict) or sorted(body) != ["f", "k", "t", "v"] or type(body["v"]) is not int \
            or body["v"] != CURSOR_VERSION:
        raise ValueError("cursor has the wrong shape or version")
    mark = Watermark(_strict_id(body["k"]), _strict_id(body["t"]), _fingerprint_pairs(body["f"]))
    if encode_cursor(mark) != text:
        raise ValueError("cursor is not in canonical form")
    return mark
