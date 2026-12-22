"""Retry limit (Thin Shell): the Build guard at the Retry limit, the one assessment Card it spawns, the owner's
recorded ``retry_limit_decision`` and the Define amendment Card that follows it. Every decision is
`verification.retry_assessment`'s; this module gathers rows."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable, Collection, Mapping, Optional

from ..config.config import (
    PLUGIN_ID, WORKER_PROFILE, holdout_dir_path, in_worker_context, kanban_spawn_lock,
    resolve_repo_max_retries, spec_file_path,
)
from ..foundation.registries import resolve_repo_forge_id
from ..foundation.store_kanban import (
    create_workstream_task, find_idempotent_task, open_board, preflight_card_creation,
    query_workstream_cards, resolve_calling_session_id, resolve_kanban_db_path, state_unknown_boundary,
)
from ..foundation.validators import validate_idempotency_key, validate_workstream_slug
from ..foundation.vocabulary import SPEC_MODES, WITHHELD_BARRIER, names_any, scrub_public
from ..harness import resolve_holdout_scope
from ..trail import claim_answer, log_decision_once, new_decision_id, record_transition
from ..verification.findings_ledger import (
    GROUP_OPEN_NON_CODE, build_findings_ledger, ledger_groups, newest_round_has_evidence,
    render_findings_ledger, unfinished_verify_cards, unit_builds,
)
from ..verification.panel import summarize_unit_retries
from ..verification.recurrence import (
    OPEN_EPISODE, PENDING_EPISODE, RepeatEvidence, RetryAuthority, change_diff_command, completing_change,
    render_recurrence,
)
from ..verification.retry_assessment import (
    AMENDMENT_REASONS, ASSESS_SKILL, DECISION_SCHEMA, DIGEST_REASONS, OUTCOMES, PROMISE_APPROVAL_DECISION,
    PROMISE_APPROVAL_SURFACE, REPEATED_DEFECT, RETRY_LIMIT_DECISION, SPAWN_ASSESSMENT,
    amendment_binding_failures, amendment_idempotency_key, amendment_refusal, amendment_stamp_lines, amendment_stamps,
    approval_digest, assessment_awaiting, assessment_idempotency_key, assessment_result_failures, assessment_trigger,
    can_assess, completed_result, decision_binding_failures, decision_effect, decision_mode, decision_why,
    ledger_open_code_ids, newest_assessment, newest_run_id, next_build_budget, own_records, owner_reason_required,
    promise_approval_failures, promise_digest, render_amendment_card, render_assessment_card, render_fix_inventory,
    render_owner_direction, result_digest,
)
from ..verification.rounds import ASSESSMENT_CONTRACT, answer_claims, change_scope, completion_recorded, retries, target_terms
from .common import facade, optional_unit, phase_model_kwargs, registered_now, require_unit_stamp, unit_field, unit_line
from .guards import (
    RetryStoreUnavailable, current_change as _current_change, decided_id, decided_scope, guard_closed_workstream, ledger_snapshot, linked_cards, load_assessment_card,
    mechanical_receipts, read_retry_authority, refuse_advisory_only, refuse_unavailable, refusal_reason, repair_builds,
    require_deliverable, require_deliverable_answer, require_open_episode, require_same_admission, resolved_mode,
    retry_cards as _board, retry_decision_rows, spawn_records, unit_label, withheld_names,
)

OWNER_SURFACES = ("the Desktop Inbox (the dashboard's Retry assessment step), `hermes factonio retry-decision <repo> --workstream W "
                  "[--unit U] --assessment <card_id> --choice <choice> --why <text> --confirm` or the approval-gated "
                  "`factonio_record_retry_decision` tool")


class RetryDecisionConflict(ValueError):
    """The owner already decided on this assessment Card (it is decided once), or a newer assessment or run replaced
    the one decided on; nothing was recorded."""


class RetryLimitReached(ValueError):
    """A Build refused at the Unit's Retry limit; ``retry_limit`` is the tool's structured refusal."""

    def __init__(self, message: str, retry_limit: dict[str, Any]) -> None:
        super().__init__(message)
        self.retry_limit = retry_limit


def _decision_section(decision: Mapping[str, Any], mode: Optional[str], hidden: Optional[Collection[str]]) -> str:
    """The generated section a Build under ``decision`` carries, from exactly the result it approved: a
    ``complete_fix`` ``## Fix Inventory`` or a ``directed_build`` ``## Owner Direction``, else ``""``. Text naming one
    of the ``hidden`` names (`withheld_names`) is withheld from it."""
    result, effect = decision["result"], decision_effect(decision_mode(mode, decision), decision["choice"])
    if effect == "one_build":
        return render_fix_inventory(result.get("inventory") or [], decision["why"], hidden,
                                    typed=decision.get("why_source") != "assessment")
    return render_owner_direction(decision, result.get("recommendation"), hidden) if effect == "directed_build" else ""


def guard_retry_limit(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      tasks: list[dict[str, Any]], runs: Mapping[str, Any]) -> dict[str, Any]:
    """Allow another Build of ``unit`` or raise `RetryLimitReached` (spawning the one assessment Card at the limit or
    for a fresh repeated defect), as `recurrence.retry_authority` decides.

    A request whose only reason would be open advisories (`advisory_only_retry`) raises ``ValueError`` first: no
    Card, assessment or Retry. The newest Build's unanswered assessment holds every repair of that Build, whatever
    newer reports show and whatever the Retry limit is now; only the owner's decision on it lets the next Build
    start. While its proof, or the proof an owner decision approved, cannot be read, nothing is created or spent
    (`guards.refuse_unavailable`). Returns ``{retry_number, budget, decision_id, decision_section, authority}``: the Build's Retry
    number over the Unit's lifetime, how it counts under a decision (`next_build_budget`), that decision's id (both
    ``None`` under the plain budget) and the section such a Build carries (`_decision_section`). Must run under
    `kanban_spawn_lock`.
    """
    auth, entry = read_retry_authority(workstream, board, repo, unit, tasks, runs)
    builds, decision, verdict = unit_builds(tasks, unit), auth.decision, auth.verdict
    refuse_advisory_only(workstream, board, unit, tasks, runs, builds, decision)
    refuse_unavailable(unit, auth)
    mode = resolved_mode(workstream, tasks, runs)
    if auth.granted:  # `retry_findings_ledger` refuses the Build while a Verify Card is unfinished
        number = int((entry or {}).get("executions") or 0)
        return {"retry_number": number, "decision_id": verdict["decision_id"], "authority": auth,
                "budget": next_build_budget(builds, runs, resolve_repo_max_retries(repo), decision,
                                            decision_mode(mode, decision), number) if decision else None,
                "decision_section": _decision_section(decision, mode, auth.hidden) if decision else ""}
    payload = {"unit": unit, "retries_used": auth.used, "max_retries": auth.limit,
               "assessment_task_id": None, "decision_id": verdict["decision_id"], "awaiting": verdict["awaiting"],
               "trigger": auth.trigger}
    if verdict["limit"] or auth.stop:
        payload.update(_assessment_state(workstream, board, repo, unit, tasks, runs, builds, payload, auth, mode))
    directed = decision is not None and decision_effect(decision_mode(mode, decision), decision["choice"]) == "directed_build"
    raise RetryLimitReached(_refusal_message(unit, refusal_reason(auth, payload), payload,
                                             directed=directed and not verdict["limit"] and not auth.stop), payload)


def _refusal_message(unit: Optional[str], reason: str, payload: Mapping[str, Any], *, directed: bool = False) -> str:
    """The refusal text; ``directed``: the owner-directed decision waits for a new rejection, not for an assessment."""
    awaiting = payload["awaiting"]
    verify = ("a further Build under the owner's decision needs a new Verify rejection of the newest Build it allowed"
              if directed else
              "finish verifying the Unit's newest Build first; then the Retry limit spawns one assessment Card")
    nxt = {
        "verify": verify,
        "assessment": f"the assessment Card {payload['assessment_task_id']} decides the outcome first",
        "owner_decision": f"the owner records a Retry-limit decision on assessment {payload['assessment_task_id']} "
                          f"with {OWNER_SURFACES}; nothing proceeds without it",
        "amendment": "a Build waits for the done amendment Card of the owner's decision (`factonio_spawn_amendment`)",
        "none": "no Build follows this decision",
    }[awaiting]
    return (f"{unit_label(unit)}: {reason} (retries used: {payload['retries_used']}, max_retries: "
            f"{payload['max_retries']}). No Build Card was created: {nxt}.")


def _assessment_state(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      tasks: list[dict[str, Any]], runs: Mapping[str, Any], builds: list[dict[str, Any]],
                      payload: Mapping[str, Any], auth: RetryAuthority, mode: Optional[str]) -> dict[str, Any]:
    """``{awaiting, assessment_task_id}`` at the limit or a repeat: a pending episode's Card as it stands, even while
    a newer Verify Card is unfinished; ``verify`` with nothing to assess yet; else the one new Card of the newest
    Build (one key, so a repeat and the limit never assess it twice). ``mode``: the Workstream's resolved mode, for
    a new Card's choices rule."""
    if auth.current is not None:
        return {"awaiting": assessment_awaiting(auth.current.get("status")),
                "assessment_task_id": str(auth.current["id"])}
    linked, receipts = linked_cards(board, tasks), mechanical_receipts(workstream)
    newest = builds[-1] if builds else None
    if newest is None or not can_assess(
            newest, runs=runs.get(newest["id"]), unfinished=unfinished_verify_cards(tasks, unit),
            has_evidence=newest_round_has_evidence(linked, runs, receipts, unit=unit)):
        return {"awaiting": "verify"}
    key = assessment_idempotency_key(workstream, unit, str(newest["id"]))
    names = withheld_names(workstream, unit, tasks, runs)
    history = build_findings_ledger(linked, runs, receipts, unit=unit, restricted_names=names)
    ledger = render_findings_ledger(history, retry_number=int(payload["retries_used"]),
                                    max_retries=payload["max_retries"],
                                    snapshot=ledger_snapshot(board, str(repo["repo"]), workstream, unit))
    links = auth.evidence.links if auth.stop == OPEN_EPISODE else []
    recurrence = render_recurrence(links, repair_builds(builds, runs, links), names,
                                   known_ids={str(e["id"]) for e in history["entries"]}) if links else ""
    shown = [{**b, "title": WITHHELD_BARRIER if names is None or names_any(str(b.get("title")), names) else b.get("title")}
             for b in builds]
    card_id = _spawn_assessment(workstream, board, repo, unit, shown, runs, ledger + recurrence, key, payload,
                                auth.evidence, mode)
    return {"awaiting": assessment_awaiting(None), "assessment_task_id": card_id}


