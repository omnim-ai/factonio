"""Resolve one gated Change call to its `verification.delivery_target` decision, once and the same way for the
``pre_tool_call`` hook and the handler, run a cleared one, and the read-only merge restriction of an inspected
Change."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Mapping, NamedTuple, Optional

from ..foundation.vocabulary import FORGE_IDS
from .agent_tools_common import flag_problems, refuse_problems, text_problems
from .agent_tools_policy import (
    EscalationKey, MERGE_FLAGS, OPERATION, consent_kwargs, delivery_decision, escalation_key, needs_approval,
    registered_entry, strict_flag, undecided_consent,
)
from .agent_tools_schemas import CHANGE_GATE_PARAMETERS, GATE_CHANGE_ID, GATE_STACK

if TYPE_CHECKING:
    from ..verification.delivery_target import DeliveryDecision, DeliveryRefused, DeliveryRoute

PolicyOf = Callable[[str, Any], str]  # ``(tool name, repo)`` -> the effective policy


class ResolvedCall(NamedTuple):
    """``route`` without a ``refusal``; ``decision`` binds the exact terms (``None``: an argument is invalid)."""

    route: Optional[DeliveryRoute] = None
    decision: Optional[DeliveryDecision] = None
    refusal: Optional[DeliveryRefused] = None


def _resolve(operation: str, tool: str, args: Mapping[str, Any], workstream: Any, policy_of: PolicyOf) -> ResolvedCall:
    from ..repos import resolve_delivery_route
    from ..verification.delivery_target import DeliveryRefused

    entry = registered_entry(args.get("repo"))
    if entry is None:
        return ResolvedCall(refusal=DeliveryRefused("repo", "repo is not registered"))
    try:
        route = resolve_delivery_route(entry, operation, args, workstream=workstream,
                                       policy=policy_of(tool, args["repo"]))
    except DeliveryRefused as exc:
        return ResolvedCall(refusal=exc)
    decision = None if operation == "inspect" else delivery_decision(entry, args, route, workstream)
    return ResolvedCall(route, decision)


def resolve_call(tool: str, args: Mapping[str, Any], workstream: Any, policy_of: PolicyOf) -> ResolvedCall:
    return _resolve(OPERATION[tool], tool, args, workstream, policy_of)


def domain_refuses(refusal: DeliveryRefused, tool: str, args: Mapping[str, Any], policy_of: PolicyOf) -> bool:
    """An unregistered Repository under auto reaches the domain for a recorded refusal, never consent."""
    return refusal.check == "repo" and not needs_approval(policy_of(tool, args.get("repo")))


def promptable(decision: DeliveryDecision) -> DeliveryDecision:
    """``decision`` with every term an approval must name; a numbered Change's branches are read from its forge."""
    from ..repos import bind_live_branches

    # A registration that vanished meanwhile raises, which blocks the call: never a prompt without its branches.
    return bind_live_branches(registered_entry(decision.route.slug) or {}, decision) if decision.needs_branches \
        else decision


def approved_landing(decision: DeliveryDecision, key: EscalationKey) -> Optional[DeliveryDecision]:
    """Use exactly the approved branches. The domain compares them with the live Change."""
    named: dict[str, Any] = dict(part for part in key if isinstance(part, tuple))
    pins = {name: named.get(name) for name in ("source_repo", "source_branch", "base_branch")}
    bound = decision.landing(**pins)
    if bound.needs_branches:
        return None
    return bound if escalation_key(bound) == key else None


def _land(repo: Any, call: Mapping[str, Any], route: Optional[DeliveryRoute], facts: dict[str, Any]) -> dict[str, Any]:
    from ..repos import land_change

    flags: dict[str, Any] = {name: strict_flag(call, name, default) for name, default in MERGE_FLAGS}
    change_id = call.get("change_id")
    if isinstance(change_id, bool):
        raise ValueError("change_id must be a change number or local branch name, not a boolean")
    if change_id is None:
        raise ValueError("change_id is required")
    return land_change(str(repo), change_id, expected_head_sha=call.get("expected_head_sha"), method=call.get("method"),
                       expected_base_branch=route.base_branch if route is not None else None,
                       expected_source_branch=route.source_branch if route is not None else None,
                       **flags, **facts)


