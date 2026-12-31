"""Admit one specialist rerun (Thin Shell): one fresh isolated Card for one reviewer of the governing Verify round, one
Unit Retry and one reserved ``rerun_specialist`` row. `verification.rounds` and `verification.specialist_rerun` decide.

Everything runs in one `kanban_spawn_lock` hold, the lock Build, Verify, publication and landing write under. The Card
and its row live in two stores, so the Card is created held (``blocked``, never dispatched), then the row is appended,
then the Card is released. Interrupted before the row: an unrecorded Card that cannot run and cost nothing, which the
next request for the same attempt archives. Interrupted after it: a recorded, charged attempt that blocks the review
until repeating the request releases its Card.
"""

from __future__ import annotations

import contextlib
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import partial
from typing import Any, Optional

from ..config.config import in_worker_context, kanban_spawn_lock, repos_store_lock, resolve_repo_slug, settings_lock
from ..config.config.specialists import reviewer_facts
from ..foundation.store_kanban import (
    KANBAN_WORKSTREAM_COLUMN, CardStateUnknown, archive_task_lookup, check_card_creation, find_idempotent_task, open_board,
    query_workstream_cards, resolve_kanban_db_path, state_unknown_boundary, unblock_task_lookup,
)
from ..foundation.validators import decision_request_fingerprint
from ..foundation.vocabulary import RERUN_OWNER_ONLY_ERROR, RERUN_SPECIALIST_DECISION
from ..repos.specialist_gate import SpecialistStoreUnavailableError, recorded_subject
from ..trail import IdempotencyConflictError, keyed_decision, log_decision_idempotent, specialist_reruns
from ..verification.findings_ledger import unit_builds
from ..verification.rounds import (
    RERUN_ACTORS, RERUN_RESULT, SubjectClaim, build_rerun_evidence, rerun_refusal, rerun_round_id, round_binding,
)
from ..verification.specialist_rerun import (
    RerunPins, RerunRequest, build_problem, deleted_build_problem, offer_problem, parse_request, pins_problem,
    recorded_pins_of, rerun_availability, reviewer_problem,
)
from .common import facade
from .guards import StoreUnreadable, unit_label
from .rerun_target import ForgeUnproven as ForgeUnproven  # what `rerun_specialist` raises when no forge answers
from .rerun_target import ProvenTarget, governing_receipt, prove_target, same_registration
from .retry_limit import RetryLimitReached as RetryLimitReached  # raised at the limit, with what the Unit waits for
from .retry_limit import assessment_state, load_unit_retry_context
from .run_documents import review_input_digests
from .specialists import create_specialist_card, policy_reviewers, specialist_plan
from .verify import create_verify_card, verify_context

Row = Mapping[str, Any]


class RerunTargetUnknown(ValueError):
    """The request names a Repository that is not registered or a Workstream without any Card."""


def rerun_specialist(args: Mapping[str, Any], *, actor: str, plugin_ctx: Any = None, session_id: Optional[str] = None,
                     board: Optional[str] = None, offered: Optional[Row] = None) -> dict[str, Any]:
    """Start the one replacement ``args`` (`parse_request`) asks for and return its receipt; ``actor`` is the calling
    surface, never an argument of the request; ``offered``: the round's pins it confirmed (`offer_problem`). A worker is
    refused (``PermissionError``) before anything is read.
    Every refusal is a ``ValueError`` or `StateUnknown` and costs nothing."""
    if in_worker_context(plugin_ctx):
        raise PermissionError(RERUN_OWNER_ONLY_ERROR)
    if actor not in RERUN_ACTORS:
        raise ValueError("unknown rerun origin")
    request = parse_request(args)
    with kanban_spawn_lock(resolve_kanban_db_path(board)):
        return rerun_locked(request, actor, session_id, board, offered)


def rerun_locked(request: RerunRequest, actor: str, session_id: Optional[str], board: Optional[str],
                 offered: Optional[Row]) -> dict[str, Any]:
    with state_unknown_boundary(request.workstream):
        try:
            repo = _registered(request.repo)  # read under the lock: an edit saved while this request waited counts
            with open_board(board) as conn:
                return _replayed(conn, repo, request, actor, offered) or _admit(
                    conn, repo, request, actor, session_id, board, offered)
        except (sqlite3.Error, OSError, SpecialistStoreUnavailableError, StoreUnreadable) as exc:
            raise CardStateUnknown(f"the rerun's records cannot be read or written ({exc})", request.workstream) from exc


