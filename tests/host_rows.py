"""One look at a disposable board and Decision Trail, for the ``writes`` suite of `check_sdk_host`.

``python3 -B host_rows.py BOARD TRAIL`` prints it from a process of its own, which has nothing of Hermes, Factonio or the
witness. It only reads: a store that is missing stays missing. `host_probe` shares how it opens a store and reads tables.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any


ASIDE = (".copy", ".kept")  # an equal board, and the board itself while something else is in its place


def reading(path: Path, row: Any = None) -> contextlib.closing[sqlite3.Connection]:
    """A connection to this file, by its absolute path, that makes its rows this way. It can neither write nor create."""
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    conn.row_factory = row
    return contextlib.closing(conn)


def rows(conn: sqlite3.Connection, names: Iterable[str], order: str = "") -> dict[str, list[Any]]:
    """All rows of each of these tables, in the order that this clause asks for or in SQLite's own."""
    return {name: conn.execute(f'SELECT * FROM "{name}" {order}').fetchall() for name in names}


def store(path: Path) -> dict[str, Any] | None:
    """Which file it is, the rows of each table, the last ids given out, a digest of the schema and SQLite's own check. ``None``
    where there is no file."""
    if not path.exists():
        return None
    held = path.stat()
    with reading(path.resolve(), sqlite3.Row) as conn:
        conn.execute("BEGIN")  # one snapshot for all of it
        schema = [tuple(row) for row in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name")]
        names = [name for kind, name, *_ in schema if kind == "table" and not name.startswith("sqlite_")]
        given = [name for _, name, *_ in schema if name == "sqlite_sequence"]
        return {"file": f"{held.st_dev}:{held.st_ino}", "given": {name: last for table in rows(conn, given).values() for name, last in map(tuple, table)},
                "rows": {name: [dict(row) for row in found] for name, found in rows(conn, names, "ORDER BY rowid").items()},
                "schema": hashlib.sha256(repr(schema).encode()).hexdigest(),
                "integrity": [row[0] for row in conn.execute("PRAGMA integrity_check")]}


def journal(path: Path) -> str | None:
    """The journal mode that the file is in."""
    if not path.exists():
        return None
    with reading(path.resolve()) as conn:
        return str(conn.execute("PRAGMA journal_mode").fetchone()[0])


def look(board: str, trail: str) -> dict[str, Any]:
    """Both stores, the board's files that a fixture has set aside, and the names of all databases in the home, so that one made
    elsewhere shows too."""
    home = Path(board).parent
    names = (path.relative_to(home).as_posix() for path in home.rglob("*.db"))
    aside = {path.name: store(path) for end in ASIDE if (path := Path(board).with_suffix(end)).exists()}
    return {"board": store(Path(board)), "journal": journal(Path(board)), "aside": aside, "trail": store(Path(trail)), "databases": sorted(name for name in names if not name.startswith("plugins/"))}


if __name__ == "__main__":
    print(json.dumps(look(*sys.argv[1:]), default=repr))