def _publish(repo: Any, call: Mapping[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
    from ..repos import publish_pr

    raw: Callable[[str], Any] = call.get
    return publish_pr(repo, raw("branch"), expected_head_sha=raw("expected_head_sha"), title=raw("title"),
                      body=raw("body"), base_branch=raw("base_branch"), draft=call.get("draft", False),
                      remote=call.get("remote", "origin"), agent=True, **facts)


def dispatch_delivery(tool: str, args: Mapping[str, Any], decision: Optional[DeliveryDecision],
                      trail: Mapping[str, Any]) -> dict[str, Any]:
    """Run one cleared call. A decided call runs only the decision's terms, whatever the registration says by now, and
    only while its remote still pushes where the decision says. An
    undecided one reaches the domain without consent, only for its structured refusal."""
    from ..repos import require_push_target

    route = decision.route if decision is not None else None
    if decision is None or route is None:
        repo, call, consent = args.get("repo"), dict(args), undecided_consent(tool)
    else:
        require_push_target(route)
        repo, call, consent = route.slug, {**args, **dict(decision.terms)}, consent_kwargs(decision)
    facts = {**trail, **consent}
    return _land(repo, call, route, facts) if OPERATION[tool] == "land" else _publish(repo, call, facts)


def _accepts(validate: Callable[..., Any], value: Any, **options: Any) -> bool:
    try:
        validate(value, **options)
    except (ValueError, OverflowError):
        return False
    return True


def change_problems(args: Mapping[str, Any], *, any_forge: bool = False) -> list[str]:
    """What is wrong with a given ``change_id``, as the forge of the call's Repository judges it; with ``any_forge``, only
    what no forge accepts."""
    from ..foundation.registries import resolve_repo_forge_id
    from ..foundation.validators import validate_change_id

    forges = FORGE_IDS if any_forge else (resolve_repo_forge_id(registered_entry(args.get("repo")) or {}),)
    valid = any(_accepts(validate_change_id, args["change_id"], forge=forge) for forge in forges)
    return [] if valid else [f"change_id must be {GATE_CHANGE_ID}"]


def _direct_selector(args: Mapping[str, Any], *, proven: bool) -> list[str]:
    """What is wrong with the selector of a direct gate read: a nonempty stack wins over ``change_id``. Until the route is
    ``proven`` the forge is not known either: only an id no forge accepts is wrong."""
    from ..repos.gate_stack import validate_stack_numbers

    stack = args.get("stack_change_ids")
    if stack:
        valid = isinstance(stack, list) and _accepts(validate_stack_numbers, stack)
        return [] if valid else [f"stack_change_ids must be {GATE_STACK}"]
    if args.get("change_id") is not None:
        return change_problems(args, any_forge=not proven)
    takes = {"change_id": GATE_CHANGE_ID, "stack_change_ids": GATE_STACK}
    if takes.keys() & args.keys():
        return [*(f"{name} must be {what}" for name, what in takes.items() if name in args),
                *(f"or pass {name}, {what}" for name, what in takes.items() if name not in args)]
    detail = f": change_id is {GATE_CHANGE_ID}; stack_change_ids is {GATE_STACK}" if proven else ""
    return [f"pass change_id or stack_change_ids{detail}"]


def gate_request(args: Mapping[str, Any], workstream: Any, policy_of: PolicyOf) -> dict[str, Any]:
    """Validate the selector before contacting the forge. A gate read never grants consent."""
    from ..verification.delivery_target import merge_restriction

    unnamed, flags = text_problems(CHANGE_GATE_PARAMETERS, args), flag_problems(args, "fetch")
    if unnamed:
        refuse_problems([*unnamed, *_direct_selector(args, proven=False), *flags])
    route, _, refusal = _resolve("inspect", "factonio_land_change", args, workstream, policy_of)
    if refusal is not None and refusal.check != "repo":
        raise refusal
    if route or flags or args.get("stack_change_ids") or args.get("change_id") is None:
        refuse_problems([*_direct_selector(args, proven=route is not None), *flags])
    if route is None:
        return {"merge_restriction": {"policy_field": "merge_policy", "policy": "ask",
                                      "approval_required": True, "authorized": False}}
    return {"merge_restriction": merge_restriction(route)}
