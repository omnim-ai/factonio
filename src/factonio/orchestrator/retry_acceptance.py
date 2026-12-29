"""Reported acceptance failures at the Retry limit (Thin Shell): gathers and re-reads the records a report rests on, issues
its one checking Card, keeps what that Card's checked handoff delivers and passes a confirmed failure to the ordinary Retry
assessment. `verification.use_cases` decides; nothing here creates a Build, charges a Retry or changes a review.

Two private records prove the way there and back. The issue record commits with the Card. The result record is written for
each checked handoff and holds only for the completed run whose stored metadata names it."""

from __future__ import annotations

import hashlib
import shlex
import sqlite3
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, NamedTuple, Optional

from ..config.config import (
    PLUGIN_ID, WORKER_PROFILE, contract_version_path, get_root_hermes_home_path, kanban_spawn_lock, plan_approval_lock,
    repos_store_lock, settings_lock, spec_file_path,
)
from ..foundation.host_bindings import CardFence
from ..foundation.run_files import DOCUMENT_MAX_BYTES, intact_version, read_private
from ..foundation.store_kanban import (
    WORKSTREAM_SELECT, create_workstream_task, load_runs_by_task, open_board, open_board_ro, preflight_card_creation,
    read_task_row, resolve_kanban_db_path, state_unknown_boundary,
)
from ..foundation.validators import validate_workstream_slug
from ..foundation.vocabulary import hidden_names
from ..projections.dependencies import parse_task_dag
from ..repos.git_ops import is_local_only_repo
from ..trail import log_decision_once, query_decisions_in_append_order, retry_decided_id
from ..trail.reserved_rows import trail_held
from ..verification.panel import parse_unit_slug
from ..verification.pause import round_card_ids
from ..verification.retry_assessment import build_assessment, newest_run_id
from ..verification.review_correction import FindingFacts, ReviewTarget, lane_cards, parse_json_dict
from ..verification.rounds import pinned_specification, recorded_pins
from ..verification.use_cases import (
    CHECK_DECISION, CHECK_KEY_PREFIX, CHECK_TITLE, CHECKED, ISSUED, REVIEWED_GOALS, SUBMISSION_KEY, AcceptanceRefused,
    AcceptanceReport, CheckedResult, CheckState, ConfirmedFailure, Standing, check_key, check_route, checked_result, confirmed_failure,
    assignment_history, contract_proof, digest, find_criterion, goals_span, parse_report, render_check_card, report_unsafe, result_failures,
    seal, standing_refusal, unconfirmed, unseal,
)
from .common import card_reporter, facade, optional_unit, phase_model_kwargs, require_unit_stamp, unit_field, unit_line
from .finding_retry import finding_facts
from .gate_retry import live_state, reviewed_change
from .guards import (
    RetryContext, advisories_alone, awaited_repeats, guard_closed_workstream, guard_non_code_only, restricted_scenario_names,
    retry_decisions, unit_allowance,
)
from .plan_design import admit_build
from .retry_limit import RetryLimitReached, limit_reached, load_unit_retry_context, registered_repo
from .retry_pins import bound_integration
from .run_documents import board_id, publish_private, read_run_document, store_contract

_UNREADABLE = (sqlite3.Error, OSError, ValueError)
_ASSESSMENT = "spawn_assessment"


class ValidationPending(ValueError):
    """The report waits for its checking Card ``task_id``."""

    def __init__(self, task_id: str, status: str) -> None:
        super().__init__(f"acceptance_failure: checking Card {task_id} ({status}) must first reproduce the failure on its own. "
                         "No Build Card or assessment was created. Repeat this same request once that Card is done.")
        self.task_id = task_id


class _Request(NamedTuple):
    repo: Mapping[str, Any]
    workstream: str
    unit: Optional[str]
    report: AcceptanceReport
    board: Optional[str]


class _Review(NamedTuple):
    """One whole read of what a report rests on. ``binding`` holds every identity that must still be the same when the
    checked result is used; ``contract`` the public bytes the checker is given."""

    context: RetryContext
    runs: Mapping[str, Any]
    target: ReviewTarget
    verdict: Mapping[str, Any]
    binding: dict[str, Any]
    contract: bytes


