"""AI Verification Verify orchestration: standard Verify pairs and high-rigor panels."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional

from ..config.config import PLUGIN_ID, WORKER_PROFILE, resolve_rigor, resolve_verify_panel, spec_file_path
from ..harness import HARNESS_DIR_NAME, VERIFY_MD_NAME
from ..foundation.store_kanban import (
    CardStateUnknown,
    board_txn,
    create_workstream_task,
    open_board,
    preflight_card_creation,
    require_known_state,
    require_reasoning_effort_support,
    resolve_calling_session_id,
)
from .. import trail
from ..trail import scrub_public
from ..foundation.validators import is_full_sha, validate_workstream_slug
from ..foundation.vocabulary import RESUME_CARD_KEY_PREFIX
from ..verification.use_cases import assignment_evidence
from ..verification.panel import BEHAVIOR_CHECK_MODE_FULL, BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY, valid_mechanical_checks_receipt
from .common import (
    facade,
    mapping_or_empty,
    meant_unit,
    phase_model_kwargs,
    require_supplied_unit_stamp,
    require_unit_stamp,
    unit_field,
    unit_line,
)
from .verify_cards import (
    PANEL_LANE_NOTE,
    assign_contract,
    behavior_entry,
    blackbox_card_body,
    diff_card_body,
    diff_forge_kwargs,
    mode_sections,
    panel_card_line,
    resolve_verify_target,
    scope_is_zero,
    scoped_holdout_dir,
    verification_mode,
    verify_harness_hint,
    verify_models,
    verify_task_ids,
)
from .plan_design import design_files, design_for_verify
from .run_documents import require_specification, review_input_digests
from .contracts import format_journey_section
from .pause import board_lock, open_holds, resume_decision_id, workstream_tasks
from .mechanical_verify import mv_blocked, mv_spawn_inputs, mv_summary, mechanical_verify_sections
from .verify_identity import (
    active_round,
    pin_change_base,
    pin_review_base,
    review_checks,
    review_key_evidence,
    review_policy,
    review_target,
)
from .verify_prior import guard_recurrences, lane_body, verify_round_inputs
from .verify_result import LANE_ID_KEYS, round_result
from .specialists import policy_reviewers, spawn_specialist_cards, specialist_plan


def scrub_mechanical_checks_receipt(fast_path: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The fast-path `mechanical_checks_result` as a public-safe receipt, or ``None`` unless it is clean and passing."""
    raw = fast_path.get("mechanical_checks_result") if isinstance(fast_path, Mapping) else None
    if not isinstance(raw, Mapping) or not valid_mechanical_checks_receipt(raw):
        return None
    receipt = scrub_public(dict(raw))
    return receipt if valid_mechanical_checks_receipt(receipt) else None


def mechanical_only_receipt(
    panel: Optional[dict[str, Any]], rigor: str, mode: Optional[dict[str, Any]], fast_path: Optional[Mapping[str, Any]],
    head_sha: Any,
) -> Optional[dict[str, Any]]:
    """The receipt that lets a standard fast path skip the LLM Black-Box card, else ``None`` (spawn both cards).
    The target must be bound to a full ``head_sha`` (stamped on the Diff card), so a PR without one keeps both."""
    if panel is not None or rigor != "standard" or mode is None or not is_full_sha(head_sha):
        return None
    if mode["diff_mode"] != "fast_path" or mode["exploratory_checks_required"] is not False:
        return None
    if mode["diff_escalation_reasons"] or mode["blackbox_escalation_reasons"]:
        return None
    return scrub_mechanical_checks_receipt(fast_path)


def _resume_key(ctx: Mapping[str, Any], lane: str) -> Optional[str]:
    """For the owner's resume (``resume_of``), the Card's idempotency key: the pause, this run's nonce, the Unit, the
    head and the ``lane`` (its check, and its Code Check's panel member index or its reviewer), never a title, model, provider
    or effort. The nonce makes it unique to the run, so Hermes never returns a Card created before it (it replays
    any unarchived Card for a known key)."""
    if ctx.get("resume_of") is None:
        return None
    return (f"{RESUME_CARD_KEY_PREFIX}{ctx['resume_of']}:{ctx['resume_nonce']}:{ctx.get('unit') or '-'}:"
            f"{ctx['target_info'].get('head_sha') or '-'}:{lane}")


