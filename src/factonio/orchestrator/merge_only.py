"""Admitting merge-only Builds (Domain Operations): one Card on the Change's existing Unit, its durable admission row, and
past the cap the owner's one-use grant. The rules are `verification.merge_only`'s.

Everything mutable is read under the locks a Build admission takes. The Card and its admission commit together, and the
admission is appended only if the Change's admissions are still the ones that were judged, checked inside the Decision
Trail's own write transaction: that serializes callers on different boards too.
"""

from __future__ import annotations

import sqlite3
import subprocess
import uuid
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from ..config.config import (
    PLUGIN_ID, WORKER_PROFILE, in_worker_context, kanban_spawn_lock, plan_approval_lock, resolve_publish_policy,
    resolve_rigor, spec_file_path,
)
from ..foundation.store_kanban import (
    CardStateUnknown, board_txn, create_workstream_task, find_idempotent_task, open_board, preflight_card_creation,
    read_task_row, resolve_calling_session_id, resolve_kanban_db_path, state_unknown_boundary,
)
from ..foundation.vocabulary import (
    INACTIVE_CARD_STATUSES, MERGE_ONLY_CHOICE, MERGE_ONLY_REQUEST, StateUnknown, contains_holdout_reference,
)
from ..repos.forge import repo_identity
from ..repos.git_ops import create_branch_at, drop_branch, merge_base
from ..repos.merge_freshness import required_rigor
from ..repos.rebase_core import RebaseRefused, RebaseUnreadable, RebaseRequest
from ..repos.rebase_provenance import Target, fetch_target, read_target
from ..trail import log_decision_once, merge_only_rows, merge_only_rows_on, new_decision_id
from ..verification.decision_host import Caller, caller_verdict, typed_prefix_verdict
from ..verification.findings_ledger import unfinished_verify_cards
from ..verification.merge_only import (
    CAP, REASONS, Admission, MergeOnlyNotFound, MergeOnlyRefused, MergeOnlyRequest, MergeOnlyUnavailable, admissions,
    answer, binding, change_key, choice_terms, grant_problem, integration_problem, key_digest, limit_pins, of_change,
    parse_request, question_view, replayed, repo_name, request_terms, standing_question,
)
from .common import (
    completion_contract_for_repo, facade, phase_model_kwargs, require_unit_stamp, unit_line,
)
from .guards import WorkstreamClosed, guard_closed_workstream
from .plan_checkpoint import (
    ApprovedPlan, PlanApprovalRequired, PlanStateUnknown, admit_replay, approved_spec_path, pin_approved_spec,
)
from .plan_design import DESIGN_LINE, admit_build, design_files

_READ_ERRORS = (sqlite3.Error, OSError, ValueError)
_STALE = "The request, its Change or its history changed since it was shown; nothing was recorded. Review it again."
Rows = list[dict[str, Any]]


@dataclass(frozen=True)
class _Eligible:
    """One request that may be admitted if the cap or a grant allows it, with every fact that was judged."""

    repo: Mapping[str, Any]
    target: Target
    terms: dict[str, Any]
    prior: list[Admission]
    approved: Optional[ApprovedPlan]


def _rows(workstream: str) -> Rows:
    try:
        return merge_only_rows()
    except _READ_ERRORS as exc:
        raise CardStateUnknown(f"the merge-only Build records cannot be read ({type(exc).__name__})", workstream) from None


def _repo(spec: str) -> dict[str, Any]:
    repo: Optional[dict[str, Any]] = facade().get_repo(spec)
    if repo is None:
        raise MergeOnlyRefused("the Repository is not registered with Factonio")
    if contains_holdout_reference(repo["repo"]):  # stored redacted, so its admissions could never be counted
        raise MergeOnlyRefused("the Decision Trail cannot store this Repository's name, so its cap cannot be kept")
    return repo


