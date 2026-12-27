"""The facts behind `verification.delivery_target`: resolve one agent request to its route and exact terms, bind the
live branches an approved landing names, and dispatch a direct publish or a consented decision for a bound Workstream."""

from __future__ import annotations

from functools import partial
from typing import Any, Mapping, Optional

from ..config.config import get_repo, resolve_merge_policy, resolve_publish_policy
from ..foundation.ports import ForgeError
from ..foundation.store_kanban import forge_gate_refusal
from ..foundation.validators import (
    DEFAULT_GITHUB_HOST, DEFAULT_GITLAB_HOST, validate_branch_field, validate_change_id,
)
from ..verification.delivery_target import (
    DeliveryBinding,
    DeliveryDecision,
    DeliveryRefused,
    DeliveryRegistration,
    DeliveryRequest,
    DeliveryRoute,
    delivery_route,
    policy_field,
    push_target,
    route_facts,
)
from .forge import FORGE_ERRORS, entry_checkout, inspect_forge_change, repo_forge_id, repo_identity
from .gate_query import GateQueryError, gate_graphql
from .git_ops import gh_call_kwargs, repo_host, validate_remote
from .integration_fork import integration_policy, resolve_integration_fork
from . import land_fork, publish_change, publish_fork
from .land_fork import recorded_publication
from .pause_gate import (
    UNIDENTIFIED_REPO, bind_source_owners, consent_refusal, delivery_held, fork_context as fork_context, governing_binding, require_active_fork_owners,
    require_active_release_owners,
    workstream_binding as workstream_binding,
)
from .pr_gate import head_repository
from .publish_fork import first_base_refusal as first_base_refusal, fork_base_seen as fork_base_seen
from .repo_origin import assert_origin_on_host, remote_push_path, remote_pushes_to_repo

_LIVE_ERRORS: tuple[type[BaseException], ...] = (GateQueryError, *FORGE_ERRORS)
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


def _known_change(operation: str, change: Any, forge: str) -> Any:
    """``change`` as the board and Trail record it; ``None`` when it is not one (the exact terms then refuse it)."""
    if operation == "publish":
        return change if isinstance(change, str) else None
    try:
        return validate_change_id(change, forge=forge)
    except ValueError:
        return None


def _push(entry: Mapping[str, Any], remote: Any) -> Optional[tuple[str, str]]:
    """The `push_target` fact of ``remote`` in the registered checkout, read now. A name `validate_remote` would refuse
    or have to strip is refused here, so the decision and `publish_pr` always mean the same remote."""
    try:
        plain = validate_remote(remote) == remote
    except ValueError:
        plain = False
    if not plain:
        raise DeliveryRefused("remote", "remote must be the exact plain name of a configured git remote")
    checkout = entry_checkout(entry)
    if checkout is None:
        return None
    ident = repo_identity(entry)
    if remote_pushes_to_repo(checkout, remote, ident):
        return "repo", ident.path
    local = remote_push_path(checkout, remote)
    if local is not None and ident.forge == "github" and ident.host is not None:
        try:
            assert_origin_on_host(checkout, ident.host)  # registration's rule: GitHub Enterprise takes no path `origin`
        except ValueError:
            local = None
    return ("path", local) if local is not None else ("unknown", "")


def require_push_target(route: DeliveryRoute) -> None:
    """Refuse a direct publish whose remote no longer pushes where ``route`` says, right before it runs."""
    if route.operation != "publish" or route.forge == "local":
        return
    if push_target(route.registered_repo, route.remote, _push(get_repo(route.slug) or {}, route.remote)) \
            != route.push_repo:
        raise DeliveryRefused("remote", "refused before any write: the remote's push destination changed")