def _registered(spec: str) -> Row:
    try:
        repo = facade().get_repo(spec)
    except ValueError as exc:
        raise CardStateUnknown(f"the Repository registry cannot be read ({exc})") from exc
    if repo is None:
        raise RerunTargetUnknown(f"Repository {spec!r} is not registered with Factonio.")
    return repo


@contextlib.contextmanager
def _settings_held(judged: Row) -> Iterator[Row]:
    """The Repository's entry as it is now, held still until the attempt is recorded: no edit of its policy, models or
    Retry limit lands in between. ``ValueError`` when it no longer is the Repository and checkout ``judged`` names."""
    with settings_lock(), repos_store_lock():
        repo = _registered(str(judged["slug"]))
        if not same_registration(repo, judged):
            raise ValueError("the Repository's registration changed while this request was checked; repeat the request")
        yield repo


def _receipt(row: Row, *, replayed: bool) -> dict[str, Any]:
    ev = row["evidence"]
    used, limit = ev["budget"]["retries"], ev["budget"]["max_retries"]
    return {"ok": True, "decision_id": row["id"], "round_id": ev["round"]["round_id"], "reviewer_id": ev["reviewer"]["id"],
            "attempt": ev["next"]["attempt"], "card_id": ev["next"]["card_id"], "retries": used,
            "retries_remaining": max(0, limit - used), "max_retries": limit, **({"replayed": True} if replayed else {})}


def _append_fields(repo: Row, request: RerunRequest, actor: str, card_id: str) -> dict[str, Any]:
    return {"workstream": request.workstream, "repo_slug": str(repo["slug"]), "phase": "verify", "card_id": card_id,
            "actor": actor, "why": request.why, "result": RERUN_RESULT}


def _replayed(conn: Any, repo: Row, request: RerunRequest, actor: str, offered: Optional[Row]) -> Optional[dict[str, Any]]:
    """The original receipt of a committed ``idempotency_key``, its Card released if that was interrupted; a key bound
    to any other request is `IdempotencyConflictError`."""
    found = None if request.idempotency_key is None else keyed_decision(request.idempotency_key)
    if found is None:
        return None
    bound, row = found
    if row["decision"] == RERUN_SPECIALIST_DECISION:
        unit = row["evidence"]["round"]["unit"] if request.unit is None else request.unit
        fields = _append_fields(repo, request, actor, row["card_id"])
        same = bound == decision_request_fingerprint(decision=RERUN_SPECIALIST_DECISION, evidence=request.terms(
            unit, str(repo["slug"])), **{**fields, "repo_slug": resolve_repo_slug(fields["repo_slug"])})
        if same and offer_problem(offered, row["evidence"]["round"]) is None:
            _release(conn, request.workstream, row["card_id"])
            return _receipt(row, replayed=True)
    raise IdempotencyConflictError("idempotency_key was already used for a different request")


def _release(conn: Any, workstream: str, card_id: str) -> None:
    """Let the held Card of a recorded attempt run; one that already ran, ended or is gone is left alone."""
    unblock_task = unblock_task_lookup()
    held = conn.execute("SELECT 1 FROM tasks t WHERE id = ? AND status = 'blocked' AND NOT EXISTS "
                        "(SELECT 1 FROM task_runs r WHERE r.task_id = t.id)", (card_id,)).fetchone()
    if held is None:
        return
    check_card_creation(conn, workstream)  # a pause recorded since keeps it held
    if not unblock_task()(conn, card_id):
        raise CardStateUnknown(f"rerun Card {card_id} is recorded but still held; repeat the request", workstream)


def _discard(conn: Any, card_id: str) -> None:
    """Archive a held Card no row records. When that cannot be told it stays held: it never runs unrecorded."""
    archive_task = archive_task_lookup()
    try:
        if all(r["card_id"] != card_id for r in specialist_reruns()):
            archive_task()(conn, card_id)
    except (sqlite3.Error, OSError):
        facade().logger.warning("factonio rerun: held Card %s could not be archived", card_id)


