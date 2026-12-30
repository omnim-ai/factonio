"""The registered destination, policy and exact terms covered by a delivery approval."""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any, Optional

from .land_gate import needs_approval

OPERATIONS = ("publish", "land", "inspect")  # `inspect` reads the Merge Gate: it routes like `land`, authorizes nothing


@dataclass(frozen=True)
class DeliveryRegistration:

    slug: str
    repo: str
    forge: str
    host: str
    default_branch: str
    policy: str


@dataclass(frozen=True)
class DeliveryRequest:
    """The branch to publish or Change to land, and the actual push destination when publishing."""

    operation: str
    change: Any
    workstream: Optional[str] = None
    base_branch: Any = None
    remote: Any = None
    push: Optional[tuple[str, str]] = None


@dataclass(frozen=True)
class DeliveryRoute:
    """``base_branch`` and ``source_branch`` are ``None`` only for a direct landing of a numbered Change whose branches
    were not read from its forge: an ``ask`` landing always binds them (`DeliveryDecision.landing`), an ``auto`` one has
    no approval to compare. ``push_repo`` is what ``remote`` pushes to (``None``: no checkout, so nothing can be
    pushed)."""

    operation: str
    policy_field: str
    policy: str
    forge: str
    host: str
    slug: str
    registered_repo: str
    source_repo: str
    source_branch: Any
    base_branch: Any
    remote: Any = None
    push_repo: Optional[str] = None
    workstream: Optional[str] = None


@dataclass(frozen=True)
class DeliveryDecision:
    """A route plus the exact terms of one call: ``terms`` are ``(argument name, value)`` pairs, the only arguments an
    execution of this decision may use. ``head_sha`` is ``None`` only for an ``auto`` landing that pins none."""

    route: DeliveryRoute
    change: str
    head_sha: Optional[str]
    terms: tuple[tuple[str, Any], ...]

    @property
    def consent_key(self) -> tuple[Any, ...]:
        """The hashable identity one approval authorizes: equal only when every route field and term is equal."""
        return (self.route.operation, self.route.slug, self.change, self.head_sha,
                *asdict(self.route).items(), *self.terms)

    @property
    def needs_branches(self) -> bool:
        """Whether an approval of this landing must first bind the branches only the Change's forge knows."""
        return self.route.operation == "land" and None in (self.route.source_branch, self.route.base_branch)

    def landing(self, *, source_repo: Any, source_branch: Any, base_branch: Any) -> DeliveryDecision:
        """This decision bound to exactly these branches of its Change."""
        return replace(self, route=replace(self.route, source_repo=source_repo, source_branch=source_branch,
                                           base_branch=base_branch))


class DeliveryRefused(PermissionError):
    """No route: ``check`` names the rule. The message never echoes unvalidated input."""

    def __init__(self, check: str, message: str) -> None:
        super().__init__(message)
        self.check = check


def push_target(repo: str, remote: Any, push: Optional[tuple[str, str]]) -> Optional[str]:
    """The repository a direct publish through ``remote`` pushes to; `DeliveryRefused` unless it is the registered
    ``repo``, whatever the remote is called. ``push`` is ``("repo", path)`` on the registered forge host, ``("path",
    location)`` for a filesystem ``origin`` (a local mirror, which registration allows), any other pair when it is
    missing, ambiguous or elsewhere, and ``None`` without a checkout."""
    if push is None:
        return None
    kind, where = push
    if kind == "repo" and where.lower() == repo.lower():
        return repo
    if kind == "path" and remote == "origin":
        return f"local path {where}"
    raise DeliveryRefused("remote", f"remote does not push to only the registered Repository {repo}: it is missing, "
                                    "ambiguous, or reaches another repository")


def delivery_route(reg: DeliveryRegistration, req: DeliveryRequest) -> DeliveryRoute:
    if req.operation not in OPERATIONS:
        raise DeliveryRefused("operation", "unknown delivery operation")
    publish = req.operation == "publish"
    remote = ("origin" if req.remote is None else req.remote) if publish else None
    base = req.base_branch if publish else None
    if base is None and (publish or reg.forge == "local"):
        base = reg.default_branch
    return DeliveryRoute(
        operation=req.operation, policy_field="publish_policy" if publish else "merge_policy",
        policy=reg.policy, forge=reg.forge,
        host=reg.host, slug=reg.slug, registered_repo=reg.repo, source_repo=reg.repo,
        source_branch=req.change if publish or reg.forge == "local" else None,
        base_branch=base, remote=remote, push_repo=push_target(reg.repo, remote, req.push) if publish else None,
        workstream=req.workstream)


def merge_restriction(route: DeliveryRoute) -> dict[str, Any]:
    """What governs landing the inspected Change. ``authorized`` is always false: reading a gate is not consent."""
    return {"target_repo": route.registered_repo, "policy_field": route.policy_field,
            "policy": route.policy, "approval_required": needs_approval(route.policy), "authorized": False}
