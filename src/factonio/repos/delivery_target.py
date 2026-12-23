"""The facts behind `verification.delivery_target`: resolve one agent request to its route and exact terms, and dispatch
a consented decision for a bound Workstream."""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from ..foundation.ports import ForgeError
from ..foundation.store_kanban import forge_gate_refusal
from ..foundation.validators import DEFAULT_GITHUB_HOST, DEFAULT_GITLAB_HOST, validate_change_id
from ..trail import query_decisions_in_append_order
from ..verification.delivery_target import (
    DeliveryBinding,
    DeliveryDecision,
    DeliveryRefused,
    DeliveryRegistration,
    DeliveryRequest,
    DeliveryRoute,
    delivery_route,
    policy_field,
    route_facts,
)
from .forge import repo_forge_id
from .git_ops import repo_host
from .integration_fork import integration_policy, resolve_integration_fork
from .pause_gate import governing_binding

_DEFAULT_HOSTS = {"github": DEFAULT_GITHUB_HOST, "gitlab": DEFAULT_GITLAB_HOST}


def _registration(entry: Mapping[str, Any], operation: str, upstream_policy: str, *, prove_fork: bool
                  ) -> DeliveryRegistration:
    """The registration facts; ``prove_fork`` checks the fork's live remotes now (only a bound request needs it)."""
    forge = repo_forge_id(entry)
    fork_repo = fork_error = policy = None
    if prove_fork:
        try:
            fork_repo = resolve_integration_fork(entry).path
        except (ForgeError, ValueError, OSError) as exc:
            fork_error = str(exc)
        try:
            policy = integration_policy(entry, policy_field(operation, "integration"))
        except ValueError:
            policy = None  # refused by the route: an unusable stored policy never falls back
    remote = entry.get("integration_remote")
    return DeliveryRegistration(
        slug=str(entry["slug"]), repo=str(entry.get("repo") or ""), forge=forge,
        host="local" if forge == "local" else repo_host(entry) or _DEFAULT_HOSTS.get(forge, forge),
        default_branch=str(entry.get("default_branch") or "main"), upstream_policy=upstream_policy,
        integration_policy=policy, fork_remote=remote if isinstance(remote, str) and remote else None,
        fork_repo=fork_repo, fork_error=fork_error)


def _publication(workstream: str, target: Any, repo: Optional[str], change: Any) -> Optional[Mapping[str, Any]]:
    """The newest successful ``publish_change`` evidence of ``workstream`` for ``change`` on exactly ``target`` and its
    Repository (two Repositories can hold the same Change number)."""
    try:
        rows = query_decisions_in_append_order(("publish_change",), workstream=workstream)
    except (sqlite3.Error, OSError) as exc:
        raise DeliveryRefused("state_unknown", "state_unknown: the recorded publications cannot be read") from exc
    want = (target, str(repo or "").lower(), change)
    found = [r["evidence"] for r in rows if r["result"] == "published" and isinstance(r["evidence"], Mapping)
             and (r["evidence"].get("target"), str(r["evidence"].get("target_repo") or "").lower(),
                  r["evidence"].get("change_id")) == want]
    return found[-1] if found else None


def _known_change(operation: str, change: Any, forge: str) -> Any:
    """``change`` as the board and Trail record it; ``None`` when it is not one (the exact terms then refuse it)."""
    if operation == "publish":
        return change if isinstance(change, str) else None
    try:
        return validate_change_id(change, forge=forge)
    except ValueError:
        return None


def resolve_delivery_route(entry: Mapping[str, Any], operation: str, args: Mapping[str, Any], *,
                           workstream: Any, upstream_policy: str) -> DeliveryRoute:
    """The route of one ``publish`` / ``land`` / ``inspect`` call from the current registration, binding and
    publications; `DeliveryRefused` otherwise. Local reads only: no forge call, nothing recorded."""
    forge = repo_forge_id(entry)
    change = _known_change(operation, args.get("branch" if operation == "publish" else "change_id"), forge)
    named = workstream.strip() if isinstance(workstream, str) and workstream.strip() else None
    bind: DeliveryBinding = governing_binding(named, str(entry.get("repo") or ""), change)
    if bind.state == "bound" and operation != "inspect":  # the domain checks the pause of a direct delivery itself
        paused = forge_gate_refusal(str(bind.workstream), "delivering")
        if paused is not None:
            raise DeliveryRefused("workstream_paused", paused.rstrip("."))
    reg = _registration(entry, operation, upstream_policy, prove_fork=bind.state == "bound")
    target, publication = _explicit(args, "target"), None
    if operation == "land" and bind.state == "bound":
        repo = reg.fork_repo if target == "integration" else reg.repo
        publication = _publication(str(bind.workstream), target, repo, change)
    return delivery_route(reg, bind, DeliveryRequest(
        operation=operation, change=args.get("branch") if operation == "publish" else change, workstream=named,
        target=target, from_integration=args.get("from_integration", False), base_branch=args.get("base_branch"),
        remote=_explicit(args, "remote"), publication=publication,
        stacked=bool(args.get("allow_stacked_merge") or args.get("stack_change_ids"))))


def _explicit(args: Mapping[str, Any], name: str) -> Any:
    """``None`` only for an omitted argument: an explicit null reads as an (invalid) empty value."""
    return None if name not in args else "" if args[name] is None else args[name]


def deliver_bound(decision: DeliveryDecision) -> dict[str, Any]:
    """The shared dispatch of a consented decision for a bound Workstream. Fork publication, fork landing and the
    combined release are not implemented yet, so it refuses before any Git or forge write and reports the exact route
    and head it was given.

    shortcut: every bound route refuses here, replace per stage when that delivery ships."""
    route = decision.route
    return {"ok": False, "refused": True, "check": "integration_unavailable", "head_sha": decision.head_sha,
            "change": decision.change, **route_facts(route),
            "error": f"{route.operation} with target={route.target} is not available yet for a Workstream with an "
                     "integration branch; nothing was pushed, created or merged"}
