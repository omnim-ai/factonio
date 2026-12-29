"""Retry limit (Thin Shell): the Build guard at the limit or a repeated blocker (`early_wait`), its one assessment Card,
the owner's recorded ``retry_limit_decision`` and the Define amendment Card that follows it. Every decision is
`verification.retry_assessment`'s; this module gathers rows."""

from __future__ import annotations

import sqlite3
import time
from contextlib import nullcontext
from typing import Any, Callable, Mapping, Optional

from ..config.config import (
    PLUGIN_ID, WORKER_PROFILE, in_worker_context, kanban_spawn_lock, resolve_repo_max_retries,
    spec_file_path,
)
from ..foundation.host_bindings import AdmittedAmendment, CardFence, retry_follow_up
from ..foundation.registries import resolve_repo_forge_id
from ..foundation.retry_decision import ARCHIVED_FIRST, DECIDE_AGAIN, archived_build, decided_before, owner_budget
from ..foundation.store_kanban import (
    create_workstream_task, find_idempotent_task, open_board, preflight_card_creation, query_workstream_cards,
    read_task_row, resolve_kanban_db_path, state_unknown_boundary,
)
from ..foundation.validators import validate_idempotency_key, validate_workstream_slug
from ..foundation.vocabulary import ASSESS_PHASE, SPEC_MODES
from ..metrics.card_scope import read_retry_records
from ..trail import log_decision_once, merge_only_card_ids, new_decision_id, record_transition, retry_decided_id, retry_decided_locked
from ..verification.define_outputs import carry_contract, contract_carried
from ..verification.findings_ledger import (
    GROUP_OPEN_NON_CODE, build_findings_ledger, ledger_groups, newest_round_has_evidence, newest_round_passed,
    newest_round_verdicts, open_advisories_only, render_findings_ledger, unfinished_verify_cards, unit_builds,
)
from ..verification.merge_only import repair_cards
from ..verification.panel import card_targets, classify_phase_from_card
from ..verification.retry_assessment import (
    AMENDMENT_REASONS, ASSESS_SKILL, DIGEST_REASONS, OUTCOMES, PROMISE_APPROVAL_DECISION, PROMISE_APPROVAL_SURFACE,
    RETRY_LIMIT_DECISION, advisory_only_retry, amendment_binding_failures, amendment_idempotency_key,
    amendment_done, amendment_refusal, amendment_stamp_lines, amendment_stamps, assessment_awaiting, assessment_idempotency_key,
    assessment_metadata, bound_decision, build_assessment, can_assess, change_diff_command, decided_assessment,
    decision_binding_failures, decision_effect, ledger_open_code_ids, newest_assessment, newest_build_rejected, newest_run_id, owner_reason_failures,
    owner_reason_required, promise_approval_failures, promise_digest, render_amendment_card, render_assessment_card,
    repeat_reason, retry_allowance, retry_choice_failures,
)
from ..verification.retry_charges import RetryRecords, answered_stamp_line, build_budget, epoch_charges, unit_retries
from .common import AutomaticStart, card_reporter, facade, generated_contract_rule, optional_unit, phase_model_kwargs, require_unit_stamp, unit_field, unit_line
from .guards import (
    RetryContext, awaited_repeats, decision_section, guard_closed_workstream, keep_wait, ledger_snapshot, linked_cards, mechanical_receipts,
    resolved_mode, restricted_scenario_names, retry_decisions, unit_label, unit_scenario_dir,
)
from .run_documents import retain_original

# The Desktop shows no assessment step below the limit, so an early wait names only these two.
OWNER_COMMANDS = ("`hermes factonio retry-decision <repo> --workstream W [--unit U] --assessment <card_id> --choice "
                  "<choice> --why <text> --confirm` or the approval-gated `factonio_record_retry_decision` tool")
OWNER_SURFACES = f"the Desktop Inbox (the dashboard's Retry assessment step), {OWNER_COMMANDS}"


class RetryDecisionConflict(ValueError):
    """The owner already decided on this assessment Card (it is decided once), or a newer assessment or run replaced
    the one decided on; nothing was recorded."""


class RetryStoreUnavailable(ValueError):
    """`kanban.db` cannot be read, so the assessment Card cannot be checked; nothing was recorded."""