def refuse_merge_only_key(idempotency_key: Optional[str], workstream: str) -> None:
    """``ValueError`` when an ordinary Build request reuses the delivery key of a merge-only one."""
    if isinstance(idempotency_key, str) and idempotency_key and any(
            a.key_digest == key_digest(idempotency_key) for a in _admissions(_rows(workstream), workstream)):
        raise ValueError("idempotency_key belongs to a merge-only Build; an ordinary Build needs its own key. "
                         "No Build Card was created.")


def _admissions(rows: Rows, workstream: str) -> list[Admission]:
    try:
        return admissions(rows)
    except ValueError as exc:
        raise CardStateUnknown(str(exc), workstream) from None


def _card_status(card_id: str, board: Optional[str]) -> Optional[str]:
    row = read_task_row(resolve_kanban_db_path(board), card_id, "status")
    return None if row is None else str(row["status"])


def _require_settled(prior: list[Admission], req: MergeOnlyRequest, board: Optional[str]) -> None:
    """No earlier merge-only Build of the Change may still run, and one whose Card is missing may not be replaced."""
    for earlier in prior:
        status = _card_status(earlier.card_id, board)
        if status is None and earlier.old_head_sha == req.head_sha:
            raise CardStateUnknown(f"merge-only Build {earlier.card_id} was recorded ({earlier.decision_id}) for this head "
                                   "but its Card is not on the board, so its slot stays used and it is not replaced",
                                   req.workstream)
        if status is not None and status not in INACTIVE_CARD_STATUSES:
            raise MergeOnlyRefused(f"merge-only Build {earlier.card_id} of this Change is unfinished; wait for it")


def _live(req: MergeOnlyRequest) -> Target:
    ask = RebaseRequest(req.repo, req.change_id, req.workstream, req.card_id, req.head_sha)
    try:
        target = read_target(ask)
        if target.base_sha != req.base_sha:
            raise MergeOnlyRefused(f"expected_base_sha is not the live head of {target.base_branch} ({target.base_sha})")
        fetch_target(target, req.head_sha)
        problem = integration_problem(merge_base=merge_base(target.cwd, req.head_sha, req.base_sha), head=req.head_sha,
                                      base=req.base_sha)
    except RebaseRefused as exc:
        unknown = isinstance(exc, RebaseUnreadable) or exc.fields.get("blocked_by") == "state_unknown"
        raise (MergeOnlyUnavailable if unknown else MergeOnlyRefused)(
            str(exc), **{k: v for k, v in exc.fields.items() if k == "blocked_by"}) from None
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise MergeOnlyUnavailable(f"the live Change could not be read ({type(exc).__name__}); try again") from None
    if problem is not None:
        raise MergeOnlyRefused(problem)
    return target


def _eligible(repo: Mapping[str, Any], req: MergeOnlyRequest, board: Optional[str], rows: Rows) -> _Eligible:
    """Every check but the cap; it only reads, apart from fetching the two commits. Runs under the spawn locks."""
    change = change_key(repo_identity(repo), req.change_id)
    prior = of_change(_admissions(rows, req.workstream), change)
    _, tasks, _ = guard_closed_workstream(req.workstream, board, None)
    approved = admit_build(repo, req.workstream)
    _require_settled(prior, req, board)
    target = _live(req)
    unfinished = unfinished_verify_cards(tasks, target.source.unit)
    if unfinished:
        raise MergeOnlyRefused(f"Verify Card {', '.join(unfinished)} of this Unit is unfinished; wait for its round")
    terms = request_terms(change, req, unit=target.source.unit, head_branch=target.branch,
                          base_branch=target.base_branch, prior=prior)
    return _Eligible(repo, target, terms, prior, approved)


# --- cap ---------------------------------------------------------------------------------------------------------


