"""Resolve one gated Change call to its `verification.delivery_target` decision, once and the same way for the
``pre_tool_call`` hook and the handler, run a cleared one, and the read-only merge restriction of an inspected
Change."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Mapping, NamedTuple, Optional

from .agent_tools_policy import (
    EscalationKey, MERGE_FLAGS, OPERATION, consent_kwargs, delivery_decision, escalation_key, needs_approval,
    registered_entry, strict_flag, undecided_consent,
)

if TYPE_CHECKING:
    from ..verification.delivery_target import DeliveryDecision, DeliveryRefused, DeliveryRoute

PolicyOf = Callable[[str, Any], str]  # ``(tool name, repo)`` -> the effective upstream policy
_UNPROVEN = frozenset({"repo", "state_unknown"})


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
                                       upstream_policy=policy_of(tool, args["repo"]))
    except DeliveryRefused as exc:
        return ResolvedCall(refusal=exc)
    decision = None if operation == "inspect" else delivery_decision(entry, args, route, workstream)
    return ResolvedCall(route, decision)


def resolve_call(tool: str, args: Mapping[str, Any], workstream: Any, policy_of: PolicyOf) -> ResolvedCall:
    return _resolve(OPERATION[tool], tool, args, workstream, policy_of)


def _names_target(args: Mapping[str, Any]) -> bool:
    return "target" in args or "from_integration" in args


def domain_refuses(refusal: DeliveryRefused, tool: str, args: Mapping[str, Any], policy_of: PolicyOf) -> bool:
    """An ``auto`` direct call whose Repository or binding is unproven goes on to the domain only for its structured,
    recorded refusal (`undecided_consent`); a call naming a target never does."""
    return (refusal.check in _UNPROVEN and not _names_target(args)
            and not needs_approval(policy_of(tool, args.get("repo"))))


def promptable(decision: DeliveryDecision) -> DeliveryDecision:
    """``decision`` with every term an approval must name; a numbered Change's branches are read from its forge."""
    from ..repos import bind_live_branches

    # A registration that vanished meanwhile raises, which blocks the call: never a prompt without its branches.
    return bind_live_branches(registered_entry(decision.route.slug) or {}, decision) if decision.needs_branches \
        else decision


def approved_landing(decision: DeliveryDecision, key: EscalationKey) -> Optional[DeliveryDecision]:
    """``decision`` bound to the branches the approval ``key`` names and to the current binding of their owners, when
    it approves exactly this landing. The handler never asks the forge which branches are live: ``land_change`` compares
    the approved ones with them."""
    from ..repos.pause_gate import bind_source_owners

    named: dict[str, Any] = dict(part for part in key if isinstance(part, tuple))
    pins = {name: named.get(name) for name in ("source_repo", "source_branch", "base_branch")}
    bound = decision.landing(**pins)
    if bound.needs_branches:
        return None
    bound = bind_source_owners(bound)
    return bound if escalation_key(bound) == key else None


def _approved_binding(route: Optional[DeliveryRoute]) -> Optional[str]:
    """The integration binding revision a consumed approval names (``""``: never bound); ``None`` without an approval."""
    return None if route is None or not needs_approval(route.policy) else route.binding_revision or ""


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
                       approved_binding=_approved_binding(route), **flags, **facts)


def _publish(repo: Any, call: Mapping[str, Any], route: Optional[DeliveryRoute], facts: dict[str, Any]) -> dict[str, Any]:
    from ..repos import publish_pr

    raw: Callable[[str], Any] = call.get
    return publish_pr(repo, raw("branch"), expected_head_sha=raw("expected_head_sha"), title=raw("title"),
                      body=raw("body"), base_branch=raw("base_branch"), draft=call.get("draft", False),
                      remote=call.get("remote", "origin"), approved_binding=_approved_binding(route), **facts)


def dispatch_delivery(tool: str, args: Mapping[str, Any], decision: Optional[DeliveryDecision],
                      trail: Mapping[str, Any]) -> dict[str, Any]:
    """Run one cleared call. A decided call runs only the decision's terms, whatever the registration says by now, and
    only while its remote still pushes where the decision says; a bound Workstream's goes to `deliver_bound`. An
    undecided one reaches the domain without consent, only for its structured refusal."""
    from ..repos import deliver_bound, require_push_target

    route = decision.route if decision is not None else None
    if decision is None or route is None:
        repo, call, consent = args.get("repo"), dict(args), undecided_consent(tool)
    elif route.bound:
        return deliver_bound(decision, card_id=trail["card_id"], actor=trail["actor"])
    else:
        require_push_target(route)
        repo, call, consent = route.slug, {**args, **dict(decision.terms)}, consent_kwargs(decision)
    facts = {**trail, **consent}
    return _land(repo, call, route, facts) if OPERATION[tool] == "land" else _publish(repo, call, route, facts)


def inspected_restriction(args: Mapping[str, Any], workstream: Any, policy_of: PolicyOf) -> dict[str, Any]:
    """The ``merge_restriction`` of a Merge Gate read, plus the ``route`` of a bound Workstream (`bound_gate`).
    Raises the refusal of a request without a route; an omitted target on an unregistered Repository or an unknown
    binding is still inspected, reported under ``ask``."""
    from ..verification.delivery_target import merge_restriction

    route, _, refusal = _resolve("inspect", "factonio_land_change", args, workstream, policy_of)
    if refusal is not None:
        if refusal.check not in _UNPROVEN or _names_target(args):
            raise refusal
        return {"merge_restriction": {"target": "upstream", "policy_field": "merge_policy", "policy": "ask",
                                      "approval_required": True, "authorized": False}}
    assert route is not None  # `_resolve` returns a route or a refusal
    out: dict[str, Any] = {"merge_restriction": merge_restriction(route)}
    if route.bound:
        out["route"] = route
    return out


def bound_gate(found: dict[str, Any], args: Mapping[str, Any], *, card_id: Any, actor: Any) -> Optional[dict[str, Any]]:
    """The Merge Gate of a bound Workstream's Change on its fork, or its refusal while the combined release does not exist;
    ``None`` when ``found`` (`inspected_restriction`) names no such route. Never consent."""
    from ..repos import inspect_bound

    route: Optional[DeliveryRoute] = found.pop("route", None)
    if route is None:
        return None
    if route.stage != "unit":
        return {"ok": False, "refused": True, "ready_to_merge": False, **found, "error": (
            f"the Merge Gate with target={route.target} is not available yet for a Workstream with an integration branch")}
    if args.get("change_id") is None:
        raise ValueError("pass the change_id of one Change on the fork")
    gate = inspect_bound(route, args["change_id"], verified_head_sha=args.get("verified_head_sha") or None, card_id=card_id,
                         actor=actor)
    return {**gate, "workstream": route.workstream, "binding_revision": route.binding_revision, **found}
