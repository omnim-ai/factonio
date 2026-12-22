"""The trusted completion of a Retry assessment (Thin Shell). The worker's ``kanban_complete`` first records the digest of
the exact result it hands in, while its run is still open (`report_assessment_result`; refused then, the Card does not
complete). When Hermes reports the Card completed, the result its run stored is bound to that run on the Decision Trail,
once, and only if it is the reported one (`rounds.completion_terms`): the stored run alone, which can be edited later,
never proves itself. No read, refresh, restart, confirmation or repeated notification makes or repairs either record, so a
result nothing recorded is not decidable until the Card completes a new run."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Optional

from ..foundation.store_kanban import WORKSTREAM_SELECT, query_workstream_cards, read_task_row, resolve_kanban_db_path
from ..foundation.vocabulary import ASSESS_PHASE, REPORT_ASSESSMENT
from ..trail import claim_completion, completion_recorded_id, log_decision, log_decision_once, new_decision_id, reported_result
from ..verification.panel import classify_phase_from_card
from ..verification.retry_assessment import (
    assessment_result_failures, assessment_stamps, completed_result, creation_agrees, newer_contract, newest_run_id,
    own_records, result_digest,
)
from ..verification.rounds import (
    ASSESSMENT_CONTRACT, COMPLETE_ASSESSMENT, COMPLETION_ACTOR, COMPLETION_RESULT, completion_terms, run_problem,
)
from .common import facade
from .guards import RetryStoreUnavailable, spawn_records

_LOG = logging.getLogger("factonio.assessment_completion")

_COLUMNS = f"id, title, body, skills, status, idempotency_key, {WORKSTREAM_SELECT}"


def report_assessment_result(card_id: str, metadata: Any, db_path: Path) -> None:
    """Record the digest of the result ``metadata`` the worker of assessment Card ``card_id``'s open run is about to
    complete it with. Nothing for an original Card or without an open run; a Trail that cannot take it raises, so the
    completion waits."""
    card = read_task_row(db_path, card_id, _COLUMNS)
    if card is None:
        return
    workstream = str(card["workstream"])
    status, _, runs = query_workstream_cards(db_path, workstream=workstream)
    if status != "ok":  # never an absent run: the completion waits
        raise RetryStoreUnavailable(f"kanban.db is {status}; the assessment result cannot be recorded, retry kanban_complete.")
    listed, rows = runs.get(card_id) or [], spawn_records(workstream, [card_id])
    if not newer_contract(card, rows) or not listed or listed[-1].get("outcome") is not None:
        return
    full_repo = assessment_stamps(card["body"])[0]
    repo: Mapping[str, Any] = (facade().get_repo(full_repo) if full_repo else None) or {}
    run_id = newest_run_id(listed)
    log_decision(REPORT_ASSESSMENT, workstream=workstream, repo_slug=repo.get("slug"), phase="build", card_id=card_id,
                 actor=COMPLETION_ACTOR, why=f"Retry assessment run {run_id} reported its result", result="reported",
                 evidence={"contract": ASSESSMENT_CONTRACT, "assessment_run_id": run_id,
                           "result_sha256": result_digest(metadata, card["body"])})


def _completed(db_path: Path, card_id: str, run_id: int) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
    """``(assessment Card, its result)`` when ``run_id`` is the newest run of a ``done`` assessment Card and the
    Factonio worker's completed one (`run_problem`), as `kanban.db` holds them now; else ``None``."""
    card = read_task_row(db_path, card_id, _COLUMNS)
    if card is None or classify_phase_from_card(card) != ASSESS_PHASE or card.get("status") != "done":
        return None
    _, _, runs = query_workstream_cards(db_path, workstream=str(card["workstream"]))
    listed = runs.get(card_id)
    result = completed_result(listed)
    return (card, result) if result and newest_run_id(listed) == run_id and not run_problem(card_id, run_id, listed) else None


def record_assessment_completion(card_id: str, run_id: int, db_path: Path) -> Optional[str]:
    """Record what run ``run_id`` completed assessment Card ``card_id`` with; the Trail row's id. ``None``, and nothing
    written, for any other Card, an original one (`newer_contract`), a run that did not complete it, a result its Card's
    contract refuses, one its worker did not report before completing (`report_assessment_result`), or a Card its own creation record contradicts. A run already recorded keeps its first record: the
    record and its claim on that run (the Trail's append-only `decision_idempotency`) are one transaction, so a delivery
    that finds the claim without the record knows it was lost and writes none (``DecisionNotFoundError``; with another
    result ``IdempotencyConflictError``)."""
    found = _completed(db_path, card_id, run_id)
    if found is None:
        return None
    card, result = found
    workstream, body = str(card["workstream"]), card["body"]
    rows, (full_repo, _, _) = spawn_records(workstream, [card_id]), assessment_stamps(body)
    repo: Mapping[str, Any] = (facade().get_repo(full_repo) if full_repo else None) or {}
    if not newer_contract(card, rows) or assessment_result_failures(result, body) or not creation_agrees(
            card, rows, repo_slug=repo.get("slug"), key=str(card["idempotency_key"] or "")):
        return None

    row_id, digest = new_decision_id(), result_digest(result, body)

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        recorded = completion_recorded_id(conn, COMPLETE_ASSESSMENT, card_id, run_id)
        if recorded is None:
            if reported_result(conn, card_id, run_id) != digest:
                raise ValueError("the run no longer holds the result its worker reported before it completed")
            claim_completion(conn, card_id, row_id)
        return recorded
    row, _ = log_decision_once(
        COMPLETE_ASSESSMENT, existing=existing, row_id=row_id, workstream=workstream, repo_slug=str(repo["slug"]), phase="build",
        card_id=card_id, actor=COMPLETION_ACTOR, why=f"Retry assessment run {run_id} completed", result=COMPLETION_RESULT,
        idempotency_key=f"{COMPLETE_ASSESSMENT}:{card_id}:{run_id}",
        evidence=completion_terms(card_id, run_id, digest, own_records(card_id, rows)))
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
