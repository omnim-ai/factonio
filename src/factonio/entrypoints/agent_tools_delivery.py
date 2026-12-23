"""Resolve one gated Change call to its `verification.delivery_target` decision, once and the same way for the
``pre_tool_call`` hook and the handler, and the read-only merge restriction of an inspected Change."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Mapping, NamedTuple, Optional

from .agent_tools_policy import OPERATION, delivery_decision, needs_approval, registered_entry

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
    """An ``auto`` direct call whose Repository or binding is unproven goes on to the domain, which re-reads both before
    any write and refuses with its own structured result; a call naming a target never does."""
    return (refusal.check in _UNPROVEN and not _names_target(args)
            and not needs_approval(policy_of(tool, args.get("repo"))))


def inspected_restriction(args: Mapping[str, Any], workstream: Any, policy_of: PolicyOf) -> dict[str, Any]:
    """The ``merge_restriction`` of a Merge Gate read, plus ``unavailable`` when its route cannot be inspected yet.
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
        out["unavailable"] = (f"the Merge Gate with target={route.target} is not available yet for a Workstream with "
                              "an integration branch")
    return out