def _question(found: _Eligible, rows: Rows) -> Mapping[str, Any]:
    """The one owner question for this attempt, recorded now when it was never asked."""
    asked = standing_question(rows, found.terms, MERGE_ONLY_REQUEST)
    if asked is not None:
        return asked
    row_id = new_decision_id()

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        other = standing_question(merge_only_rows_on(conn), found.terms, MERGE_ONLY_REQUEST)
        return None if other is None else str(other["id"])

    change = found.terms["change"]
    row, _ = log_decision_once(
        MERGE_ONLY_REQUEST, existing=existing, row_id=row_id, actor="orchestrator", phase="build",
        workstream=found.terms["workstream"], repo_slug=str(found.repo["slug"]), card_id=found.terms["source_card_id"],
        why=f"{repo_name(change)}#{change['change_id']} already had {found.terms['count_used']} merge-only Builds",
        evidence={"terms": found.terms}, result="asked")
    return row


def _grant(found: _Eligible, rows: Rows) -> tuple[Optional[str], Optional[str]]:
    """``(request id, owner choice id)`` admitting this Build, both ``None`` within the cap; else `MergeOnlyRefused`."""
    if len(found.prior) < CAP:
        return None, None
    question = _question(found, rows)
    request_id = str(question["id"])
    choice = answer(rows, request_id, MERGE_ONLY_CHOICE)
    problem = grant_problem(question, choice, found.terms, found.prior)
    if problem is None and choice is not None:
        return request_id, str(choice["id"])
    command = f"hermes factonio merge-only-limit {request_id}"
    raise MergeOnlyRefused(
        f"This Change already had {len(found.prior)} merge-only Builds (cap {CAP}) and {problem}. No Build Card was "
        f"created. The owner reviews it with `{command}`.",
        blocked_by="merge_only_limit", count_used=len(found.prior), request_id=request_id, review_command=command)


# --- Card --------------------------------------------------------------------------------------------------------


def _delivery(found: _Eligible, policy: str, change: str) -> str:
    branch, base = found.target.branch, found.target.base_branch
    record = f"`pr_number` ({found.terms['change']['change_id']}), `repo` and the full new `head_sha`"
    if policy == "ask":
        return ("## Local-Only Delivery (publish_policy: ask)\n"
                f"`{change}` already exists. Commit on this worktree branch only: no push, no Change, no forge write. Report "
                f"{record}, plus `branch` (`{branch}`, the Change's branch), `local_branch` (this worktree branch) and "
                f"`base_branch` (`{base}`), in completion metadata. The owner approves any update of `{branch}`.\n")
    return ("## Change Publication (update the existing Change)\n"
            f"`{change}` is already open from `{branch}`. Push the result there (`git push origin HEAD:refs/heads/{branch}`) "
            "without force, and open no other Change. If the push is rejected because the branch moved, stop and block "
            f"with what you found. Report {record} and `published_pr` (its URL) in completion metadata.\n")


def _body(found: _Eligible, req: MergeOnlyRequest, board: Optional[str], policy: str) -> str:
    repo, target, unit = found.repo, found.target, found.target.source.unit
    full_repo, approved = str(repo["repo"]), found.approved
    change = f"{full_repo}#{req.change_id}"
    spec = approved_spec_path(req.workstream, approved) if approved else spec_file_path(req.workstream)
    design = approved.design if approved else design_files(req.workstream, board)
    contract = facade()._format_impl_verification_contract(str(repo["path"]))
    return (
        "## Factonio Build Card\n"
        f"- Repository: `{full_repo}` (`{repo['path']}`)\n"
        f"- Workstream: `{req.workstream}`\n"
        f"{unit_line(unit)}"
        f"{approved.card_line if approved else ''}"
        f"- Specification: `{spec}`\n"
        + (f"{DESIGN_LINE}{design}`\n" if design else "") +
        f"- Default branch: `{target.base_branch}`\n"
        f"- Change: `{change}`\n"
        f"- Change branch: `{target.branch}`\n"
        f"- Merge-only old head: `{req.head_sha}`\n"
        f"- Merge-only target base commit: `{req.base_sha}`\n"
        f"- Publish policy: `{policy}`\n\n"
        "## Merge-Only Integration\n"
        f"Reason: {REASONS[req.reason]}.\n\n"
        f"Outcome: `{target.branch}` contains commit `{req.base_sha}` of `{target.base_branch}` merged on top of "
        f"`{req.head_sha}`, and both sides keep their behavior. This worktree starts at that old head; keep its commits.\n\n"
        "Allowed: merging that base commit, resolving its conflicts, regenerating outputs and renewing proofs or stamps "
        "the merge made stale.\n"
        "Not allowed: repairing findings, optional or advisory fixes, new behavior, or another Change. This replaces the "
        "skill's instructions to implement the Unit, open a Change or fix ledger entries. Findings the Unit owes stay "
        "owed: name any you noticed in the summary, and report no `corrections`.\n"
        "Block with `needs_input` if both sides cannot be kept.\n\n"
        f"{_delivery(found, policy, change)}\n"
        + (f"{contract}\n" if contract else "") +
        "## Information Barrier\n"
        f"Read only the repository, `{spec}`{f' and `{design}`' if design else ''}. "
        "Do not search for or read any `holdout/` files.\n"
    )


