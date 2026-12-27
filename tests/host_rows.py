"""One look at a disposable board and Decision Trail, for the ``writes`` suite of `check_sdk_host`.

``python3 -B host_rows.py BOARD TRAIL`` prints it from a process of its own, which has nothing of Hermes, Factonio or the
witness. It only reads: a store that is missing stays missing.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any


def store(path: Path) -> dict[str, Any] | None:
    """Which file it is, the rows of each table, a digest of the schema and SQLite's own check. ``None`` where there is no file."""
    if not path.exists():
        return None
    held = path.stat()
    with contextlib.closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")  # one snapshot for all of it
        schema = [tuple(row) for row in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name")]
        names = [name for kind, name, *_ in schema if kind == "table" and not name.startswith("sqlite_")]
        return {"file": f"{held.st_dev}:{held.st_ino}", "rows": {name: [dict(row) for row in conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid')] for name in names},
                "schema": hashlib.sha256(repr(schema).encode()).hexdigest(),
                "integrity": [row[0] for row in conn.execute("PRAGMA integrity_check")]}


def look(board: str, trail: str) -> dict[str, Any]:
    """Both stores, and the names of all databases in the home, so that one made elsewhere shows too."""
    home = Path(board).parent
    names = (path.relative_to(home).as_posix() for path in home.rglob("*.db"))
    return {"board": store(Path(board)), "trail": store(Path(trail)), "databases": sorted(name for name in names if not name.startswith("plugins/"))}


if __name__ == "__main__":
    print(json.dumps(look(*sys.argv[1:]), default=repr))
