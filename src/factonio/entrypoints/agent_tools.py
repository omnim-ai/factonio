"""Agent-callable tools registered by Factonio, as a declarative `ToolSpec` registry."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Callable, Iterator, Optional, cast

from ..config.config import (
    PLUGIN_ID,
    active_config_reader,
    in_worker_context,
    is_worker_profile,
    resolve_merge_policy,
    resolve_publish_policy,
)
from ..foundation.store_kanban import forge_gate_refusal, resolve_env_workstream
from ..foundation.vocabulary import contains_holdout_reference, scrub_public
from ..projections.interventions import parse_run_id
from ..trail import log_decision
from .agent_tools_common import (
    flag_problems, json_err, json_ok, passthrough, present, refuse_problems, refuse_reserved, strict_int, text_problems,
    slug_problems, ToolSpec,
)
from .agent_tools_delivery import (
    approved_landing, change_problems, dispatch_delivery, domain_refuses, gate_request, promptable,
    resolve_call, ResolvedCall,
)
from .agent_tools_intervention import handoff_directive, note_drift_refusal, REQUEST_INTERVENTION_TOOL
from .agent_tools_retry import (
    assessment_handoff_directive, RECORD_RETRY_DECISION, RECORD_RETRY_DECISION_DESCRIPTION,
    RECORD_RETRY_DECISION_PARAMETERS, record_approved_decision, retry_decision_gate, SPAWN_AMENDMENT_TOOL,
)
from .agent_tools_verify_handoff import amendment_submission, verify_handoff_gate
from .agent_tools_policy import (
    approval_message,
    approve_directive,
    APPROVING_CHOICES,
    completion_barrier_block_message,
    COMPLETION_BARRIER_TOOLS,
    COMPLETION_SUMMARY_FIELDS,
    decide_policy_gate,
    escalation_key,
    ESCALATION_TTL_SECONDS,
    EscalationKey,
    MAX_PENDING_ESCALATIONS,
    needs_approval,
    OWNER_SURFACE,
    POLICY_GATED_TOOLS,
    registered_entry,
    strict_flag,
    truthy,
    UNATTENDED_PLATFORMS,
)
from .agent_tools_schemas import (
    BOOTSTRAP_VERIFY_DESCRIPTION,
    BOOTSTRAP_VERIFY_PARAMETERS,
    CHANGE_GATE_DESCRIPTION,
    CHANGE_GATE_PARAMETERS,
    LAND_CHANGE_DESCRIPTION,
    LAND_CHANGE_PARAMETERS,
    LOG_DECISION_DESCRIPTION,
    LOG_DECISION_PARAMETERS,
    PUBLISH_CHANGE_DESCRIPTION,
    PUBLISH_CHANGE_PARAMETERS,
    RESTACK_CHANGE_DESCRIPTION,
    RESTACK_CHANGE_PARAMETERS,
    SPAWN_BUILD_DESCRIPTION,
    SPAWN_BUILD_PARAMETERS,
    SPAWN_MERGE_ONLY_BUILD_DESCRIPTION,
    SPAWN_MERGE_ONLY_BUILD_PARAMETERS,
    TRIAGE_ISSUES_DESCRIPTION,
    TRIAGE_ISSUES_PARAMETERS,
)
from .agent_tools_workflow import (
    ADD_REPO_TOOL,
    EVALUATE_ARENA_TOOL,
    EVALUATE_PANEL_TOOL,
    MARK_DONE_TOOL,
    RERUN_SPECIALIST_TOOL,
    SPAWN_ARENA_TOOL,
    SPAWN_DESIGN_TOOL,
    SPAWN_VERIFY_TOOL,
    START_TOOL,
    STATUS_TOOL,
    tool_spawn_verify,
    tool_status,
    UPDATE_REPO_TOOL,
)

if TYPE_CHECKING:
    from ..orchestrator import define_guardrails
    from ..verification.delivery_target import DeliveryDecision

logger = logging.getLogger("factonio.agent_tools")


def runtime_actor(ctx: Any = None) -> str:
    """The trail ``actor`` of a tool call, from runtime context only (never from tool arguments): ``"worker"``
    inside the worker profile (including a `PluginContext` ``ctx`` naming it) or a Kanban worker run, else
    ``"orchestrator"``."""
    return "worker" if is_worker_profile(ctx) else "orchestrator"


def _trail_context(args: dict[str, Any], ctx: Any = None) -> dict[str, Any]:
    """Workstream/card/actor for tool-originated trail rows, defaulting to the Kanban worker env; ``actor`` is always
    `runtime_actor` of the registering ``ctx`` (a model-supplied ``actor`` argument is ignored here and refused by
    ``factonio_log_decision``)."""
    worker_card = os.environ.get("HERMES_KANBAN_TASK") or ""
    return {
        "workstream": args.get("workstream") or resolve_env_workstream() or "",
        "card_id": args.get("card_id") or worker_card,
        "actor": runtime_actor(ctx),
    }


def _domain_trail_kwargs(args: dict[str, Any], plugin_ctx: Any = None) -> dict[str, Any]:
    """`_trail_context` as domain keyword arguments (empty workstream/card become ``None``)."""
    ctx = _trail_context(args, plugin_ctx)
    return {"workstream": ctx["workstream"] or None, "card_id": ctx["card_id"] or None, "actor": ctx["actor"]}


def _tool_spawn_build(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..orchestrator import spawn_build_card
    from ..orchestrator.retry_limit import OWNER_SURFACES, RetryLimitReached

    if "merge_only" in args:  # present, even null: never an ordinary Build
        raise ValueError("merge_only is not an option of factonio_spawn_build: call factonio_spawn_merge_only_build with "
                         "repo, workstream, idempotency_key and merge_only; nothing was created.")
    if "allow_retry_overflow" in args:
        raise ValueError("allow_retry_overflow is no longer accepted: past the Retry limit the owner records a "
                         f"Retry-limit decision with {OWNER_SURFACES}; nothing was created.")
    refuse_problems([*text_problems(SPAWN_BUILD_PARAMETERS, args), *slug_problems(args),
                     *flag_problems(args, "allow_closed_workstream")])
    # repro_test_path passes through raw so spawn_build_card fails closed on bad input.
    extra = {**passthrough(args, "repro_test_path", "unit"), **present(args, "allow_closed_workstream", "retry_finding_ids")}
    try:
        return spawn_build_card(
            args["repo"],
            args["workstream"],
            args["title"],
            args["body"],
            parents=args.get("parents"),
            session_id=kwargs.get("session_id"),
            idempotency_key=args.get("idempotency_key"),
            base_branch=args.get("base_branch") or None,
            stack_parent_pr=args.get("stack_parent_change_id"),
            seed_branch=args.get("seed_branch"),
            **extra,
        )
    except RetryLimitReached as exc:
        return {"ok": False, "error": str(exc), "retry_limit": exc.retry_limit}


_SPAWN_BUILD_TOOL = ToolSpec(
    name="factonio_spawn_build",
    description=SPAWN_BUILD_DESCRIPTION,
    parameters=SPAWN_BUILD_PARAMETERS,
    handler=_tool_spawn_build,
)


def _tool_spawn_merge_only_build(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..orchestrator.merge_only import spawn_merge_only

    return spawn_merge_only(args, session_id=kwargs.get("session_id"))


_SPAWN_MERGE_ONLY_BUILD_TOOL = ToolSpec(
    name="factonio_spawn_merge_only_build",
    description=SPAWN_MERGE_ONLY_BUILD_DESCRIPTION,
    parameters=SPAWN_MERGE_ONLY_BUILD_PARAMETERS,
    handler=_tool_spawn_merge_only_build,
)


def _tool_change_gate(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    """The read-only gate plus ``merge_restriction``: what consent landing still needs, never consent itself."""
    found = gate_request(args, _trail_context(args)["workstream"], effective_tool_policy)
    return {**_inspect_gate(args, **kwargs), **found}


def _inspect_gate(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..repos import inspect_change_gate, inspect_stack_gate

    fetch = strict_flag(args, "fetch", False)
    stack_ids = args.get("stack_change_ids")
    if stack_ids:
        return inspect_stack_gate(
            str(args["repo"]), stack_ids, fetch=fetch,
            **_domain_trail_kwargs(args, kwargs.get("plugin_ctx")),
        )
    try:
        return inspect_change_gate(
            str(args["repo"]), args["change_id"], verified_head_sha=args.get("verified_head_sha") or None, fetch=fetch,
            **_domain_trail_kwargs(args, kwargs.get("plugin_ctx")),
        )
    except ValueError:
        refuse_problems(change_problems(args))  # an id only the domain judged: never repeat it
        raise


_CHANGE_GATE_TOOL = ToolSpec(
    name="factonio_change_gate",
    description=CHANGE_GATE_DESCRIPTION,
    parameters=CHANGE_GATE_PARAMETERS,
    handler=_tool_change_gate,
)


def effective_tool_policy(tool_name: str, repo: Any) -> str:
    """The registered Repository's effective merge/publish policy; ``"ask"`` on any error or unregistered repo."""
    entry = registered_entry(repo)
    if entry is None:
        return "ask"
    try:
        if tool_name == "factonio_land_change":
            policy = resolve_merge_policy(repo_slug=str(entry["slug"]), repo=entry)
        else:
            policy = resolve_publish_policy(repo_slug=str(entry["slug"]), repo=entry)
    except Exception:
        return "ask"
    return "auto" if policy == "auto" else "ask"