class RetryLimitReached(ValueError):
    """A Build refused at the Retry limit or a repeated blocker; ``retry_limit`` is the tool's structured refusal."""

    def __init__(self, message: str, retry_limit: dict[str, Any]) -> None:
        super().__init__(message)
        self.retry_limit = retry_limit


def unit_retry_entry(repo: Mapping[str, Any], unit: Optional[str], tasks: list[dict[str, Any]], runs: Mapping[str, Any],
                     records: RetryRecords) -> tuple[Optional[int], Optional[dict[str, Any]]]:
    """``(Retry limit of the Repository, the Unit's `unit_retries` entry)``."""
    limit = resolve_repo_max_retries(repo)
    return limit, unit_retries(tasks, runs, records, max_retries=limit, implicit_unit=True)["by_unit"].get(unit)


def load_unit_retry_context(workstream: str, repo: Mapping[str, Any], unit: Optional[str], tasks: list[dict[str, Any]],
                            runs: Mapping[str, Any]) -> RetryContext:
    """The `RetryContext` a Build and a specialist rerun of ``unit`` share. Must run under `kanban_spawn_lock`."""
    records = read_retry_records()
    limit, entry = unit_retry_entry(repo, unit, tasks, runs, records)
    tasks = repair_cards(tasks, records.merge_only)
    builds = unit_builds(tasks, unit)
    rows, ended = retry_decisions(workstream, runs)
    decision = bound_decision(rows, repo=repo, workstream=workstream, unit=unit, tasks=tasks, runs=runs) if builds else None
    reruns = epoch_charges(records, workstream, unit, None if decision is None else str(decision["id"]))
    return RetryContext(limit, entry, tasks, builds, owner_budget(build_budget(entry, limit), decision, ended, unit, builds), decision,
                        amendment_done(tasks, decision, workstream, unit), resolved_mode(workstream, tasks, runs), reruns,
                        answered_stamp_line(tasks, runs, records, workstream, unit, int(time.time())))


def guard_retry_limit(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      tasks: list[dict[str, Any]], runs: Mapping[str, Any], *, selected: bool = False,
                      repair: Callable[[], Any] = str, start: Optional[AutomaticStart] = None) -> dict[str, Any]:
    """Allow another Build of ``unit`` or raise `RetryLimitReached` (spawning the one assessment Card).

    A request whose only reason would be open advisories (`advisory_only_retry`) raises ``ValueError`` first: no Card,
    assessment or Retry (not when ``selected``: validated `retry_finding_ids` are the reason). Only then ``repair``
    (`gate_retry.gate_repair`) returns the refusal's next step (a ``str``) or the reason that lifts it. Returns the retry
    entry, the decision to stamp (``None``: plain budget), the `answered_stamp_line`, the ``## Fix Inventory`` and that
    reason, all without merge-only Builds (`merge_only.repair_cards`). An automatic ``start`` is allowed only by its own
    decision and never starts an assessment. Must run under `kanban_spawn_lock`.
    """
    limit, entry, tasks, builds, budget, decision, amended, mode, reruns, answered = load_unit_retry_context(
        workstream, repo, unit, tasks, runs)
    reason = None if selected else _refuse_advisory_only(workstream, board, unit, tasks, runs, builds, decision, repair)
    directed = decision is not None and decision_effect(mode, decision["choice"]) == "directed_build"
    verdict = retry_allowance(builds, limit, decision, amended, budget=budget, runs=runs, mode=mode,
                              reruns=reruns, newest_rejected=directed and newest_build_rejected(
                                  builds, newest_round_verdicts(linked_cards(board, tasks), runs, unit=unit),
                                  unfinished_verify_cards(tasks, unit)))
    repeats = awaited_repeats(workstream, board, repo, unit, tasks, runs, builds, decision, verdict["allowed"])
    allowed = verdict["allowed"] and not repeats
    if start and not (allowed and verdict["decision_id"] == start.decision_id):
        raise ValueError(f"{unit_label(unit)}: the recorded decision {start.decision_id} allows no Build now "
                         f"({verdict['reason'] or 'another decision or blocker governs'})")
    if allowed:
        return {"entry": entry, "decision_id": verdict["decision_id"], "repair": reason, "answered": answered,
                "decision_section": decision_section(decision, runs, mode) if decision else ""}
    payload = {"unit": unit, "retries_used": (entry or {}).get("retries") or 0, "max_retries": limit,
               "assessment_task_id": None, "decision_id": verdict["decision_id"], "awaiting": verdict["awaiting"]}
    if verdict["limit"] or repeats:
        payload.update(assessment_state(workstream, board, repo, unit, tasks, runs, builds, payload, mode, repeats))
    raise RetryLimitReached(_refusal_message(unit, repeat_reason(repeats) or verdict["reason"], payload, early=bool(repeats),
                                             directed=directed and not verdict["limit"]), payload)


