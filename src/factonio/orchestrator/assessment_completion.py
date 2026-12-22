"""The trusted completion of a Retry assessment (Thin Shell): when Hermes reports the Card completed, the exact result
its run stored is bound to that run on the Decision Trail, once (`rounds.completion_terms`). It is the only writer of that
record: no read, refresh, restart or confirmation ever makes or repairs one, so a result nothing recorded is not
decidable until the Card completes a new run."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import WORKSTREAM_SELECT, query_workstream_cards, read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import ASSESS_PHASE
from ..trail import completion_recorded_id, log_decision_once
from ..verification.panel import classify_phase_from_card
from ..verification.retry_assessment import (
    assessment_result_failures, assessment_stamps, completed_result, creation_agrees, newer_contract, newest_run_id,
    own_records, result_digest,
)
from ..verification.rounds import COMPLETE_ASSESSMENT, COMPLETION_ACTOR, COMPLETION_RESULT, completion_terms
from .common import facade
from .guards import spawn_records

_LOG = logging.getLogger("factonio.assessment_completion")


def _completed(db_path: Path, card_id: str, run_id: int) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
    """``(assessment Card, its result)`` when ``run_id`` is the newest run of a ``done`` assessment Card and completed
    it, as `kanban.db` holds them now; else ``None``."""
    card = read_task_row(db_path, card_id, f"id, title, body, skills, status, idempotency_key, {WORKSTREAM_SELECT}")
    if card is None or classify_phase_from_card(card) != ASSESS_PHASE or card.get("status") != "done":
        return None
    _, _, runs = query_workstream_cards(db_path, workstream=str(card["workstream"]))
    listed = runs.get(card_id)
    result = completed_result(listed)
    return (card, result) if result and newest_run_id(listed) == run_id else None


def record_assessment_completion(card_id: str, run_id: int, db_path: Path) -> Optional[str]:
    """Record what run ``run_id`` completed assessment Card ``card_id`` with; the Trail row's id. ``None``, and nothing
    written, for any other Card, an original one (`newer_contract`), a run that did not complete it, a result its Card's
    contract refuses, or a Card its own creation record contradicts. A run already recorded keeps its first record: the
    record and its claim on that run (the Trail's append-only `decision_idempotency`) are one transaction, so a delivery
    that finds the claim without the record knows it was lost and writes none (``DecisionNotFoundError``; with another
    result ``IdempotencyConflictError``)."""
    found = _completed(db_path, card_id, run_id)
    if found is None:
        return None
    card, result = found
    workstream, body = str(card["workstream"]), card["body"]
    rows, (full_repo, _, _) = spawn_records(workstream), assessment_stamps(body)
    repo: Mapping[str, Any] = (facade().get_repo(full_repo) if full_repo else None) or {}
    if not newer_contract(card, rows) or assessment_result_failures(result, body) or not creation_agrees(
            card, rows, repo_slug=repo.get("slug"), key=str(card["idempotency_key"] or "")):
        return None

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        return completion_recorded_id(conn, COMPLETE_ASSESSMENT, card_id, run_id)
    row, _ = log_decision_once(
        COMPLETE_ASSESSMENT, existing=existing, workstream=workstream, repo_slug=str(repo["slug"]), phase="build",
        card_id=card_id, actor=COMPLETION_ACTOR, why=f"Retry assessment run {run_id} completed", result=COMPLETION_RESULT,
        idempotency_key=f"{COMPLETE_ASSESSMENT}:{card_id}:{run_id}",
        evidence=completion_terms(card_id, run_id, result_digest(result, body), own_records(card_id, rows)))
    return str(row["id"])


def on_task_completed(kwargs: Mapping[str, Any]) -> Optional[str]:
    """`kanban_task_completed`: `record_assessment_completion` of the run Hermes names. A failure is logged and leaves the
    result unrecorded (so undecidable); it never breaks the Kanban transition."""
    from ..repos.worktree_hooks import resolve_hook_board

    card_id, run_id = kwargs.get("task_id"), kwargs.get("run_id")
    if not isinstance(card_id, str) or not card_id or type(run_id) is not int:
        return None
    try:
        board, pinned = resolve_hook_board(kwargs.get("board"))
        return record_assessment_completion(card_id, run_id, pinned or resolve_kanban_db_path(board))
    except Exception as exc:  # a hook never breaks a Kanban transition
        _LOG.warning("factonio assessment completion of %s was not recorded: %s", card_id, type(exc).__name__)
        return None