def _spawn_assessment(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      builds: list[dict[str, Any]], runs: Mapping[str, Any], ledger: str, key: str,
                      payload: Mapping[str, Any], evidence: RepeatEvidence, mode: Optional[str]) -> str:
    """Spawn it: the cumulative diff is of the Change the newest Build's completing run delivered
    (`completing_change`), and the creation record keeps the contract's version, the trigger, the active allowance's
    counts, the finding ids a complete inventory owes, the registered target and the governing records (``evidence``)
    its episode rests on."""
    slug, newest, scope = str(repo["slug"]), builds[-1], change_scope(repo)
    links = evidence.links if payload["trigger"] == REPEATED_DEFECT else []
    default_branch = str(repo.get("default_branch") or "main")
    pr, local = completing_change(newest, runs.get(newest["id"]), scope=scope, default_branch=default_branch)
    header = {
        "full_repo": repo["repo"], "repo_path": repo["path"], "workstream": workstream, "unit_line": unit_line(unit),
        "retries_used": payload["retries_used"], "max_retries": payload["max_retries"],
        "spec_path": spec_file_path(workstream), "mode": mode,
        "diff_command": change_diff_command(pr, local, forge=resolve_repo_forge_id(repo), repo_path=str(repo["path"]),
                                            default_branch=default_branch, host=scope.host if scope else None),
    }
    body = render_assessment_card(header=header, builds=[(str(b["id"]), str(b.get("title") or "")) for b in builds],
                                  ledger=ledger, repeated=bool(links), governing=list(evidence.records))
    require_unit_stamp(body, unit, "Generated assessment Card body")
    title = f"[assess] {'Repeated defect' if links else 'Retry limit'}: {unit or workstream}"
    task_id = _create_worker_card(repo, workstream, board, title=title, body=body, key=key, skill=ASSESS_SKILL,
                                  session_id=None, workspace_kind="scratch", goal_mode=False)
    record_transition(SPAWN_ASSESSMENT, workstream=workstream, repo_slug=slug, phase="build", card_id=task_id,
                      why=(f"{'Repeated blocking defect' if links else 'Retry limit reached'} at {payload['retries_used']} of "
                           f"{retries(payload['max_retries'])}"),
                      evidence={"idempotency_key": key, "newest_build_id": str(newest["id"]),
                                "retries_used": payload["retries_used"], "max_retries": payload["max_retries"],
                                "contract": ASSESSMENT_CONTRACT, "target": target_terms(scope),
                                "trigger": payload["trigger"], **unit_field(unit),
                                "governing": list(evidence.records), "mandatory": ledger_open_code_ids(body),
                                **({"repeats": [{"earlier": link["earlier"]["id"], "current": link["current"]["id"],
                                                 "lane": link["lane"], "via": link["via"]} for link in links]}
                                   if links else {})},
                      result="spawned")
    return task_id