def bind_live_branches(entry: Mapping[str, Any], decision: DeliveryDecision) -> DeliveryDecision:
    """``decision``, a landing of a numbered Change, bound to the source and base branches its forge reports now (one
    read-only query) and to the integration binding of whoever owns that source; `DeliveryRefused` when they cannot be
    read, so no approval is ever asked without them."""
    change, repo = dict(decision.terms)["change_id"], str(entry["repo"])
    try:
        if repo_forge_id(entry) == "github":
            live = gate_graphql(repo, int(change), **gh_call_kwargs(repo_host(entry)))
            source, base = live.get("headRefName"), live.get("baseRefName")
            cross = head_repository(repo, live.get("isCrossRepository"), live.get("headRepository"))
        else:
            state = inspect_forge_change(entry, change)
            source, base = state.head_branch, state.base_branch
            attested = {"nameWithOwner": state.source_repo} if state.source_repo else None
            cross = head_repository(repo, state.is_cross_repository, attested)
        bound = decision.landing(source_repo=cross["head_repository"] or UNIDENTIFIED_REPO,
                                 source_branch=validate_branch_field(source, "source branch"),
                                 base_branch=validate_branch_field(base, "base branch"))
    except _LIVE_ERRORS as exc:
        raise DeliveryRefused("branches", f"the Change's live source and base branches cannot be read ({exc})") from exc
    return bind_source_owners(bound)


def resolve_delivery_route(entry: Mapping[str, Any], operation: str, args: Mapping[str, Any], *,
                           workstream: Any, upstream_policy: str) -> DeliveryRoute:
    """The route of one ``publish`` / ``land`` / ``inspect`` call from the current registration, binding and
    publications; `DeliveryRefused` otherwise. Local reads only: no forge call, nothing recorded."""
    forge = repo_forge_id(entry)
    change = _known_change(operation, args.get("branch" if operation == "publish" else "change_id"), forge)
    named = workstream.strip() if isinstance(workstream, str) and workstream.strip() else None
    target, publication = _explicit(args, "target"), None
    on_the_fork = target == "integration" and operation != "publish"
    if on_the_fork and named is None:
        raise DeliveryRefused("workstream", "target=integration needs the Workstream that published the Change")
    # A number on the fork says nothing about who owns the upstream Change of that number.
    bind: DeliveryBinding = governing_binding(named, str(entry.get("repo") or ""), None if on_the_fork else change)
    if bind.state == "bound" and operation != "inspect":  # the domain checks the pause of a direct delivery itself
        paused = forge_gate_refusal(str(bind.workstream), "delivering")
        if paused is not None:
            raise DeliveryRefused("workstream_paused", paused.rstrip("."))
    reg = _registration(entry, operation, upstream_policy, prove_fork=bind.state == "bound")
    if operation == "land" and bind.state == "bound":
        repo = reg.fork_repo if target == "integration" else reg.repo
        publication = recorded_publication(str(bind.workstream), target, repo, change)
        if on_the_fork and publication is not None:  # `land_fork` lands no other branch than the published one
            require_active_fork_owners(reg.repo, str(repo), change, str(publication.get("source_branch")))
    remote = _explicit(args, "remote")
    direct_push = operation == "publish" and bind.state == "unbound" and forge != "local"
    route = delivery_route(reg, bind, DeliveryRequest(
        operation=operation, change=args.get("branch") if operation == "publish" else change, workstream=named,
        target=target, from_integration=args.get("from_integration", False), base_branch=args.get("base_branch"),
        remote=remote, publication=publication,
        push=_push(entry, "origin" if remote is None else remote) if direct_push else None,
        stacked=bool(args.get("allow_stacked_merge") or args.get("stack_change_ids"))))
    if route.stage == "release" and operation != "inspect":
        require_active_release_owners(reg.repo, route.source_repo, change, str(route.source_branch))
    return route


def _explicit(args: Mapping[str, Any], name: str) -> Any:
    """``None`` only for an omitted argument: an explicit null reads as an (invalid) empty value."""
    return None if name not in args else "" if args[name] is None else args[name]


def _moved_consent(repo_spec: str, branch: str, workstream: Optional[str], approved: str) -> Optional[dict[str, Any]]:
    return consent_refusal(workstream, (get_repo(repo_spec) or {}).get("repo"), branch, approved, "publish_policy")


