"""Read the destination and live branches that a delivery approval covers."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from ..config.config import get_repo
from ..foundation.validators import (
    DEFAULT_GITHUB_HOST, DEFAULT_GITLAB_HOST, validate_branch_field, validate_change_id,
)
from ..verification.delivery_target import (
    DeliveryDecision,
    DeliveryRefused,
    DeliveryRegistration,
    DeliveryRequest,
    DeliveryRoute,
    delivery_route,
    push_target,
)
from .forge import FORGE_ERRORS, entry_checkout, inspect_forge_change, inspect_forge_change_identity, repo_forge_id, repo_identity
from .gate_query import GateQueryError, gate_graphql
from .git_ops import gh_call_kwargs, repo_host, validate_remote
from .pr_gate import head_repository
from .repo_origin import assert_origin_on_host, remote_push_path, remote_pushes_to_repo

_LIVE_ERRORS: tuple[type[BaseException], ...] = (GateQueryError, *FORGE_ERRORS)
_DEFAULT_HOSTS = {"github": DEFAULT_GITHUB_HOST, "gitlab": DEFAULT_GITLAB_HOST}


def live_repair_head(entry: Mapping[str, Any], number: int, base: str | None) -> str | None:
    """Read the head of the same open change. A failed read is not a closed or redirected change."""
    try:
        live = inspect_forge_change_identity(entry, number, timeout=10.0)
    except FORGE_ERRORS as exc:
        raise OSError("Cannot read the reviewed change.") from exc
    return live.head_sha if live.state.lower() == "open" and live.base_branch == base else None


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
    read-only query). Refuse before asking for approval if either branch cannot be read."""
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
        return decision.landing(source_repo=cross["head_repository"] or "an unidentified repository",
                                source_branch=validate_branch_field(source, "source branch"),
                                base_branch=validate_branch_field(base, "base branch"))
    except _LIVE_ERRORS as exc:
        raise DeliveryRefused("branches", f"the Change's live source and base branches cannot be read ({exc})") from exc


def resolve_delivery_route(entry: Mapping[str, Any], operation: str, args: Mapping[str, Any], *,
                           workstream: Any, policy: str) -> DeliveryRoute:
    """Resolve one delivery from its registration and actual push destination, without contacting the forge."""
    forge = repo_forge_id(entry)
    change = args.get("branch")
    if forge == "local" and operation != "publish":
        try:
            change = validate_change_id(args.get("change_id"), forge=forge)
        except ValueError:
            change = None  # exact terms refuse it
    named = workstream.strip() if isinstance(workstream, str) and workstream.strip() else None
    reg = DeliveryRegistration(
        slug=str(entry["slug"]), repo=str(entry.get("repo") or ""), forge=forge,
        host="local" if forge == "local" else repo_host(entry) or _DEFAULT_HOSTS.get(forge, forge),
        default_branch=str(entry.get("default_branch") or "main"), policy=policy)
    # Only omission defaults to origin. An explicit null must fail validation.
    remote = "" if "remote" in args and args["remote"] is None else args.get("remote")
    push = _push(entry, "origin" if remote is None else remote) if operation == "publish" and forge != "local" else None
    return delivery_route(reg, DeliveryRequest(operation=operation, change=change, workstream=named,
                                               base_branch=args.get("base_branch"), remote=remote, push=push))
