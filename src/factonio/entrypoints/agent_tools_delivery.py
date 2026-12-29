"""Resolve one gated Change call to its `verification.delivery_target` decision, once and the same way for the
``pre_tool_call`` hook and the handler, run a cleared one, and the read-only merge restriction of an inspected
Change. And what a specialist reviewer's head check returns (`head_only_for_specialists`)."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Callable, Mapping, NamedTuple, Optional

from ..config.config import is_worker_profile
from ..foundation.store_kanban import read_task_row, resolve_kanban_db_path
from ..foundation.validators import is_full_sha
from ..foundation.vocabulary import DELIVERY_TARGETS, FORGE_IDS, SPECIALIST_PHASE
from ..verification.panel_parts.stamps import parse_json_list
from .agent_tools_common import flag_problems, refuse_problems, text_problems
from .agent_tools_policy import (
    EscalationKey, MERGE_FLAGS, OPERATION, consent_kwargs, delivery_decision, escalation_key, needs_approval,
    registered_entry, strict_flag, undecided_consent,
)
from .agent_tools_schemas import CHANGE_GATE_PARAMETERS, GATE_CHANGE_ID, GATE_STACK, GATE_TARGET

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


def _bound_selector(args: Mapping[str, Any], where: str = "", *, any_forge: bool = False) -> list[str]:
    """What is wrong with the selector of a gate read through an integration branch: one ``change_id``, never a stack."""
    stack = ["omit stack_change_ids: an integration branch takes one change_id"] if args.get("stack_change_ids") else []
    if "change_id" not in args:
        return [*stack, f"pass change_id, the number of one Change{where}, not a stack"]
    return [*stack, *change_problems(args, any_forge=any_forge)]


def _workstream_problems(args: Mapping[str, Any], workstream: Any) -> list[str]:
    """``target=integration`` always needs the Workstream; ``workstream`` is the call's or the worker's own."""
    if args.get("target") != "integration" or (isinstance(workstream, str) and workstream.strip()):
        return []
    return [f"workstream {'must be' if 'workstream' in args else 'required:'} the slug of the Workstream that published the Change"]


def _unrouted_problems(args: Mapping[str, Any], workstream: Any) -> list[str]:
    """What is wrong besides ``repo`` when that is missing or unregistered, so neither the route nor the forge is known."""
    if args.get("target") == "integration":
        return [*_workstream_problems(args, workstream), *_bound_selector(args, any_forge=True)]
    known = "target" not in args or args["target"] in DELIVERY_TARGETS
    return [*([] if known else [f"target must be {GATE_TARGET}"]), *_direct_selector(args, proven=False)]


def _route_problems(refusal: DeliveryRefused, args: Mapping[str, Any], workstream: Any, policy_of: PolicyOf) -> list[str]:
    """What a refused gate read still misses besides, on the route that refusal points to."""
    if refusal.check == "unbound":
        return _direct_selector(args, proven=True)
    if refusal.check != "target" or not _names_target(args):
        target = [] if "target" in args else [f"target is {GATE_TARGET}"]
        return [*_workstream_problems(args, workstream), *target, *_bound_selector(args)]
    # An unusable target is refused before the binding is read: the same call without one shows the route.
    rest = {name: value for name, value in args.items() if name not in ("target", "from_integration")}
    other = _resolve("inspect", "factonio_land_change", rest, workstream, policy_of).refusal
    if other is None:
        return [*(["omit target for direct delivery"] if "target" in args else []), *_direct_selector(args, proven=True)]
    if other.check == "state_unknown":
        return _direct_selector(args, proven=False)
    return [*([] if other.check == "target" else [str(other)]), *_bound_selector(args)]


def gate_request(args: Mapping[str, Any], workstream: Any, policy_of: PolicyOf) -> dict[str, Any]:
    """`inspected_restriction` of one complete gate call. An incomplete one raises everything it misses on its own
    route at once, before any forge call; a refusal that is not about its arguments stays as it is."""
    from ..verification.delivery_target import DeliveryRefused

    unnamed, flags = text_problems(CHANGE_GATE_PARAMETERS, args), flag_problems(args, "fetch")
    if unnamed:
        refuse_problems([*unnamed, *_unrouted_problems(args, workstream), *flags])
    try:
        found = inspected_restriction(args, workstream, policy_of)
    except DeliveryRefused as exc:
        if exc.check == "repo":
            refuse_problems([str(exc), *_unrouted_problems(args, workstream), *flags])
        if exc.check in ("target", "workstream", "stacked", "unbound"):
            refuse_problems([str(exc), *_route_problems(exc, args, workstream, policy_of), *flags])
        raise
    route: Optional[DeliveryRoute] = found.get("route")
    proven = "target_repo" in found["merge_restriction"]
    if not (proven or flags or args.get("stack_change_ids") or args.get("change_id") is None):
        return found  # without a proven route the domain judges a lone id
    selector = _bound_selector(args, f" on {route.target_repo}") if route is not None else _direct_selector(args, proven=proven)
    refuse_problems([*selector, *flags])
    return found


def bound_gate(found: dict[str, Any], args: Mapping[str, Any], *, card_id: Any, actor: Any) -> Optional[dict[str, Any]]:
    """The Merge Gate of a bound Workstream's Change on its fork, or of its combined release upstream;
    ``None`` when ``found`` (`inspected_restriction`) names no such route. Never consent."""
    from ..repos import inspect_bound

    route: Optional[DeliveryRoute] = found.pop("route", None)
    if route is None:
        return None
    if args.get("change_id") is None:
        raise ValueError(f"pass the change_id of one Change on {route.target_repo}")
    gate = inspect_bound(route, args["change_id"], verified_head_sha=args.get("verified_head_sha") or None, card_id=card_id,
                         actor=actor)
    return {**gate, "workstream": route.workstream, "binding_revision": route.binding_revision, **found}


def _sees_only_the_head(plugin_ctx: Any) -> bool:
    """Whether this caller is a specialist reviewer, or a worker whose Card cannot prove that it is not one: no readable
    Card, or none of our skills on it. The Card's stored skills decide, never its title or an argument."""
    if not is_worker_profile(plugin_ctx):
        return False
    try:
        row = read_task_row(resolve_kanban_db_path(), (os.environ.get("HERMES_KANBAN_TASK") or "").strip(), "skills")
        skills = {str(s).lower() for s in parse_json_list(row["skills"])} if row is not None else set()
    except Exception:
        return True
    return f"factonio:{SPECIALIST_PHASE}" in skills or not any(s.startswith("factonio:") for s in skills)


def head_only_for_specialists(gate: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
    """``gate``, the Change gate tool, as each audience gets it: a specialist reviewer sees the live head alone, because
    the full result quotes free text of the Change, such as review threads. That head is an observation, not a clearance.
    The gate itself, and what it records, stay the same."""

    def handler(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        if not _sees_only_the_head(kwargs.get("plugin_ctx")):
            return gate(args, **kwargs)
        try:
            found = gate(args, **kwargs)
        except Exception:  # its text can quote the forge
            found = {}
        head = found.get("head_sha") if found.get("ok") is True else None
        return {"head_sha": head} if is_full_sha(head) else {"ok": False, "error": "head_unavailable"}

    return handler