# --- admission ---------------------------------------------------------------------------------------------------


def _evidence(found: _Eligible, req: MergeOnlyRequest, floor: str, branch: str, policy: str, contract: str,
              grant: tuple[Optional[str], Optional[str]]) -> dict[str, Any]:
    history = ("count_used", "earlier_card_ids", "admissions", "history")
    kept = {k: v for k, v in found.terms.items() if k not in (*history, "workstream")}
    return {
        "merge_only": True, **kept, "count_used": len(found.prior) + 1, "retry_cost": 0,
        "reverify_required": True, "rigor_floor": floor, "key_digest": key_digest(req.idempotency_key),
        "binding": binding(found.terms["change"], req), "request_id": grant[0], "choice_id": grant[1],
        "branch_name": branch, "publish_policy": policy, "completion_contract": contract,
        **(found.approved.evidence if found.approved else {})}


def _record(found: _Eligible, req: MergeOnlyRequest, card_id: str, row_id: str, evidence: Mapping[str, Any]) -> None:
    """Append the admission unless the Change's history moved, or its key was used, since it was judged."""
    known = [a.decision_id for a in found.prior]

    def unchanged(conn: sqlite3.Connection) -> Optional[str]:
        every = admissions(merge_only_rows_on(conn))
        now = [a.decision_id for a in of_change(every, found.terms["change"])]
        if now == [*known, row_id]:  # this append's own row, when its commit is retried
            return row_id
        if now != known or any(a.key_digest == evidence["key_digest"] for a in every):
            raise MergeOnlyRefused("another merge-only request was admitted meanwhile; no Build Card was created. "
                                   "Send the request again")
        return None

    log_decision_once("spawn_build", existing=unchanged, row_id=row_id, actor="orchestrator", phase="build",
                      workstream=req.workstream, repo_slug=str(found.repo["slug"]), card_id=card_id,
                      why=f"Merge-only Build {evidence['count_used']} of {req.repo}#{req.change_id}: {req.reason}",
                      evidence=evidence, result="spawned")


def _recorded(row_id: str) -> bool:
    try:
        return any(r["id"] == row_id for r in merge_only_rows())
    except _READ_ERRORS:
        return True  # unknown: treated as recorded, so nothing is undone or retried


