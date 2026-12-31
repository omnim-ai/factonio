"""Create the assessment at the repair limit; apply the ledger decision to Builds and amendments."""

from __future__ import annotations

import time
from contextlib import nullcontext
from typing import Any, Callable, Mapping, Optional

from ..config.config import (
    PLUGIN_ID, WORKER_PROFILE, kanban_spawn_lock, resolve_repo_max_retries,
    spec_file_path,
)
from ..foundation.host_bindings import CardFence
from ..foundation.registries import resolve_repo_forge_id
from ..ledger import read as history
from ..foundation.store_kanban import (
    create_workstream_task, find_idempotent_task, open_board, preflight_card_creation, read_task_row, resolve_kanban_db_path, state_unknown_boundary,
)
from ..foundation.validators import validate_idempotency_key, validate_workstream_slug
from ..foundation.vocabulary import ASSESS_PHASE, SPEC_MODES
from ..metrics.card_scope import read_retry_records
from ..trail import record_transition
from ..verification.define_outputs import carry_contract, contract_carried
from ..verification.findings_ledger import (
    GROUP_OPEN_NON_CODE, build_findings_ledger, ledger_groups, newest_round_has_evidence, newest_round_passed,
    newest_round_verdicts, open_advisories_only, render_findings_ledger, unfinished_verify_cards, unit_builds,
)
from ..verification.merge_only import repair_cards
from ..verification.panel import card_targets, classify_phase_from_card
from ..verification.retry_assessment import (
    AMENDMENT_REASONS, ASSESS_SKILL, DIGEST_REASONS, advisory_only_retry, amendment_binding_failures,
    amendment_idempotency_key, amendment_done, amendment_refusal, amendment_stamp_lines, assessment_awaiting,
    assessment_idempotency_key, bound_decision, build_assessment, can_assess, change_diff_command, decided_assessment,
    decision_effect, newest_build_rejected, parse_promise_digest, promise_digest, render_amendment_card, render_assessment_card,
    repeat_reason, retry_allowance,
)
from ..verification.retry_charges import RetryRecords, answered_stamp_line, build_budget, epoch_charges, unit_retries
from .common import AutomaticStart, card_session, facade, generated_contract_rule, optional_unit, phase_model_kwargs, require_unit_stamp, unit_field, unit_line
from .guards import (
    RetryContext, awaited_repeats, current_change, decision_section, guard_closed_workstream, keep_wait, ledger_snapshot, linked_cards, mechanical_receipts,
    resolved_mode, restricted_scenario_names, unit_label, unit_scenario_dir,
)
from .run_documents import retain_original

OWNER_SURFACES = "the owner question in chat, the Inbox, the Inspector or `hermes factonio decide`"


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
    rows = history(workstream) if builds else []
    decision = bound_decision(rows, repo=repo, workstream=workstream, unit=unit, tasks=tasks, runs=runs) if builds else None
    reruns = epoch_charges(records, workstream, unit, None if decision is None else str(decision["id"]))
    return RetryContext(limit, entry, tasks, builds, build_budget(entry, limit), decision,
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
    if allowed and decision and not start:
        first = decision["started"]
        if not first or not any(c["id"] == first for c in tasks):
            raise ValueError("Factonio must finish the owner's first action before another Build can start.")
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
                          f"with {OWNER_SURFACES}; nothing proceeds without it",
        "amendment": "a Build waits for the done amendment Card of the owner's decision (`factonio_spawn_amendment`)",
        "none": "no Build follows this decision",
    }[awaiting]
    return (f"{unit_label(unit)}: {reason} (retries used: {payload['retries_used']}, max_retries: "
            f"{payload['max_retries']}). No Build Card was created: {nxt}.")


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
    asked = build_assessment(tasks, unit, str(newest["id"])) or {}
    waiting = asked if repeats and asked else None
    if waiting is not None:
        keep_wait(board, waiting, repeats)
    card_id = str(waiting["id"]) if waiting else find_idempotent_task(resolve_kanban_db_path(board), key)
    if not (repeats and card_id) and not can_assess(
            newest, has_evidence=newest_round_has_evidence(linked, runs, receipts, unit=unit),
            unfinished=unfinished_verify_cards(tasks, unit)):
        return {"awaiting": "verify"}
    if card_id is None:
        ledger = render_findings_ledger(
            build_findings_ledger(linked, runs, receipts, unit=unit,
                                  restricted_names=restricted_scenario_names(workstream)),
            retry_number=int(payload["retries_used"]), max_retries=payload["max_retries"],
            snapshot=ledger_snapshot(board, str(repo["repo"]), workstream, unit))
        card_id = _spawn_assessment(workstream, board, repo, unit, builds, runs, ledger, key, payload, mode, repeats)
    status = next((t.get("status") for t in tasks if str(t.get("id")) == card_id), None)
    return {"awaiting": assessment_awaiting(status), "assessment_task_id": card_id}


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
                        fence: Optional[CardFence] = None, **workspace: Any) -> str:
    """The runner subscribes automatic Cards before settlement; tool calls subscribe here."""
    model = phase_model_kwargs("define", str(repo["slug"]))
    with open_board(board) as conn, fence() if fence else nullcontext() as last:
        session = card_session(session_id, start)
        task_id = create_workstream_task(
            conn, title=title[:120], body=body, assignee=WORKER_PROFILE, created_by=PLUGIN_ID, project_id="",
            workstream=workstream, idempotency_key=key, skills=[skill], model_override=model["model_override"],
            provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"],
            session_id=session, board=board, completion_contract="local-only", fence=last, **workspace)
        if not start:
            facade().auto_subscribe_task(conn, task_id, session_id=session)
    return task_id