def publish_pr(repo_spec: str, branch: str, *, approved_binding: Optional[str] = None, workstream: Optional[str] = None,
               **publication: Any) -> dict[str, Any]:
    """The one way to publish, for the owner's CLI, the Dashboard and the agent tool: `publish_change.publish_pr` while no
    integration branch can be bound, changed or cleared. Its owner, pause and proof checks then hold until its push and
    Change are done, and an owner's change comes before all of them or waits for the result. ``approved_binding``: the
    integration binding revision the human approval names (`consent_refusal`). Locks that cannot be taken refuse."""
    refuse = None if approved_binding is None else partial(_moved_consent, repo_spec, branch, workstream, approved_binding)
    with delivery_held(refuse) as stale:
        if stale is not None:
            return {"ok": False, "refused": True, "published": False, "pushed": False, "created": False, **stale}
        return publish_change.publish_pr(repo_spec, branch, workstream=workstream, **publication)


def _current_route(decision: DeliveryDecision) -> tuple[dict[str, Any], DeliveryRoute]:
    """The registry entry and route of a cleared delivery as they are now; `DeliveryRefused` when there is none."""
    entry = get_repo(decision.route.slug)
    if entry is None:
        raise DeliveryRefused("repo", "the Repository is no longer registered")
    route = decision.route
    call = {**dict(decision.terms), "target": route.target}
    if route.stage == "release" and route.operation == "publish":
        call["from_integration"] = True
    return entry, resolve_delivery_route(entry, route.operation, call, workstream=route.workstream,
                                         upstream_policy=_upstream_policy(entry, route.operation))


def _upstream_policy(entry: Mapping[str, Any], operation: str) -> str:
    """The effective upstream policy now, ``ask`` when the stored one is unusable."""
    try:
        return resolve_publish_policy(repo=entry) if operation == "publish" else resolve_merge_policy(repo=entry)
    except ValueError:
        return "ask"


def deliver_bound(decision: DeliveryDecision, *, card_id: Optional[str] = None, actor: Optional[str] = None
                  ) -> dict[str, Any]:
    """The shared dispatch of a consented decision for a bound Workstream: a Unit on the fork or the
    combined release upstream is published (`publish_fork.publish_bound`) or landed (`land_fork.land_bound`)."""
    route = decision.route
    publish = route.operation == "publish"
    with delivery_held(None) as unheld:
        if unheld is not None:
            effects = ("published", "pushed", "created") if publish else ("merged", "queued", "local_synced")
            return {"ok": False, "refused": True, **dict.fromkeys(effects, False), **route_facts(route), **unheld}
        deliver = publish_fork.publish_bound if publish else land_fork.land_bound
        return deliver(decision, _current_route, card_id=card_id, actor=actor)


def inspect_bound(route: DeliveryRoute, change_id: Any, **inspection: Any) -> dict[str, Any]:
    """The Merge Gate of a bound Workstream's Change on its target repository (`land_fork.inspect_change`)."""
    change = validate_change_id(change_id, forge=route.forge)
    return land_fork.inspect_change(get_repo(route.slug) or {}, route, int(change), **inspection)


def inspect_fork_change(repo_slug: str, change_id: int, target_repo: str) -> dict[str, Any]:
    """`inspect_bound` for a refresh, which knows only the Change: for the Workstream that published it. Records nothing."""
    entry = get_repo(repo_slug) or {}
    try:
        publication = recorded_publication(None, "integration", target_repo, change_id) or {}
        route = resolve_delivery_route(entry, "inspect", {"change_id": change_id, "target": "integration"},
                                       workstream=publication.get("workstream"), upstream_policy="ask")
    except (DeliveryRefused, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    if route.target_repo.lower() != target_repo.lower():
        return {"ok": False, "error": "the integration fork changed"}
    return inspect_bound(route, change_id, source=None, record_trail=False, as_published=True)
