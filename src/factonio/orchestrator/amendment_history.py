"""The public Acceptance Contract before and after one authorized Define amendment, recovered read-only (Thin Shell).

`run_documents` keeps both versions when the Card is issued and when it hands over. This reads the Card with its runs, the
records and the versions back; `verification.define_outputs.judge_amendment` decides what they prove.
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
from collections.abc import Mapping
from typing import Any, Optional

from ..config.config import contract_version_path, get_root_hermes_home_path
from ..foundation.run_files import DOCUMENT_MAX_BYTES, read_private
from ..foundation.store_kanban import WORKSTREAM_SELECT, load_runs_by_task, open_kanban_ro, resolve_kanban_db_path
from ..foundation.validators import validate_workstream_slug
from ..trail import query_decisions_in_append_order
from ..verification.define_outputs import (
    ISSUED, OBSERVED_GAPS, SUBMITTED, UNREADABLE, UNRECORDED, AmendmentRevision, Gap, Recorded, decode_record,
    define_card_from_row, judge_amendment,
)
from ..verification.panel_parts.stamps import REPO_LINE_RE, card_header_block
from .run_documents import RECORD_MAX_BYTES, amendment_record_path, board_id, submission_binding

_CARD_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


class AmendmentStoreUnreadable(RuntimeError):
    """The board or the Decision Trail could not be read, so nothing is known about the amendment."""


def _read_record(workstream: str, name: str, kind: str, binding: Mapping[str, Any]) -> Recorded:
    try:
        raw = read_private(get_root_hermes_home_path(), amendment_record_path(workstream, name), RECORD_MAX_BYTES)
    except FileNotFoundError:
        return Gap(UNRECORDED)
    except OSError:
        return Gap(UNREADABLE)
    return decode_record(raw, kind, binding)


def _read_card(card_id: str, board: Optional[str]) -> tuple[Optional[dict[str, Any]], list[dict[str, Any]]]:
    conn = open_kanban_ro(resolve_kanban_db_path(board), strict=True)
    if conn is None:
        return None, []
    with contextlib.closing(conn):
        row = conn.execute(f"SELECT id, title, body, skills, {WORKSTREAM_SELECT} FROM tasks WHERE id = ?", (card_id,)).fetchone()
        return (dict(row), load_runs_by_task(conn, [card_id]).get(card_id, [])) if row else (None, [])


def _identity(row: Optional[Mapping[str, Any]], workstream: str) -> Optional[dict[str, Any]]:
    """The identity fields the Card's own header states, ``None`` unless it is an amendment Card of ``workstream``."""
    card = define_card_from_row(row) if row else None
    if row is None or card is None or card.amendment is None or not card.factory or card.workstream != workstream:
        return None
    repo = REPO_LINE_RE.search(card_header_block(row["body"]))
    return {"workstream": workstream, "repo": repo.group(1) if repo else None, "unit": card.unit,
            "reason": card.amendment.reason, "decision_id": card.amendment.decision_id}


def _spawned(identity: Mapping[str, Any], card_id: str) -> bool:
    """Whether Factonio's own ``spawn_amendment`` row names this Card for the same amendment."""
    keys = ("unit", "reason", "decision_id")
    return any(row["card_id"] == card_id and all(row["evidence"].get(key) == identity[key] for key in keys)
               for row in query_decisions_in_append_order(("spawn_amendment",), workstream=str(identity["workstream"])))


def amendment_revision(workstream: str, card_id: str, *, board: Optional[str] = None) -> AmendmentRevision:
    """The amendment Card ``card_id`` of ``workstream`` with the exact public contract before and after it, read-only.

    Every call reads the board, the records and both versions again. ``ValueError`` when the board has no such authorized
    amendment: a Card only stamped like one was never issued. `AmendmentStoreUnreadable` when that cannot be told."""
    validate_workstream_slug(workstream)
    if not isinstance(card_id, str) or not _CARD_ID_RE.fullmatch(card_id):
        raise ValueError("card_id must be a Kanban Card id")
    home, here = get_root_hermes_home_path(), board_id(board)

    def version(sha256: str) -> Optional[bytes]:
        try:
            return read_private(home, contract_version_path(workstream, sha256), DOCUMENT_MAX_BYTES)
        except OSError:
            return None

    try:
        row, runs = _read_card(card_id, board)
        identity = _identity(row, workstream)
        if identity is None:
            raise ValueError(f"{card_id} is no amendment Card of Workstream {workstream} on this board")
        issued = _read_record(workstream, card_id, ISSUED, {**identity, "board": here, "card_id": card_id})
        proven = not isinstance(issued, Gap) or issued.reason in OBSERVED_GAPS
        if not proven and not _spawned(identity, card_id):
            raise ValueError(f"no record shows that Factonio issued the amendment Card {card_id}")
    except (sqlite3.Error, OSError):
        raise AmendmentStoreUnreadable("the board or the Decision Trail could not be read; try again") from None
    return judge_amendment(
        {**identity, "card_id": card_id}, runs, issued,
        lambda name, run_id: _read_record(workstream, name, SUBMITTED, submission_binding(workstream, card_id, here, name, run_id)),
        version)
