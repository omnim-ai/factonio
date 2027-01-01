"""Ledger origins. The Trail connection is a lock and health check, not a source of Workstream facts."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Callable, Optional, TypeVar

from .. import ledger
from ..config.config import StoreProblem
from ..foundation.store_kanban import resolve_board
from ..ledger.plans import governing_plan, origin_of as origin_of
from .store import query_trail_ro, read_trail_snapshot, resolve_db_path, store_errors, trail_health

T = TypeVar("T")


def _require_store(path: Path, *, write_probe: bool = False) -> None:
    problem = trail_health(path, write_probe=write_probe)
    if problem == "missing":
        raise FileNotFoundError(f"no such file: {path.name}")
    if problem is not None:
        raise StoreProblem(path.name, problem)


def known_on(conn: sqlite3.Connection, names: list[str]) -> set[str]:
    if len(names) == 1:
        return set(names) if origin_on(conn, names[0]) else set()
    histories = ledger.histories("request.accepted")
    return {name for name in names if origin_of(histories.get(name, []))}


def origin_on(conn: sqlite3.Connection, workstream: str) -> ledger.Event | None:
    return origin_of(ledger.read(workstream))


def origin_board_on(conn: sqlite3.Connection, workstream: str) -> tuple[Optional[str], bool]:
    origin = origin_on(conn, workstream)
    return (resolve_board(origin.data.get("board", "")), True) if origin else (None, False)


def read_known(workstream: str, read: Callable[[sqlite3.Connection], T], *, db_path: Optional[Path] = None) -> T:
    path = resolve_db_path(db_path)
    with store_errors(workstream):
        _require_store(path)
        with closing(query_trail_ro(path)) as conn, read_trail_snapshot(conn):
            return read(conn)


def put_away(workstream: str) -> bool:
    from ..ledger.closures import archived
    return archived(ledger.read(workstream))


def repo_slug(workstream: str) -> str:
    origin = governing_plan(ledger.read(workstream)).origin
    return origin.data["repo"] if origin else ""


def require_writable(workstream: Optional[str] = None, *, db_path: Optional[Path] = None) -> None:
    with store_errors(workstream):
        _require_store(resolve_db_path(db_path), write_probe=True)
