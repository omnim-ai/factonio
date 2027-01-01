"""Landing store health and the deferred CI criteria reported by Behavior Checks."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from typing import Any, Optional

from ..config.config import resolve_repo_slug
from ..foundation.store_kanban import continues_from, open_kanban_ro, resolve_kanban_db_path, table_columns
from ..foundation.vocabulary import StateUnknown
from ..trail.store import query_trail_ro, resolve_db_path, trail_db_exists
from ..verification.deferred_criteria import deferral_ci_status, deferred_kinds, store_loss_refusal
from ..verification.rounds import SubjectClaim
from .round_scope import Target, read_landing_round, round_records


def _store_state(probe: Any) -> Optional[str]:
    try:
        return None if probe() else "missing"
    except (sqlite3.Error, OSError):
        return "unreadable or corrupt"


def _kanban_present() -> bool:
    conn = open_kanban_ro(resolve_kanban_db_path(), strict=True)
    if conn is None:
        return False
    with closing(conn):
        table_columns(conn, "tasks", strict=True)
    return True


def _trail_present() -> bool:
    path = resolve_db_path(None)
    if not trail_db_exists(path):
        return False
    with closing(query_trail_ro(path)) as conn:
        conn.execute("SELECT id FROM decisions LIMIT 1").fetchall()
    return True


def land_store_health() -> dict[str, Optional[str]]:
    return {"kanban.db": _store_state(_kanban_present), "trail.db": _store_state(_trail_present)}


def land_store_refusal(full_repo: str, target: Target, claim: Optional[SubjectClaim] = None) -> Optional[str]:
    if lost := store_loss_refusal(land_store_health()):
        return lost
    found = read_landing_round(full_repo, target, claim)
    if not found.readable:
        return "The review record could not be read. Cannot land this change."
    # A deleted Card cannot undo its verdict. A replacement board cannot establish the old pause state.
    try:
        board = open_kanban_ro(resolve_kanban_db_path(), strict=True) if found.review else None
        if found.review and board:
            with closing(board):
                if not continues_from(board, found.review.opened.data.get("board_mark")):
                    return ("The review belongs to a lost or recreated board (kanban.db), or this is an older copy of it. "
                            "Restore the newest backup of the board, or run Verify again.")
        elif found.review:
            return "The reviewed board (kanban.db) is missing; refusing to land."
    except (OSError, sqlite3.Error):
        return "Cannot confirm the reviewed board (kanban.db); refusing to land."
    return None


def bound_deferral(full_repo: str, target: Target, head_sha: str) -> Optional[frozenset[str]]:
    """Every deferral on this exact revision, including a branch since published as a numbered Change."""
    change = target.get("pr_number")
    records, index = round_records(full_repo, resolve_repo_slug(full_repo), change, branch=target.get("branch"))
    kinds: set[str] = set()
    for record in records:
        ev = record.evidence
        if (record.linked_change or ev["pr_number"], ev["head"].lower()) != (change, head_sha.lower()):
            continue
        if not change and ev["branch"] != target["branch"]:
            continue
        for check in index[record.decision_id].checks:
            if check.lane == "behavior" and check.report:
                found = deferred_kinds(check.report.data)
                if found is None:
                    return None
                kinds |= found
    return frozenset(kinds)


DEFERRAL_UNREADABLE = "The Behavior Checks bound to this Change could not be read; refusing to land."


def deferral_gate(facts: dict[str, Any], gate: dict[str, Any], full_repo: str, target: Target, *, forge: str,
                  conclusions: Any) -> tuple[dict[str, Any], Optional[str]]:
    try:
        kinds = bound_deferral(full_repo, target, str(gate.get("head_sha") or ""))
    except (StateUnknown, sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        return gate, DEFERRAL_UNREADABLE
    facts["ci_status"], why = deferral_ci_status(
        facts.get("ci_status"), kinds, forge=forge, checks=gate.get("checks"), check_conclusions=conclusions,
        blocker_categories=gate.get("blocker_categories"))
    return (gate if why is None else {**gate, "blockers": [*(gate.get("blockers") or []), why]}), None
