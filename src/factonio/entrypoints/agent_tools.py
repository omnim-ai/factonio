"""Agent-callable tools registered by Factonio, as a declarative `ToolSpec` registry."""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Callable, Iterator, Optional, cast

from ..config.config import (
    PLUGIN_ID,
    in_worker_context,
    is_worker_profile,
    resolve_merge_policy,
    resolve_publish_policy,
)
from ..foundation.store_kanban import forge_gate_refusal, resolve_env_workstream
from ..foundation.vocabulary import contains_holdout_reference, WITHHELD_BARRIER
from ..trail.readers import local_reply
from ..projections.interventions import parse_run_id
from .agent_tools_common import (
    flag_problems, json_err, json_ok, passthrough, present, refuse_problems, strict_int, text_problems,
    slug_problems, ToolSpec,
)
from .agent_tools_delivery import (
    change_problems, dispatch_delivery, domain_refuses, gate_request,
    resolve_call, ResolvedCall,
)
from .agent_tools_intervention import handoff_directive, note_drift_refusal, REQUEST_INTERVENTION_TOOL
from .agent_tools_retry import (
    assessment_handoff_directive, SPAWN_AMENDMENT_TOOL,
)
from .agent_tools_verify_handoff import verify_handoff_gate
from .agent_tools_common import completion_metadata
from .agent_tools_policy import (
    completion_barrier_block_message, COMPLETION_BARRIER_TOOLS, COMPLETION_SUMMARY_FIELDS,
    needs_approval, OWNER_SURFACE, POLICY_GATED_TOOLS, registered_entry, strict_flag,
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
    from ..orchestrator import decisions
    from ..orchestrator.merge_only import limit_facts, spawn_merge_only

    result = spawn_merge_only(args, session_id=kwargs.get("session_id"))
    if row := result.pop("pending", None):
        asked = decisions.ask(row["workstream"], "merge_only", limit_facts(row), row["evidence"].get("session") or None)
        result.update(request_id=asked["question_id"], directive=asked.get("directive"))
    return result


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


def _resolved(tool_name: str, args: dict[str, Any]) -> ResolvedCall:
    return resolve_call(tool_name, args, _trail_context(args)["workstream"], effective_tool_policy)


def _owner_hint(tool_name: str) -> str:
    return f" The owner runs {OWNER_SURFACE[tool_name]}."


def _blocked(tool_name: str, reason: str) -> dict[str, Any]:
    return {"action": "block", "message": f"BLOCKED: {tool_name} {reason}.{_owner_hint(tool_name)}"}


def policy_gate_directive(ctx: Any, tool_name: str, args: Any) -> Optional[dict[str, Any]]:
    """Block invalid proposals. Only a recorded owner answer can authorize them."""
    if tool_name not in POLICY_GATED_TOOLS:
        return None
    if is_worker_profile(ctx):
        return _blocked(tool_name, "is owner-only and refused in the factonio worker profile and Kanban worker runs")
    route, decision, refusal = _resolved(tool_name, args if isinstance(args, dict) else {})
    if route is None:
        return {"action": "block", "message": f"BLOCKED: {tool_name} refused before any write: {refusal}."}
    if decision is None and needs_approval(route.policy):
        return _blocked(tool_name, f"under {route.policy_field}: ask needs a full expected_head_sha and valid terms")
    return None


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


# Hermes isolates hook contexts. Pair its successful completion with this exact Card run.
_plan_notices: dict[tuple[str, int], str] = {}


def plan_handoff_result(tool_name: str, result: str, **_: Any) -> str | None:
    """Hermes owns kanban_complete. Add the notice to its successful reply, not the Card."""
    if tool_name != "kanban_complete" or not _plan_notices:
        return None
    try:
        reply = json.loads(result)
    except (TypeError, ValueError):
        return None
    if not isinstance(reply, dict) or not reply.get("ok"):
        return None
    card, run = reply.get("task_id"), reply.get("run_id")
    if not isinstance(card, str) or not isinstance(run, int):
        return None
    notice = _plan_notices.pop((card, run), None)
    if not notice:
        return None
    reply["message"] = f"{reply.get('message', '')} {notice}".strip()
    return json.dumps(reply)


def define_handoff_directive(args: Any = None) -> Optional[dict[str, Any]]:
    """Block a Define handoff until its checks pass and its plan is recorded."""
    from ..orchestrator import define_guardrails

    card_id = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    if not card_id:
        return None
    card = define_guardrails.load_define_card(card_id)
    if card is None or not card.factory:
        return None
    state = define_guardrails.read_handoff_state(card)
    failures = define_guardrails.define_handoff_failures(card, state)
    if failures:
        return {"action": "block", "message": define_guardrails.handoff_message(failures)}
    if card.mode == define_guardrails.INVESTIGATE_MODE:
        from ..orchestrator.plan_submission import record_report
        record_report(card, completion_metadata(args))
        return None
    if card.arena == "candidate":
        return None
    return _submit_define(card, state, args)


def _submit_define(card: define_guardrails.DefineCard, state: Any, args: Any) -> Optional[dict[str, Any]]:
    from ..foundation.vocabulary import StateUnknown
    from ..orchestrator.plan_submission import plan_notice, record_plan

    supplied = args.get("metadata") if isinstance(args, dict) else None
    metadata = {} if supplied is None else completion_metadata(args)
    if not isinstance(metadata, dict):
        return {"action": "block", "message": "BLOCKED: kanban_complete metadata must be a JSON object."}
    try:
        notice = plan_notice(state.text)
        run = record_plan(card, state, parse_run_id(os.environ.get("HERMES_KANBAN_RUN_ID")))
        if notice:
            _plan_notices[card.card_id, run] = notice
        else:
            _plan_notices.pop((card.card_id, run), None)
    except StateUnknown:
        reason = "The Workstream record is unavailable. Try again when it can be read and written."
    except ValueError as exc:
        reason = str(exc)
    except OSError:
        reason = "The plan documents could not be kept. Check the run directory and available space."
    except Exception:
        logger.exception("Unexpected failure recording the plan for %s", card.card_id)
        reason = "An unexpected error occurred. Ask the operator to check the log."
    else:
        return None
    return {"action": "block", "message": f"The plan could not be recorded. {reason}"}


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
        from ..trail import log_decision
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


def _gate_error(exc: Exception) -> str:
    try:
        stream = resolve_env_workstream()
    except Exception:
        return WITHHELD_BARRIER
    return str(local_reply(str(exc), stream or None))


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
            f"BLOCKED: role_drift guard failed closed: {_gate_error(exc)}. Call kanban_block with kind "
            '"needs_input" and reason "role_drift: guard failed closed".')}
    if out is not None:
        note_drift_refusal(card_id)
    return out


