"""Workstream closure: the start supplies quick mode, the ledger supplies the latest manual Done."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Optional

from .. import ledger
from .audit import read_rows_ro, wanted_workstreams
from .store import parse_iso, resolve_db_path


def workstream_closure_marks_from_trail(workstreams: Iterable[str], *, db_path: Optional[Path] = None,
                                        conn: Optional[sqlite3.Connection] = None) -> dict[str, dict[str, Any]]:
    wanted = wanted_workstreams(workstreams)
    if not wanted:
        return {}
    rows = read_rows_ro(
        resolve_db_path(db_path),
        "SELECT {ws} AS workstream, evidence_json FROM decisions WHERE decision = 'start_workstream' "
        f"AND {{ws}} IN ({','.join('?' for _ in wanted)}) ORDER BY ts DESC, rowid DESC", wanted, conn,
    )
    out: dict[str, dict[str, Any]] = {}
    empty = {"quick": False, "marked_done_at": None, "marked_done_id": None, "card_ids": None}
    for row in rows or []:
        try:
            ev = json.loads(row["evidence_json"] or "{}")
        except ValueError:
            ev = None
        out.setdefault(str(row["workstream"]), {**empty, "quick": isinstance(ev, dict) and ev.get("skip_define") is True})
    for event in ledger.commands(["done"], wanted):
        entry = out.setdefault(event.stream, dict(empty))
        if entry["marked_done_id"] is None:
            entry.update(marked_done_at=parse_iso(event.at).timestamp(), marked_done_id=event.id,
                         card_ids=event.data["card_ids"])
    return out