# --- Records -------------------------------------------------------------------------------------------------------------


def _record_path(workstream: str, name: str) -> Path:
    return contract_version_path(workstream, name).parents[1] / "acceptance-checks" / f"{name}.record"


def _read_record(workstream: str, name: str, kind: str) -> Optional[dict[str, Any]]:
    try:
        return unseal(read_private(get_root_hermes_home_path(), _record_path(workstream, name), DOCUMENT_MAX_BYTES), kind)
    except OSError:
        return None


def _write_record(workstream: str, name: str, record: bytes) -> None:
    path = _record_path(workstream, name)
    publish_private(path, record)
    if read_private(get_root_hermes_home_path(), path, DOCUMENT_MAX_BYTES) != record:
        raise OSError("another record is stored there")


def _body_sha256(body: Any) -> str:
    return hashlib.sha256(str(body or "").encode("utf-8", "surrogatepass")).hexdigest()


# --- What the report rests on ----------------------------------------------------------------------------------------------


def _reviewed(facts: FindingFacts) -> tuple[Mapping[str, Any], ReviewTarget, Mapping[str, Any]]:
    try:
        return reviewed_change(facts)
    except _UNREADABLE:
        raise AcceptanceRefused("the Unit's newest Verify round is not one finished review of the Change its newest Build "
                                "delivered; finish or run that Verify first") from None


def _promise(request: _Request, evidence: Mapping[str, Any], behavior: Mapping[str, Any], units: frozenset[str]
             ) -> tuple[dict[str, Any], bytes]:
    """``(the proof of the reviewed contract, its public bytes)`` while today's documents still make that promise.
    ``units``: the Units with Cards, beside those the Specification plans and numbers."""
    home, workstream, card_id = get_root_hermes_home_path(), request.workstream, str(behavior["id"])
    history = assignment_history(evidence, lambda sha: intact_version(home, contract_version_path(workstream, sha)))
    pinned = pinned_specification(evidence)
    proof = contract_proof(history, pinned, card_id, behavior.get("body"))
    spec, acceptance = (read_run_document(p) for p in (spec_file_path(workstream), facade().acceptance_file_path(workstream)))
    if spec is None or pinned is not None and hashlib.sha256(spec).hexdigest() != pinned:
        raise AcceptanceRefused("the Specification is not the one the passing round pinned; run a fresh Verify")
    plan = dict[str, str]()
    try:
        plan = {str(number): slug for number, slug, _ in parse_task_dag(spec.decode("utf-8")) or ()}
        goals = goals_span(spec)
    except (ValueError, ImportError):
        goals = None
    names = units | frozenset(plan.values())
    promised = goals if acceptance is None else acceptance
    if proof.kind == REVIEWED_GOALS:
        contract = goals
        if acceptance is not None:  # generated from those Goals or not, it must still promise the same
            find_criterion(acceptance, request.report.criterion, request.unit, names, plan)
    else:
        contract = read_private(home, contract_version_path(workstream, proof.sha256), DOCUMENT_MAX_BYTES)
        if promised != contract or hashlib.sha256(contract).hexdigest() != proof.sha256:
            raise AcceptanceRefused("today's public acceptance contract is not the one the passing round was assigned; run a "
                                    "fresh Verify")
    if contract is None:
        raise AcceptanceRefused("the Goals of the reviewed Specification cannot be told for certain")
    find_criterion(contract, request.report.criterion, request.unit, names, plan)
    return {**proof._asdict(), "specification": pinned}, contract


def _binding(request: _Request, facts: FindingFacts, build: Mapping[str, Any], target: ReviewTarget, row: Mapping[str, Any],
             context: RetryContext, proof: Mapping[str, Any]) -> dict[str, Any]:
    """Every identity the report is bound to. The base is a branch; the commit the round recorded for it is kept as evidence
    and never compared with today's tip."""
    cards = {str(t["id"]): t for t in facts.tasks}

    def card(card_id: str) -> dict[str, Any]:
        runs = facts.runs.get(card_id) or []
        return {"card_id": card_id, "run_id": newest_run_id(runs),
                "sha256": digest([cards[card_id].get("body"), [r.get("metadata") for r in runs[-1:]]])}
    repo = request.repo
    return {
        "board": board_id(request.board), "repository": str(repo["repo"]), "host": repo.get("host"),
        "workstream": request.workstream, "unit": request.unit, "build": card(str(build["id"])),
        "assessed_build": str(context.builds[-1]["id"]), "change_id": target.pr_number, "head_sha": target.head_sha,
        "base": {"branch": target.base_branch, "commit": recorded_pins(row["evidence"])["base_commit"]},
        "round": {"id": str(row["id"]), "sha256": digest(row["evidence"]),
                  "reviews": [card(i) for i in sorted(round_card_ids(row["evidence"]) or ())]},
        "contract": dict(proof),
    }