def _owner_gate(ctx: Any, tool_name: str, args: Any) -> Optional[dict[str, Any]]:
    """The approval gate of an owner-consent tool; any exception blocks."""
    try:
        return policy_gate_directive(ctx, tool_name, args)
    except Exception as exc:
        return {"action": "block", "message": f"BLOCKED: {tool_name} policy gate failed closed: {exc}"}


def completion_directive(ctx: Any, tool_name: str, args: Any) -> Optional[dict[str, Any]]:
    """The ``kanban_complete`` gates in order (barrier, Define, assessment and Verify handoff); each fails closed."""
    # Hermes scopes completion to the worker's own Card. Reject a different target
    # before any handoff can be recorded against the worker's actual assignment.
    current = (os.environ.get("HERMES_KANBAN_TASK") or "").strip()
    if current and isinstance(args, dict) and str(args.get("task_id") or "").strip() not in ("", current):
        return {"action": "block", "message": f"This worker is scoped to task {current}."}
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
                f"BLOCKED: {tool_name} {label} gate failed closed: {_gate_error(exc)}")}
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
        refusal = f"the paused-workstream push guard failed closed: {_gate_error(exc)}."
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
        if tool_name in POLICY_GATED_TOOLS:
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
    """Validate the delivery route independently of the pre-call hook."""
    if in_worker_context():
        raise PermissionError(f"{tool_name} is owner-only and refused in the factonio worker profile and Kanban "
                              f"worker runs.{_owner_hint(tool_name)}")
    route, decision, refusal = _resolved(tool_name, args)
    if route is None:
        if refusal is not None and domain_refuses(refusal, tool_name, args, effective_tool_policy):
            return None
        raise PermissionError(f"{tool_name} refused before any write: {refusal}.")
    if decision is None and needs_approval(route.policy):
        raise PermissionError(f"{tool_name} refused: give the exact commit and valid terms for {route.policy_field}: ask.")
    return decision


