"""Create the assessment at the repair limit; apply the ledger decision to Builds and amendments."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Callable, Mapping, Optional

from pathlib import Path

from ..harness import resolve_holdout_scope
from ..config.config import (
    holdout_dir_path,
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
from ..verification.plan_review import Plan
from ..verification.findings_ledger import (
    GROUP_OPEN_CODE, GROUP_OPEN_NON_CODE, build_findings_ledger, ledger_groups, newest_round_has_evidence, newest_round_passed,
    newest_round_verdicts, open_advisories_only, render_findings_ledger, unfinished_verify_cards, unit_builds,
)
from ..verification.merge_only import repair_cards
from ..verification.panel import card_targets, classify_phase_from_card
from ..verification.retry_assessment import (
    AMENDMENT_REASONS, ASSESS_SKILL, DIGEST_REASONS, advisory_only_retry,
    amendment_idempotency_key, amendment_done, amendment_refusal, amendment_stamp_lines,
    assessment_idempotency_key, bound_decision, build_assessment, can_assess, change_diff_command, decided_assessment,
    decision_effect, newest_build_rejected, render_amendment_card, render_assessment_card,
    repeat_reason, retry_allowance,
)
from ..verification.retry_charges import RetryRecords, admission_charge, build_budget, epoch_charges, unit_retries
from ..foundation.worker_execution import definition_command
from .common import facade, meant_unit, phase_model_kwargs, require_unit_stamp, unit_field, unit_line
from .guards import (
    AutomaticStart, RetryContext, awaited_repeats, card_session, decision_section, guard_closed_workstream, keep_wait, ledger_snapshot, linked_cards, mechanical_receipts,
    resolved_mode, restricted_scenario_names, unit_label,
)
from .plan_checkpoint import approved_plan, approved_spec_path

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
    rows = history(workstream)
    records = read_retry_records(events={workstream: rows}, deciding=workstream)
    tasks = records.inputs(workstream, tasks)
    limit, entry = unit_retry_entry(repo, unit, tasks, runs, records)
    tasks = repair_cards(tasks, records.merge_only)
    builds = unit_builds(tasks, unit)
    decision = bound_decision(rows, repo=repo, workstream=workstream, unit=unit) if builds else None
    reruns = epoch_charges(records, workstream, unit, None if decision is None else str(decision["id"]))
    return RetryContext(limit, entry, tasks, builds, build_budget(entry, limit), decision,
                        amendment_done(tasks, decision, workstream, unit), resolved_mode(workstream), reruns,
                        records)


def guard_retry_limit(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      tasks: list[dict[str, Any]], runs: Mapping[str, Any], *, selected: bool = False,
                      repair: Callable[[], Any] = str, start: Optional[AutomaticStart] = None) -> dict[str, Any]:
    """Allow another Build of ``unit`` or raise `RetryLimitReached` (spawning the one assessment Card).

    A request whose only reason would be open advisories (`advisory_only_retry`) raises ``ValueError`` first: no Card,
    assessment or Retry (not when ``selected``: validated `retry_finding_ids` are the reason). Only then ``repair``
    (`gate_retry.gate_repair`) returns the refusal's next step (a ``str``) or the reason that lifts it. Returns the retry
    entry, the governing decision (``None``: plain budget), the admission charge and that reason, all without
    merge-only Builds (`merge_only.repair_cards`). An automatic ``start`` is allowed only by its own
    decision and never starts an assessment. Must run under `kanban_spawn_lock`.
    """
    limit, entry, tasks, builds, budget, decision, amended, mode, reruns, records = load_unit_retry_context(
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
        if not first or not (amended or any(c["id"] == first for c in tasks)):
            raise ValueError("Factonio must finish the owner's first action before another Build can start.")
    if allowed:
        from ..ledger.builds import UnitBuilds
        earlier = records.units(workstream).get(unit, UnitBuilds()).ordinary
        previous = builds[-1] if earlier else None
        charge = admission_charge(tasks, unit, previous, selected)
        return {"entry": entry, "decision_id": verdict["decision_id"], "repair": reason, "charge": charge,
                "decision_section": decision_section(decision, mode, workstream) if decision else ""}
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
    if asked.get("kind") == "assessment":
        return {"awaiting": "owner_decision", "assessment_task_id": asked["id"]}
    waiting = asked if repeats and asked else None
    if waiting is not None:
        if not waiting["repeated"]:
            keep_wait(workstream, board, waiting, repeats)
    card_id = str(waiting["id"]) if waiting else find_idempotent_task(resolve_kanban_db_path(board), key)
    if card_id is not None and not waiting and card_id != asked.get("id"):
        raise ValueError("Cannot confirm the recorded assessment for this Build.")
    if not (repeats and card_id) and not can_assess(
            newest, has_evidence=newest_round_has_evidence(linked, runs, receipts, unit=unit),
            unfinished=unfinished_verify_cards(tasks, unit)):
        return {"awaiting": "verify"}
    if card_id is None:
        findings = build_findings_ledger(linked, runs, receipts, unit=unit, restricted_names=restricted_scenario_names(workstream))
        ledger = render_findings_ledger(findings, retry_number=int(payload["retries_used"]), max_retries=payload["max_retries"],
                                        snapshot=ledger_snapshot(board, str(repo["repo"]), workstream, unit))
        ids = [e["id"] for e in ledger_groups(findings)[GROUP_OPEN_CODE]]
        card_id = _spawn_assessment(workstream, board, repo, unit, builds, ids, ledger, key, payload, mode, repeats)
    return {"awaiting": "assessment", "assessment_task_id": card_id}


def _spawn_assessment(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      builds: list[dict[str, Any]], ids: list[str], ledger: str, key: str,
                      payload: Mapping[str, Any], mode: Optional[str], repeats: list[str]) -> str:
    from contextlib import contextmanager
    from ..ledger import New, append

    newest = builds[-1]
    if "handoff" not in newest:
        raise ValueError("Cannot confirm the Build to assess.")
    pr, local = card_targets(newest, [])

    @contextmanager
    def assignment() -> Any:
        def commit(conn: Any, card_id: str) -> None:
            data = dict(kind="assessment_assigned", repository=repo["repo"], card_id=card_id, unit=unit,
                        builds=[b["id"] for b in builds], open_ids=ids, repeated=repeats,
                        retries_used=payload["retries_used"], max_retries=payload["max_retries"])
            append(workstream, lambda _: [New("observation.recorded", "system", data, cause=newest["report_id"])])
        yield commit

    header = {
        "full_repo": repo["repo"], "repo_path": repo["path"], "workstream": workstream, "unit_line": unit_line(unit),
        "retries_used": payload["retries_used"], "max_retries": payload["max_retries"],
        "spec_path": (approved_spec_path(workstream, admitted[1]) if (admitted := approved_plan(repo, workstream, "assessment", board))
                      else spec_file_path(workstream)), "mode": mode, "repeated": repeats,
        "diff_command": change_diff_command(pr, local, forge=resolve_repo_forge_id(repo), repo_path=str(repo["path"]),
                                            default_branch=str(repo.get("default_branch") or "main")),
    }
    body = render_assessment_card(header=header, names=restricted_scenario_names(workstream),
                                  builds=[(str(b["id"]), str(b.get("title") or "")) for b in builds],
                                  ledger=ledger)
    require_unit_stamp(body, unit, "Generated assessment Card body")
    cause = "Repeated blocker" if repeats else "Retry limit"
    task_id = _create_worker_card(repo, workstream, board, title=f"[assess] {cause}: {unit or workstream}",
                                  body=body, key=key, skill=ASSESS_SKILL, session_id=None, workspace_kind="scratch",
                                  goal_mode=False, fence=assignment)
    return task_id


def _create_worker_card(repo: Mapping[str, Any], workstream: str, board: Optional[str], *, title: str, body: str,
                        key: Optional[str], skill: str, session_id: Optional[str], start: Optional[AutomaticStart] = None,
                        fence: Optional[CardFence] = None, **workspace: Any) -> str:
    """The runner subscribes automatic Cards before settlement; tool calls subscribe here."""
    model = phase_model_kwargs("define", str(repo["slug"]))
    with open_board(board) as conn, fence() if fence else nullcontext() as last:
        session = card_session(session_id, start)
        task_id = create_workstream_task(
            conn, title=title, body=body, assignee=WORKER_PROFILE, created_by=PLUGIN_ID, project_id="",
            workstream=workstream, idempotency_key=key, skills=[skill], model_override=model["model_override"],
            provider_override=model["provider_override"], reasoning_effort=model["reasoning_effort"],
            session_id=session, board=board, completion_contract="local-only", fence=last, **workspace)
        if not start:
            facade().auto_subscribe_task(conn, task_id, session_id=session)
    return task_id


# --- Owner decision -----------------------------------------------------------------------------------------------


def unit_scenario_dir(workstream: str, unit: Optional[str]) -> Path:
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


def load_assessment_card(card_id: str) -> Optional[dict[str, Any]]:
    """The Card ``card_id`` (read-only) when it is an assessment Card, else ``None`` (also with no `kanban.db`)."""
    from ..foundation.store_kanban import WORKSTREAM_SELECT
    card = read_task_row(resolve_kanban_db_path(None), card_id,
                         f"id, skills, status, current_run_id, rowid AS seq, created_at, {WORKSTREAM_SELECT}")
    return card if card is not None and classify_phase_from_card(card) == ASSESS_PHASE else None


def registered_repo(repo_spec: Any) -> dict[str, Any]:
    if (repo := facade().get_repo(repo_spec)) is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")
    return dict(repo)

# --- Define amendment ---------------------------------------------------------------------------------------------


def _amendment_inputs(workstream: Any, unit: Any, reason: Any, brief: Any, idempotency_key: Any) -> Optional[str]:
    """The validated Unit; ``ValueError`` on any malformed argument (before anything is read)."""
    validate_workstream_slug(workstream)
    clean_unit = meant_unit(workstream, unit)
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


def _spec_promise(plan: Plan, reason: str) -> Optional[str]:
    if reason not in DIGEST_REASONS:
        return None
    if not plan.promise_digest:
        raise ValueError("The original promise cannot be established.")
    return plan.promise_digest


def _amendment_body(repo: Mapping[str, Any], workstream: str, unit: Optional[str], reason: str, brief: str,
                    decision: Optional[Mapping[str, Any]], tasks: list[dict[str, Any]], runs: Mapping[str, Any],
                    ledger: Mapping[str, Any], plan: Plan) -> tuple[str, Optional[str]]:
    """``(Card body, promise digest)``; ``ValueError`` before any Card when the Workstream has nothing to amend."""
    mode = resolved_mode(workstream)
    if mode not in SPEC_MODES:
        raise ValueError(f"Workstream mode {mode!r} has no Specification to amend (only {', '.join(SPEC_MODES)})")
    digest = _spec_promise(plan, reason)
    records = read_retry_records(events={workstream: history(workstream)}, deciding=workstream)
    limit, entry = unit_retry_entry(repo, unit, tasks, runs, records)
    group = records.units(workstream).get(unit)
    change = "none recorded for this Unit"
    if group:
        for a in reversed(group.attempts):
            if a.report and a.report.data["head"]:
                d = a.report.data
                change = (f"`{a.start.data['repo']}#{d['change_id']}`" if d.get("change_id") else
                          f"`{d['branch']}@{d['head'][:12]}`")
                break
    header = {
        "full_repo": repo["repo"], "repo_path": repo["path"], "workstream": workstream, "mode": mode,
        "unit_line": unit_line(unit), "definition_path": spec_file_path(workstream).with_name("definition.json"),
        "scenario_dir": unit_scenario_dir(workstream, unit),
        "reason": reason, "stamps": amendment_stamp_lines(reason, decision["id"] if decision else None, digest),
        "change": change,
    }
    body = render_amendment_card(
        header={**header, "contract_rule": definition_command(spec_file_path(workstream).parent)},
        decision=decision, brief=brief, assessment=decided_assessment(decision), names=plan.scenarios,
        ledger=render_findings_ledger(ledger, retry_number=int((entry or {}).get("retries") or 0), max_retries=limit))
    require_unit_stamp(body, unit, "Generated amendment Card body")
    return body, digest


def _amendment_target(workstream: str, board: Optional[str], repo: Mapping[str, Any], unit: Optional[str],
                      reason: str, tasks: list[dict[str, Any]], runs: Mapping[str, Any], names: list[str] | None
                      ) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """``(the decision the amendment answers, the Unit's ledger)``; ``ValueError`` when ``reason`` is not allowed."""
    rows = history(workstream)
    decision = bound_decision(rows, repo=repo, workstream=workstream, unit=unit) \
        if unit_builds(tasks, unit) else None
    ledger = build_findings_ledger(linked_cards(board, tasks), runs, mechanical_receipts(workstream), unit=unit,
                                   restricted_names=names)
    refusal = amendment_refusal(reason, decision, [e["id"] for e in ledger_groups(ledger)[GROUP_OPEN_NON_CODE]])
    if refusal is not None:
        raise ValueError(f"{unit_label(unit)}: {refusal}. No amendment Card was created.")
    return (None if reason == "scenario_fix" else decision), ledger


def _require_bound_replay(card_id: str, workstream: str) -> Optional[str]:
    """The promise it amends. The key names the Workstream, Unit and decision already; a Card nobody requested is none."""
    from ..ledger.plans import amendment_request
    from .run_documents import original_promise

    events = history(workstream)
    request = amendment_request(events, card_id)
    if not request:
        raise ValueError(f"the replay key names Card {card_id}, which is not this amendment. No amendment Card was created.")
    return original_promise(events, request)


def spawn_amendment_locked(repo: Mapping[str, Any], workstream: str, unit: Optional[str], reason: str, brief: str,
                           idempotency_key: Optional[str], session_id: Optional[str], board: Optional[str], *,
                           start: Optional[AutomaticStart] = None) -> dict[str, Any]:
    """`spawn_amendment` after input validation, holding `kanban_spawn_lock`; ``start`` when no session asks for it."""
    preflight_card_creation(workstream, board)
    _, tasks, runs = guard_closed_workstream(workstream, board, None)  # amendments have no closed override
    names = restricted_scenario_names(workstream)
    decision, ledger = _amendment_target(workstream, board, repo, unit, reason, tasks, runs, names)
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
        digest = _require_bound_replay(existing, workstream)
        return {**result, "task_id": existing, "replayed": True, "promise_digest": digest}
    from ..foundation.run_files import AmendmentSourceUnavailable
    from .run_documents import amendment_fence, amendment_source
    # A replay above creates nothing. A new Card needs the same complete inventory for the findings and plan.
    if names is None:
        raise AmendmentSourceUnavailable()
    plan = amendment_source(repo, workstream, start.key if start else None, board)
    if plan.scenarios != names:
        raise AmendmentSourceUnavailable()
    body, digest = _amendment_body(repo, workstream, unit, reason, brief, decision, tasks, runs, ledger, plan)
    fence = amendment_fence(plan, reason, unit, start.fence if start else None)
    task_id = _create_worker_card(repo, workstream, board, title=f"[define] [amend] {unit or workstream}: {reason}",
                                  body=body, key=key, skill="factonio:define", session_id=session_id, start=start,
                                  fence=fence, workspace_kind="worktree", workspace_path=str(repo["path"]), goal_mode=True)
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
