"""Start one replacement under the same lock and delivery protocol as a full review."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator, Mapping
from typing import Any

from .. import ledger
from ..config.config import in_worker_context, kanban_spawn_lock, repos_store_lock, settings_lock
from ..config.config.specialists import reviewer_facts
from ..foundation.store_kanban import (
    CardStateUnknown, board_id, check_card_creation, open_board, query_workstream_cards, resolve_kanban_db_path, state_unknown_boundary,
)
from ..foundation.vocabulary import RERUN_OWNER_ONLY_ERROR
from ..ledger.builds import builds, review_inputs
from ..repos.specialist_gate import SpecialistStoreUnavailableError, recorded_subject
from ..trail import IdempotencyConflictError
from ..verification.findings_ledger import unit_builds
from ..verification.review_record import reviews
from ..verification.rounds import RERUN_ACTORS, SubjectClaim, build_rerun_evidence, rerun_refusal, round_binding
from ..verification.specialist_rerun import (
    FULL_VERIFY, RerunPins, RerunRequest, build_problem, deleted_build_problem, offer_problem, parse_request, pins_problem,
    recorded_pins_of, rerun_availability, reviewer_problem,
)
from .common import facade
from .guards import StoreUnreadable, unit_label
from .rerun_target import ForgeUnproven as ForgeUnproven
from .rerun_target import ProvenTarget, governing_receipt, prove_target, same_registration
from .retry_limit import RetryLimitReached as RetryLimitReached
from .retry_limit import assessment_state, load_unit_retry_context
from .review_delivery import confirm_round
from ..config.config.settings import digest_matches, stable_digest, private_digest
from ..config.config.specialists import required_policy_revision
from ..verification.decision_host import terms_digest
from .run_documents import review_input_digests
from .specialists import create_specialist_card, policy_reviewers, specialist_plan
from .verify import create_verify_card, staged_round, verify_context

Row = Mapping[str, Any]


class RerunTargetUnknown(ValueError):
    """The request names an unknown Repository or Workstream."""


def rerun_specialist(args: Row, *, actor: str, plugin_ctx: Any = None, session_id: str | None = None,
                     board: str | None = None, offered: Row | None = None) -> dict[str, Any]:
    if in_worker_context(plugin_ctx):
        raise PermissionError(RERUN_OWNER_ONLY_ERROR)
    if actor not in RERUN_ACTORS:
        raise ValueError("unknown rerun origin")
    request = parse_request(args, why_mark=private_digest(str(args.get("why")).strip()))
    with kanban_spawn_lock(resolve_kanban_db_path(board)):
        return rerun_locked(request, actor, session_id, board, offered)


def rerun_locked(request: RerunRequest, actor: str, session_id: str | None, board: str | None,
                 offered: Row | None) -> dict[str, Any]:
    with state_unknown_boundary(request.workstream):
        try:
            repo = _registered(request.repo)
            events = ledger.read(request.workstream)
            if not events:
                raise RerunTargetUnknown(f"Workstream {request.workstream!r} has no recorded review")
            for owed in ledger.outstanding(events):
                if owed.data["kind"] == "specialist_card":
                    confirm_round(owed, board)
            events = ledger.read(request.workstream)
            raw_key = request.idempotency_key
            refused = {e.cause for e in events if e.type == "action.settled" and e.data["outcome"] == "refused"}
            previous = [e for e in events if raw_key and e.type == "action.requested" and e.data["kind"] == "specialist_card"
                        and digest_matches(e.data["key"], raw_key)]
            for event in previous:
                data = event.data
                binding = data["attempt"]["round"]
                unit = request.unit if request.unit is not None else binding["unit"]
                if data["terms"] != terms_digest(request.terms(unit, str(repo["slug"]))) or actor != data["origin"] or offer_problem(offered, binding):
                    raise IdempotencyConflictError("idempotency_key was already used for a different request")
                if event.id not in refused:
                    reviews(events)  # unresolved delivery cannot yield a receipt
                    return _receipt(event, replayed=True)
            with open_board(board) as conn:
                key = stable_digest(raw_key) if raw_key else None
                return _admit(conn, repo, request, actor, session_id, board, offered, key, len(previous))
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
    with settings_lock(), repos_store_lock():
        repo = _registered(str(judged["slug"]))
        if not same_registration(repo, judged):
            raise ValueError("the Repository's registration changed while this request was checked; repeat the request")
        yield repo


def _receipt(event: ledger.Event, *, replayed: bool) -> dict[str, Any]:
    ev = event.data["attempt"]
    used, limit = ev["budget"]["retries"], ev["budget"]["max_retries"]
    return {"ok": True, "decision_id": event.id, "round_id": ev["round"]["round_id"], "reviewer_id": ev["reviewer"]["id"],
            "attempt": ev["next"]["attempt"], "card_id": ev["next"]["card_id"], "retries": used,
            "retries_remaining": max(0, limit - used), "max_retries": limit, **({"replayed": True} if replayed else {})}


def _plan(repo: Row, request: RerunRequest, row: Row, roster: Row, binding: Row, live: ProvenTarget,
          session_id: str | None, board: str | None) -> tuple[dict[str, Any], Row]:
    ctx = verify_context(dict(repo), request.workstream, binding["target"].get("pr_number"), live.local,
                         head_sha=binding["head_sha"], impl_card_id=binding["parent"], run_hint=None,
                         session_id=session_id, board=board, gate=governing_receipt(repo, binding), unit=binding["unit"])
    if ctx["version"] != row["evidence"]["version"]:
        raise ValueError(f"The plan changed; {FULL_VERIFY}")
    # This is another attempt in the same round, not a review of this round's findings.
    ctx["round"].pop(f"specialist:{request.reviewer_id}", None)
    reviewers = policy_reviewers(repo)
    plan = specialist_plan(ctx, reviewers, binding["base_branch"], only=request.reviewer_id) or {}
    problem = pins_problem(recorded_pins_of(row, binding),
                           RerunPins(live.head_sha, live.base_branch, live.base_commit, live.diff_base_sha,
                                     required_policy_revision(reviewers, roster=roster), review_input_digests(ctx)))
    entry = next(iter(plan.get("entries") or ()), None)
    prior = next(r for r in roster["reviewers"] if r["id"] == request.reviewer_id)
    current = None if entry is None else reviewer_facts(entry["reviewer"], entry["model"]["resolved"], recorded=prior["brief_sha256"])
    problem = problem or reviewer_problem(prior, current)
    if problem is not None or entry is None:
        raise ValueError(problem)
    return ctx, entry


def _guard_limit(workstream: str, board: str | None, repo: Row, unit: str | None,
                 tasks: list[dict[str, Any]], runs: Row) -> tuple[dict[str, Any], str | None]:
    limit, entry, tasks, builds, _, decision, amended, mode, reruns, _ = load_unit_retry_context(workstream, repo, unit, tasks, runs)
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


def _admit(conn: Any, repo: Row, request: RerunRequest, actor: str, session_id: str | None, board: str | None,
           offered: Row | None, key: str | None, failures: int) -> dict[str, Any]:
    stream = request.workstream
    check_card_creation(conn, stream)
    before = ledger.read(stream)
    target = {"pr_number": request.change_id} if isinstance(request.change_id, int) else {"branch": request.change_id}
    row, roster, decided = recorded_subject(repo, target, SubjectClaim(workstream=stream, unit=request.unit, unit_named=offered is not None), conn)
    if row["id"] != request.round_id:
        raise ValueError(f"Verify round {row['id']} decides this Unit now, not {request.round_id}; read its status again")
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=stream)
    if status != "ok":
        raise CardStateUnknown(f"kanban.db is {status}", stream)
    reviewer = next((r for r in decided if r["id"] == request.reviewer_id), None)
    refusal = rerun_refusal(reviewer, state=str((reviewer or {}).get("state")), expected_attempt=request.expected_attempt,
                            card_status=(reviewer or {}).get("card_status"))
    if refusal is not None or reviewer is None:
        raise ValueError(refusal)
    binding = round_binding(row, roster, str(repo["repo"]))
    if binding["workstream"] != stream:
        raise ValueError(f"Verify round {row['id']} does not belong to Workstream {stream}")
    if problem := offer_problem(offered, binding):
        raise ValueError(problem)
    if binding["parent"] and not any(t["id"] == binding["parent"] for t in tasks):
        raise ValueError(deleted_build_problem(binding["parent"]))
    recorded = review_inputs(builds(before), tasks)
    if problem := build_problem(unit_builds(recorded, binding["unit"]), binding):
        raise ValueError(problem)
    live = prove_target(repo, request.change_id, binding)
    with _settings_held(repo) as repo:
        ctx, entry = _plan(repo, request, row, roster, binding, live, session_id, board)
        budget, epoch = _guard_limit(stream, board, repo, binding["unit"], tasks, runs)
        with staged_round(ctx, conn):
            card = create_specialist_card(ctx, conn, entry, create_verify_card)
            attempt = build_rerun_evidence(binding=binding, reviewer=reviewer, change_id=request.change_id, card_id=card,
                                           prior_attempt=request.expected_attempt, prior_card_id=reviewer["card_id"],
                                           budget_epoch=epoch, budget=budget)
            data = dict(kind="specialist_card", unit=binding["unit"], board=board_id(board), cards=[card], origin=actor,
                        why=request.why, key=key, terms=terms_digest(request.terms(binding["unit"], repo["slug"])), attempt=attempt)

            def start(events: list[ledger.Event]) -> list[ledger.New]:
                current = reviews(events)[binding["unit"]][-1]
                member = next(r for r in current.roster["reviewers"] if r["id"] == request.reviewer_id)
                if (events != before or current.row["id"] != request.round_id or not current.current
                        or len(member["attempts"]) != request.expected_attempt or member["card_id"] != reviewer["card_id"]):
                    raise ValueError("The review changed. Read its status again.")
                origin = "owner" if actor in ("cli", "human") else actor
                return [ledger.New("action.requested", origin, data, cause=current.opened.id,
                                   key=f"specialist:{key}:{failures}" if key else None)]

            ctx["delivery"] = ledger.append(stream, start)[0]
    facade().auto_subscribe_task(conn, card, session_id=ctx["session_id"])
    return _receipt(ctx["delivery"], replayed=False)