def _create_worker_card(repo: Mapping[str, Any], workstream: str, board: Optional[str], *, title: str, body: str,
                        key: Optional[str], skill: str, session_id: Optional[str], **workspace: Any) -> str:
    """Create one local-only worker Card of ``skill`` on the Workstream's board (the `define` phase models), subscribed
    to the calling session; ``workspace`` is its ``workspace_kind`` / ``workspace_path`` / ``goal_mode``."""
    model = phase_model_kwargs("define", str(repo["slug"]))
    session = resolve_calling_session_id(session_id)
    with open_board(board) as conn:
        task_id = create_workstream_task(
            conn, title=title[:120], body=body, assignee=WORKER_PROFILE, created_by=PLUGIN_ID, project_id="",
            workstream=workstream, idempotency_key=key, skills=[skill], model_override=model["model_override"],
            provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"],
            session_id=session, board=board, completion_contract="local-only", **workspace,
        )
        facade().auto_subscribe_task(conn, task_id, session_id=session)
    return task_id


# --- Owner decision -----------------------------------------------------------------------------------------------


def _decision_inputs(workstream: Any, unit: Any, assessment_card_id: Any, choice: Any, why: Any,
                     *, optional_why: bool = False) -> tuple[Optional[str], str, Optional[str]]:
    """``(Unit, assessment Card id, stripped why)``; ``optional_why`` (the dashboard) lets ``why`` be ``None``
    (``None`` then) or blank (``""``), for `owner_reason_failures` to judge once the Workstream's mode is known."""
    validate_workstream_slug(workstream)
    clean_unit = optional_unit(unit)
    if choice not in OUTCOMES:
        raise ValueError(f"choice must be exactly one of {', '.join(OUTCOMES)}")
    typed = isinstance(why, str) and (optional_why or bool(why.strip()))
    if not typed and not (optional_why and why is None):
        raise ValueError("why must be a non-blank string")
    if not isinstance(assessment_card_id, str) or not assessment_card_id.strip():
        raise ValueError("assessment_card_id must be a non-blank Card id")
    return clean_unit, assessment_card_id.strip(), why.strip() if isinstance(why, str) else None