def _refuse_advisory_only(workstream: str, board: Optional[str], unit: Optional[str], tasks: list[dict[str, Any]],
                          runs: Mapping[str, Any], builds: list[dict[str, Any]],
                          decision: Optional[Mapping[str, Any]], repair: Callable[[], Any]) -> Any:
    linked = linked_cards(board, tasks)
    ids = advisory_only_retry(
        open_advisories_only(build_findings_ledger(linked, runs, mechanical_receipts(workstream), unit=unit)), builds,
        round_passed=newest_round_passed(linked, runs, unit=unit), unfinished=unfinished_verify_cards(tasks, unit),
        decision=decision)
    found = repair() if ids else None
    if isinstance(found, str):
        raise ValueError(f"{unit_label(unit)}: only open advisories {', '.join(ids)} remain and no repair is owed; an "
                         "advisory is optional and never spends a Retry or starts an assessment. No Build Card was "
                         f"created. {found}".rstrip())
    return found


def _refusal_message(unit: Optional[str], reason: str, payload: Mapping[str, Any], *, early: bool = False,
                     directed: bool = False) -> str:
    """The refusal text; ``early``: below the limit; ``directed``: the owner-directed decision waits for a rejection."""
    awaiting = payload["awaiting"]
    verify = ("a further Build under the owner's decision needs a new Verify rejection of the newest Build it allowed"
              if directed else
              "finish verifying the Unit's newest Build first; then the Retry limit spawns one assessment Card")
    nxt = {
        "verify": verify,
        "assessment": f"the assessment Card {payload['assessment_task_id']} decides the outcome first" + (
            "; if it is archived, restore it to Ready on the Hermes Kanban board so it can finish" if early else ""),
        "owner_decision": f"the owner records a Retry-limit decision on assessment {payload['assessment_task_id']} "
                          f"with {OWNER_COMMANDS if early else OWNER_SURFACES}; nothing proceeds without it",
        "amendment": "a Build waits for the done amendment Card of the owner's decision (`factonio_spawn_amendment`)",
        "none": "no Build follows this decision",
    }[awaiting]
    return (f"{unit_label(unit)}: {reason} (retries used: {payload['retries_used']}, max_retries: "
            f"{payload['max_retries']}). No Build Card was created: {payload.get('ended') or nxt}.")


def assessment_state(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      tasks: list[dict[str, Any]], runs: Mapping[str, Any], builds: list[dict[str, Any]],
                      payload: Mapping[str, Any], mode: Optional[str], repeats: list[str]) -> dict[str, Any]:
    """``{awaiting, assessment_task_id}``: ``verify`` with nothing to assess yet, else the one Card (one that ``repeats``
    already waits on stays the answer while a later Verify Card runs or once archived)."""
    linked, receipts = linked_cards(board, tasks), mechanical_receipts(workstream)
    if not builds:
        return {"awaiting": "verify"}
    newest = builds[-1]
    key = assessment_idempotency_key(workstream, unit, str(newest["id"]))
    replaced = retry_decisions(workstream, runs)[1]
    asked = build_assessment(tasks, unit, str(newest["id"])) or {}
    ended = replaced.get(str(asked.get("id")))  # an archived one whose decision ended takes no other
    waiting = asked if repeats and asked and not (ended and asked["status"] == "archived") else None
    if waiting is not None:
        keep_wait(board, waiting, repeats)
    card_id = str(waiting["id"]) if waiting else find_idempotent_task(resolve_kanban_db_path(board), key)
    if not (repeats and card_id) and not can_assess(
            newest, has_evidence=newest_round_has_evidence(linked, runs, receipts, unit=unit),
            unfinished=unfinished_verify_cards(tasks, unit)):
        return {"awaiting": "verify", "ended": decided_before(ended if newest["status"] == "archived" else None, asked.get("id"), str(newest["id"]))}
    if card_id is None:
        ledger = render_findings_ledger(
            build_findings_ledger(linked, runs, receipts, unit=unit,
                                  restricted_names=restricted_scenario_names(workstream)),
            retry_number=int(payload["retries_used"]), max_retries=payload["max_retries"],
            snapshot=ledger_snapshot(board, str(repo["repo"]), workstream, unit))
        card_id = _spawn_assessment(workstream, board, repo, unit, builds, runs, ledger, key, payload, mode, repeats)
    status = next((t.get("status") for t in tasks if str(t.get("id")) == card_id), None)
    return {"awaiting": assessment_awaiting(status), "assessment_task_id": card_id} if card_id not in replaced else \
        {"awaiting": "assessment", "assessment_task_id": card_id, "ended": decided_before(replaced[card_id], card_id, archived_build(replaced[card_id], tasks))}


