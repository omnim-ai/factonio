"""Admit one specialist rerun (Thin Shell): one fresh isolated Card for one reviewer of the governing Verify round, one
Unit Retry and one reserved ``rerun_specialist`` row. `verification.rounds` and `verification.specialist_rerun` decide.

Everything runs in one `kanban_spawn_lock` hold, the lock Build, Verify, publication and landing write under. The Card
and its row live in two stores, so the Card is created held (``blocked``, never dispatched), then the row is appended,
then the Card is released. Interrupted before the row: an unrecorded Card that cannot run and cost nothing, which the
next request for the same attempt archives. Interrupted after it: a recorded, charged attempt that blocks the review
until repeating the request releases its Card.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from typing import Any, Optional

from ..config.config import in_worker_context, kanban_spawn_lock, resolve_repo_max_retries, resolve_repo_slug
from ..config.config.specialists import brief_sha256, model_selection
from ..foundation.store_kanban import (
    CardStateUnknown, check_card_creation, find_idempotent_task, open_board, query_workstream_cards,
    resolve_kanban_db_path, state_unknown_boundary,
)
from ..foundation.validators import decision_request_fingerprint
from ..foundation.vocabulary import RERUN_OWNER_ONLY_ERROR, RERUN_SPECIALIST_DECISION
from ..metrics.card_scope import read_retry_records
from ..repos.specialist_gate import SpecialistStoreUnavailableError, recorded_subject
from ..trail import IdempotencyConflictError, keyed_decision, log_decision_idempotent, specialist_reruns
from ..verification.merge_only import repair_cards
from ..verification.retry_assessment import amendment_done, assessment_awaiting, bound_decision, build_assessment
from ..verification.retry_charges import epoch_charges, unit_retries
from ..verification.rounds import (
    RERUN_ACTORS, RERUN_RESULT, SubjectClaim, build_rerun_evidence, rerun_refusal, rerun_round_id, round_binding,
)
from ..verification.specialist_rerun import (
    RerunPins, RerunRequest, parse_request, pins_problem, rerun_allowance, reviewer_problem,
)
from .common import facade
from .guards import require_current_build, unit_label
from .rerun_target import governing_receipt, prove_target
from .retry_limit import RetryLimitReached, assessment_state, resolved_mode, retry_decision_rows
from .run_documents import review_input_digests
from .specialists import create_specialist_card, policy_reviewers, specialist_plan
from .verify import create_verify_card, verify_context

Row = Mapping[str, Any]


def rerun_specialist(args: Mapping[str, Any], *, actor: str, plugin_ctx: Any = None, session_id: Optional[str] = None,
                     board: Optional[str] = None) -> dict[str, Any]:
    """Start the one replacement ``args`` (`parse_request`) asks for and return its receipt; ``actor`` is the calling
    surface, never an argument of the request. A worker is refused (``PermissionError``) before anything is read.
    Every refusal is a ``ValueError`` or `StateUnknown` and costs nothing."""
    if in_worker_context(plugin_ctx):
        raise PermissionError(RERUN_OWNER_ONLY_ERROR)
    if actor not in RERUN_ACTORS:
        raise ValueError("unknown rerun origin")
    request = parse_request(args)
    repo = facade().get_repo(request.repo)
    if repo is None:
        raise ValueError(f"Repository {request.repo!r} is not registered with Factonio.")
    with state_unknown_boundary(request.workstream), kanban_spawn_lock(resolve_kanban_db_path(board)):
        try:
            with open_board(board) as conn:
                return _replayed(conn, repo, request, actor) or _admit(conn, repo, request, actor, session_id, board)
        except (sqlite3.Error, OSError, SpecialistStoreUnavailableError) as exc:
            raise CardStateUnknown(f"the rerun's records cannot be read or written ({exc})", request.workstream) from exc


def _receipt(row: Row, *, replayed: bool) -> dict[str, Any]:
    ev = row["evidence"]
    used, limit = ev["budget"]["retries"], ev["budget"]["max_retries"]
    return {"ok": True, "decision_id": row["id"], "round_id": ev["round"]["round_id"], "reviewer_id": ev["reviewer"]["id"],
            "attempt": ev["next"]["attempt"], "card_id": ev["next"]["card_id"], "retries": used,
            "retries_remaining": max(0, limit - used), "max_retries": limit, **({"replayed": True} if replayed else {})}


def _append_fields(repo: Row, request: RerunRequest, actor: str, card_id: str) -> dict[str, Any]:
    return {"workstream": request.workstream, "repo_slug": str(repo["slug"]), "phase": "verify", "card_id": card_id,
            "actor": actor, "why": request.why, "result": RERUN_RESULT}


def _replayed(conn: Any, repo: Row, request: RerunRequest, actor: str) -> Optional[dict[str, Any]]:
    """The original receipt of a committed ``idempotency_key``, its Card released if that was interrupted; a key bound
    to any other request is `IdempotencyConflictError`."""
    found = None if request.idempotency_key is None else keyed_decision(request.idempotency_key)
    if found is None:
        return None
    bound, row = found
    if row["decision"] == RERUN_SPECIALIST_DECISION:
        unit = row["evidence"]["round"]["unit"] if request.unit is None else request.unit
        fields = _append_fields(repo, request, actor, row["card_id"])
        if bound == decision_request_fingerprint(decision=RERUN_SPECIALIST_DECISION, evidence=request.terms(
                unit, str(repo["slug"])), **{**fields, "repo_slug": resolve_repo_slug(fields["repo_slug"])}):
            _release(conn, request.workstream, row["card_id"])
            return _receipt(row, replayed=True)
    raise IdempotencyConflictError("idempotency_key was already used for a different request")


def _release(conn: Any, workstream: str, card_id: str) -> None:
    """Let the held Card of a recorded attempt run; one that already ran, ended or is gone is left alone."""
    from hermes_cli import kanban_db

    held = conn.execute("SELECT 1 FROM tasks t WHERE id = ? AND status = 'blocked' AND NOT EXISTS "
                        "(SELECT 1 FROM task_runs r WHERE r.task_id = t.id)", (card_id,)).fetchone()
    if held is None:
        return
    check_card_creation(conn, workstream)  # a pause recorded since keeps it held
    if not kanban_db.unblock_task(conn, card_id):
        raise CardStateUnknown(f"rerun Card {card_id} is recorded but still held; repeat the request", workstream)


def _discard(conn: Any, card_id: str) -> None:
    """Archive a held Card no row records. When that cannot be told it stays held: it never runs unrecorded."""
    from hermes_cli import kanban_db

    try:
        if all(r["card_id"] != card_id for r in specialist_reruns()):
            kanban_db.archive_task(conn, card_id)
    except (sqlite3.Error, OSError):
        facade().logger.warning("factonio rerun: held Card %s could not be archived", card_id)


def _plan(repo: Row, request: RerunRequest, row: Row, roster: Row, binding: Row, session_id: Optional[str],
          board: Optional[str]) -> tuple[dict[str, Any], Row]:
    """``(context, Card plan entry)`` of the replacement, once every input is proven the one the round reviewed."""
    live = prove_target(repo, request.change_id, binding)
    ctx = verify_context(dict(repo), request.workstream, binding["target"].get("pr_number"), live.local,
                         head_sha=binding["head_sha"], impl_card_id=binding["parent"], run_hint=None,
                         session_id=session_id, board=board, gate=governing_receipt(repo, binding), unit=binding["unit"])
    reviewers = policy_reviewers(repo)
    plan = specialist_plan(ctx, reviewers, binding["base_branch"], only=request.reviewer_id) or {}
    pins = row["evidence"].get("review_pins")
    inputs = pins.get("inputs") if isinstance(pins, Mapping) else None
    problem = pins_problem(
        RerunPins(**{k: binding[k] for k in ("head_sha", "base_branch", "base_commit", "diff_base_sha", "policy_revision")},
                  inputs=inputs if isinstance(inputs, Mapping) else {}),
        RerunPins(live.head_sha, live.base_branch, live.base_commit, live.diff_base_sha, plan.get("policy_revision"),
                  review_input_digests(ctx)))
    entry = next(iter(plan.get("entries") or ()), None)
    current = None if entry is None else {
        "role": entry["reviewer"]["role"], "brief_sha256": brief_sha256(entry["reviewer"]["brief"]),
        "model_selection": model_selection(entry["reviewer"])["selection"], "model": entry["model"]["resolved"]}
    problem = problem or reviewer_problem(next(r for r in roster["reviewers"] if r["id"] == request.reviewer_id), current)
    if problem is not None or entry is None:
        raise ValueError(problem)
    return ctx, entry


def _guard_limit(workstream: str, board: Optional[str], repo: Row, unit: Optional[str],
                 builds: list[dict[str, Any]], tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> tuple[dict[str, Any], Optional[str]]:
    """``({retries, max_retries}, budget epoch)`` of the Unit once one more specialist rerun is spent, or
    `RetryLimitReached` (`specialist_rerun.rerun_allowance`), starting or reusing the one assessment Card when the limit
    can be assessed. An assessment of the newest Build the owner has not decided on is waited for below the limit too.
    Must run under `kanban_spawn_lock`, after every other check: only a valid request may start an assessment."""
    limit, records = resolve_repo_max_retries(repo), read_retry_records()
    if records.reruns is None:
        raise ValueError("trail.db is unreadable; the Retries this Unit used are unknown.")
    entry = unit_retries(tasks, runs, records, max_retries=limit, implicit_unit=True)["by_unit"].get(unit)
    tasks = repair_cards(tasks, records.merge_only)
    builds, mode, used = repair_cards(builds, records.merge_only), resolved_mode(workstream, tasks, runs), \
        int((entry or {}).get("retries") or 0)
    decision = bound_decision(retry_decision_rows(workstream), repo=repo, workstream=workstream, unit=unit,
                              tasks=tasks, runs=runs) if builds else None
    allowance = rerun_allowance(
        builds, runs, limit, decision, entry=entry, amendment_done=amendment_done(tasks, decision, workstream, unit),
        mode=mode, epoch_used=0 if decision is None else epoch_charges(records, workstream, unit, decision["id"]))
    payload: dict[str, Any] = {"unit": unit, "retries_used": used, "max_retries": limit, "assessment_task_id": None,
                               "decision_id": decision["id"] if decision else None, "awaiting": allowance.awaiting}
    waiting = build_assessment(tasks, unit, str(builds[-1]["id"])) if builds else None
    if waiting is not None and (decision is None or decision["assessment_card_id"] != str(waiting["id"])):
        payload.update(awaiting=assessment_awaiting(waiting.get("status")), assessment_task_id=str(waiting["id"]))
    elif allowance.allowed:
        return {"retries": used + 1, "max_retries": limit}, allowance.epoch
    elif allowance.assess:
        payload.update(assessment_state(workstream, board, repo, unit, tasks, runs, builds, payload, mode, []))
    reason = allowance.reason or "the Unit waits for a Retry-limit decision"
    card = f" on assessment Card {payload['assessment_task_id']}" if payload["assessment_task_id"] else ""
    raise RetryLimitReached(f"{unit_label(unit)}: {reason}. No specialist rerun was started (awaiting: "
                            f"{payload['awaiting']}{card}).", payload)


def _admit(conn: Any, repo: Row, request: RerunRequest, actor: str, session_id: Optional[str],
           board: Optional[str]) -> dict[str, Any]:
    workstream = request.workstream
    check_card_creation(conn, workstream)  # the pause gate, before anything else is judged
    for record in specialist_reruns():  # an interrupted admission of this round starts first, then controls
        if record["workstream"] == workstream and rerun_round_id(record) == request.round_id:
            _release(conn, workstream, record["card_id"])
    target = {"pr_number": request.change_id} if isinstance(request.change_id, int) else {"branch": request.change_id}
    row, roster, decided = recorded_subject(repo, target, SubjectClaim(workstream=workstream, unit=request.unit))
    if row["id"] != request.round_id:
        raise ValueError(f"Verify round {row['id']} decides this Unit now, not {request.round_id}; read its status again")
    reviewer = next((r for r in decided if r["id"] == request.reviewer_id), None)
    refusal = rerun_refusal(reviewer, state=str((reviewer or {}).get("state")), expected_attempt=request.expected_attempt)
    if refusal is not None or reviewer is None:
        raise ValueError(refusal)
    binding = round_binding(row, roster, str(repo["repo"]))
    if binding["workstream"] != workstream:
        raise ValueError(f"Verify round {row['id']} does not belong to Workstream {workstream}")
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status != "ok":
        raise CardStateUnknown(f"kanban.db is {status}", workstream)
    builds = require_current_build(tasks, binding)
    ctx, entry = _plan(repo, request, row, roster, binding, session_id, board)
    budget, epoch = _guard_limit(workstream, board, repo, binding["unit"], builds, tasks, runs)
    ctx["held_key"] = f"specialist-rerun:{row['id']}:{request.reviewer_id}:{request.expected_attempt + 1}"
    left_over = find_idempotent_task(resolve_kanban_db_path(board), ctx["held_key"])
    if left_over is not None:  # this attempt is not recorded, so its Card is an interrupted request's
        _discard(conn, left_over)
    card_id = create_specialist_card(ctx, conn, entry, create_verify_card)
    try:
        recorded, _ = log_decision_idempotent(
            RERUN_SPECIALIST_DECISION, **_append_fields(repo, request, actor, card_id),
            evidence=build_rerun_evidence(
                binding=binding, reviewer=reviewer, change_id=request.change_id, prior_attempt=request.expected_attempt,
                prior_card_id=reviewer["card_id"], card_id=card_id, budget_epoch=epoch, budget=budget),
            request_evidence=request.terms(binding["unit"], str(repo["slug"])), idempotency_key=request.idempotency_key)
    except BaseException:
        _discard(conn, card_id)
        raise
    _release(conn, workstream, card_id)
    facade().auto_subscribe_task(conn, card_id, session_id=ctx["session_id"])
    return _receipt(recorded, replayed=False)