# Pending prompts are NEVER authorizing; only `post_approval_response` with a human approval arms a one-shot
# entry in `_AUTHORIZED_ESCALATIONS`, which only `require_policy_clearance` consumes.
_ESCALATION_LOCK = threading.Lock()
_PENDING_ESCALATIONS: dict[str, tuple[EscalationKey, float]] = {}
_AUTHORIZED_ESCALATIONS: list[tuple[EscalationKey, float]] = []


def _clock() -> float:
    return time.monotonic()


def _register_pending_escalation(pattern_key: str, key: EscalationKey) -> None:
    with _ESCALATION_LOCK:
        now = _clock()
        for stale in [k for k, (_, expires_at) in _PENDING_ESCALATIONS.items() if now > expires_at]:
            del _PENDING_ESCALATIONS[stale]
        while len(_PENDING_ESCALATIONS) >= MAX_PENDING_ESCALATIONS:
            del _PENDING_ESCALATIONS[next(iter(_PENDING_ESCALATIONS))]
        _PENDING_ESCALATIONS[pattern_key] = (key, now + ESCALATION_TTL_SECONDS)


def post_approval_response(*, pattern_key: Any = "", choice: Any = "", decided_by: Any = "", **_: Any) -> None:
    """``post_approval_response`` hook: resolve a pending escalation at most once, arming a one-shot authorization
    only for an unexpired human ``once`` / ``session`` / ``always`` answer (never an ``aux_llm`` decision); deny,
    timeout, cancellation, notify failure and every other outcome discard it."""
    if not isinstance(pattern_key, str) or pattern_key not in _PENDING_ESCALATIONS:
        return
    with _ESCALATION_LOCK:
        pending = _PENDING_ESCALATIONS.pop(pattern_key, None)
        if pending is None:
            return
        now = _clock()
        human = str(decided_by or "").strip().lower() != "aux_llm"
        if isinstance(choice, str) and choice in APPROVING_CHOICES and human and now <= pending[1]:
            _AUTHORIZED_ESCALATIONS[:] = [e for e in _AUTHORIZED_ESCALATIONS if now <= e[1]]
            _AUTHORIZED_ESCALATIONS.append(pending)