def _read_review(request: _Request) -> _Review:
    """The Unit as its local records show it now, or `AcceptanceRefused`. Reads only."""
    repo, workstream, unit, report, board = request
    _, tasks, runs = guard_closed_workstream(workstream, board, None)
    if is_local_only_repo(repo) or bound_integration(workstream) is not None:
        raise AcceptanceRefused("it is supported only for a published Change on its own target branch")
    guard_non_code_only(workstream, board, unit, tasks, runs)
    admit_build(repo, workstream)  # a plan that waits for the owner stops this as it stops a Build
    context = load_unit_retry_context(workstream, repo, unit, tasks, runs)
    if not context.builds:
        raise AcceptanceRefused("this Unit has no Build yet")
    try:
        facts = finding_facts(workstream, board, repo, unit, tasks, runs)
    except _UNREADABLE:
        raise AcceptanceRefused("the Unit's review records cannot be read; restore them, then repeat the request") from None
    unsafe = report_unsafe(report, facts.restricted_names)
    if unsafe is not None:
        raise AcceptanceRefused(unsafe)
    verdict = unit_allowance(board, unit, context, runs)
    repeats = awaited_repeats(workstream, board, repo, unit, context.tasks, runs, context.builds, context.decision, verdict["allowed"])
    build, target, row = _reviewed(facts)
    used = (context.entry or {}).get("retries")
    refusal = standing_refusal(Standing(
        limit_reached=bool(verdict["limit"]) and not verdict["allowed"] and type(context.limit) is int and type(used) is int
        and context.reruns is not None and (context.decision is not None or used >= context.limit),
        decision_reason=None if context.decision is None or verdict["limit"] else verdict["reason"] or "it allows a Build",
        repeated=bool(repeats), advice_only=bool(advisories_alone(workstream, board, unit, context, runs)),
        same_change=(target.pr_number, target.head_sha) == (report.change_id, report.head_sha),
        same_check=lane_cards(row["evidence"]).get(report.behavior_card_id) == "behavior", base_known=target.base_branch is not None))
    if refusal is not None:
        raise AcceptanceRefused(refusal)
    behavior = next(t for t in facts.tasks if str(t["id"]) == report.behavior_card_id)
    try:
        units = frozenset(slug for t in facts.tasks if (slug := parse_unit_slug(t.get("body"))) is not None)
        proof, contract = _promise(request, row["evidence"], behavior, units)
    except OSError:
        raise AcceptanceRefused("the reviewed contract cannot be read whole; restore it, then repeat the request") from None
    return _Review(context, runs, target, verdict, _binding(request, facts, build, target, row, context, proof), contract)


def _current_review(request: _Request) -> _Review:
    """`_read_review`, then one fresh read of the live Change, which the records must outlast."""
    review = _read_review(request)
    state, step = live_state(request.repo, review.target)
    if state != "clean":
        raise AcceptanceRefused(step.rstrip(".") if step else "the live Change has a confirmed failed check or an unresolved "
                                "review thread; request an ordinary Build for that repair")
    return _require_unchanged(request, review)


def _require_unchanged(request: _Request, review: _Review) -> _Review:
    """The records as they are now, in the one comparison of ``review`` with them. `_read_review` decides again whether the report
    counts at all; what it was judged on must be the same too."""
    def judged(found: _Review) -> tuple[Any, ...]:
        context = found.context
        return found.binding, found.verdict, context.limit, context.entry, context.decision
    if registered_repo(request.repo["slug"]) == request.repo and judged(now := _read_review(request)) == judged(review):
        return now
    raise AcceptanceRefused("the review records or settings changed while this request was handled; repeat the request")