def _require_decidable(tasks: list[dict[str, Any]], runs: Mapping[str, Any], unit: Optional[str], card_id: str,
                       choice: str, expected_run_id: Optional[int] = None, *, recorded: bool = False) -> int:
    """The newest run of ``card_id``; ``ValueError`` unless that is the Unit's newest assessment Card, ``done``, with a
    valid outcome that backs ``choice`` (`retry_choice_failures`) and, given ``expected_run_id``, that run as its
    newest. ``recorded``: the Trail holds a completion of ``card_id``, so a Card or run that is gone is a lost
    binding (`RetryDecisionConflict`), not an invalid request."""
    lost = RetryDecisionConflict(f"the completion of assessment Card {card_id} is recorded, but the board no longer holds "
                                 "that Card or run; restore it or complete a new run")
    card = newest_assessment(tasks, unit)
    if recorded and not any(str(t.get("id")) == card_id for t in tasks):
        raise lost
    if card is None or str(card["id"]) != card_id:
        newest = card["id"] if card else "none"
        raise ValueError(f"{card_id} is not the newest assessment Card of {unit_label(unit)} (newest: {newest})")
    newest_run = newest_run_id(runs.get(card["id"]))
    if expected_run_id is not None and newest_run is not None and newest_run != expected_run_id:  # before not-done:
        raise RetryDecisionConflict(f"assessment Card {card_id} was re-run since run {expected_run_id}; refresh and "
                                    "decide on its newest outcome")  # a re-run still in flight is a conflict too
    if str(card.get("status") or "").strip().lower() != "done":  # an archived one is neither queued nor decidable
        raise ValueError(f"assessment Card {card_id} is not done (status {card.get('status')!r})")
    result = completed_result(runs.get(card["id"]))
    if recorded and newest_run is None:
        raise lost
    if newest_run is None or expected_run_id is not None and newest_run != expected_run_id:
        raise ValueError(f"assessment Card {card_id} has no run {expected_run_id or ''} to decide on")
    failures = assessment_result_failures(result, card.get("body"), choice)
    if failures:
        raise ValueError(f"assessment Card {card_id} holds no valid outcome for {choice}: {'; '.join(failures)}")
    return newest_run


def _not_yet_decided(card_id: str, decision: str = RETRY_LIMIT_DECISION, what: str = "assessment Card", *,
                     mine: Optional[Callable[[Any], bool]] = None, recheck: Optional[Callable[[], None]] = None,
                     row_id: Optional[str] = None) -> Any:
    """The once-only check `log_decision_once` runs under the Trail write lock, for a Retry-limit decision over the
    rows ``mine`` accepts (`decided_scope`); ``recheck`` re-reads the stores there too, so a run, result or governing
    fact replaced after validation is refused with the append. ``row_id``: the decision about to be appended also claims
    the Card's one answer (`claim_answer`), so losing its row never reopens the question."""
    def existing(conn: sqlite3.Connection) -> Optional[str]:
        decided = decided_id(conn, decision, card_id, mine)
        if decided is not None:
            raise RetryDecisionConflict(f"the owner already decided on {what} {card_id} ({decided}); it is decided once")
        if recheck is not None:
            recheck()
        if row_id is not None:
            claim_answer(conn, card_id, row_id)
        return None
    return existing


def _still_valid(pending: Mapping[str, Any], validate: Callable[[], dict[str, Any]]) -> Callable[[], None]:
    """The recheck under the Trail write lock: exactly the decision ``pending`` still validates over the stores read
    now."""
    def check() -> None:
        if validate() != pending:
            raise RetryDecisionConflict(f"assessment Card {pending['evidence']['assessment_card_id']} or the facts its "
                                        "decision rests on changed since it was checked; refresh and decide again")
    return check