def consume_authorized_escalation(key: EscalationKey) -> bool:
    """``True`` exactly once per human-approved escalation of ``key``, and only before it expires."""
    with _ESCALATION_LOCK:
        now = _clock()
        _AUTHORIZED_ESCALATIONS[:] = [e for e in _AUTHORIZED_ESCALATIONS if now <= e[1]]
        for entry in _AUTHORIZED_ESCALATIONS:
            if entry[0] == key:
                _AUTHORIZED_ESCALATIONS.remove(entry)
                return True
    return False


def _as_approved(decision: DeliveryDecision) -> DeliveryDecision:
    """``decision`` with the branches of its newest unexpired approval (`approved_landing`); unchanged without one."""
    if not decision.needs_branches:
        return decision
    with _ESCALATION_LOCK:
        now = _clock()
        armed = [key for key, expires_at in reversed(_AUTHORIZED_ESCALATIONS) if now <= expires_at]
    return next((d for d in (approved_landing(decision, key) for key in armed) if d is not None), decision)


def _approvals_off() -> bool:
    """``approvals.mode`` is ``off`` (YAML ``off`` loads as ``False``); unreadable or unknown values fail closed."""
    try:
        approvals = active_config_reader()().get("approvals") or {}
        mode = approvals.get("mode", "manual") if isinstance(approvals, dict) else None
    except Exception:
        return True
    return not (isinstance(mode, str) and mode.strip().lower() in ("manual", "smart"))


def _yolo_active() -> bool:
    """``HERMES_YOLO_MODE``, a session ``/yolo``, or an unattended ``hermes -z`` turn; errors fail closed."""
    if truthy(os.environ.get("HERMES_YOLO_MODE")):
        return True
    try:
        from gateway.session_finite import unattended_turn
        from tools.approval import is_current_session_yolo_enabled

        return bool(is_current_session_yolo_enabled()) or bool(unattended_turn())
    except Exception:
        return True


def _session_reader() -> Callable[..., str]:
    """Hermes's session context for the two consent checks below; routing reads its own in `kanban_subscribe`."""
    from gateway.session_context import get_session_env

    return get_session_env


def _unattended_session() -> bool:
    from gateway.session_finite import finite_turn_required

    read_session = _session_reader()
    if finite_turn_required() is True:
        return True
    if truthy(read_session("HERMES_SINGLE_QUERY_SESSION")) or truthy(read_session("HERMES_CRON_SESSION")):
        return True
    return read_session("HERMES_SESSION_PLATFORM").strip().lower() in UNATTENDED_PLATFORMS


def _interactive_human() -> bool:
    """A human can answer an approval prompt now: never in single-query, cron or unattended-platform sessions;
    otherwise a local interactive session, a viewer turn with an approver, or the CLI/gateway ask markers."""
    try:
        if _unattended_session():
            return False
        from tools.approval_context import is_local_interactive_session, is_viewer_turn_with_approver

        read_session = _session_reader()
        if is_local_interactive_session() or is_viewer_turn_with_approver():
            return True
        markers = ("HERMES_INTERACTIVE", "HERMES_GATEWAY_SESSION", "HERMES_EXEC_ASK")
        return any(truthy(os.environ.get(m)) for m in markers) or bool(read_session("HERMES_SESSION_PLATFORM").strip())
    except Exception:
        return False


def _resolved(tool_name: str, args: dict[str, Any]) -> ResolvedCall:
    return resolve_call(tool_name, args, _trail_context(args)["workstream"], effective_tool_policy)


def _owner_hint(tool_name: str) -> str:
    return f" The owner runs {OWNER_SURFACE[tool_name]}."


def _blocked(tool_name: str, reason: str) -> dict[str, Any]:
    return {"action": "block", "message": f"BLOCKED: {tool_name} {reason}.{_owner_hint(tool_name)}"}