# --- The checking Card ---------------------------------------------------------------------------------------------------


def _result(request: _Request, card_id: str, run: Mapping[str, Any]) -> Optional[CheckedResult]:
    """What ``run`` handed over: its stored fields, only while they equal the record its metadata names."""
    metadata = parse_json_dict(run.get("metadata"))
    name, found = metadata.get(SUBMISSION_KEY), checked_result(metadata)
    if found is None or not isinstance(name, str) or not name.isalnum():
        return None
    handed = {"board": board_id(request.board), "card_id": card_id, "run_id": run.get("id"), "submission": name,
              "result": found._asdict()}
    return found if _read_record(request.workstream, name, CHECKED) == handed else None


def _check_state(request: _Request, binding: Mapping[str, Any], key: str) -> Optional[CheckState]:
    """The one Card issued for the report, archived or not; two or a vanished one is `AcceptanceRefused`."""
    try:
        with open_board_ro(request.board) as conn:
            rows = [dict(r) for r in conn.execute(
                f"SELECT id, body, status, {WORKSTREAM_SELECT} FROM tasks WHERE idempotency_key = ?", (key,)).fetchall()]
            runs = load_runs_by_task(conn, [r["id"] for r in rows])
        issued_rows = query_decisions_in_append_order((CHECK_DECISION,), workstream=request.workstream)
    except _UNREADABLE:
        raise AcceptanceRefused("the board or the Decision Trail cannot be read; repeat the request once it can") from None
    logged = {str(r["card_id"]) for r in issued_rows if r["evidence"].get("idempotency_key") == key}
    if len(rows) > 1 or logged - {str(r["id"]) for r in rows}:
        raise AcceptanceRefused("the checking Card recorded for this report is missing or not the only one; restore it")
    if not rows:
        return None
    row, card_id = rows[0], str(rows[0]["id"])
    record = _read_record(request.workstream, card_id, ISSUED) or {}
    issued = (record.get("card_id"), record.get("body_sha256"), record.get("report"), row["workstream"]) == (
        card_id, _body_sha256(row["body"]), request.report._asdict(), request.workstream)
    status, last = str(row["status"]).lower(), (runs.get(card_id) or [{}])[-1]
    finished = status in ("done", "archived") and last.get("outcome") == "completed"
    result = _result(request, card_id, last) if finished else None
    return CheckState(card_id, status, issued, record.get("binding") == binding, finished, result, last.get("id"))


def _fence(request: _Request, review: _Review, key: str, check: Optional[CheckState],
           record: Callable[[str], None] = lambda _: None) -> CardFence:
    """The last step of the transaction that creates a Card for this report: whatever ``review`` and ``check`` said must still
    hold, or that Card is rolled back; then ``record`` it. The board, the Decision Trail, the registration and the settings
    take no other write until the commit; a pause waits for the request's `kanban_spawn_lock`. The run documents have no lock,
    and the forge is not read again."""
    @contextmanager
    def held() -> Iterator[Callable[[Any, str], None]]:
        with settings_lock(), repos_store_lock(), ExitStack() as until_commit:
            def last(_conn: Any, card_id: str) -> None:
                until_commit.enter_context(trail_held(request.workstream))
                now = _require_unchanged(request, review)
                if _check_state(request, review.binding, key) != check:  # reads what is committed, so never the new Card
                    raise AcceptanceRefused("the checking Card changed while this request was handled; repeat the request")
                _require_own_assessment(request, now, None)
                record(card_id)
            yield last
    return held


def _issue_record(request: _Request, binding: Mapping[str, Any], body: str, contract_sha256: str) -> Callable[[str], None]:
    def write(card_id: str) -> None:
        try:
            _write_record(request.workstream, card_id, seal(ISSUED, {
                "card_id": card_id, "body_sha256": _body_sha256(body), "report": request.report._asdict(), "binding": binding,
                "contract_sha256": contract_sha256}))
        except OSError:
            raise AcceptanceRefused("its record could not be stored for certain; repeat the request") from None
    return write