def validate_retry_decision(repo_spec: Any, workstream: Any, unit: Any, assessment_card_id: Any, choice: Any,
                            why: Any, *, board: Optional[str] = None, expected_run_id: Optional[int] = None
                            ) -> dict[str, Any]:
    """The ``retry_limit_decision`` row the owner would record (``repo_slug``, ``why``, ``evidence``), read-only.
    ``ValueError`` unless it names the Unit's newest ``done`` assessment Card and binds exactly to the Repository,
    Workstream and Unit that Card is stamped for, with a choice its outcome backs (`decision_binding_failures`), and
    `RetryDecisionConflict` when that Card is already decided. The evidence pins the assessed run and the exact result
    approved there on every surface, with the governing records its episode rests on, the choice's effect and whether
    the owner typed the why: no later run, edited result or changed mode inherits the answer.
    A choice whose why directs the next Build (`owner_reason_required` in the Workstream's resolved mode) needs a
    non-blank typed ``why`` on every surface. With ``expected_run_id`` (the dashboard) any other choice takes no
    ``why`` (``None``): the why is that run's recommendation, read with every other rule from one board read.
    That run's result must be the one its trusted completion recorded (`RetryAuthority.unproven`; else a conflict): a
    confirmation that pins only the run approves nothing else, with or without a dashboard read before it.
    ``effect`` is the choice's `decision_effect` (never recorded).
    """
    dashboard = expected_run_id is not None
    clean_unit, card_id, clean_why = _decision_inputs(workstream, unit, assessment_card_id, choice, why,
                                                      optional_why=dashboard)
    repo = registered_now(repo_spec)
    tasks, runs = _board(workstream, board)
    card = load_assessment_card(card_id, board)  # refuses a Card whose creation record contradicts it
    _refuse_decided(workstream, card_id, decided_scope(repo_spec, workstream, clean_unit, card_id))
    records = spawn_records(workstream, [card_id])
    run_id = _require_decidable(tasks, runs, clean_unit, card_id, choice, expected_run_id,
                                recorded=completion_recorded(card_id, records))
    auth, _ = read_retry_authority(workstream, board, repo, clean_unit, tasks, runs)
    require_open_episode(auth, clean_unit, card_id, str((card or {}).get("idempotency_key") or ""))
    if auth.unproven:
        raise RetryDecisionConflict(f"{auth.unproven}, so it is not what was confirmed; restore it or complete a new run")
    mode, result = resolved_mode(workstream, tasks, runs), completed_result(runs.get(card_id))
    body, effect = (card or {}).get("body"), decision_effect(mode, choice)
    opened = [r["evidence"].get("governing") for r in own_records(card_id, records)]
    typed, reason = not dashboard or owner_reason_required(mode, choice), decision_why(mode, choice, clean_why, result, card_id, dashboard)
    require_deliverable({**(card or {}), "workstream": workstream}, choice, result, reason, withheld_names(workstream, clean_unit, tasks, runs))
    row = {"id": "pending", "decision": RETRY_LIMIT_DECISION, "repo_slug": str(repo["slug"]),
           "why": scrub_public(reason),  # as it is stored
           "evidence": {"schema": DECISION_SCHEMA, "workstream": workstream, "unit": clean_unit,
                        "assessment_card_id": card_id, "choice": choice, "retries_used": auth.used,
                        "max_retries": auth.limit, "assessment_run_id": run_id,
                        "result_sha256": result_digest(result, body), "trigger": assessment_trigger(body),
                        "effect": effect, "mode": mode, "why_source": "owner" if typed else "assessment",
                        "governing": next((g for g in opened if g is not None), list(auth.evidence.records))},
           "effect": effect}
    failures = decision_binding_failures(row, repo=repo, workstream=workstream, unit=clean_unit, tasks=tasks, runs=runs)
    if failures:
        raise ValueError(f"the decision does not bind to assessment Card {card_id}: {'; '.join(failures)}")
    return row


def _refuse_decided(workstream: Any, card_id: str, mine: Callable[[Any], bool]) -> None:
    decided = next((str(r["id"]) for r in retry_decision_rows(workstream, [card_id]) if mine(r)), None) \
        or answer_claims(spawn_records(workstream, [card_id])).get(card_id)
    if decided is not None:
        raise RetryDecisionConflict(f"the owner already decided on assessment Card {card_id} ({decided}); it is "
                                    "decided once")


def _owner_only() -> None:
    if in_worker_context():
        raise PermissionError(f"the Retry-limit decision is owner-only and refused in the factonio worker profile and "
                              f"Kanban worker runs; the owner uses {OWNER_SURFACES}.")