def _tool_land_change(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    decision = require_policy_clearance("factonio_land_change", args)
    facts = dict(_domain_trail_kwargs(args), session=kwargs.get("session_id"), agent=decision is not None)
    return dispatch_delivery("factonio_land_change", args, decision, facts)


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
    facts = dict(_domain_trail_kwargs(args), session=kwargs.get("session_id"), agent=decision is not None)
    return dispatch_delivery("factonio_publish_change", args, decision, facts)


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


ASK_OWNER_TOOL = ToolSpec(
    name="factonio_ask_owner",
    description="Ask the owner. Put the returned directive on its own line in chat. Give question, why, options, "
                "recommended option id and optionally what this blocks. Or give just the Workstream and status (question id) to read the "
                "recorded answer, or withdraw (question id) and why to take it back. Chat never answers it.",
    parameters={"type": "object", "required": ["workstream"], "additionalProperties": False, "properties": {
        **{k: {"type": "string"} for k in ("workstream", "question", "why", "recommended", "blocks", "status", "withdraw")},
        "options": {"type": "array", "minItems": 2, "items": {
            "type": "object", "required": ["id", "label", "consequence"], "additionalProperties": False,
            "properties": {k: {"type": "string"} for k in ("id", "label", "consequence")}}}}},
    handler=_ask_owner,
)


def _refuse_reserved(args: Mapping[str, Any]) -> None:
    """Refuse a note that takes or supersedes a reserved system decision, however incomplete it is: such a call must not
    read as one that only lacks a reason."""
    from ..trail import get_decision, validate_user_decision

    if isinstance(args.get("decision"), str) and args["decision"].strip():
        try:
            validate_user_decision(args["decision"])
        except ValueError:  # its message repeats the submitted label
            raise ValueError("decision is reserved for Factonio's own system transitions") from None
    old = args.get("supersedes_id")
    row = get_decision(old.strip()) if isinstance(old, str) and old.strip() else None
    if not row:
        return
    try:
        validate_user_decision(row["decision"])
    except ValueError:
        raise ValueError("supersedes_id references a reserved system decision and cannot be superseded") from None


def _tool_log_decision(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    from ..orchestrator.decisions import refuse_owner_decision
    if "actor" in args:
        raise ValueError("actor is derived from the runtime context ('worker' or 'orchestrator') and must not be "
                         "supplied")
    if problems := text_problems(LOG_DECISION_PARAMETERS, args):
        _refuse_reserved(args)
        refuse_problems(problems)
    evidence = args.get("evidence")
    if isinstance(evidence, str) and evidence.strip():
        evidence = json.loads(evidence)
    decision, context = args["decision"], _trail_context(args, kwargs.get("plugin_ctx"))
    fields: dict[str, Any] = {"repo_slug": args.get("repo"), "phase": args.get("phase"), "why": args["why"],
                              "evidence": evidence, "result": args.get("result"),
                              "supersedes_id": args.get("supersedes_id"), "reject_reserved": True}
    refuse_owner_decision(decision)
    if stream := context["workstream"]:
        from ..foundation.store_kanban import require_known_state, resolve_kanban_db_path
        if resolve_kanban_db_path(None).exists():
            require_known_state(stream)
    from ..trail import log_decision
    return {"ok": True, "decision": log_decision(decision, idempotency_key=args.get("idempotency_key"), **fields, **context)}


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
    ASK_OWNER_TOOL,
    _LOG_DECISION_TOOL,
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
        workstream = args.get("workstream") if isinstance(args, dict) else None
        try:
            if "tenant" in args:  # retired spelling: fail closed before any side effect, even with `workstream`
                raise ValueError("tenant is no longer accepted: pass workstream.")
            from ..ledger.store import require_switched
            require_switched()
            payload = spec.handler(args, **kwargs)
        except Exception as exc:
            from ..foundation.vocabulary import StateUnknown
            if isinstance(exc, StateUnknown) and exc.workstream is None and isinstance(workstream, str):
                exc.workstream = workstream
            return json_err(exc, workstream=workstream if isinstance(workstream, str) and workstream else resolve_env_workstream())
        stream = workstream or payload.get("workstream") or resolve_env_workstream()
        return json_ok(payload, workstream=stream)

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