def _issue(request: _Request, review: _Review, key: str, session_id: Optional[str]) -> str:
    repo, workstream, unit, report, board = request
    try:
        sha256, path = store_contract(workstream, review.contract)
    except OSError:
        raise AcceptanceRefused("the public contract could not be stored for the checker; repeat the request") from None
    checkout = (f"git clone --no-hardlinks --no-checkout {shlex.quote(str(repo['path']))} app && cd app && "
                f"git checkout --detach {report.head_sha}")
    body = render_check_card(report, repo=str(repo["repo"]), repo_path=str(repo["path"]), workstream=workstream,
                             unit_line=unit_line(unit), contract_path=str(path), contract_sha256=sha256, checkout=checkout)
    require_unit_stamp(body, unit, "Generated checking Card body")
    model = phase_model_kwargs("verify", str(repo["slug"]), subphase="verify_behavior")
    fence = _fence(request, review, key, None, _issue_record(request, review.binding, body, sha256))
    with open_board(board) as conn, fence() as last:
        session, subscribe = card_reporter(conn, session_id, None)
        card_id = create_workstream_task(
            conn, title=CHECK_TITLE, body=body, assignee=WORKER_PROFILE, created_by=PLUGIN_ID, project_id="",
            workstream=workstream, idempotency_key=key, skills=[], model_override=model["model_override"],
            provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"], session_id=session,
            board=board, completion_contract="local-only", workspace_kind="scratch", goal_mode=False,
            fence=last)
        subscribe(card_id)
    return str(card_id)


def _record_once(request: _Request, decision: str, card_id: str, why: str, evidence: Mapping[str, Any]) -> Mapping[str, Any]:
    """The Card's one ``decision`` row, appended when an interrupted request left none; a failed write raises."""
    try:
        return log_decision_once(
            decision, existing=lambda conn: retry_decided_id(conn, card_id, decision), workstream=request.workstream,
            repo_slug=str(request.repo["slug"]), phase="verify" if decision == CHECK_DECISION else "build", card_id=card_id,
            why=why, evidence={**evidence, **unit_field(request.unit)}, result="spawned")[0]
    except (sqlite3.Error, OSError):
        raise AcceptanceRefused(f"Card {card_id} exists but the Decision Trail could not record it; repeat the request") from None


# --- The request ---------------------------------------------------------------------------------------------------------


def _require_own_assessment(request: _Request, review: _Review, confirmed: Optional[ConfirmedFailure]) -> None:
    """`AcceptanceRefused` when the newest Build's one assessment Card exists and is not proven to carry ``confirmed``."""
    card = build_assessment(review.context.tasks, request.unit, str(review.context.builds[-1]["id"]))
    if card is None:
        return
    ended = str(card["id"]) in retry_decisions(request.workstream, review.runs)[1]
    archived = str(card["status"]).lower() == "archived"
    if archived and ended:
        return  # its decision no longer counts, so the ordinary flow makes a new one
    if confirmed is None or confirmed.section not in str(card["body"]):
        raise AcceptanceRefused(f"assessment Card {card['id']} already covers this Unit's newest Build without this confirmed "
                                "failure; let the owner decide on that one first")
    if archived:
        raise AcceptanceRefused(f"assessment Card {card['id']} already carries this failure but is archived; restore it to Ready")


def _assess(request: _Request, review: _Review, confirmed: ConfirmedFailure, fence: CardFence) -> RetryLimitReached:
    """The ordinary Retry-limit answer, with its one assessment Card proven to carry ``confirmed``."""
    _require_own_assessment(request, review, confirmed)
    reached = limit_reached(request.workstream, request.board, request.repo, request.unit, review.context, review.runs,
                            review.verdict, [], (*confirmed, fence))
    card_id = reached.retry_limit["assessment_task_id"]
    if card_id is None:
        return reached
    row = read_task_row(resolve_kanban_db_path(request.board), card_id, "body") or {}
    linked = _record_once(request, _ASSESSMENT, card_id, "Retry limit reached; a reported acceptance failure was confirmed", {
        "newest_build_id": review.binding["assessed_build"], "retries_used": reached.retry_limit["retries_used"],
        "max_retries": reached.retry_limit["max_retries"], **confirmed.evidence})
    if confirmed.section not in str(row.get("body")) \
            or linked["evidence"].get("acceptance_failure") != confirmed.evidence["acceptance_failure"]:
        raise AcceptanceRefused(f"assessment Card {card_id} does not carry this confirmed failure; nothing was added to it")
    return reached