def _parents(ctx: Mapping[str, Any], conn: Any) -> list[str]:
    """The Card's parents: its Build, plus, for the owner's resume, the pause hold Card that keeps it unstarted."""
    if ctx.get("resume_of") is None:
        return list(ctx["parents"])
    holds = open_holds(workstream_tasks(conn, ctx["workstream"]))
    if not holds:
        raise CardStateUnknown("the pause hold Card is missing; run resume again", ctx["workstream"])
    return [holds[0]]  # the admission, not a possibly missing Build Card, identifies this round


def create_verify_card(ctx: dict[str, Any], conn: Any, *, title: str, body: str, skill: str,
                       model: dict[str, Any], lane: str) -> str:
    """One Verification Card for ``lane``; under the owner's resume, a child of the pause hold Card keyed by
    `_resume_key`. A failure carries the note ``lane <lane>``, so the resume can name the lane it is missing."""
    try:
        return _create_verify_card(ctx, conn, title=title, body=body, skill=skill, model=model, lane=lane)
    except Exception as exc:
        exc.add_note(f"lane {lane}")
        raise


def _resume_link(ctx: Mapping[str, Any], body: str) -> str:
    """``body`` of a Card the owner's resume creates, linked to the resume decision that created it."""
    decision = ctx.get("resume_decision")
    return f"{body.rstrip()}\n- Resume decision: `{decision}`\n" if decision else body


def _create_verify_card(ctx: dict[str, Any], conn: Any, *, title: str, body: str, skill: str,
                        model: dict[str, Any], lane: str) -> str:
    return create_workstream_task(
        conn,
        title=title,
        body=_resume_link(ctx, body),
        assignee=WORKER_PROFILE,
        created_by=PLUGIN_ID,
        workspace_kind="scratch",
        project_id="",
        workstream=ctx["workstream"],
        parents=_parents(ctx, conn),
        skills=[skill],
        model_override=model["model_override"],
        provider_override=model["provider_override"],
        reasoning_effort=model["reasoning_effort"],
        goal_mode=False,
        session_id=ctx["session_id"],
        board=ctx["board"],
        completion_contract="local-only",
        resume_of=ctx.get("resume_of"),
        idempotency_key=_resume_key(ctx, lane),
        initial_status="running",
    )