def _plan(repo: Row, request: RerunRequest, row: Row, roster: Row, binding: Row, live: ProvenTarget,
          session_id: Optional[str], board: Optional[str]) -> tuple[dict[str, Any], Row]:
    """``(context, Card plan entry)`` of the replacement, once every input is proven the one the round reviewed."""
    ctx = verify_context(dict(repo), request.workstream, binding["target"].get("pr_number"), live.local,
                         head_sha=binding["head_sha"], impl_card_id=binding["parent"], run_hint=None,
                         session_id=session_id, board=board, gate=governing_receipt(repo, binding), unit=binding["unit"])
    reviewers = policy_reviewers(repo)
    plan = specialist_plan(ctx, reviewers, binding["base_branch"], only=request.reviewer_id) or {}
    problem = pins_problem(
        recorded_pins_of(row, binding),
        RerunPins(live.head_sha, live.base_branch, live.base_commit, live.diff_base_sha, plan.get("policy_revision"),
                  review_input_digests(ctx)))
    entry = next(iter(plan.get("entries") or ()), None)
    current = None if entry is None else reviewer_facts(entry["reviewer"], entry["model"]["resolved"])
    problem = problem or reviewer_problem(next(r for r in roster["reviewers"] if r["id"] == request.reviewer_id), current)
    if problem is not None or entry is None:
        raise ValueError(problem)
    return ctx, entry