def _answer(request: _Request, session_id: Optional[str]) -> ValidationPending | RetryLimitReached:
    review, key = _current_review(request), check_key(request.workstream, request.unit, request.report)
    check = _check_state(request, review.binding, key)
    step = check_route(check)
    if step == "wait":  # `_fence` asks the same before a new Card
        _require_own_assessment(request, review, None)
    card_id = _issue(request, review, key, session_id) if check is None else check.card_id
    _record_once(request, CHECK_DECISION, card_id, "A reported acceptance failure needs an independent check", {
        "idempotency_key": key, "report_sha256": digest(request.report._asdict()), "binding_sha256": digest(review.binding),
        "change_id": request.report.change_id, "head_sha": request.report.head_sha, "round_id": review.binding["round"]["id"],
        "base_branch": review.binding["base"]["branch"], "contract_sha256": review.binding["contract"]["sha256"]})
    if check is None or step == "wait":
        return ValidationPending(card_id, "ready" if check is None else check.status)
    if step == "unconfirmed":
        raise unconfirmed(check)
    return _assess(request, review, confirmed_failure(request.report, check, review.binding), _fence(request, review, key, check))


def request_acceptance_assessment(repo_spec: Any, workstream: Any, acceptance_failure: Any, *, unit: Any = None,
                                  session_id: Optional[str] = None, board: Optional[str] = None) -> dict[str, Any]:
    """The answer to a strict ``acceptance_failure`` report, never a Build: ``validation_task_id`` while its one checking Card
    has not finished, the ordinary ``retry_limit`` once that Card reproduced the failure. Every other case raises a
    ``ValueError`` and starts nothing."""
    report = parse_report(acceptance_failure)
    validate_workstream_slug(workstream)
    request = _Request(registered_repo(repo_spec), workstream, optional_unit(unit), report, board)
    with state_unknown_boundary(workstream), kanban_spawn_lock(resolve_kanban_db_path(board)), plan_approval_lock():
        preflight_card_creation(workstream, board)
        answer = _answer(request, session_id)
    return {"ok": False, "error": str(answer), **({"validation_task_id": answer.task_id} if isinstance(answer, ValidationPending)
                                                  else {"retry_limit": answer.retry_limit})}


# --- The checker's handoff -------------------------------------------------------------------------------------------------


def checked_handoff(card_id: str, metadata: Any, run_id: Optional[int]) -> Optional[tuple[list[str], dict[str, str]]]:
    """``(why the checking Card `card_id` cannot hand over ``metadata``, what its completion metadata must add: the name of
    this submission)``; ``None`` for any other Card. It proves nothing until the run it names has completed."""
    row = read_task_row(resolve_kanban_db_path(), card_id, f"body, idempotency_key, current_run_id, {WORKSTREAM_SELECT}")
    if row is None or not str(row["idempotency_key"] or "").startswith(CHECK_KEY_PREFIX):
        return None
    workstream, running = str(row["workstream"]), row["current_run_id"]
    issued = _read_record(workstream, card_id, ISSUED)
    if issued is None or (issued["card_id"], issued["body_sha256"], issued["binding"]["board"]) != (
            card_id, _body_sha256(row["body"]), board_id()):
        return ["this Card is not provably the one Factonio issued; report that with kanban_block"], {}
    if type(running) is not int or run_id not in (None, running):
        return ["this is not the Card's current run"], {}
    failures = result_failures(
        metadata, head_sha=issued["report"]["head_sha"], contract_sha256=issued["contract_sha256"],
        expected=issued["report"]["expected"], hidden=hidden_names(metadata, restricted_scenario_names(workstream)))
    result, name = checked_result(metadata), uuid.uuid4().hex
    if failures or result is None:
        return failures or ["a result field is missing"], {}
    try:
        _write_record(workstream, name, seal(CHECKED, {"board": board_id(), "card_id": card_id, "run_id": running,
                                                       "submission": name, "result": result._asdict()}))
    except OSError:
        return ["the result could not be stored for certain; call kanban_complete again"], {}
    return [], {SUBMISSION_KEY: name}