def verify_context(repo: dict[str, Any], workstream: str, pr: Optional[int], local: Optional[dict[str, str]], *,
                   head_sha: Optional[str], impl_card_id: Optional[str], run_hint: Optional[str],
                   session_id: Optional[str], board: Optional[str],
                   gate: Optional[dict[str, Any]] = None, unit: Optional[str] = None,
                   mode: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Everything both card bodies, the `spawn_verify` row and the result share for one verification target."""
    from .plan_checkpoint import recorded_plan
    from ..config.config import contract_version_path
    plan = recorded_plan(repo, workstream, "Verify", board)
    if plan.direct:
        spec, acceptance = spec_file_path(workstream), plan.request
    elif plan.adopted and (digest := plan.documents[0].sha256):
        spec = contract_version_path(workstream, digest)
        acceptance = plan.behavior_acceptance(unit)
    else:
        raise ValueError("Verify must wait for the newest requested plan to be finished and adopted.")
    full_repo, repo_path = str(repo["repo"]), str(repo["path"])
    pr_ref = f"{full_repo}@{local['branch']}" if local else f"{full_repo}#{pr}"
    zero = scope_is_zero(workstream, unit, mode)
    stamps = mechanical_verify_sections(gate, zero_scope=zero)
    proven = bool(stamps[0]) and mapping_or_empty((gate or {}).get("receipt")).get("harness_present") is True
    hint_section, harness_section = verify_harness_hint(repo_path, local, run_hint, proven, zero)
    journeys = format_journey_section(repo_path)
    target_why = (
        f"Local branch {local['branch']} (base {local['base_branch']}) at {local['head_sha'][:12]}"
        if local
        else f"PR #{pr} opened" + (f" at {head_sha[:12]}" if head_sha else "")
    )
    return {
        "workstream": workstream,
        "slug": str(repo["slug"]),
        "full_repo": full_repo,
        "pr": pr,
        "pr_ref": pr_ref,
        "impl_card_id": impl_card_id,
        "parents": [impl_card_id] if impl_card_id else [],
        "session_id": resolve_calling_session_id(session_id),
        "board": board,
        "holdout_dir": scoped_holdout_dir(workstream, unit),
        "zero_scope": zero,
        "acceptance": acceptance.encode(), "direct": plan.direct, "version": plan.version,
        "contract": None,  # set for a new round with a Behavior Check (`assign_contract`)
        "hint_section": hint_section,
        "harness_present": bool(harness_section),
        "harness_path": str(Path(repo_path) / HARNESS_DIR_NAME / VERIFY_MD_NAME) if harness_section else None,
        "target_why": target_why,
        "unit": unit,
        "round": verify_round_inputs(workstream, board, unit),
        "mv_stamps": stamps,
        "mv_evidence": {"mechanical_verify_decision_id": gate.get("decision_id"), "mechanical_verify": mv_summary(gate)} if gate else {},
        "diff_forge": diff_forge_kwargs(repo, pr),
        "code_journeys": f"\n{journeys}" if journeys else "",
        "common": {
            "full_repo": full_repo,
            "repo_path": repo_path,
            "pr_ref": pr_ref,
            "pr_number": pr,
            "sha_line": f"- Expected HEAD SHA: `{head_sha}`\n" if head_sha else "",
            "workstream": workstream,
            "spec_path": spec,
            "design_dir": design_for_verify(repo, workstream, board, impl_card_id),
            "local": local,
            "unit_line": unit_line(unit),
        },
        "target_info": {
            "target_mode": "local" if local else "pr",
            "branch": local["branch"] if local else None,
            "base_branch": local["base_branch"] if local else None,
            "head_sha": head_sha,
        },
    }


def record_spawn_verify(ctx: dict[str, Any], conn: Any, *, why: str, evidence: dict[str, Any]) -> dict[str, Any]:
    """Record the round's durable receipt and return its evidence: a Trail that refuses it fails the round (an ordinary
    round's Cards roll back). A Behavior Check without its assigned contract, or the reverse, is refused the same way."""
    contract = ctx["contract"]
    recorded = {"pr_number": ctx["pr"], **ctx["target_info"], **evidence, **ctx.get("mv_evidence", {}),
                "harness_present": ctx["harness_present"],
                **assignment_evidence(evidence, contract and contract.source, contract and contract.sha256),
                **ctx["provenance"], **unit_field(ctx.get("unit"))}
    from .. import ledger
    from ..foundation.store_kanban import board_id, board_mark
    from ..verification.pause import round_lane_ids
    from ..verification.review_record import admit

    prior = {lane: None if items is None else {e["id"]: [e["kind"], e["severity"]] for e in items}
             for lane, items in ctx["round"].items() if lane in ("code", "behavior") or lane.startswith("specialist:")}
    vendors = {lane: behavior_entry(model)["vendor"] for lane in prior if (model := recorded.get(f"{lane}_model"))}
    repository = ctx["review_target"].repository
    data = dict(recorded, repo=ctx["full_repo"], slug=ctx["slug"], forge=repository.forge, host=repository.host,
                unit=ctx["unit"], head=recorded["head_sha"],
                base=ctx["review_target"].base_branch, parent=ctx["impl_card_id"], version=ctx["version"],
                prior=prior, lane_vendors=vendors, board_mark=board_mark(conn))
    board = board_id(ctx["board"])
    ctx["delivery"] = ledger.append(ctx["workstream"], lambda events: admit(
        events, data, board=board, cards=round_lane_ids(recorded), automatic=ctx.get("resume_of") is not None))[-1]
    # Specialist reruns, Mechanical Verification and merge-only freshness still use this Trail position.
    trail.log_decision(
        "spawn_verify",
        workstream=ctx["workstream"],
        repo_slug=ctx["slug"],
        phase="verify",
        card_id=ctx["impl_card_id"] or "",
        why=why,
        evidence=recorded,
        result="spawned",
        row_id=ctx["provenance"]["round_id"],
    )
    return recorded


def blackbox_fields(bb_id: Optional[str], receipt: Optional[dict[str, Any]]) -> dict[str, Any]:
    if receipt is None:
        return {"blackbox_card_id": bb_id, "blackbox_mode": BEHAVIOR_CHECK_MODE_FULL}
    return {"blackbox_card_id": None, "blackbox_mode": BEHAVIOR_CHECK_MODE_MECHANICAL_ONLY, "mechanical_checks_receipt": receipt}


def specialist_round(ctx: dict[str, Any], conn: Any, plan: Optional[dict[str, Any]]) -> dict[str, Any]:
    """One specialist Card per planned reviewer on the round's board ``conn``, after the built-in Cards: the additive
    ``specialists`` roster evidence (``{}`` with no reviewer)."""
    return {} if plan is None else {"specialists": spawn_specialist_cards(ctx, conn, plan, create_verify_card)}


@contextmanager
def staged_round(ctx: dict[str, Any], conn: Any) -> Iterator[None]:
    """Assign ids inside one transaction; record the obligation before any Card becomes visible."""
    from .review_delivery import confirm_round

    try:
        with board_txn(conn):
            yield
    finally:
        if request := ctx.get("delivery"):
            confirmed = confirm_round(request, ctx["board"])
    if not request or not confirmed:
        raise CardStateUnknown("The review could not be confirmed.", ctx["workstream"])


def spawn_standard_verify(ctx: dict[str, Any], mode: Optional[dict[str, Any]],
                          receipt: Optional[dict[str, Any]],
                          specialists: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """One Code Check + Behavior Check pair, or only Code Check when a Mechanical Checks ``receipt`` replaces it."""
    diff_suffix, bb_suffix = mode_sections(mode, zero=ctx["zero_scope"])
    diff_suffix, bb_suffix = ctx["mv_stamps"][0] + diff_suffix, ctx["mv_stamps"][1] + bb_suffix
    code_lane_model = phase_model_kwargs("verify", ctx["slug"], subphase="verify_code")
    behavior_lane_model = None if receipt is not None else phase_model_kwargs("verify", ctx["slug"], subphase="verify_behavior")
    bb_id: Optional[str] = None
    diff_body = code_lane_body(ctx, diff_suffix)
    require_verify_unit_stamps(ctx, [diff_body])
    require_reasoning_effort_support([code_lane_model["reasoning_effort"], (behavior_lane_model or {}).get("reasoning_effort")])
    diff_mode = {"diff_mode": mode["diff_mode"]} if mode is not None else {}
    models = verify_models(code_lane_model["resolved"], behavior_lane_model["resolved"] if behavior_lane_model is not None else None)
    policy = review_policy(ctx, [models], specialists)
    with open_board(ctx["board"]) as conn:
        active = active_round(ctx, conn, policy, specialists)
        if active is not None:
            return round_result(ctx, conn, active, mode=mode, panel=None, reused=True)
        bb_body = None if behavior_lane_model is None else behavior_lane_body(ctx, bb_suffix)
        with staged_round(ctx, conn):
            diff_id = create_verify_card(ctx, conn, title=f"[verify:code] {ctx['pr_ref']}", body=diff_body,
                                         skill="factonio:verify-code", model=code_lane_model, lane="code")
            if behavior_lane_model is not None and bb_body is not None:
                bb_id = create_verify_card(ctx, conn, title=f"[verify:behavior] {ctx['pr_ref']}", body=bb_body,
                                           skill="factonio:verify-behavior", model=behavior_lane_model,
                                           lane="behavior")
            created = record_spawn_verify(ctx, conn, why=ctx["target_why"], evidence={
                **verify_task_ids(diff_id, bb_id), **models, "rigor": "standard", **blackbox_fields(bb_id, receipt),
                **diff_mode, **review_key_evidence(ctx, policy), **specialist_round(ctx, conn, specialists),
            })
        return round_result(ctx, conn, created, mode=mode, panel=None, reused=False)


def panel_lane_model(panel: Mapping[str, Any], entry: Mapping[str, Any]) -> dict[str, Any]:
    """A Code Check runs at its own member's effort only (``None`` = worker profile), never the ``verify`` Phase effort."""
    effort = entry.get("reasoning_effort")
    return {
        "model_override": entry["model"],
        "provider_override": entry.get("provider") or None,
        "reasoning_effort": effort,
        "resolved": {
            "phase": "verify",
            "provider": entry.get("provider") or None,
            "model": entry["model"],
            "source": panel["source"],
            "reasoning_effort": effort,
            "reasoning_effort_source": panel["source"] if effort else "unset",
        },
    }


def require_verify_unit_stamps(ctx: dict[str, Any], bodies: list[str]) -> None:
    """Every Verification card body must parse back to the requested ``unit`` before any card exists."""
    for body in bodies:
        require_unit_stamp(body, ctx.get("unit"), "Generated Verification card body")


def code_lane_body(ctx: dict[str, Any], suffix: str, *, panel_line: str = "", panel_note: str = "") -> str:
    """The Code Check body: it ends with the `## Verdict Report` and, when the Unit has an earlier Code Check Verdict,
    the stamped `## Prior Findings` (in a Retry round also the public-surface rule); the stamp must parse back."""
    return lane_body(ctx["round"], "code", lambda stamp: diff_card_body(
        **ctx["common"], **ctx["diff_forge"], panel_line=panel_line, prior_line=stamp),
        ctx["code_journeys"] + panel_note + suffix)


def behavior_lane_body(ctx: dict[str, Any], suffix: str, *, panel_line: str = "", panel_note: str = "") -> str:
    """The Behavior Check body of a new round, on the contract it assigns (`assign_contract`), with its `## Verdict
    Report` and (after an earlier Behavior Check Verdict) its stamped `## Prior Findings`; the stamps must parse back."""
    assign_contract(ctx)
    body = lane_body(ctx["round"], "behavior", lambda stamp: blackbox_card_body(
        **ctx["common"], holdout_dir=ctx["holdout_dir"], hint_section=ctx["hint_section"], panel_line=panel_line,
        contract=ctx["contract"], prior_line=stamp, head_sha=ctx["target_info"]["head_sha"],
        zero_scope=ctx["zero_scope"]),
        panel_note + suffix)
    require_verify_unit_stamps(ctx, [body])
    return body


@dataclass(frozen=True)
class PanelLane:
    """One planned built-in Card of a high-rigor round. ``key`` tells two members of one vendor apart."""

    role: str  # "code" or "behavior"
    key: str
    entry: Mapping[str, Any]
    model: dict[str, Any]
    body: str  # "" for the Behavior Check until a new round assigns its contract


def panel_stamp(panel_id: str, entry: Mapping[str, Any]) -> dict[str, str]:
    return {"panel_line": panel_card_line(panel_id, entry), "panel_note": PANEL_LANE_NOTE}


def plan_panel_lanes(ctx: dict[str, Any], panel: dict[str, Any], panel_id: str, code_suffix: str) -> list[PanelLane]:
    """One Code Check per panel member in configuration order, then the round's one Behavior Check on the Repository's
    Verify model (never a member's, nor a ``verify_behavior`` override)."""
    lanes = [PanelLane("code", f"panel:{member}:code", entry, panel_lane_model(panel, entry),
                       code_lane_body(ctx, code_suffix, **panel_stamp(panel_id, entry)))
             for member, entry in enumerate(panel["entries"])]
    model = phase_model_kwargs("verify", ctx["slug"])
    return [*lanes, PanelLane("behavior", "panel:behavior", behavior_entry(model["resolved"]), model, "")]


def spawn_panel_lane(ctx: dict[str, Any], conn: Any, lane: PanelLane) -> dict[str, Any]:
    """The Card of ``lane`` and its ``panel_lanes`` evidence row: both roles' id and model keys, the other role's ``None``."""
    entry, resolved, code = lane.entry, lane.model["resolved"], lane.role == "code"
    card_id = create_verify_card(
        ctx, conn, title=f"[verify:{lane.role}] {ctx['pr_ref']} [panel:{entry['vendor'] or 'unknown'}]", body=lane.body,
        skill="factonio:verify-code" if code else "factonio:verify-behavior", model=lane.model, lane=lane.key)
    return {
        "vendor": entry["vendor"],
        "label": entry["label"],
        **(verify_task_ids(card_id, None) if code else verify_task_ids(None, card_id)),
        **(verify_models(resolved, None) if code else verify_models(None, resolved)),
    }


def spawn_panel_verify(ctx: dict[str, Any], panel: dict[str, Any], mode: Optional[dict[str, Any]],
                       specialists: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """One Code Check per panel member and one Behavior Check under a shared ``panel_id`` (rigor=high)."""
    panel_id = f"vp_{uuid.uuid4().hex[:10]}"
    diff_suffix, bb_suffix = mode_sections(mode, zero=ctx["zero_scope"])
    plan = plan_panel_lanes(ctx, panel, panel_id, ctx["mv_stamps"][0] + diff_suffix)
    require_verify_unit_stamps(ctx, [lane.body for lane in plan[:-1]])
    require_reasoning_effort_support([lane.model["reasoning_effort"] for lane in plan])
    lane_models = [verify_models(lane.model["resolved"], None) if lane.role == "code"
                   else verify_models(None, lane.model["resolved"]) for lane in plan]
    policy = review_policy(ctx, lane_models, specialists)
    with open_board(ctx["board"]) as conn:
        active = active_round(ctx, conn, policy, specialists)
        if active is not None:
            return round_result(ctx, conn, active, mode=mode, panel=panel, reused=True)
        plan[-1] = replace(plan[-1], body=behavior_lane_body(ctx, ctx["mv_stamps"][1] + bb_suffix,
                                                             **panel_stamp(panel_id, plan[-1].entry)))
        with staged_round(ctx, conn):
            lanes = [spawn_panel_lane(ctx, conn, lane) for lane in plan]
            lane_ids = [lane[k] for lane in lanes for k in LANE_ID_KEYS if lane[k]]
            first, behavior = lanes[0], lanes[-1]
            behavior_id = behavior["verify_behavior_task_id"]
            created = record_spawn_verify(ctx, conn, why=ctx["target_why"] + f"; high-rigor panel {panel_id} "
                                          f"({', '.join(panel['vendors'])})", evidence={
                **verify_task_ids(first["verify_code_task_id"], behavior_id),
                **verify_models(first["code_model"], behavior["behavior_model"]),
                **blackbox_fields(behavior_id, None),
                "rigor": "high",
                "panel_id": panel_id,
                "vendors": list(panel["vendors"]),
                "panel_source": panel["source"],
                "panel_lanes": lanes,
                "expected_lane_ids": lane_ids,
                **review_key_evidence(ctx, policy),
                **specialist_round(ctx, conn, specialists),
            })
        return round_result(ctx, conn, created, mode=mode, panel=panel, reused=False)


def spawn_verification_pair(
    repo_spec: str,
    workstream: str,
    pr_number: Optional[int] = None,
    *,
    branch: Optional[str] = None,
    base_branch: Optional[str] = None,
    impl_card_id: Optional[str] = None,
    head_sha: Optional[str] = None,
    run_hint: Optional[str] = None,
    rigor: Optional[str] = None,
    panel_models: Optional[list[Any]] = None,
    session_id: Optional[str] = None,
    board: Optional[str] = None,
    fast_path: Optional[Mapping[str, Any]] = None,
    gate_verify_on_ci: Optional[str] = None,
    mechanical_only: bool = False,
    has_ui: Optional[bool] = None,
    run_mechanical_checks_fn: Any = None,
    pr_gate_fn: Any = None,
    unit: Optional[str] = None,
    resume_of: Optional[str] = None,
) -> dict[str, Any]:
    """Run the Mechanical Verification, then spawn isolated parallel Verification cards (Diff + Black-Box).

    Mechanical Verification (`run_mechanical_verify`: zero LLM, synchronous, fail closed) always runs or reuses a passing
    ``head_sha``-pinned ``mechanical_verify`` receipt first, for every rigor and target. ``mechanical_only``
    returns its result without creating any card. A ``fail`` or ``pending`` gate creates **zero** cards and returns
    ``ok: False``, ``blocked_by: "mechanical_verification"``, ``mechanical_verify_status``, ``mechanical_verify_receipt``,
    ``mechanical_verify_reasons`` and ``public_errors``. On ``pass`` every Diff and
    Black-Box card carries a `## Mechanical Verification Receipt` section (pinned ``head_sha``, receipt id, proven
    checks, do-not-re-run instruction) and the earned fast path is derived strictly from that receipt: a caller's
    ``fast_path`` never overrides a real Mechanical Verification receipt (it applies only when the gate recorded none).

    ``rigor`` (default: the repo's / global ``default_rigor``) of ``"standard"`` spawns one pair.
    ``"high"`` resolves a multi-vendor ``verify_panel`` and spawns one Code Check per panel
    member plus one full Behavior Check on the ``verify`` Phase model, tagged with a shared ``panel_id``; it raises ``ValueError`` (fail closed) when the
    panel has fewer than 2 members or fewer than 2 distinct known vendor families.

    The target is either a PR (``pr_number``) or, for ``publish_policy: ask``, an unpublished local
    branch (``branch`` + full ``head_sha``, optional ``base_branch`` defaulting to the repo's default
    branch). Passing both, neither, a local target without a full SHA, an invalid branch ref, or
    ``branch == base`` raises ``ValueError`` before any card is created. Local cards verify the exact
    local commit (Diff: ``git diff <base_sha>...<head_sha>``, `pin_review_base`; Black-Box: a ``--no-hardlinks`` clone
    detached at ``head_sha``) with the same barriers and panel shape as PR cards.

    The receipt-derived evidence (or, without a receipt, ``fast_path``) feeds
    `formal_verification.evaluate_verification_fast_path` (evaluated at the effective rigor): Diff cards get a `## Verification Mode` section, Black-Box cards a
    `## Behavior Check Execution` section (Mechanical Checks always required), and the result is returned as
    ``verification_mode``. When a standard-rigor fast path earns ``diff_mode: fast_path`` with Exploratory Checks skipped, no
    escalation reason and a clean passing Mechanical Checks receipt, only the Diff card is created: the result and the
    `spawn_verify` row carry ``blackbox_mode: mechanical_only``, ``verify_behavior_task_id`` /
    ``blackbox_card_id`` ``None`` and the scrubbed ``mechanical_checks_receipt``. Otherwise ``blackbox_mode`` is
    ``full``.

    ``unit`` (validated before any side effect) stamps ``- Unit:`` on every Diff and Black-Box card and is returned
    and recorded in the ``spawn_verify`` row additively. It also scopes Mechanical Verification and points every Black-Box card's
    hidden scenario directory at ``holdout/<unit>`` when that directory exists (Diff cards stay holdout-blind).

    The Repository's specialist reviewer policy is validated first (invalid: ``ValueError``, nothing runs). After a
    passing Mechanical Verification and the built-in Cards, every round (any rigor, fast path or not) creates one
    `factonio:verify-specialist` Card per configured reviewer, required first (`orchestrator.specialists`): the
    ``spawn_verify`` row gains the ``specialists`` roster and the result gains ``specialists`` (``policy_revision``,
    ``reviewers[]`` of ``id``, ``role``, ``card_id``, ``status`` ``pending`` / ``not_started``, ``model``) and
    ``specialist_cards``; ``spawned_cards`` still lists only built-in Cards. No reviewer: no new key, no extra Card.

    A recurring non-code finding of ``unit`` with no ``verification_fix`` record (`verify_prior.guard_recurrences`)
    raises ``ValueError`` before Mechanical Verification: no receipt, Card or trail row.

    The Workstream's state is read first (`require_known_state`): when it is unknown, ``CardStateUnknown`` is raised
    before any Trail row or Mechanical Verification. Every Card of the round is created in one `kanban_spawn_lock`
    hold, where the Card creation point refuses (`CardCreationRefused`, a ``ValueError``) a paused Workstream, so a
    pause recorded while the gate ran creates no Card. In that same hold an equivalent request (the same `review_key`
    and required policy revision) whose round still has an active Card gets that round back, with ``round_reused: true``
    and no new Card or row (`verify_identity.active_round`). An active round that cannot be returned whole, or that a
    newer round of the same Unit and target replaced at the Merge Gate, is ``CardStateUnknown``. ``resume_of`` (the
    owner's resume of that pause) creates a fresh full round under the pause hold Card, each Card keyed uniquely to this call (`_resume_key`), and verifies
    the exact recorded ``head_sha`` of a local target whether or not its branch still points there (Mechanical
    Verification and the Card instructions check that commit, never the branch tip).
    """
    validate_workstream_slug(workstream)
    require_known_state(workstream, board)
    clean_unit = meant_unit(workstream, unit)
    require_supplied_unit_stamp(clean_unit, workstream, run_hint)
    repo = facade().get_repo(repo_spec)
    if repo is None:
        raise ValueError(f"Repository {repo_spec!r} is not registered with Factonio.")

    pr, local = resolve_verify_target(repo, pr_number, branch, base_branch, head_sha)
    if local is not None and resume_of is not None:  # the owner's resume verifies the recorded commit, not the tip
        local = {**local, "exact_commit": "true"}
    slug = str(repo["slug"])
    round_id = None if mechanical_only else trail.new_decision_id()
    reviewers = policy_reviewers(repo)
    effective_rigor = resolve_rigor(repo_slug=slug, override=rigor)
    if fast_path is not None:
        verification_mode(fast_path, effective_rigor)
    panel: Optional[dict[str, Any]] = None
    if effective_rigor == "high" and not mechanical_only:
        panel = resolve_verify_panel(repo_slug=slug, override=panel_models)
        if not panel["valid"]:
            raise ValueError(panel["warning"])
    ui = has_ui if has_ui is not None else (True if design_files(workstream, board) else None)
    guard_recurrences(workstream, board, clean_unit)
    gate = facade().run_mechanical_verify(
        repo_spec, workstream, pr, branch=branch, base_branch=base_branch, head_sha=head_sha, impl_card_id=impl_card_id,
        rigor=effective_rigor, gate_verify_on_ci=gate_verify_on_ci, has_ui=ui, run_mechanical_checks_fn=run_mechanical_checks_fn,
        session_id=resolve_calling_session_id(session_id),
        pr_gate_fn=pr_gate_fn, unit=clean_unit, round_id=round_id, **({"exact_commit": True} if resume_of is not None else {}),
    )
    if (mechanical_only or not gate["ok"]) and resume_of is None:
        with board_lock(board):  # the creation gate's own check: a paused Workstream is refused naming its pause
            preflight_card_creation(workstream, board)
    if mechanical_only:
        extra = {} if gate["ok"] else {"blocked_by": "mechanical_verification"}
        return {**gate, **extra, "mechanical_only": True, "mechanical_verify_decision_id": gate["decision_id"],
                "mechanical_verify_receipt": gate["receipt"], "mechanical_verify_reasons": list(gate["reasons"]),
                "spawned_cards": [], **verify_task_ids(None, None)}
    if not gate["ok"]:
        return mv_blocked(gate)
    local = pin_review_base(repo, local)
    pinned = local["head_sha"] if local is not None else (head_sha or gate["head_sha"])
    mode, evidence = mv_spawn_inputs(gate, fast_path, effective_rigor)
    ctx = verify_context(repo, workstream, pr, local, head_sha=pinned, impl_card_id=impl_card_id, run_hint=run_hint,
                         session_id=session_id, board=board, gate=gate if gate["decision_id"] else None,
                         unit=clean_unit, mode=mode)
    ctx["mv_summary"] = mv_summary(gate)
    ctx["resume_of"], ctx["resume_nonce"] = resume_of, uuid.uuid4().hex[:12]
    ctx["resume_decision"] = resume_decision_id(workstream, resume_of) if resume_of is not None else None
    base = local["base_branch"] if local is not None else gate.get("base_branch")
    ctx["review_target"] = review_target(ctx, repo, base, pin_change_base(repo, pr, pinned, base))
    ctx["provenance"] = {"round_id": round_id, "base_sha": ctx["review_target"].base_commit}
    ctx["review_checks"] = review_checks(ctx, gate, mode, rigor=effective_rigor, has_ui=ui)
    plan = specialist_plan(ctx, reviewers, base)
    with board_lock(board):
        receipt = mechanical_only_receipt(panel, effective_rigor, mode, evidence, pinned)
        require_specification(ctx["common"]["spec_path"])
        ctx["review_inputs"] = review_input_digests(ctx)
        if panel is not None:
            return spawn_panel_verify(ctx, panel, mode, plan)
        return spawn_standard_verify(ctx, mode, receipt, plan)