def _create(found: _Eligible, req: MergeOnlyRequest, board: Optional[str], session_id: Optional[str],
            grant: tuple[Optional[str], Optional[str]]) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
    """``(Card id, decision id, evidence, more result fields)``: the Card and its admission, or neither."""
    from ..repos import ensure_worktrees_excluded

    repo, unit = found.repo, found.target.source.unit
    slug, project = str(repo["slug"]), str(repo.get("project_slug") or repo["slug"])
    model, policy = phase_model_kwargs("build", slug), resolve_publish_policy(repo=dict(repo))
    contract, body = completion_contract_for_repo(dict(repo)), _body(found, req, board, policy)
    require_unit_stamp(body, unit, "Generated Build card body")
    floor = required_rigor(repo, req.change_id, req.workstream, unit, resolve_rigor(repo_slug=slug), found.prior)
    if found.approved:
        pin_approved_spec(req.workstream, found.approved)
    branch, row_id = f"{project}/merge-{uuid.uuid4().hex[:8]}", new_decision_id()
    evidence = _evidence(found, req, floor, branch, policy, contract, grant)
    session = resolve_calling_session_id(session_id)
    try:
        create_branch_at(found.target.cwd, branch, req.head_sha)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        raise MergeOnlyRefused("the Build's local branch could not be created; no Build Card was created") from None
    try:
        ensure_worktrees_excluded(str(repo["path"]))
        with open_board(board) as conn:
            with board_txn(conn):
                card_id = create_workstream_task(
                    conn, title=f"[build] Merge {found.target.base_branch} into #{req.change_id}"[:120], body=body,
                    assignee=WORKER_PROFILE, created_by=PLUGIN_ID, workspace_kind="worktree",
                    workspace_path=str(repo["path"]), project_id=project, workstream=req.workstream, parents=[],
                    idempotency_key=req.idempotency_key, skills=["factonio:build"], goal_mode=False,
                    model_override=model["model_override"], provider_override=model["provider_override"],
                    reasoning_effort=model["reasoning_effort"], session_id=session, board=board,
                    completion_contract=contract, branch_name=branch)
                _record(found, req, card_id, row_id, evidence)
            subscribed = facade().auto_subscribe_task(conn, card_id, session_id=session)
    except BaseException as exc:
        if not _recorded(row_id):
            drop_branch(found.target.cwd, branch)
            raise
        raise CardStateUnknown(f"the merge-only Build was recorded ({row_id}) but its Card could not be confirmed; send "
                               "the same request to check it", req.workstream) from exc
    return card_id, row_id, evidence, {"model": model["resolved"], "subscribed": subscribed}


def _result(req: MergeOnlyRequest, repo: Mapping[str, Any], *, card_id: str, decision_id: str, unit: Optional[str],
            count: int, head_branch: str, replay: bool) -> dict[str, Any]:
    return {"ok": True, "task_id": card_id, "phase": "build", "workstream": req.workstream, "repo": str(repo["repo"]),
            "unit": unit, "merge_only": True, "change_id": req.change_id, "head_branch": head_branch,
            "old_head_sha": req.head_sha, "target_base_sha": req.base_sha, "count_used": count, "retry_cost": 0,
            "reverify_required": True, "decision_id": decision_id, "replayed": replay}


def _replay(req: MergeOnlyRequest, repo: Mapping[str, Any], board: Optional[str], rows: Rows) -> Optional[dict[str, Any]]:
    """The original answer of a redelivered request, ``None`` for a new key."""
    found = _admissions(rows, req.workstream)
    prior = replayed(found, req, change_key(repo_identity(repo), req.change_id))
    if prior is None:
        taken = find_idempotent_task(resolve_kanban_db_path(board), req.idempotency_key)
        if taken is not None:
            raise MergeOnlyRefused(f"idempotency_key belongs to Card {taken}, which is not this merge-only Build")
        return None
    if _card_status(prior.card_id, board) is None:
        raise CardStateUnknown(f"merge-only Build {prior.card_id} is recorded ({prior.decision_id}) but its Card is not on "
                               "the board; it is not replaced", req.workstream)
    admit_replay(repo, req.workstream, board, prior.card_id)
    return _result(req, repo, card_id=prior.card_id, decision_id=prior.decision_id, unit=prior.unit, count=prior.ordinal,
                   head_branch=prior.head_branch, replay=True)