def _spawn_assessment(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      builds: list[dict[str, Any]], runs: Mapping[str, Any], ledger: str, key: str,
                      payload: Mapping[str, Any], mode: Optional[str], repeats: list[str]) -> str:
    slug, newest = str(repo["slug"]), builds[-1]
    pr, local = card_targets(newest, list(runs.get(newest["id"]) or []))
    header = {
        "full_repo": repo["repo"], "repo_path": repo["path"], "workstream": workstream, "unit_line": unit_line(unit),
        "retries_used": payload["retries_used"], "max_retries": payload["max_retries"],
        "spec_path": spec_file_path(workstream), "mode": mode, "repeated": repeats,
        "diff_command": change_diff_command(pr, local, forge=resolve_repo_forge_id(repo), repo_path=str(repo["path"]),
                                            default_branch=str(repo.get("default_branch") or "main")),
    }
    body = render_assessment_card(header=header, builds=[(str(b["id"]), str(b.get("title") or "")) for b in builds],
                                  ledger=ledger)
    require_unit_stamp(body, unit, "Generated assessment Card body")
    cause = "Repeated blocker" if repeats else "Retry limit"
    task_id = _create_worker_card(repo, workstream, board, title=f"[assess] {cause}: {unit or workstream}",
                                  body=body, key=key, skill=ASSESS_SKILL, session_id=None, workspace_kind="scratch",
                                  goal_mode=False)
    record_transition("spawn_assessment", workstream=workstream, repo_slug=slug, phase="build", card_id=task_id,
                      why=f"{cause} reached at {payload['retries_used']} of {payload['max_retries']} retries",
                      evidence={"idempotency_key": key, "newest_build_id": str(newest["id"]),
                                "retries_used": payload["retries_used"], "max_retries": payload["max_retries"],
                                **unit_field(unit)},
                      result="spawned")
    return task_id


def _create_worker_card(repo: Mapping[str, Any], workstream: str, board: Optional[str], *, title: str, body: str,
                        key: Optional[str], skill: str, session_id: Optional[str], start: Optional[AutomaticStart] = None,
                        source_card: Optional[str] = None, fence: Optional[CardFence] = None, **workspace: Any) -> str:
    """Create one local-only worker Card of ``skill`` on the Workstream's board (the `define` phase models), subscribed
    by `card_reporter`; ``workspace`` is its ``workspace_kind`` / ``workspace_path`` / ``goal_mode``."""
    model = phase_model_kwargs("define", str(repo["slug"]))
    with open_board(board) as conn, fence() if fence else nullcontext() as last:
        session, subscribe = card_reporter(conn, session_id, start, source_card)
        task_id = create_workstream_task(
            conn, title=title[:120], body=body, assignee=WORKER_PROFILE, created_by=PLUGIN_ID, project_id="",
            workstream=workstream, idempotency_key=key, skills=[skill], model_override=model["model_override"],
            provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"],
            session_id=session, board=board, completion_contract="local-only", fence=last, **workspace)
        subscribe(task_id)
    return task_id


# --- Owner decision -----------------------------------------------------------------------------------------------


