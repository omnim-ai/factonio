"""Trail facts needed for pause: Workstream history, board origin and store health."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Callable, Optional, TypeVar

from ..foundation.vocabulary import ORIGIN_DECISIONS
from ..config.config import StoreProblem
from .store import (
    query_trail_ro, read_trail_snapshot, resolve_db_path, row_to_dict, store_errors, trail_health, workstream_column,
)

T = TypeVar("T")


def _require_store(path: Path, *, write_probe: bool = False) -> None:
    problem = trail_health(path, write_probe=write_probe)
    if problem == "missing":
        raise FileNotFoundError(f"no such file: {path.name}")
    if problem is not None:
        raise StoreProblem(path.name, problem)


def known_on(conn: sqlite3.Connection, names: list[str]) -> set[str]:
    col = workstream_column(conn, "decisions")
    from .store import facade
    known = {str(r[0]) for r in conn.execute(f"SELECT DISTINCT {col} FROM decisions WHERE {col} IN "
                                            "(SELECT value FROM json_each(?))", (json.dumps(names),))}
    if missing := set(names) - known:
        known.update(missing & facade()._checked_streams())
    return known


def origin_board_on(conn: sqlite3.Connection, workstream: str) -> tuple[Optional[str], bool]:
    origin = origin_on(conn, workstream)
    evidence = row_to_dict(origin).get("evidence") if origin is not None else None
    board = evidence.get("board") if isinstance(evidence, dict) else None
    return board if isinstance(board, str) and board else None, origin is not None


def origin_on(conn: sqlite3.Connection, workstream: str) -> Optional[sqlite3.Row]:
    col = workstream_column(conn, "decisions")
    return conn.execute(f"SELECT * FROM decisions WHERE decision IN (?, ?) AND {col} = ? ORDER BY ts DESC, rowid DESC "
                        "LIMIT 1", (*ORIGIN_DECISIONS, workstream)).fetchone()


def read_known(workstream: str, read: Callable[[sqlite3.Connection], T], *, db_path: Optional[Path] = None) -> T:
    path = resolve_db_path(db_path)
    with store_errors(workstream):
        _require_store(path)
        with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
            return read(conn)


def repo_slug(workstream: str) -> str:
    """The Workstream's repository from its start entry; refuse when the Trail is unreadable."""
    from .store import facade
    return read_known(workstream, lambda conn: facade().workstream_repos_on_conn(conn, [workstream]).get(workstream, ""))


def require_writable(workstream: Optional[str] = None, *, db_path: Optional[Path] = None) -> None:
    with store_errors(workstream):
        _require_store(resolve_db_path(db_path), write_probe=True)