# --- Owner decision -----------------------------------------------------------------------------------------------


def load_assessment_card(card_id: str) -> Optional[dict[str, Any]]:
    """The Card ``card_id`` (read-only) when it is an assessment Card, else ``None`` (also with no `kanban.db`)."""
    card = read_task_row(resolve_kanban_db_path(None), card_id, "id, title, body, skills")
    return card if card is not None and classify_phase_from_card(card) == ASSESS_PHASE else None


def registered_repo(repo_spec: Any) -> dict[str, Any]:
    if (repo := facade().get_repo(repo_spec)) is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    return dict(repo)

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


def _amendment_body(repo: Mapping[str, Any], workstream: str, unit: Optional[str], reason: str, brief: str,
                    decision: Optional[Mapping[str, Any]], tasks: list[dict[str, Any]], runs: Mapping[str, Any],
                    ledger: Mapping[str, Any]) -> tuple[str, Optional[str]]:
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
        "reason": reason, "stamps": amendment_stamp_lines(reason, decision["id"] if decision else None, digest),
        "change": current_change(unit_builds(tasks, unit), runs),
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
    rows = history(workstream)
    decision = bound_decision(rows, repo=repo, workstream=workstream, unit=unit, tasks=tasks, runs=runs) \
        if unit_builds(tasks, unit) else None
    ledger = build_findings_ledger(linked_cards(board, tasks), runs, mechanical_receipts(workstream), unit=unit,
                                   restricted_names=restricted_scenario_names(workstream))
    refusal = amendment_refusal(reason, decision, [e["id"] for e in ledger_groups(ledger)[GROUP_OPEN_NON_CODE]])
    if refusal is not None:
        raise ValueError(f"{unit_label(unit)}: {refusal}. No amendment Card was created.")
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
    preflight_card_creation(workstream, board)
    _, tasks, runs = guard_closed_workstream(workstream, board, None)  # amendments have no closed override
    decision, ledger = _amendment_target(workstream, board, repo, unit, reason, tasks, runs)
    decision_id = decision["id"] if decision else None
    if start is not None and start.decision_id != decision_id:
        raise ValueError(f"{unit_label(unit)}: another owner decision than {start.decision_id} governs. No amendment Card was created.")
    key = start.key if start else amendment_idempotency_key(workstream, unit, decision_id, idempotency_key)
    result = {"ok": True, "workstream": workstream, "reason": reason, "decision_id": decision_id, **unit_field(unit)}
    if decision and start is None:
        existing = decision["started"]
        if not existing:
            raise ValueError("Factonio has not yet started the owner's amendment.")
    else:
        existing = find_idempotent_task(resolve_kanban_db_path(board), key) if key else None
    if existing is not None:
        _require_bound_replay(existing, tasks, workstream, unit, reason, decision_id)
        card = next(t for t in tasks if t["id"] == existing)
        return {**result, "task_id": existing, "replayed": True, "promise_digest": parse_promise_digest(card["body"])}
    body, digest = _amendment_body(repo, workstream, unit, reason, brief, decision, tasks, runs, ledger)
    fence = retain_original({"workstream": workstream, "repo": str(repo["repo"]), "unit": unit, "reason": reason, "decision_id": decision_id},
                            board=board, generated=contract_carried(tasks), fence=start.fence if start else None)
    task_id = _create_worker_card(repo, workstream, board, title=f"[define] [amend] {unit or workstream}: {reason}",
                                  body=body, key=key, skill="factonio:define", session_id=session_id, start=start,
                                  fence=fence, workspace_kind="worktree", workspace_path=str(repo["path"]), goal_mode=True)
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