def policy_gate_directive(ctx: Any, tool_name: str, args: Any) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for ``factonio_land_change`` / ``factonio_publish_change`` (``None`` for every other
    tool or an explicit ``auto`` policy of the exact target): ``block`` in workers, for a request without a route and
    whenever no human can approve an ``ask`` call, else ``approve`` with a per-invocation ``rule_key`` and a
    NON-authorizing pending escalation for the exact decision (only a human approval seen by
    ``post_approval_response`` arms it)."""
    if tool_name not in POLICY_GATED_TOOLS:
        return None
    if is_worker_profile(ctx):
        return _blocked(tool_name, "is owner-only and refused in the factonio worker profile and Kanban worker runs")
    route, decision, refusal = _resolved(tool_name, args if isinstance(args, dict) else {})
    if route is None:
        return {"action": "block", "message": f"BLOCKED: {tool_name} refused before any write: {refusal}."}
    gate = decide_policy_gate(is_worker=False, policy=route.policy, approvals_off=_approvals_off(),
                              yolo=_yolo_active(), interactive_human=_interactive_human())
    if gate == "allow":
        return None
    if gate == "block":
        return _blocked(tool_name, f"needs human approval ({route.policy_field}: ask) but this session has approvals "
                                   "off, YOLO active, or no interactive human to approve it")
    if decision is None:
        return {"action": "block", "message": (
            f"BLOCKED: {tool_name} under {route.policy_field}: ask needs a registered repo, a full 40/64-hex "
            "expected_head_sha and a valid change id, merge method and boolean flags (land) or single-line branch, "
            "title, base_branch and remote, a boolean draft and an inline body instead of body_file (publish).")}
    decision = promptable(decision)
    return approve_directive(escalation_key(decision), approval_message(decision), _register_pending_escalation)


def completion_barrier_fields(args: Any) -> tuple[str, ...]:
    """The ``summary`` / ``result`` string fields of ``args`` that reference a restricted scenario (``metadata``
    and non-string values are never inspected)."""
    if not isinstance(args, Mapping):
        return ()
    return tuple(
        field for field in COMPLETION_SUMMARY_FIELDS
        if isinstance(args.get(field), str) and contains_holdout_reference(args[field])
    )


def decide_completion_barrier_gate(*, is_worker: bool, args: Any) -> Optional[dict[str, Any]]:
    """Pure ``pre_tool_call`` decision for ``kanban_complete``: block a worker summary/result that is not
    barrier-clean, else ``None``."""
    if not is_worker:
        return None
    blocked = completion_barrier_fields(args)
    if not blocked:
        return None
    return {"action": "block", "message": completion_barrier_block_message(blocked)}


def completion_barrier_directive(ctx: Any, tool_name: str, args: Any) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for ``kanban_complete`` in a Factonio worker (``None`` for every other tool)."""
    if tool_name not in COMPLETION_BARRIER_TOOLS:
        return None
    return decide_completion_barrier_gate(is_worker=is_worker_profile(ctx), args=args)


def define_handoff_directive(args: Any = None) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for ``kanban_complete`` of the worker's own factory Define Card (non-Arena, carrying
    the Define skill): block until every declared output passes `define_guardrails.define_handoff_failures`, then
    `amendment_submission` (``None`` for any other Card, a title-only Define Card included, or none)."""
    from ..orchestrator import define_guardrails

    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    if not card_id:
        return None
    card = define_guardrails.load_define_card(card_id)
    if card is None or card.arena or not card.factory:
        return None
    state = define_guardrails.read_handoff_state(card)
    failures = define_guardrails.define_handoff_failures(card, state)
    if not failures:
        return amendment_submission(args, card, state.handed_over, parse_run_id(os.environ.get("HERMES_KANBAN_RUN_ID")))
    return {"action": "block", "message": define_guardrails.handoff_message(failures)}


ROLE_DRIFT_EXEMPT_TOOL = "kanban_block"
# Card ids whose first `role_drift` detection in this process is already on the Decision Trail. Read and written
# under `_ROLE_DRIFT_LOCK`: parallel tool calls and delegated children run the hook on concurrent threads.
_ROLE_DRIFT_LOGGED: set[str] = set()
_ROLE_DRIFT_LOCK = threading.Lock()


def _log_role_drift_once(card: define_guardrails.DefineCard, drift: define_guardrails.RoleDrift) -> None:
    """Append the Card's one ``role_drift`` row for this process; the Card is marked only after the append succeeds."""
    from ..orchestrator import define_guardrails
    if card.card_id in _ROLE_DRIFT_LOGGED:
        return
    with _ROLE_DRIFT_LOCK:
        if card.card_id in _ROLE_DRIFT_LOGGED:
            return
        evidence = define_guardrails.role_drift_evidence(drift)
        run_id = parse_run_id(os.environ.get("HERMES_KANBAN_RUN_ID"))
        if run_id is not None:  # binds the block that follows to this row (`projections.interventions.bind`)
            evidence["run_id"] = run_id
        log_decision("role_drift", phase="define", actor="worker", card_id=card.card_id,
                     workstream=card.workstream or None, result="blocked",
                     why=define_guardrails.role_drift_why(drift), evidence=evidence)
        _ROLE_DRIFT_LOGGED.add(card.card_id)


def role_drift_directive(card_id: str) -> Optional[dict[str, Any]]:
    """``pre_tool_call`` directive for any tool but ``kanban_block`` of the worker's own Define Card: block while one of
    its stop conditions holds, tracked edits or the output deadline (`role_drift_decision`; ``None`` for any
    other Card). The first detection per process appends one ``role_drift`` Decision Trail row; a failed write is
    retried on the next call and never unblocks."""
    from ..orchestrator import define_guardrails

    card = define_guardrails.load_define_card(card_id)
    if card is None:
        return None
    drift = define_guardrails.role_drift_findings(card)
    if not drift:
        return None
    try:
        _log_role_drift_once(card, drift)
    except Exception:  # the Trail row is evidence, not the gate: the block below stands either way
        logger.warning("role_drift Decision Trail write failed for %s", card.card_id, exc_info=True)
    return {"action": "block", "message": define_guardrails.role_drift_message(drift)}


def role_drift_gate(tool_name: str) -> Optional[dict[str, Any]]:
    """`role_drift_directive` for every tool but ``kanban_block`` in a Kanban worker (``None`` with no Card id, before
    any read); any exception blocks."""
    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    if not card_id or tool_name == ROLE_DRIFT_EXEMPT_TOOL:
        return None
    try:
        out = role_drift_directive(card_id)
    except Exception as exc:
        out = {"action": "block", "message": (
            f"BLOCKED: role_drift guard failed closed: {scrub_public(str(exc))}. Call kanban_block with kind "
            '"needs_input" and reason "role_drift: guard failed closed".')}
    if out is not None:
        note_drift_refusal(card_id)
    return out


