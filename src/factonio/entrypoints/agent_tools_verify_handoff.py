"""The Verify handoff gate: a worker's ``kanban_complete`` on its own Code Check / Behavior Check Card is blocked until
its metadata is a complete Verdict report (`findings_ledger.verify_handoff_failures`)."""

from __future__ import annotations

import json
import os
from contextlib import closing
from typing import Any, Optional

from ..foundation.store_kanban import open_kanban_ro, resolve_kanban_db_path
from ..trail import scrub_public
from ..verification.findings_ledger import (
    VERIFY_HANDOFF_PREFIX, parse_prior_findings_stamp, verify_handoff_failures, verify_handoff_message,
)
from ..verification.panel_parts.stamps import classify_phase

_LANE_OF_PHASE = {"verify-code": "code", "verify-behavior": "behavior"}


def load_verify_card(card_id: str) -> Optional[tuple[str, str]]:
    """``(lane, body)`` of a Card carrying the Code Check or Behavior Check skill, read-only; ``None`` for any other
    Card, an absent row or an absent `kanban.db`."""
    conn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
    if conn is None:
        return None
    with closing(conn):
        row = conn.execute("SELECT body, skills FROM tasks WHERE id = ?", (card_id,)).fetchone()
    lane = _LANE_OF_PHASE.get(classify_phase({"skills": row["skills"]})) if row is not None else None
    return (lane, str(row["body"] or "")) if lane is not None else None


def _metadata(args: Any) -> Any:
    """The call's ``metadata``: an object as given, a JSON text decoded (undecodable: ``None``)."""
    value = args.get("metadata") if isinstance(args, dict) else None
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def verify_handoff_directive(args: Any) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for ``kanban_complete`` of the worker's own Verify Card (``None`` for any other Card
    or no Card)."""
    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    card = load_verify_card(card_id) if card_id else None
    if card is None:
        return None
    lane, body = card
    failures = verify_handoff_failures(lane, parse_prior_findings_stamp(body), _metadata(args))
    return {"action": "block", "message": verify_handoff_message(failures)} if failures else None


def verify_handoff_gate(args: Any) -> Optional[dict[str, Any]]:
    """`verify_handoff_directive`, failing closed: any error blocks the completion."""
    try:
        return verify_handoff_directive(args)
    except Exception as exc:
        return {"action": "block", "message": f"{VERIFY_HANDOFF_PREFIX} gate failed closed: {scrub_public(str(exc))}"}