def _guard_limit(workstream: str, board: Optional[str], repo: Row, unit: Optional[str],
                 tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> tuple[dict[str, Any], Optional[str]]:
    """``({retries, max_retries}, budget epoch)`` of the limit this rerun spends from once it is spent, or
    `RetryLimitReached` (`specialist_rerun.rerun_availability`), starting or reusing the one assessment Card when the limit
    can be assessed. As for a Build, only an assessment stamped with repeated blockers is waited for below the limit too.
    Must run under `kanban_spawn_lock`, after every other check: only a valid request may start an assessment."""
    limit, entry, tasks, builds, _, decision, amended, mode, reruns, _ = load_unit_retry_context(
        workstream, repo, unit, tasks, runs)
    if reruns is None:
        raise StoreUnreadable("trail.db is unreadable; the Retries this Unit used are unknown.")
    used = int((entry or {}).get("retries") or 0)
    allowance, repeats, refusal = rerun_availability(tasks, unit, builds, runs, limit, decision, entry=entry,
                                                     amendment_done=amended, mode=mode, epoch_used=reruns)
    payload: dict[str, Any] = {"unit": unit, "retries_used": used, "max_retries": limit, "assessment_task_id": None,
                               "decision_id": decision["id"] if decision else None, "awaiting": allowance.awaiting}
    if refusal is None:
        return {"retries": allowance.used + 1, "max_retries": limit}, allowance.epoch
    if allowance.assess or repeats:
        payload.update(assessment_state(workstream, board, repo, unit, tasks, runs, builds, payload, mode, repeats))
    card = f" on assessment Card {payload['assessment_task_id']}" if payload["assessment_task_id"] else ""
    again = payload.get("ended", "")
    raise RetryLimitReached(f"{unit_label(unit)}: {refusal}. No specialist rerun was started (awaiting: "
                            f"{payload['awaiting']}{card}).{again and f' {again}.'}", payload)


def _commit(conn: Any, repo: Row, request: RerunRequest, actor: str, ctx: dict[str, Any], entry: Row,
            evidence: Callable[..., dict[str, Any]]) -> Row:
    """Create the held Card of the planned reviewer ``entry`` and append its row (``evidence`` of a ``card_id``)."""
    ctx["held_key"] = f"specialist-rerun:{request.round_id}:{request.reviewer_id}:{request.expected_attempt + 1}"
    left_over = find_idempotent_task(resolve_kanban_db_path(ctx["board"]), ctx["held_key"])
    if left_over is not None:  # this attempt is not recorded, so its Card is an interrupted request's
        _discard(conn, left_over)
    card_id = create_specialist_card(ctx, conn, entry, create_verify_card)
    try:
        return log_decision_idempotent(
            RERUN_SPECIALIST_DECISION, **_append_fields(repo, request, actor, card_id), evidence=evidence(card_id=card_id),
            request_evidence=request.terms(ctx["unit"], str(repo["slug"])), idempotency_key=request.idempotency_key)[0]
    except BaseException:
        _discard(conn, card_id)
        raise


def _outlast_second(builds: Sequence[Row]) -> None:
    """Wait (under a second) until none of ``builds`` was created in the current one. Cards record whole seconds, so this
    is what tells an attempt made after an archived Build from one made before it once the attempt's Card is deleted."""
    left = max((b["created_at"] for b in builds), default=0) + 1 - time.time()
    if 0 < left <= 1:
        time.sleep(left)


def _current_builds(conn: Any, tasks: Sequence[Row], binding: Row) -> list[dict[str, Any]]:
    """The Unit's Builds; ``ValueError`` when the reviewed one is gone or another retires the round (`build_problem`)."""
    if binding["parent"] and conn.execute("SELECT 1 FROM tasks WHERE id = ?", (binding["parent"],)).fetchone() is None:
        raise ValueError(deleted_build_problem(binding["parent"]))
    builds = unit_builds(tasks, binding["unit"])
    if (problem := build_problem(builds, binding)) is not None:
        raise ValueError(problem)
    return builds


def _admit(conn: Any, repo: Row, request: RerunRequest, actor: str, session_id: Optional[str],
           board: Optional[str], offered: Optional[Row]) -> dict[str, Any]:
    workstream = request.workstream
    if conn.execute(f"SELECT 1 FROM tasks WHERE {KANBAN_WORKSTREAM_COLUMN} = ? LIMIT 1", (workstream,)).fetchone() is None:
        raise RerunTargetUnknown(f"Workstream {workstream!r} has no Cards")
    check_card_creation(conn, workstream)  # the pause gate, before anything else is judged
    for record in specialist_reruns():  # an interrupted admission of this round starts first, then controls
        if record["workstream"] == workstream and rerun_round_id(record) == request.round_id:
            _release(conn, workstream, record["card_id"])
    target = {"pr_number": request.change_id} if isinstance(request.change_id, int) else {"branch": request.change_id}
    row, roster, decided = recorded_subject(repo, target, SubjectClaim(
        workstream=workstream, unit=request.unit, unit_named=offered is not None))  # an offer's null is the implicit Unit
    if row["id"] != request.round_id:
        raise ValueError(f"Verify round {row['id']} decides this Unit now, not {request.round_id}; read its status again")
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status != "ok":
        raise CardStateUnknown(f"kanban.db is {status}", workstream)
    reviewer = next((r for r in decided if r["id"] == request.reviewer_id), None)
    card = next((t for t in tasks if reviewer is not None and t["id"] == reviewer["card_id"]), {})
    refusal = rerun_refusal(reviewer, state=str((reviewer or {}).get("state")), expected_attempt=request.expected_attempt,
                            card_status=card.get("status"))
    if refusal is not None or reviewer is None:
        raise ValueError(refusal)
    binding = round_binding(row, roster, str(repo["repo"]))
    if binding["workstream"] != workstream:
        raise ValueError(f"Verify round {row['id']} does not belong to Workstream {workstream}")
    if (problem := offer_problem(offered, binding)) is not None:
        raise ValueError(problem)
    builds = _current_builds(conn, tasks, binding)
    _outlast_second([b for b in builds if str(b["id"]) != binding["parent"]])
    # May wait for a forge, so before the settings are held.
    live = prove_target(repo, request.change_id, binding)
    with _settings_held(repo) as repo:
        ctx, entry = _plan(repo, request, row, roster, binding, live, session_id, board)
        budget, epoch = _guard_limit(workstream, board, repo, binding["unit"], tasks, runs)
        recorded = _commit(conn, repo, request, actor, ctx, entry, partial(
            build_rerun_evidence, binding=binding, reviewer=reviewer, change_id=request.change_id,
            prior_attempt=request.expected_attempt, prior_card_id=reviewer["card_id"], budget_epoch=epoch, budget=budget))
    _release(conn, workstream, recorded["card_id"])
    facade().auto_subscribe_task(conn, recorded["card_id"], session_id=ctx["session_id"])
    return _receipt(recorded, replayed=False)