def load_assessment_card(card_id: str) -> Optional[dict[str, Any]]:
    """The Card ``card_id`` (read-only) when it is an assessment Card, else ``None`` (also with no `kanban.db`)."""
    card = read_task_row(resolve_kanban_db_path(None), card_id, "id, title, body, skills")
    return card if card is not None and classify_phase_from_card(card) == ASSESS_PHASE else None


def decision_inputs(workstream: Any, unit: Any, assessment_card_id: Any, choice: Any, why: Any,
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


def registered_repo(repo_spec: Any) -> dict[str, Any]:
    if (repo := facade().get_repo(repo_spec)) is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    return dict(repo)


def require_decidable(tasks: list[dict[str, Any]], runs: Mapping[str, Any], unit: Optional[str], card_id: str,
                       choice: str, expected_run_id: Optional[int] = None) -> None:
    """``ValueError`` unless ``card_id`` is the Unit's newest assessment Card, ``done``, with a valid outcome that
    backs ``choice`` (`retry_choice_failures`) and, given ``expected_run_id``, that run as its newest."""
    card = newest_assessment(tasks, unit)
    if card is None or str(card["id"]) != card_id:
        newest = card["id"] if card else "none"
        raise ValueError(f"{card_id} is not the newest assessment Card of {unit_label(unit)} (newest: {newest})")
    newest_run = newest_run_id(runs.get(card["id"]))
    if expected_run_id is not None and newest_run is not None and newest_run != expected_run_id:  # before not-done:
        raise RetryDecisionConflict(f"assessment Card {card_id} was re-run since run {expected_run_id}; refresh and "
                                    "decide on its newest outcome")  # a re-run still in flight is a conflict too
    if str(card.get("status") or "").strip().lower() != "done":
        raise ValueError(f"assessment Card {card_id} is not done (status {card.get('status')!r})")
    if expected_run_id is not None and newest_run != expected_run_id:
        raise ValueError(f"assessment Card {card_id} has no run {expected_run_id} to decide on")
    failures = retry_choice_failures(assessment_metadata(runs.get(card["id"])), ledger_open_code_ids(card.get("body")),
                                     choice)
    if failures:
        raise ValueError(f"assessment Card {card_id} holds no valid outcome for {choice}: {'; '.join(failures)}")


def _refuse_decided(decided: Optional[str], card_id: str, what: str = "assessment Card") -> None:
    if decided is not None:
        raise RetryDecisionConflict(f"the owner already decided on {what} {card_id} ({decided}); it is decided once" + (
            f". If that decision does not count: {DECIDE_AGAIN}; {ARCHIVED_FIRST}" if what == "assessment Card" else ""))


def require_undecided(card_id: str) -> None:
    """`RetryDecisionConflict` if ``card_id`` is decided, `StateUnknown` on an unreadable Trail; reserves nothing."""
    _refuse_decided(retry_decided_locked(card_id), card_id)


def not_yet_decided(card_id: str, decision: str = RETRY_LIMIT_DECISION, what: str = "assessment Card", *,
                     still_newest: Optional[Callable[[], None]] = None) -> Any:
    """The once-only check `log_decision_once` runs under the Trail write lock; ``still_newest`` re-reads the board
    there too, so a pinned run that was superseded after validation is refused together with the append."""
    def existing(conn: sqlite3.Connection) -> Optional[str]:
        _refuse_decided(retry_decided_id(conn, card_id, decision), card_id, what)
        if still_newest is not None:
            still_newest()
        return None
    return existing


def _still_newest(workstream: Any, board: Optional[str], card_id: str, expected_run_id: int) -> Callable[[], None]:
    def check() -> None:
        _, runs = read_board(workstream, board)
        if newest_run_id(runs.get(card_id)) != expected_run_id:
            raise RetryDecisionConflict(f"assessment Card {card_id} was re-run since run {expected_run_id}; refresh "
                                        "and decide on its newest outcome")
    return check


def validate_retry_decision(repo_spec: Any, workstream: Any, unit: Any, assessment_card_id: Any, choice: Any,
                            why: Any, *, board: Optional[str] = None, expected_run_id: Optional[int] = None
                            ) -> dict[str, Any]:
    """The ``retry_limit_decision`` row the owner would record (``repo_slug``, ``why``, ``evidence``), read-only.

    ``ValueError`` unless it names the Unit's newest ``done`` assessment Card and binds exactly to the Repository,
    Workstream and Unit that Card is stamped for, with a choice its outcome backs (`decision_binding_failures`).
    A choice whose why directs the next Build (`owner_reason_required` in the Workstream's resolved mode) needs a
    non-blank typed ``why`` on every surface. With ``expected_run_id`` (the dashboard) any other choice takes no
    ``why`` (``None``): the why is that run's recommendation, read with every other rule from one board read.
    ``effect`` is the choice's `decision_effect` (never recorded).
    """
    dashboard = expected_run_id is not None
    clean_unit, card_id, clean_why = decision_inputs(workstream, unit, assessment_card_id, choice, why,
                                                      optional_why=dashboard)
    repo = registered_repo(repo_spec)
    tasks, runs = read_board(workstream, board)
    require_decidable(tasks, runs, clean_unit, card_id, choice, expected_run_id)
    mode = resolved_mode(workstream, tasks, runs)
    missing = owner_reason_failures(mode, choice, clean_why)
    if missing:
        raise ValueError(f"{missing[0]}; nothing was recorded")
    if dashboard and not owner_reason_required(mode, choice):
        if clean_why is not None:
            raise ValueError(f"why is not accepted for {choice} here: the assessment's recommendation is recorded as "
                             "the why")
        recommendation = assessment_metadata(runs.get(card_id)).get("recommendation")
        if not isinstance(recommendation, str) or not recommendation.strip():
            raise ValueError(f"assessment Card {card_id} holds no recommendation to record as the why")
        clean_why = recommendation.strip()
    limit, entry = unit_retry_entry(repo, clean_unit, tasks, runs, read_retry_records())
    row = {"id": "pending", "decision": RETRY_LIMIT_DECISION, "repo_slug": str(repo["slug"]), "why": clean_why,
           "evidence": {"schema": 1, "workstream": workstream, "unit": clean_unit, "assessment_card_id": card_id,
                        "choice": choice, "retries_used": (entry or {}).get("retries") or 0, "max_retries": limit},
           "effect": decision_effect(mode, choice)}
    failures = decision_binding_failures(row, repo=repo, workstream=workstream, unit=clean_unit, tasks=tasks, runs=runs)
    if failures:
        raise ValueError(f"the decision does not bind to assessment Card {card_id}: {'; '.join(failures)}")
    return row


def read_board(workstream: Any, board: Optional[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    status, tasks, runs = query_workstream_cards(resolve_kanban_db_path(board), workstream=workstream)
    if status != "ok":
        raise RetryStoreUnavailable(f"kanban.db is {status}; the assessment Card cannot be read.")
    return repair_cards(tasks, merge_only_card_ids()), runs


def owner_only() -> None:
    if in_worker_context():
        raise PermissionError(f"the Retry-limit decision is owner-only and refused in the factonio worker profile and "
                              f"Kanban worker runs; the owner uses {OWNER_SURFACES}.")


def record_retry_decision(repo_spec: Any, workstream: Any, unit: Any, assessment_card_id: Any, choice: Any, why: Any,
                          *, actor: str, board: Optional[str] = None, expected_run_id: Optional[int] = None,
                          approved: Optional[str] = None) -> dict[str, Any]:
    """Record the owner's one ``retry_limit_decision`` that `validate_retry_decision` accepts. ``approved``: the evidence
    (`retry_pins.evidence_token`) a human approval was given on; any other evidence is `RetryDecisionConflict`.

    Owner-only (``PermissionError`` in a worker); every refusal (``ValueError``) writes nothing.
    """
    owner_only()
    clean_unit, _, _ = decision_inputs(workstream, unit, assessment_card_id, choice, why, optional_why=expected_run_id is not None)
    enrolling = retry_follow_up().pin(registered_repo(repo_spec), workstream, clean_unit, choice, board=board, approved=approved)
    pending = validate_retry_decision(repo_spec, workstream, unit, assessment_card_id, choice, why, board=board,
                                      expected_run_id=expected_run_id)
    evidence = pending["evidence"]
    card_id, decision_id = evidence["assessment_card_id"], new_decision_id()
    recheck = None if expected_run_id is None else _still_newest(workstream, board, card_id, expected_run_id)
    row, _ = log_decision_once(RETRY_LIMIT_DECISION, existing=enrolling(not_yet_decided(card_id, still_newest=recheck), decision_id),
                               row_id=decision_id, workstream=workstream,
                               repo_slug=pending["repo_slug"], phase="build", card_id=card_id, actor=actor,
                               why=pending["why"], evidence=evidence, result="recorded")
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
                            board: Optional[str] = None, still_waiting: Optional[Callable[[], None]] = None
                            ) -> dict[str, Any]:
    """Record the owner's one ``promise_approval`` for one digest-stamped amendment Card: it lets exactly that Card
    hand off a changed promise (`promise_approved`) and nothing else. ``still_waiting`` (Desktop) refuses a Card that
    left the wait shown, under the Trail write lock. ``PermissionError`` in a worker; a ``ValueError`` wrote nothing."""
    if in_worker_context():
        raise PermissionError("the promise approval is owner-only and refused in the factonio worker profile and "
                              f"Kanban worker runs; the owner uses {PROMISE_APPROVAL_SURFACE}.")
    validate_workstream_slug(workstream)
    clean_unit = optional_unit(unit)
    if not all(isinstance(v, str) and v.strip() for v in (card_id, why)):
        raise ValueError("the amendment Card id and why must be non-blank strings")
    clean_id, clean_why = str(card_id).strip(), str(why).strip()
    repo = registered_repo(repo_spec)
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
                               existing=not_yet_decided(clean_id, PROMISE_APPROVAL_DECISION, "amendment Card",
                                                         still_newest=still_waiting),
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


def _current_change(builds: list[dict[str, Any]], runs: Mapping[str, Any]) -> str:
    """The Change the Unit's newest Build that recorded one is on: ``owner/repo#N`` or ``branch@head_sha``."""
    for build in reversed(builds):
        pr, local = card_targets(build, list(runs.get(build["id"]) or []))
        if pr is not None:
            return f"`{pr['repo']}#{int(pr['number'])}`"
        if local is not None:
            return f"`{local['branch']}@{local['head_sha']}`"
    return "none recorded on the Unit's Build Cards"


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


def _amendment_body(repo: Mapping[str, Any], workstream: str, unit: Optional[str], reason: str, brief: str,
                    decision: Optional[Mapping[str, Any]], tasks: list[dict[str, Any]], runs: Mapping[str, Any],
                    ledger: Mapping[str, Any], admitted: AdmittedAmendment) -> tuple[str, Optional[str]]:
    """``(Card body, promise digest)``; ``ValueError`` before any Card when the Workstream has nothing to amend."""
    mode = resolved_mode(workstream, tasks, runs)
    if mode not in SPEC_MODES:
        raise ValueError(f"Workstream mode {mode!r} has no Specification to amend (only {', '.join(SPEC_MODES)})")
    digest = _spec_promise(workstream, reason)
    limit, entry = unit_retry_entry(repo, unit, tasks, runs, read_retry_records())
    header = {
        "full_repo": repo["repo"], "repo_path": repo["path"], "workstream": workstream, "mode": mode,
        "unit_line": unit_line(unit), "spec_path": spec_file_path(workstream),
        "acceptance_path": facade().acceptance_file_path(workstream), "scenario_dir": unit_scenario_dir(workstream, unit),
        "reason": reason, "stamps": amendment_stamp_lines(reason, decision["id"] if decision else None, digest) + admitted.continues,
        "change": admitted.change or _current_change(unit_builds(tasks, unit), runs),
    }
    body = render_amendment_card(
        header=carry_contract(header, tasks, generated_contract_rule(facade().acceptance_file_path(workstream))),
        decision=decision, brief=brief, assessment=decided_assessment(decision, runs),
        ledger=render_findings_ledger(ledger, retry_number=int((entry or {}).get("retries") or 0), max_retries=limit))
    require_unit_stamp(body, unit, "Generated amendment Card body")
    return body, digest


def _amendment_target(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      reason: str, tasks: list[dict[str, Any]], runs: Mapping[str, Any]
                      ) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """``(the decision the amendment answers, the Unit's ledger)``; ``ValueError`` when ``reason`` is not allowed."""
    rows, replaced = retry_decisions(workstream, runs)
    decision = bound_decision(rows, repo=repo, workstream=workstream, unit=unit, tasks=tasks, runs=runs) \
        if unit_builds(tasks, unit) else None
    ledger = build_findings_ledger(linked_cards(board, tasks), runs, mechanical_receipts(workstream), unit=unit,
                                   restricted_names=restricted_scenario_names(workstream))
    refusal = amendment_refusal(reason, decision, [e["id"] for e in ledger_groups(ledger)[GROUP_OPEN_NON_CODE]])
    if refusal is not None:
        ended = None if decision else replaced.get(asked := str((newest_assessment(tasks, unit) or {}).get("id")))
        hint = "" if ended is None else decided_before(ended, asked, archived_build(ended, tasks))
        raise ValueError(f"{unit_label(unit)}: {refusal}{hint and f'; {hint}'}. No amendment Card was created.")
    return (None if reason == "scenario_fix" else decision), ledger


def _require_bound_replay(card_id: str, tasks: list[dict[str, Any]], workstream: str, unit: Optional[str],
                          reason: str, decision_id: Optional[str]) -> None:
    """``ValueError`` unless the Card a replay key names is this Workstream's amendment of exactly this Unit, reason
    and decision: a key never returns another Workstream's or Unit's Card."""
    card = next((t for t in tasks if str(t.get("id")) == card_id), None)
    failures = amendment_binding_failures(card, workstream=workstream, unit=unit, reason=reason,
                                          decision_id=decision_id)
    if failures:
        raise ValueError(f"the replay key names Card {card_id}, which is not this amendment: {'; '.join(failures)}. "
                         "No amendment Card was created.")


def spawn_amendment_locked(repo: Mapping[str, Any], workstream: str, unit: Optional[str], reason: str, brief: str,
                           idempotency_key: Optional[str], session_id: Optional[str], board: Optional[str], *,
                           start: Optional[AutomaticStart] = None) -> dict[str, Any]:
    """`spawn_amendment` after input validation, holding `kanban_spawn_lock`; ``start`` when no session asks for it."""
    held = start is not None and start.held is not None  # a known hold: every other check, and no Card
    if not held:
        preflight_card_creation(workstream, board)  # paused or unknown state: refused before any read or Card
    _, tasks, runs = guard_closed_workstream(workstream, board, None)  # amendments have no closed override
    decision, ledger = _amendment_target(workstream, board, repo, unit, reason, tasks, runs)
    decision_id = decision["id"] if decision else None
    if start is not None and start.decision_id != decision_id:
        raise ValueError(f"{unit_label(unit)}: another owner decision than {start.decision_id} governs. No amendment Card was created.")
    key = amendment_idempotency_key(workstream, unit, decision_id, idempotency_key)
    result = {"ok": True, "workstream": workstream, "reason": reason, "decision_id": decision_id, **unit_field(unit)}
    admitted = retry_follow_up().admit_amendment(repo, decision_id, board=board, start=start)
    existing = admitted.existing or (find_idempotent_task(resolve_kanban_db_path(board), key) if key is not None else None)
    if existing is not None:
        _require_bound_replay(existing, tasks, workstream, unit, reason, decision_id)
        return {**result, "task_id": existing, "replayed": True}
    body, digest = _amendment_body(repo, workstream, unit, reason, brief, decision, tasks, runs, ledger, admitted)
    if held:
        return result
    fence = retain_original({"workstream": workstream, "repo": str(repo["repo"]), "unit": unit, "reason": reason, "decision_id": decision_id},
                            board=board, generated=contract_carried(tasks), fence=admitted.fence)
    task_id = _create_worker_card(repo, workstream, board, title=f"[define] [amend] {unit or workstream}: {reason}",
                                  body=body, key=key, skill="factonio:define", session_id=session_id, start=start,
                                  source_card=admitted.source_card, fence=fence, workspace_kind="worktree", workspace_path=str(repo["path"]), goal_mode=True)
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
    repo = registered_repo(repo_spec)
    with state_unknown_boundary(workstream), kanban_spawn_lock(resolve_kanban_db_path(board)):
        return spawn_amendment_locked(repo, workstream, clean_unit, reason, brief, idempotency_key, session_id, board)