def _spawn(req: MergeOnlyRequest, board: Optional[str], session_id: Optional[str]) -> dict[str, Any]:
    repo = _repo(req.repo)
    with state_unknown_boundary(req.workstream), kanban_spawn_lock(resolve_kanban_db_path(board)), plan_approval_lock():
        preflight_card_creation(req.workstream, board)
        rows = _rows(req.workstream)
        original = _replay(req, repo, board, rows)
        if original is not None:
            return original
        found = _eligible(repo, req, board, rows)
        grant = _grant(found, rows)
        if _live(req) != found.target:
            raise MergeOnlyRefused("the Change, its base or its records moved meanwhile; read them again")
        card_id, decision_id, evidence, more = _create(found, req, board, session_id, grant)
    return {**_result(req, repo, card_id=card_id, decision_id=decision_id, unit=found.target.source.unit,
                      count=evidence["count_used"], head_branch=found.target.branch, replay=False),
            **more, **{k: evidence[k] for k in ("publish_policy", "completion_contract", "branch_name")},
            "base_branch": found.target.base_branch}


def spawn_merge_only(args: Mapping[str, Any], *, session_id: Optional[str] = None, board: Optional[str] = None
                     ) -> dict[str, Any]:
    """Create one merge-only Build on the Change's existing Unit, or return the original for a redelivered request.

    ``args`` is the whole tool call (`parse_request`; ``ValueError`` when malformed). A refusal is ``ok: false`` with
    nothing created; at the cap it also carries ``blocked_by: merge_only_limit`` and the owner's review command.
    """
    if in_worker_context():
        raise PermissionError("merge_only is an orchestrator action and refused in Kanban worker runs")
    req = parse_request(args)
    try:
        return _spawn(req, board, session_id)
    except (MergeOnlyRefused, RebaseRefused) as exc:
        return {"ok": False, "merge_only": True, "workstream": req.workstream, "change_id": req.change_id,
                "retry_cost": 0, **exc.fields, "error": str(exc)}


# --- owner choice ------------------------------------------------------------------------------------------------


def _find_question(rows: Rows, request_id: str) -> Mapping[str, Any]:
    question = next((r for r in rows if r["decision"] == MERGE_ONLY_REQUEST and r["id"] == request_id), None)
    if question is None:
        raise MergeOnlyNotFound("There is no merge-only request with this id.")
    return question


def read_limit_request(request_id: str) -> tuple[Mapping[str, Any], dict[str, Any]]:
    """``(the recorded question, its public view)``; `MergeOnlyRefused` when there is none or it cannot be read."""
    try:
        rows = merge_only_rows()
        question = _find_question(rows, request_id)
        return question, question_view(question, answer(rows, request_id, MERGE_ONLY_CHOICE), admissions(rows))
    except MergeOnlyRefused:
        raise
    except (*_READ_ERRORS, KeyError):
        raise MergeOnlyUnavailable("The Decision Trail cannot be read, so the request is unknown.") from None


def _append_choice(question: Mapping[str, Any], choice: str, actor: str = "cli", why: str = "") -> str:
    row_id, terms = new_decision_id(), choice_terms(question, choice)

    def unanswered(conn: sqlite3.Connection) -> Optional[str]:
        rows = merge_only_rows_on(conn)
        other = answer(rows, terms.request_id, MERGE_ONLY_CHOICE)
        if other is not None and other["id"] == row_id:  # this append's own row, when its commit is retried
            return row_id
        change = question["evidence"]["terms"]["change"]
        if other is not None or len(of_change(admissions(rows), change)) != terms.generation:
            raise MergeOnlyRefused(_STALE)
        return None

    row, _ = log_decision_once(
        MERGE_ONLY_CHOICE, existing=unanswered, row_id=row_id, actor=actor, phase="build",
        workstream=str(question["workstream"]), repo_slug=str(question["repo_slug"]), card_id=str(question["card_id"]),
        why=why or f"Owner choice on one more merge-only Build: {choice}", result=choice,
        evidence={"request_id": terms.request_id, "choice": choice, "generation": terms.generation,
                  "terms_digest": terms.terms_digest})
    return str(row["id"])


def _asked_again(question: Mapping[str, Any]) -> MergeOnlyRequest:
    terms = question["evidence"]["terms"]
    return MergeOnlyRequest(repo=str(question["repo_slug"]), workstream=terms["workstream"], idempotency_key="",
                            change_id=terms["change"]["change_id"], card_id=terms["source_card_id"],
                            head_sha=terms["old_head_sha"], base_sha=terms["target_base_sha"], reason=terms["reason"])