def _owner_gate(ctx: Any, tool_name: str, args: Any) -> Optional[dict[str, Any]]:
    """The approval gate of an owner-consent tool; any exception blocks."""
    try:
        if tool_name == RECORD_RETRY_DECISION:
            return retry_decision_gate(ctx, args, approvals_off=_approvals_off(), yolo=_yolo_active(),
                                       interactive_human=_interactive_human(),
                                       register=_register_pending_escalation)
        return policy_gate_directive(ctx, tool_name, args)
    except Exception as exc:
        return {"action": "block", "message": f"BLOCKED: {tool_name} policy gate failed closed: {exc}"}


def completion_directive(ctx: Any, tool_name: str, args: Any) -> Optional[dict[str, Any]]:
    """The ``kanban_complete`` gates in order (barrier, Define, assessment and Verify handoff); each fails closed."""
    gates: tuple[tuple[str, Callable[[], Optional[dict[str, Any]]]], ...] = (
        ("completion barrier", lambda: completion_barrier_directive(ctx, tool_name, args)),
        ("define handoff", lambda: define_handoff_directive(args)),
        ("assessment handoff", lambda: assessment_handoff_directive(args)),
    )
    for label, gate in gates:
        try:
            out = gate()
        except Exception as exc:
            return {"action": "block", "message": (
                f"BLOCKED: {tool_name} {label} gate failed closed: {scrub_public(str(exc))}")}
        if out is not None:
            return out
    return verify_handoff_gate(args)


# The shell and code tools whose raw text the push guard reads.
PAUSE_GUARDED_TOOLS = frozenset({"terminal", "execute_code", "process_manage"})


