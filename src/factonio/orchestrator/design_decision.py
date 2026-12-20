"""The owner's one decision on a Design Card (Thin Shell, #635): gathers the Card and Trail facts, commits the row
once per Workstream and Design Card through `log_decision_once` and, only for a newly written decision on a Design
Card that still awaits it, asks the Workstream's driving session to continue (`retry_wake.wake_design_driver`) after
the commit. The rule is `metrics.design_decision`'s; eligibility is `design_awaiting`'s on the live governing Trail,
the served action's own."""

from __future__ import annotations

from typing import Any

from ..foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
from ..metrics.design_decision import settled_id
from ..metrics.workstream_summary.governing import public_governing_row
from ..metrics.workstream_summary.projection import design_awaiting
from ..trail import design_decided, governing_decisions_from_trail, log_decision_once
from ..verification.panel import classify_phase_from_card, parse_arena_tag
from .retry_wake import wake_design_driver


def record_design_decision(decision: str, choice: str, *, workstream: str, card_id: str, **fields: Any
                           ) -> tuple[dict[str, Any], str]:
    """Append ``decision`` on Design Card ``card_id`` of ``workstream`` unless that Card already records a Design
    decision there (`design_decided`, compared as stored), in the same Trail write transaction: ``(row, "written" |
    "existing" | "replayed")``; the other choice raises `DesignDecisionConflict` and writes nothing. An idempotency
    key keeps its replay / conflict precedence."""
    return log_decision_once(
        decision, existing=lambda conn: settled_id(choice, design_decided(conn, workstream, card_id), card_id),
        workstream=workstream, card_id=card_id, **fields)


def design_card_awaits(workstream: str, card_id: str, decision_id: str) -> bool:
    """Whether ``card_id`` is a Factonio Design Card of ``workstream`` that awaits the owner (`design_awaiting`, as the
    served action decides it) on the live governing Trail without decision ``decision_id``: a Design another
    effective decision already settled never does. ``False`` on any unreadable board or Trail."""
    rows = governing_decisions_from_trail([workstream]).get(workstream)
    status, tasks, _ = query_workstream_cards(resolve_kanban_db_path(None), workstream=workstream)
    if rows is None or status != "ok":
        return False
    cards = [{**t, "phase": classify_phase_from_card(t), "arena_role": (parse_arena_tag(t.get("body")) or {}).get("role")}
             for t in tasks]
    card = next((c for c in cards if c.get("id") == card_id), None)
    trail_rows = [public_governing_row(r) for r in rows if r.get("id") != decision_id]
    return card is not None and design_awaiting(card, cards, trail_rows)


def record_owner_design_decision(decision: str, choice: str, *, workstream: str, card_id: str, **fields: Any
                                 ) -> tuple[dict[str, Any], bool, bool]:
    """`record_design_decision` for the owner's sidebar action: ``(row, replayed, notified)``. Only a newly written
    row on a Design Card that awaits it attempts the one wake, after the commit; ``notified`` is the host's
    acceptance, never proof that anything started."""
    row, status = record_design_decision(decision, choice, workstream=workstream, card_id=card_id, **fields)
    if status != "written":
        return row, True, False
    ws, card = str(row["workstream"]), str(row["card_id"])
    notified = design_card_awaits(ws, card, str(row["id"])) and wake_design_driver(
        {"decision_id": row["id"], "choice": choice, "card_id": card, "workstream": ws})
    return row, False, notified