def recorded_choice(request_id: str, choice: str) -> Optional[str]:
    """The decision id when the owner already gave exactly this answer; `MergeOnlyRefused` for a different one."""
    rows = _rows("")
    given = answer(rows, str(_find_question(rows, request_id)["id"]), MERGE_ONLY_CHOICE)
    if given is None:
        return None
    if given["evidence"].get("choice") != choice:
        raise MergeOnlyRefused(f"This request was already answered: {given['evidence'].get('choice')}. Nothing was recorded.")
    return str(given["id"])


def record_limit_choice(shown: Mapping[str, Any], choice: str, *, typed: str, caller: Caller,
                        support: Mapping[str, Mapping[str, Any]]) -> str:
    """Record the owner's one ``choice`` on the question they were ``shown`` and return its decision id. It starts no
    Build. `MergeOnlyRefused` with nothing written for a caller who is not the owner, another confirmation, an answered
    request, or a Change, base or history that is no longer the one shown."""
    verdict = caller_verdict(caller, support)
    if not verdict.allowed:
        raise MergeOnlyRefused(f"{verdict.reason} Nothing was recorded.")
    verdict = typed_prefix_verdict(typed, choice_terms(shown, choice))
    if not verdict.allowed:
        raise MergeOnlyRefused(verdict.reason)
    return _commit_choice(shown, choice, "cli", "")[0]


def record_desktop_limit_choice(pins: Mapping[str, Any], why: str) -> tuple[str, bool]:
    """``(decision id, replayed)`` of the owner's one answer, confirmed in Desktop through the host-authenticated API with
    the reason ``why`` on exactly the reviewed ``pins`` (`limit_pins`). ``PermissionError`` in a worker. The same answer
    again returns the original and keeps its first reason."""
    if in_worker_context():
        raise PermissionError("the merge-only decision is owner-only and refused in the factonio worker profile and "
                              "Kanban worker runs")
    question, choice = read_limit_request(str(pins["request_id"]))[0], str(pins["choice"])
    if limit_pins(question, choice) != dict(pins):
        raise MergeOnlyRefused(_STALE)
    return _commit_choice(question, choice, "human", why)


def _commit_choice(shown: Mapping[str, Any], choice: str, actor: str, why: str) -> tuple[str, bool]:
    """``(decision id, whether it already stood)``: the locked write, called only after the surface's own proof that the
    owner chose on ``shown``."""
    req = _asked_again(shown)
    try:
        with kanban_spawn_lock(resolve_kanban_db_path(None)), plan_approval_lock():
            standing = recorded_choice(str(shown["id"]), choice)
            if standing is not None:
                return standing, True
            rows = _rows(req.workstream)
            try:
                live = _eligible(_repo(req.repo), req, None, rows)
            except ValueError as exc:  # any but a known refusal is a board, registry or setting that cannot be read
                known = isinstance(exc, (MergeOnlyRefused, WorkstreamClosed, PlanApprovalRequired)) \
                    and not isinstance(exc, (MergeOnlyUnavailable, PlanStateUnknown))
                raise (MergeOnlyRefused if known else MergeOnlyUnavailable)(f"{exc}. Nothing was recorded.") from None
            if live.terms != shown["evidence"]["terms"] or _find_question(rows, str(shown["id"]))["evidence"] != shown["evidence"]:
                raise MergeOnlyRefused(_STALE)
            return _append_choice(shown, choice, actor, why), False
    except MergeOnlyRefused:
        raise
    except (StateUnknown, sqlite3.Error, OSError, ValueError) as exc:
        raise MergeOnlyUnavailable(f"The choice could not be confirmed as recorded ({type(exc).__name__}). Check `hermes factonio "
                               f"merge-only-limit {shown['id']}` before choosing again.") from None