def _texts(value: Any) -> Iterator[str]:
    """Every string inside a tool's arguments (keys and nested values), each as raw text."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _texts(key)
            yield from _texts(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _texts(item)


def paused_push_directive(args: Any) -> Optional[dict[str, Any]]:
    """Block a Kanban worker's shell or code call that may write to a forge (`forge_write_intent`) while its Card's
    Workstream is paused or its pause state is unknown; ``None`` otherwise, and outside a Kanban worker. Any error
    blocks."""
    if not (os.environ.get("HERMES_KANBAN_TASK") or "").strip():
        return None
    try:
        from ..evals.barrier_argv import FORGE_CLI_READ_ONLY
        from ..verification.pause import forge_write_intent

        workstream = resolve_env_workstream()
        if workstream is None or not forge_write_intent("\n".join(_texts(args)), FORGE_CLI_READ_ONLY):
            return None
        refusal = forge_gate_refusal(workstream, "pushing or writing to the forge")
        if refusal is None:
            return None
    except Exception as exc:
        refusal = f"the paused-workstream push guard failed closed: {scrub_public(str(exc))}."
    return {"action": "block", "message": (
        f"BLOCKED: {refusal} Commit locally, keep that local commit and do not push. Then report back: complete your "
        "Card with local-only metadata (branch, head_sha), or, when your Card requires a published Change, call "
        'kanban_block with kind "needs_input" and reason "workstream_paused: <branch>@<sha>".')}


def make_pre_tool_call_hook(ctx: Any) -> Callable[..., Optional[dict[str, Any]]]:
    """The ``pre_tool_call`` hook ``register`` binds to ``ctx`` (fast ``None`` for non-gated tools)."""

    def pre_tool_call(tool_name: str = "", args: Any = None, **_: Any) -> Optional[dict[str, Any]]:
        if tool_name in PAUSE_GUARDED_TOOLS:
            push = paused_push_directive(args)
            if push is not None:
                return push
        if tool_name in POLICY_GATED_TOOLS or tool_name == RECORD_RETRY_DECISION:
            return _owner_gate(ctx, tool_name, args)
        drift = role_drift_gate(tool_name)
        if drift is not None:
            return drift
        handoff = handoff_directive(tool_name, args)
        if handoff is not None:
            return handoff
        if tool_name in COMPLETION_BARRIER_TOOLS:
            return completion_directive(ctx, tool_name, args)
        return None

    return pre_tool_call


def require_policy_clearance(tool_name: str, args: dict[str, Any]) -> Optional[DeliveryDecision]:
    """Handler-side guard, before any ``git`` / ``gh`` call: refuse workers and requests without a route, and under an
    ``ask`` policy consume the one-shot authorization a human approval armed for exactly this decision (missing,
    denied, expired, reused or mismatched authorizations fail closed). Returns the decision the handler must execute;
    ``None`` only for an ``auto`` direct call without one, which then reaches the domain only to be refused."""
    if in_worker_context():
        raise PermissionError(f"{tool_name} is owner-only and refused in the factonio worker profile and Kanban "
                              f"worker runs.{_owner_hint(tool_name)}")
    route, decision, refusal = _resolved(tool_name, args)
    if route is None:
        if refusal is not None and domain_refuses(refusal, tool_name, args, effective_tool_policy):
            return None
        raise PermissionError(f"{tool_name} refused before any write: {refusal}.")
    asks = needs_approval(route.policy)
    if decision is not None and asks:
        decision = _as_approved(decision)
    if decision is None and not asks:
        return None
    if decision is None or (asks and not consume_authorized_escalation(escalation_key(decision))):
        why = "is ask and no matching human approval was granted" if asks else "cannot authorize invalid arguments"
        raise PermissionError(
            f"{tool_name} refused: {route.policy_field} {why} "
            f"for this exact call (repo, target, Workstream, branches, head SHA and every method/title/flag argument; "
            f"approvals are one-shot and expire after {int(ESCALATION_TTL_SECONDS)}s).{_owner_hint(tool_name)}")
    return decision


def _tool_land_change(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    decision = require_policy_clearance("factonio_land_change", args)
    return dispatch_delivery("factonio_land_change", args, decision, _domain_trail_kwargs(args))


_LAND_CHANGE_TOOL = ToolSpec(
    name="factonio_land_change",
    description=LAND_CHANGE_DESCRIPTION,
    parameters=LAND_CHANGE_PARAMETERS,
    handler=_tool_land_change,
)


def _tool_publish_change(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    if "body_file" in args:
        raise ValueError("factonio_publish_change refused: body_file is not accepted; pass the body inline as body")
    decision = require_policy_clearance("factonio_publish_change", args)
    return dispatch_delivery("factonio_publish_change", args, decision, _domain_trail_kwargs(args))


_PUBLISH_CHANGE_TOOL = ToolSpec(
    name="factonio_publish_change",
    description=PUBLISH_CHANGE_DESCRIPTION,
    parameters=PUBLISH_CHANGE_PARAMETERS,
    handler=_tool_publish_change,
)


def _harness_init(repo: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..harness import bootstrap_verify_harness

    if args.get("prove") and args.get("dry_run"):
        raise ValueError("action=init refuses prove=true with dry_run=true (nothing was written or run): the proof "
                         "runs the approved hooks in the checkout; preview with dry_run=true alone")
    if args.get("prove") and (args.get("hooks") is not None or args.get("sensitivity_probes") is not None):
        raise ValueError("action=init refuses prove=true with model-supplied hooks or sensitivity_probes (nothing "
                         "was written or run): write the harness without prove, have the owner review and run "
                         "`hermes factonio harness approve <repo>`, then prove it with `hermes factonio harness init "
                         "<repo> --force --prove`.")
    ctx_args = _trail_context(args)
    return bootstrap_verify_harness(
        repo,
        force=bool(args.get("force", False)),
        hooks=args.get("hooks"),
        dry_run=bool(args.get("dry_run", False)),
        workstream=ctx_args["workstream"] or None,
        card_id=ctx_args["card_id"] or None,
        prove=bool(args.get("prove", False)),
        sensitivity_probes=args.get("sensitivity_probes"),
    )


def _harness_check(repo: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..harness import check_harness

    if "run_cqs" in args:
        raise ValueError("run_cqs was renamed to run_read_only_probes; pass run_read_only_probes instead")
    return check_harness(
        repo,
        run_doctor=bool(args.get("run_doctor", False)),
        run_hooks=bool(args.get("run_hooks", False)),
        base_ref=args.get("base_ref") or None,
        run_read_only_probes=bool(args.get("run_read_only_probes", False)),
        parallel_hooks=bool(args.get("parallel_hooks", False)),
    )


def _harness_verify_trace(repo: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..harness import DEFAULT_HOOK_TIMEOUT, verify_formal_trace

    if not args.get("config_path") or not args.get("trace_path"):
        raise ValueError("action=verify-trace requires config_path and trace_path")
    return verify_formal_trace(repo, config_path=str(args["config_path"]), trace_path=str(args["trace_path"]),
                               spec_path=args.get("spec_path") or None,
                               timeout=args.get("timeout", DEFAULT_HOOK_TIMEOUT))


def _harness_run_mechanical_checks(repo: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..harness import DEFAULT_HOOK_TIMEOUT, run_mechanical_checks

    return run_mechanical_checks(repo, holdout_dir=args.get("holdout_dir"), base_ref=args.get("base_ref") or None,
                                timeout=args.get("timeout", DEFAULT_HOOK_TIMEOUT), **_unit_arg(args))


def _unit_arg(args: dict[str, Any]) -> dict[str, Any]:
    """A present ``unit`` key is forwarded raw (an explicit ``null`` is refused), so the domain fails closed on it."""
    if "unit" in args and args["unit"] is None:
        raise ValueError("unit must be a Unit slug string when given; omit it to run every scenario")
    return present(args, "unit")


def _harness_show(repo: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..harness import show_harness

    return show_harness(repo)


def _harness_audit(repo: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..harness import audit_harness

    return audit_harness(repo, base_ref=args.get("base_ref") or None, **_domain_trail_kwargs(args))


def _harness_migrate(repo: str, args: dict[str, Any]) -> dict[str, Any]:
    from ..harness import migrate_harness

    dry_run = args.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run must be a boolean")
    if not dry_run and in_worker_context():
        raise PermissionError("action=migrate writes the owner's .factonio/ harness and is refused in the factonio "
                              "worker profile and Kanban worker runs (nothing was written): preview it with "
                              "dry_run=true or `hermes factonio harness migrate <repo> --dry-run --json`, then the "
                              "owner runs `hermes factonio harness migrate <repo>` and "
                              "`hermes factonio harness approve <repo>`.")
    ctx_args = _trail_context(args)
    return migrate_harness(repo, dry_run=dry_run, workstream=ctx_args["workstream"] or None,
                           card_id=ctx_args["card_id"] or None)


_HARNESS_ACTIONS: dict[str, Callable[[str, dict[str, Any]], dict[str, Any]]] = {
    "init": _harness_init,
    "check": _harness_check,
    "show": _harness_show,
    "audit": _harness_audit,
    "verify-trace": _harness_verify_trace,
    "run-mechanical-checks": _harness_run_mechanical_checks,
    "migrate": _harness_migrate,
}


_OWNER_CLI_ONLY_ACTIONS = ("prove-red", "prove-sensitivity")


def _tool_bootstrap_verify(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    action = str(args.get("action") or "init").strip().lower()
    repo = str(args["repo"])
    if action in _OWNER_CLI_ONLY_ACTIONS:
        raise ValueError(f"action={action} is not available to agents (it runs arbitrary shell commands): run "
                         f"`hermes factonio harness {action} <repo> ...` from the terminal instead.")
    run = _HARNESS_ACTIONS.get(action)
    if run is None:
        raise ValueError(f"action must be one of {', '.join(_HARNESS_ACTIONS)}; got {action!r}")
    if action not in ("init", "migrate") and args.get("dry_run") not in (None, False):
        raise ValueError(f"action={action} has no dry run (nothing was run or written); dry_run applies only to "
                         "action=init and action=migrate")
    return {"action": action, **run(repo, args)}


_BOOTSTRAP_VERIFY_TOOL = ToolSpec(
    name="factonio_bootstrap_verify",
    description=BOOTSTRAP_VERIFY_DESCRIPTION,
    parameters=BOOTSTRAP_VERIFY_PARAMETERS,
    handler=_tool_bootstrap_verify,
)


def _tool_restack(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..repos import rebase_change, restack_pr, restack_stack

    if "rebase_only" in args:
        if in_worker_context():
            raise PermissionError("rebase_only is an orchestrator action and refused in Kanban worker runs")
        return rebase_change(args, actor=runtime_actor(kwargs.get("plugin_ctx")))
    trail = _trail_context(args)
    common = {
        "new_base": args.get("new_base") or None,
        "old_base_sha": args.get("old_base_sha") or None,
        "verified_head_sha": args.get("verified_head_sha") or None,
        "push": bool(args.get("push", True)),
        "retarget": bool(args.get("retarget", True)),
        "dry_run": bool(args.get("dry_run", False)),
        "workstream": trail["workstream"],
        "card_id": trail["card_id"],
        "actor": trail["actor"],
    }
    if args.get("change_id") is not None:
        change_id = strict_int(args.get("change_id"), "change_id")
        return restack_pr(str(args["repo"]), int(change_id or 0), parent_pr=args.get("parent_change_id"), **common)
    return restack_stack(
        str(args["repo"]),
        parent_pr=args.get("parent_change_id"),
        from_branch=args.get("from_branch") or None,
        **common,
    )


_RESTACK_CHANGE_TOOL = ToolSpec(
    name="factonio_restack_change",
    description=RESTACK_CHANGE_DESCRIPTION,
    parameters=RESTACK_CHANGE_PARAMETERS,
    handler=_tool_restack,
)


def _ask_owner(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..orchestrator.decisions import ask_owner

    if in_worker_context(kwargs.get("plugin_ctx")) is not False:
        raise ValueError("A worker cannot ask on behalf of the orchestrator.")
    return ask_owner(args, kwargs.get("session_id"))


_ASK_OWNER = ToolSpec(
    name="factonio_ask_owner",
    description="Ask the owner to choose in the Inbox. Give question, why, options, recommended option id and "
                "optionally what this blocks. Or give just the Workstream and status (question id) to read the "
                "recorded answer, or withdraw (question id) and why to take it back. Chat never answers it.",
    parameters={"type": "object", "required": ["workstream"], "additionalProperties": False, "properties": {
        **{k: {"type": "string"} for k in ("workstream", "question", "why", "recommended", "blocks", "status", "withdraw")},
        "options": {"type": "array", "minItems": 2, "items": {
            "type": "object", "required": ["id", "label", "consequence"], "additionalProperties": False,
            "properties": {k: {"type": "string"} for k in ("id", "label", "consequence")}}}}},
    handler=_ask_owner,
)


def _tool_log_decision(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..metrics import capture_metrics_snapshot
    from ..orchestrator.design_decision import design_choice, record_design_decision
    if "actor" in args:
        raise ValueError("actor is derived from the runtime context ('worker' or 'orchestrator') and must not be "
                         "supplied")
    if problems := text_problems(LOG_DECISION_PARAMETERS, args):
        refuse_reserved(args)
        refuse_problems(problems)
    evidence = args.get("evidence")
    if isinstance(evidence, str) and evidence.strip():
        evidence = json.loads(evidence)
    decision, context = args["decision"], _trail_context(args, kwargs.get("plugin_ctx"))
    fields: dict[str, Any] = {"repo_slug": args.get("repo"), "phase": args.get("phase"), "why": args["why"],
                              "evidence": evidence, "result": args.get("result"),
                              "supersedes_id": args.get("supersedes_id"), "reject_reserved": True}
    choice = design_choice(decision, phase=fields["phase"], workstream=context["workstream"],
                           card_id=context["card_id"], supersedes_id=fields["supersedes_id"])
    out: dict[str, Any] = {"ok": True}
    if choice is None:
        row = log_decision(decision, **fields, **context)
    else:  # a Design Card records one decision: echoing a recorded (human) one returns it, writes nothing
        row, status = record_design_decision(decision, choice, **fields, **context)
        out["replayed"] = status != "written"
    out["decision"] = row
    if str(row.get("phase") or "").lower() == "retro":
        snapshot = capture_metrics_snapshot(
            source="retro",
            repo_slug=row.get("repo_slug") or None,
            workstream=row.get("workstream") or None,
            extra={"decision_id": row["id"], "decision": row["decision"]},
        )
        out["metrics_snapshot_id"] = (snapshot or {}).get("id")
    return out


def _tool_record_retry_decision(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    return record_approved_decision(args, consume_authorized_escalation)


_RECORD_RETRY_DECISION_TOOL = ToolSpec(
    name=RECORD_RETRY_DECISION,
    description=RECORD_RETRY_DECISION_DESCRIPTION,
    parameters=RECORD_RETRY_DECISION_PARAMETERS,
    handler=_tool_record_retry_decision,
)


_LOG_DECISION_TOOL = ToolSpec(
    name="factonio_log_decision",
    description=LOG_DECISION_DESCRIPTION,
    parameters=LOG_DECISION_PARAMETERS,
    handler=_tool_log_decision,
)


def _verify_existing_fix(args: dict[str, Any], trail: dict[str, Any], issue_number: Optional[int]) -> dict[str, Any]:
    from ..repos.issues import verify_existing_fix

    pr_number = strict_int(args.get("change_id"), "change_id")
    if pr_number is None or not args.get("head_sha"):
        raise ValueError("verify_existing_fix requires change_id and the Change's exact head_sha")
    raw: Callable[[str], Any] = args.get
    return verify_existing_fix(
        raw("before_runs") if raw("before_runs") is not None else [],
        raw("after_runs") if raw("after_runs") is not None else [],
        pr_number=pr_number,
        head_sha=str(args["head_sha"]),
        required_runs=cast(int, strict_int(args.get("required_runs"), "required_runs", default=2, minimum=2)),
        base_sha=str(args["base_sha"]) if args.get("base_sha") is not None else None,
        repo=args.get("repo") or None,
        issue_number=issue_number,
        **trail,
    )


def _tool_triage_issues(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..repos.issues import TRIAGE_ACTIONS, triage_repo_issues

    action = str(args.get("action") or "triage")
    if action not in TRIAGE_ACTIONS:
        raise ValueError(f"action must be one of {', '.join(TRIAGE_ACTIONS)}")
    trail = _trail_context(args)
    issue_number = strict_int(args.get("issue_number"), "issue_number")
    if action == "verify_existing_fix":
        return _verify_existing_fix(args, trail, issue_number)
    if not args.get("repo"):
        raise ValueError("triage requires repo")
    return triage_repo_issues(
        str(args["repo"]),
        issue_number=issue_number,
        labels=args.get("labels") or None,
        require_opt_in_label=args.get("require_opt_in_label") or None,
        allowed_authors=args.get("allowed_authors") or None,
        allowed_labels=args.get("allowed_labels") or None,
        limit=cast(int, strict_int(args.get("limit"), "limit", default=30)),
        **trail,
    )


_TRIAGE_ISSUES_TOOL = ToolSpec(
    name="factonio_triage_issues",
    description=TRIAGE_ISSUES_DESCRIPTION,
    parameters=TRIAGE_ISSUES_PARAMETERS,
    handler=_tool_triage_issues,
)


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ADD_REPO_TOOL,
    UPDATE_REPO_TOOL,
    START_TOOL,
    SPAWN_DESIGN_TOOL,
    _SPAWN_BUILD_TOOL,
    _SPAWN_MERGE_ONLY_BUILD_TOOL,
    SPAWN_VERIFY_TOOL,
    RERUN_SPECIALIST_TOOL,
    EVALUATE_PANEL_TOOL,
    SPAWN_ARENA_TOOL,
    EVALUATE_ARENA_TOOL,
    STATUS_TOOL,
    MARK_DONE_TOOL,
    _CHANGE_GATE_TOOL,
    _LAND_CHANGE_TOOL,
    _PUBLISH_CHANGE_TOOL,
    _BOOTSTRAP_VERIFY_TOOL,
    _RESTACK_CHANGE_TOOL,
    _ASK_OWNER,
    _LOG_DECISION_TOOL,
    _RECORD_RETRY_DECISION_TOOL,
    SPAWN_AMENDMENT_TOOL,
    _TRIAGE_ISSUES_TOOL,
    REQUEST_INTERVENTION_TOOL,
)


def _json_tool_handler(spec: ToolSpec, ctx: Any = None) -> Callable[..., str]:
    """Shared wrapper: every tool returns its payload as JSON, or ``{"ok": false, "error": ...}`` on any exception.
    A registering `PluginContext` ``ctx`` reaches the tool as ``plugin_ctx`` (runtime actor attribution)."""

    def handler(args: dict[str, Any], **kwargs: Any) -> str:
        if ctx is not None:
            kwargs["plugin_ctx"] = ctx
        try:
            if "tenant" in args:  # retired spelling: fail closed before any side effect, even with `workstream`
                raise ValueError("tenant is no longer accepted: pass workstream.")
            payload = spec.handler(args, **kwargs)
        except Exception as exc:
            return json_err(exc)
        return json_ok(payload)

    handler.__name__ = f"handle_{spec.name}"
    return handler


# The only tools a worker profile / Kanban worker session sees: read-only Change inspection, Decision Trail notes and
# the run-bound owner request.
WORKER_SAFE_TOOLS: frozenset[str] = frozenset({"factonio_change_gate", "factonio_log_decision",
                                               "factonio_request_intervention"})


def register_tools(ctx: Any) -> None:
    """Register Factonio's agent tools on `PluginContext`: every `TOOL_SPECS` entry, or only `WORKER_SAFE_TOOLS`
    inside the worker profile or a Kanban worker run."""
    worker = is_worker_profile(ctx)
    for spec in TOOL_SPECS:
        if worker and spec.name not in WORKER_SAFE_TOOLS:
            continue
        ctx.register_tool(name=spec.name, toolset=PLUGIN_ID, schema=spec.schema(), handler=_json_tool_handler(spec, ctx))


# Pre-split private names, still importable from this module.
_tool_status = tool_status
_SPAWN_VERIFY_TOOL = SPAWN_VERIFY_TOOL
_tool_spawn_verify = tool_spawn_verify
_approval_message = approval_message