def record_retry_decision(repo_spec: Any, workstream: Any, unit: Any, assessment_card_id: Any, choice: Any, why: Any,
                          *, actor: str, board: Optional[str] = None, expected_run_id: Optional[int] = None,
                          approved: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Record the owner's one ``retry_limit_decision`` that `validate_retry_decision` accepts, sealed with its
    `approval_digest`. ``approved``: the validated row a human was shown; anything else now is a conflict.

    Owner-only (``PermissionError`` in a worker); every refusal (``ValueError``) writes nothing.
    """
    _owner_only()

    def validate() -> dict[str, Any]:
        return validate_retry_decision(repo_spec, workstream, unit, assessment_card_id, choice, why, board=board,
                                       expected_run_id=expected_run_id)
    pending = validate() if approved is None else dict(approved)
    evidence = pending["evidence"]
    card_id, clean_unit = evidence["assessment_card_id"], evidence["unit"]
    sealed = {**evidence, "approval_sha256": approval_digest({**pending, "card_id": card_id, "actor": actor})}
    row_id = new_decision_id()
    row, _ = log_decision_once(RETRY_LIMIT_DECISION, row_id=row_id,
                               existing=_not_yet_decided(card_id, mine=decided_scope(repo_spec, workstream, clean_unit, card_id),
                                                         recheck=_still_valid(pending, validate), row_id=row_id),
                               workstream=workstream,
                               repo_slug=pending["repo_slug"], phase="build", card_id=card_id, actor=actor,
                               why=pending["why"], evidence=sealed, result="recorded")
    return {"ok": True, "decision_id": row["id"], "choice": choice, "assessment_card_id": card_id,
            "workstream": workstream, **unit_field(clean_unit), "effect": pending["effect"]}


def record_dashboard_decision(repo_slug: str, workstream: str, unit: Optional[str], assessment_card_id: str,
                              choice: str, *, expected_run_id: int, why: Optional[str] = None,
                              board: Optional[str] = None) -> dict[str, Any]:
    """The dashboard's `record_retry_decision` (``actor="human"``) on the assessed run ``expected_run_id``, which must
    still be the Card's newest run (`RetryDecisionConflict` otherwise): the owner's typed ``why`` for a choice that
    directs the next Build, else no ``why`` and the run's full recommendation recorded as it
    (`validate_retry_decision`). Owner-only; every refusal writes nothing."""
    return record_retry_decision(repo_slug, workstream, unit, assessment_card_id, choice, why, actor="human",
                                 board=board, expected_run_id=expected_run_id)


def record_promise_approval(repo_spec: Any, workstream: Any, unit: Any, card_id: Any, why: Any, *, actor: str,
                            board: Optional[str] = None) -> dict[str, Any]:
    """Record the owner's one ``promise_approval`` for one digest-stamped amendment Card: it lets exactly that Card
    hand off a changed promise (`promise_approved`) and nothing else.

    Owner-only (``PermissionError`` in a worker); every refusal (``ValueError``) writes nothing.
    """
    if in_worker_context():
        raise PermissionError("the promise approval is owner-only and refused in the factonio worker profile and "
                              f"Kanban worker runs; the owner uses {PROMISE_APPROVAL_SURFACE}.")
    validate_workstream_slug(workstream)
    clean_unit = optional_unit(unit)
    if not all(isinstance(v, str) and v.strip() for v in (card_id, why)):
        raise ValueError("the amendment Card id and why must be non-blank strings")
    clean_id, clean_why = str(card_id).strip(), str(why).strip()
    repo = registered_now(repo_spec)
    status, tasks, _ = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status != "ok":
        raise RetryStoreUnavailable(f"kanban.db is {status}; the amendment Card cannot be read.")
    card = next((t for t in tasks if str(t.get("id")) == clean_id), None)
    failures = promise_approval_failures(card, repo_full=str(repo["repo"]), workstream=workstream, unit=clean_unit)
    if failures:
        raise ValueError(f"no promise approval binds to {clean_id}: {'; '.join(failures)}")
    stamps = amendment_stamps((card or {}).get("body"))[1]
    evidence = {"schema": 1, "amendment_card_id": clean_id, "workstream": workstream, "unit": clean_unit,
                "promise_digest": stamps.digest if stamps else None, "reason": stamps.reason if stamps else None}
    row, _ = log_decision_once(PROMISE_APPROVAL_DECISION,
                               existing=_not_yet_decided(clean_id, PROMISE_APPROVAL_DECISION, "amendment Card"),
                               workstream=workstream, repo_slug=str(repo["slug"]), phase="define", card_id=clean_id,
                               actor=actor, why=clean_why, evidence=evidence, result="recorded")
    return {"ok": True, "decision_id": row["id"], "amendment_card_id": clean_id, "workstream": workstream,
            **unit_field(clean_unit)}


# --- Define amendment ---------------------------------------------------------------------------------------------


def _amendment_inputs(workstream: Any, unit: Any, reason: Any, brief: Any, idempotency_key: Any) -> Optional[str]:
    """The validated Unit; ``ValueError`` on any malformed argument (before anything is read)."""
    validate_workstream_slug(workstream)
    clean_unit = optional_unit(unit)
    if reason not in AMENDMENT_REASONS:
        raise ValueError(f"reason must be exactly one of {', '.join(AMENDMENT_REASONS)}")
    if not isinstance(brief, str) or not brief.strip() or "\x00" in brief:
        raise ValueError("brief must be a non-blank string without NUL bytes")
    if idempotency_key is not None:
        if reason != "scenario_fix":
            raise ValueError(f"idempotency_key applies only to scenario_fix: a {reason} amendment is idempotent per "
                             "owner decision")
        validate_idempotency_key(idempotency_key)
    return clean_unit


def _spec_promise(workstream: str, reason: str) -> Optional[str]:
    """The `promise_digest` of the Workstream's ``spec.md`` (``None`` for ``spec_conflict``); ``ValueError`` without a
    ``spec.md`` to amend, or a digest reason whose promise cannot be read."""
    try:
        text = spec_file_path(workstream).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ValueError("the Workstream has no spec.md to amend") from None
    if reason not in DIGEST_REASONS:
        return None
    try:
        digest = promise_digest(text)
    except ImportError as exc:
        missing = exc.name or "markdown_it"
        raise ValueError(f"the promise digest needs markdown-it-py (`{missing}` cannot be imported)") from None
    if digest is None:
        raise ValueError("spec.md has no `## Goals and acceptance criteria` section to take the promise digest of")
    return digest


def _unit_scenario_dir(workstream: str, unit: Optional[str]) -> Path:
    """The Unit's hidden scenario directory: ``holdout/<unit>`` when the directory is Unit-partitioned, else the flat
    one (`resolve_holdout_scope`); ``ValueError`` when it cannot be resolved."""
    root = holdout_dir_path(workstream)
    try:
        scope = resolve_holdout_scope(root, unit=unit)
    except (OSError, ValueError) as exc:
        raise ValueError(f"the hidden scenario directory cannot be resolved: {exc}") from None
    if scope["scoped_dir"] is not None:
        return Path(scope["scoped_dir"])
    if scope["mode"] == "missing" and unit is not None:
        return Path(scope["root"]) / unit
    raise ValueError(f"the Unit's hidden scenario directory cannot be resolved: {'; '.join(scope['errors'])}")


def _amendment_body(repo: Mapping[str, Any], workstream: str, unit: Optional[str], reason: str, brief: str,
                    decision: Optional[Mapping[str, Any]], tasks: list[dict[str, Any]], runs: Mapping[str, Any],
                    ledger: Mapping[str, Any], hidden: Optional[Collection[str]]) -> tuple[str, Optional[str]]:
    """``(Card body, promise digest)``; ``ValueError`` before any Card when the Workstream has nothing to amend."""
    mode = resolved_mode(workstream, tasks, runs)
    if mode not in SPEC_MODES:
        raise ValueError(f"Workstream mode {mode!r} has no Specification to amend (only {', '.join(SPEC_MODES)})")
    digest = _spec_promise(workstream, reason)
    limit = resolve_repo_max_retries(repo)
    entry = summarize_unit_retries(tasks, runs, max_retries=limit, implicit_unit=True)["by_unit"].get(unit)
    header = {
        "full_repo": repo["repo"], "repo_path": repo["path"], "workstream": workstream, "mode": mode,
        "unit_line": unit_line(unit), "spec_path": spec_file_path(workstream),
        "acceptance_path": facade().acceptance_file_path(workstream),
        "scenario_dir": _unit_scenario_dir(workstream, unit),
        "reason": reason, "stamps": amendment_stamp_lines(reason, decision["id"] if decision else None, digest),
        "change": _current_change(unit_builds(tasks, unit), runs),
    }
    body = render_amendment_card(
        header=header, decision=decision, brief=brief,
        assessment=decision["result"] if decision else {},
        hidden=hidden,
        ledger=render_findings_ledger(ledger, retry_number=int((entry or {}).get("retries") or 0), max_retries=limit))
    require_unit_stamp(body, unit, "Generated amendment Card body")
    return body, digest


def _amendment_target(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      reason: str, tasks: list[dict[str, Any]], runs: Mapping[str, Any]
                      ) -> tuple[Optional[dict[str, Any]], dict[str, Any], Optional[RetryAuthority]]:
    """``(the decision the amendment answers, the Unit's ledger, the authority that decision was read with)``; ``ValueError`` when
    ``reason`` is not allowed."""
    decision = None
    if reason != "scenario_fix" and unit_builds(tasks, unit):
        auth, _ = read_retry_authority(workstream, board, repo, unit, tasks, runs)
        refuse_unavailable(unit, auth)
        if auth.stop == PENDING_EPISODE and auth.current is not None:  # an earlier decision answers no later episode
            raise ValueError(f"{unit_label(unit)}: assessment Card {auth.current['id']} awaits the owner's decision "
                             "to be recorded on it, so no earlier decision allows an amendment. No amendment Card was "
                             "created.")
        decision = auth.decision
    else:
        auth = None
    ledger = build_findings_ledger(linked_cards(board, tasks), runs, mechanical_receipts(workstream), unit=unit,
                                   restricted_names=withheld_names(workstream, unit, tasks, runs))
    refusal = amendment_refusal(reason, decision, [e["id"] for e in ledger_groups(ledger)[GROUP_OPEN_NON_CODE]])
    if refusal is not None:
        raise ValueError(f"{unit_label(unit)}: {refusal}. No amendment Card was created.")
    return decision, ledger, auth


def _require_bound_replay(card_id: str, tasks: list[dict[str, Any]], repo_full: str, workstream: str, unit: Optional[str],
                          reason: str, decision_id: Optional[str]) -> None:
    """``ValueError`` unless the Card a replay key names is this Workstream's amendment of exactly this Unit, reason
    and decision: a key never returns another Workstream's or Unit's Card."""
    card = next((t for t in tasks if str(t.get("id")) == card_id), None)
    failures = amendment_binding_failures(card, workstream=workstream, unit=unit, reason=reason,
                                          decision_id=decision_id, repo=repo_full)
    if failures:
        raise ValueError(f"the replay key names Card {card_id}, which is not this amendment: {'; '.join(failures)}. "
                         "No amendment Card was created.")


def _spawn_amendment_locked(repo: Mapping[str, Any], workstream: str, unit: Optional[str], reason: str, brief: str,
                            idempotency_key: Optional[str], session_id: Optional[str], board: Optional[str]
                            ) -> dict[str, Any]:
    preflight_card_creation(workstream, board)  # paused or unknown state: refused before any read or Card
    _, tasks, runs = guard_closed_workstream(workstream, board, None)  # amendments have no closed override
    decision, ledger, auth = _amendment_target(workstream, board, repo, unit, reason, tasks, runs)
    decision_id = decision["id"] if decision else None
    key = amendment_idempotency_key(workstream, unit, decision_id, idempotency_key)
    result = {"ok": True, "workstream": workstream, "reason": reason, "decision_id": decision_id, **unit_field(unit)}
    existing = find_idempotent_task(resolve_kanban_db_path(board), key) if key is not None else None
    if existing is not None:
        _require_bound_replay(existing, tasks, str(repo["repo"]), workstream, unit, reason, decision_id)
        return {**result, "task_id": existing, "replayed": True}
    hidden = withheld_names(workstream, unit, tasks, runs)
    require_deliverable_answer(decision, tasks, workstream, hidden)
    body, digest = _amendment_body(repo, workstream, unit, reason, brief, decision, tasks, runs, ledger, hidden)
    if auth is not None:
        require_same_admission(workstream, board, repo, unit, auth)
    task_id = _create_worker_card(repo, workstream, board, title=f"[define] [amend] {unit or workstream}: {reason}",
                                  body=body, key=key, skill="factonio:define", session_id=session_id,
                                  workspace_kind="dir", workspace_path=str(repo["path"]), goal_mode=True)
    record_transition("spawn_amendment", workstream=workstream, repo_slug=str(repo["slug"]), phase="define",
                      card_id=task_id, why=f"{reason} amendment of {unit_label(unit)}", result="spawned",
                      evidence={"reason": reason, "decision_id": decision_id, "promise_digest": digest,
                                "idempotency_key": key, **unit_field(unit)})
    return {**result, "task_id": task_id, "replayed": False, "promise_digest": digest}


def spawn_amendment(repo_spec: Any, workstream: Any, unit: Any, reason: Any, brief: Any, *,
                    idempotency_key: Any = None, session_id: Optional[str] = None,
                    board: Optional[str] = None) -> dict[str, Any]:
    """Create the Define amendment Card (`factonio:define`, ``[define] [amend] ...``) of a Unit in its Workstream.

    ``approach`` / ``spec_conflict`` need the Unit's governing ``different_approach`` / ``spec_conflict`` decision and
    are idempotent per decision; ``scenario_fix`` needs an open non-code finding in the Unit's ledger. A paused or
    closed Workstream, or any refusal (``ValueError``), creates no Card and no Decision Trail row.
    """
    clean_unit = _amendment_inputs(workstream, unit, reason, brief, idempotency_key)
    with state_unknown_boundary(workstream), kanban_spawn_lock(resolve_kanban_db_path(board)):
        repo = registered_now(repo_spec)
        return _spawn_amendment_locked(repo, workstream, clean_unit, reason, brief, idempotency_key, session_id, board)
