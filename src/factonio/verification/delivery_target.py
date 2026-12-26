"""Pure Core: which destination one publish / land request reaches, under which policy (zero I/O).

`delivery_route` decides over facts the shells gathered (`repos.delivery_target`): the registration, the Workstream's
recorded integration binding and the request. It refuses, or returns the one immutable `DeliveryRoute` every surface
obeys. `DeliveryDecision` adds the exact call terms, so a consent and its execution share one value. Whether a policy
needs a human stays `land_gate.needs_approval`'s decision, and the route's ``policy`` is the ``publish_policy`` /
``merge_policy`` fact of `land_gate.publish_authorization` / `land_authorization`: there is no second table here.

=========  ======================================  ==========================  ==========================
Stage      Source -> destination                   Policy                      Verification scope
=========  ======================================  ==========================  ==========================
direct     existing route of an unbound            upstream publish / merge    unchanged
           Workstream
unit       fork Unit branch -> fork binding        integration publish/merge   the Unit's local round
release    fork binding -> upstream default        upstream publish / merge    combined round, specialists
=========  ======================================  ==========================  ==========================
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from typing import Any, Mapping, Optional, Sequence

from ..foundation.validators import validate_branch_field
from ..foundation.vocabulary import BINDING_FORK_KEY, BINDING_KEY, DELIVERY_TARGETS
from .panel_parts.stamps import card_header_block
from .land_gate import needs_approval

OPERATIONS = ("publish", "land", "inspect")  # `inspect` reads the Merge Gate: it routes like `land`, authorizes nothing


@dataclass(frozen=True)
class DeliveryRegistration:
    """The registered Repository. ``integration_policy`` is the operation's own fork policy (``None``: the stored value
    is unusable); ``fork_error`` says why the configured fork is not proven now."""

    slug: str
    repo: str
    forge: str
    host: str
    default_branch: str
    upstream_policy: str
    integration_policy: Optional[str] = None
    fork_remote: Optional[str] = None
    fork_repo: Optional[str] = None
    fork_error: Optional[str] = None


@dataclass(frozen=True)
class DeliveryBinding:
    """The integration binding governing a request: ``state`` is ``bound``, ``unbound`` or ``unknown``. ``workstream`` is
    the bound one, ``reason`` why the state is ``unknown``. ``revision`` is opaque: the decision that recorded a binding,
    else a digest of the governing decision and the current fork settings (``None``: the history is unreadable).
    ``decision`` is that governing decision (``None``: never bound) and ``fork_repo`` the fork it recorded, after a clear
    the last one recorded before."""

    state: str
    workstream: Optional[str] = None
    branch: Optional[str] = None
    revision: Optional[str] = None
    repo_slug: Optional[str] = None
    reason: Optional[str] = None
    decision: Optional[str] = None
    fork_repo: Optional[str] = None

    @property
    def consent_revision(self) -> Optional[str]:
        """The revision an approval names: every binding change makes another one, a clear too. ``None``: never bound."""
        return self.decision and self.revision


UNBOUND = DeliveryBinding("unbound")


def governing(found: Sequence[DeliveryBinding]) -> DeliveryBinding:
    """The one of ``found``, the bindings of every Workstream a Change belongs to, that governs its delivery: ``unknown``
    wins over ``bound``, which wins over ``unbound``. Among unbound ones a change of any counts in the revision."""
    for state in ("unknown", "bound"):
        for bind in found:
            if bind.state == state:
                return bind
    changed = sorted((b for b in found if b.decision), key=lambda b: str(b.workstream))
    if len(changed) < 2:
        return changed[0] if changed else UNBOUND
    joint = hashlib.sha256(json.dumps([b.revision for b in changed]).encode()).hexdigest()
    return replace(changed[0], revision=f"r_{joint[:24]}")


@dataclass(frozen=True)
class DeliveryRequest:
    """One requested operation. ``target`` / ``remote`` / ``base_branch`` are ``None`` only when omitted. ``change`` is
    the branch (publish) or Change id (land); ``publication`` the recorded publication of that Change on ``target``.
    ``push`` is where the checkout's remote really pushes (`push_target`), read only for a direct forge publish."""

    operation: str
    change: Any
    workstream: Optional[str] = None
    target: Any = None
    from_integration: Any = False
    base_branch: Any = None
    remote: Any = None
    stacked: bool = False
    publication: Optional[Mapping[str, Any]] = None
    push: Optional[tuple[str, str]] = None


@dataclass(frozen=True)
class DeliveryRoute:
    """``base_branch`` and ``source_branch`` are ``None`` only for a direct landing of a numbered Change whose branches
    were not read from its forge: an ``ask`` landing always binds them (`DeliveryDecision.landing`), an ``auto`` one has
    no approval to compare. ``push_repo`` is what ``remote`` pushes to (``None``: no checkout, so nothing can be
    pushed); ``target_repo`` is where the Change is opened."""

    operation: str
    stage: str
    target: str
    policy_field: str
    policy: str
    forge: str
    host: str
    slug: str
    registered_repo: str
    source_repo: str
    source_branch: Any
    target_repo: str
    base_branch: Any
    remote: Any = None
    push_repo: Optional[str] = None
    workstream: Optional[str] = None
    binding_revision: Optional[str] = None

    @property
    def bound(self) -> bool:
        return self.stage != "direct"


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


def _state_revision(workstream: str, decision: Optional[str], fork: Optional[Mapping[str, Any]]) -> str:
    text = json.dumps([workstream, decision, dict(fork) if fork else None], sort_keys=True)
    return f"r_{hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:24]}"


def recorded_binding(workstream: str, rows: Sequence[Mapping[str, Any]], fork: Optional[Mapping[str, Any]]
                     ) -> DeliveryBinding:
    """The binding ``rows`` (`trail.integration.binding_rows_on`, oldest first) record, checked against ``fork``, the fork
    settings registered now. The newest row carrying the binding key governs: a later start without it never unbinds,
    ``null`` does. A newer unreadable row, a stored value that is no branch, or a fork that changed since is ``unknown``."""
    for row in reversed(rows):
        evidence = row["evidence"]
        if evidence is None:
            return DeliveryBinding("unknown", workstream, reason="a start or binding record is unreadable")
        if BINDING_KEY in evidence:
            bind = _governing(workstream, str(row["id"]), str(row["repo_slug"]), evidence, fork)
            return bind if bind.state != "unbound" else \
                replace(bind, fork_repo=next(filter(None, (_fork_repo(r["evidence"] or {}) for r in reversed(rows))), None))
    return DeliveryBinding("unbound", workstream, revision=_state_revision(workstream, None, fork))


def _fork_repo(evidence: Mapping[str, Any]) -> Optional[str]:
    recorded = evidence.get(BINDING_FORK_KEY)
    return str(recorded.get("repo") or "") if isinstance(recorded, Mapping) else None


def _governing(workstream: str, decision: str, slug: str, evidence: Mapping[str, Any],
               fork: Optional[Mapping[str, Any]]) -> DeliveryBinding:
    digest, branch = _state_revision(workstream, decision, fork), evidence[BINDING_KEY]
    if branch is None:
        return DeliveryBinding("unbound", workstream, revision=digest, repo_slug=slug, decision=decision)
    try:
        validate_branch_field(branch, BINDING_KEY)
    except ValueError:
        return DeliveryBinding("unknown", workstream, revision=digest, repo_slug=slug, decision=decision,
                               reason="its recorded integration branch is not a branch name")
    fork_repo = _fork_repo(evidence)
    if BINDING_FORK_KEY in evidence and evidence[BINDING_FORK_KEY] != fork:
        return DeliveryBinding("unknown", workstream, branch, digest, slug, decision=decision, fork_repo=fork_repo,
                               reason="the registered integration fork changed since the branch was bound; the owner "
                                      "must set the integration branch again")
    return DeliveryBinding("bound", workstream, branch, decision, slug, decision=decision, fork_repo=fork_repo)


# The header stamp of a bound Build Card: its real base, a local branch, and the fork it was created for.
_INTEGRATION_STAMP_RE = re.compile(r"^- Integration base branch: `([^`\n]+)` \(local; fork `([^`\n]+)`\)[ \t]*$", re.MULTILINE)


def integration_stamp(branch: str, fork_repo: str) -> str:
    return f"- Integration base branch: `{branch}` (local; fork `{fork_repo}`)\n"


def stamped_integration(body: Any) -> Optional[tuple[str, str]]:
    """``(branch, fork)`` of the `integration_stamp` in a Card's trusted header, else ``None``."""
    found = _INTEGRATION_STAMP_RE.search(card_header_block(body))
    return (found.group(1), found.group(2)) if found else None


def policy_field(operation: str, target: str) -> str:
    """The one registry field governing ``operation`` on ``target`` (reading a Merge Gate reports the merge one)."""
    field = "publish_policy" if operation == "publish" else "merge_policy"
    return f"integration_{field}" if target == "integration" else field


def _check_request(req: DeliveryRequest) -> None:
    if req.operation not in OPERATIONS:
        raise DeliveryRefused("operation", "unknown delivery operation")
    if req.target is not None and (not isinstance(req.target, str) or req.target not in DELIVERY_TARGETS):
        raise DeliveryRefused("target", f"target must be one of {', '.join(DELIVERY_TARGETS)}")
    if not isinstance(req.from_integration, bool):
        raise DeliveryRefused("target", "from_integration must be a boolean")
    if req.from_integration and (req.operation != "publish" or req.target != "upstream"):
        raise DeliveryRefused("target", "from_integration applies only to publishing with target=upstream")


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
                                    "ambiguous, or reaches the integration fork or another repository, which the "
                                    "upstream publish_policy does not cover")


def _direct_route(reg: DeliveryRegistration, bind: DeliveryBinding, req: DeliveryRequest) -> DeliveryRoute:
    if req.target == "integration" or req.from_integration:
        raise DeliveryRefused("unbound", "this Workstream has no integration branch, so it can only deliver directly "
                                         "to the upstream Repository; omit target")
    publish = req.operation == "publish"
    if publish and reg.fork_remote is not None and req.remote == reg.fork_remote:
        raise DeliveryRefused("remote", "remote is the configured integration fork, which the upstream publish_policy "
                                        "does not cover; only a Workstream with an integration branch delivers there")
    remote = ("origin" if req.remote is None else req.remote) if publish else None
    base = req.base_branch if publish else None
    if base is None and (publish or reg.forge == "local"):
        base = reg.default_branch
    return DeliveryRoute(
        operation=req.operation, stage="direct", target="upstream",
        policy_field=policy_field(req.operation, "upstream"), policy=reg.upstream_policy, forge=reg.forge,
        host=reg.host, slug=reg.slug, registered_repo=reg.repo, source_repo=reg.repo,
        source_branch=req.change if publish or reg.forge == "local" else None, target_repo=reg.repo,
        base_branch=base, remote=remote, push_repo=push_target(reg.repo, remote, req.push) if publish else None,
        workstream=req.workstream, binding_revision=bind.consent_revision)


def _check_bound(reg: DeliveryRegistration, bind: DeliveryBinding, req: DeliveryRequest) -> None:
    """The rules every bound request obeys, before its stage is known."""
    if req.workstream != bind.workstream:
        raise DeliveryRefused("workstream", f"this work belongs to Workstream {bind.workstream!r}, which delivers "
                                            "through an integration branch; pass that workstream explicitly")
    if bind.repo_slug != reg.slug:
        raise DeliveryRefused("binding", "the Workstream's integration branch was recorded for another Repository")
    if req.target is None:
        raise DeliveryRefused("target", "this Workstream has an integration branch; pass target=integration or "
                                        "target=upstream explicitly")
    if reg.forge == "local" or reg.fork_error is not None or not reg.fork_repo or not reg.fork_remote:
        raise DeliveryRefused("fork", "the integration fork cannot be used: "
                                      f"{reg.fork_error or 'it is not configured on a forge'}")
    if not bind.branch or not bind.revision or bind.branch == reg.default_branch:
        raise DeliveryRefused("binding", "the recorded integration branch is unusable or is the default branch")
    if req.stacked:
        raise DeliveryRefused("stacked", "a stack exception cannot be used with an integration branch")


def _source(bind: DeliveryBinding, req: DeliveryRequest, base: str) -> Any:
    """The source branch of a bound request: the published branch, or the one the recorded publication names."""
    if req.operation == "publish":
        return req.change
    if req.operation == "inspect":
        return bind.branch if req.target == "upstream" else None
    pub = req.publication or {}
    if pub.get("binding_revision") != bind.revision or pub.get("base_branch") != base or not pub.get("branch"):
        raise DeliveryRefused("publication", f"no recorded publication of this Change with target={req.target} under "
                                             "the current integration branch")
    return pub["branch"]


def _check_stage(bind: DeliveryBinding, req: DeliveryRequest, reg: DeliveryRegistration, source: Any) -> None:
    release = req.target == "upstream"
    if release and source != bind.branch:
        raise DeliveryRefused("source", "only the integration branch itself is delivered upstream")
    if not release and source in (bind.branch, reg.default_branch):
        raise DeliveryRefused("source", "a Unit branch must differ from the integration and default branches")
    if release and req.operation == "publish" and not req.from_integration:
        raise DeliveryRefused("target", "publishing this Workstream with target=upstream needs from_integration=true")


def _bound_route(reg: DeliveryRegistration, bind: DeliveryBinding, req: DeliveryRequest) -> DeliveryRoute:
    _check_bound(reg, bind, req)
    integration = req.target == "integration"
    base = str(bind.branch if integration else reg.default_branch)
    if req.base_branch not in (None, base):
        raise DeliveryRefused("base", f"base_branch conflicts with target={req.target}; omit it")
    if req.remote not in (None, reg.fork_remote):
        raise DeliveryRefused("remote", "remote conflicts with the configured integration fork; omit it")
    policy = reg.integration_policy if integration else reg.upstream_policy
    field = policy_field(req.operation, req.target)
    if policy not in ("ask", "auto"):
        raise DeliveryRefused("policy", f"the stored {field} is unusable; the owner must set ask or auto")
    source = _source(bind, req, base)
    _check_stage(bind, req, reg, source)
    return DeliveryRoute(
        operation=req.operation, stage="unit" if integration else "release", target=req.target, policy_field=field,
        policy=policy, forge=reg.forge, host=reg.host, slug=reg.slug, registered_repo=reg.repo,
        source_repo=str(reg.fork_repo), source_branch=source,
        target_repo=str(reg.fork_repo) if integration else reg.repo, base_branch=base, remote=reg.fork_remote,
        workstream=bind.workstream, binding_revision=bind.revision)


def delivery_route(reg: DeliveryRegistration, bind: DeliveryBinding, req: DeliveryRequest) -> DeliveryRoute:
    """The one route of ``req``, or `DeliveryRefused`. An unknown binding is never read as unbound, and a bound
    Workstream never falls back to the direct route."""
    _check_request(req)
    if bind.state == "unbound":
        return _direct_route(reg, bind, req)
    if bind.state != "bound":
        raise DeliveryRefused("state_unknown", "state_unknown: the Workstream's integration branch cannot be "
                                               f"established ({bind.reason or 'unreadable'})")
    return _bound_route(reg, bind, req)


def route_facts(route: DeliveryRoute) -> dict[str, Any]:
    """The public facts of ``route`` a result reports."""
    names = ("target", "target_repo", "source_repo", "source_branch", "base_branch", "host", "workstream",
             "binding_revision")
    return {name: getattr(route, name) for name in names}


def merge_restriction(route: DeliveryRoute) -> dict[str, Any]:
    """What governs landing the inspected Change. ``authorized`` is always false: reading a gate is not consent."""
    return {"target": route.target, "target_repo": route.target_repo, "policy_field": route.policy_field,
            "policy": route.policy, "approval_required": needs_approval(route.policy), "authorized": False}


# --- what one Verify round proves ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifyStage:
    """Which proof a Verify round is: ``unit`` (a fork Unit against the local integration branch), ``combined`` (that
    branch against the upstream default) or ``direct`` (any other round: an unbound Workstream's, or a numbered Change).
    ``base_branch`` and its local commit ``base_sha`` are set for the first two only."""

    stage: str = "direct"
    binding_revision: Optional[str] = None
    base_branch: Optional[str] = None
    base_sha: Optional[str] = None

    @property
    def bound(self) -> bool:
        return self.stage != "direct"


@dataclass(frozen=True)
class VerifyRound:
    """One Verify request: its stage and the id its ``spawn_verify`` row gets (``None``: it can start no round)."""

    stage: VerifyStage
    round_id: Optional[str] = None

    def provenance(self, base_sha: Optional[str]) -> dict[str, Optional[str]]:
        """What the round and its Mechanical Verification receipt record; ``base_sha`` is a direct round's base commit."""
        now = self.stage
        return {"stage": now.stage, "scope": "workstream" if now.stage == "combined" else "unit",
                "base_sha": now.base_sha or base_sha, "binding_revision": now.binding_revision, "round_id": self.round_id}


def _check_verify_tuple(bind: DeliveryBinding, *, default_branch: str, branch: str, base_branch: str,
                        unit: Optional[str]) -> str:
    """The stage of a bound Workstream's exact ``(branch, base_branch)``; ``ValueError`` for any other pair."""
    if bind.branch in (None, default_branch):
        raise ValueError("the recorded integration branch is unusable or is the default branch; the owner must change it")
    if branch == bind.branch:
        if base_branch != default_branch:
            raise ValueError(f"integration branch {branch!r} is verified only against the default branch {default_branch!r}")
        if unit is not None:
            raise ValueError(f"verifying integration branch {branch!r} covers the whole Workstream; omit unit")
        return "combined"
    if branch == default_branch or base_branch != bind.branch:
        raise ValueError(f"Workstream {bind.workstream!r} delivers through integration branch {bind.branch!r}: verify a Unit "
                         f"branch with base_branch={bind.branch!r}, or {bind.branch!r} itself against {default_branch!r}")
    return "unit"


def verify_stage(bind: DeliveryBinding, *, workstream: str, repo_slug: str, default_branch: str, branch: Optional[str],
                 base_branch: Optional[str], unit: Optional[str]) -> VerifyStage:
    """The stage of a request under ``bind``, the established binding governing its work, still without its base commit.
    ``branch`` is ``None`` for a numbered Change. ``ValueError`` when a bound Workstream's request is neither stage: it
    never falls back to a direct round."""
    if bind.state == "unbound" or (branch is None and bind.workstream == workstream):
        return VerifyStage(binding_revision=bind.consent_revision)
    if bind.workstream != workstream:
        raise ValueError(f"this work belongs to Workstream {bind.workstream!r}, which delivers through an integration "
                         "branch; pass that workstream")
    if bind.repo_slug != repo_slug:
        raise ValueError(f"the integration branch of Workstream {workstream!r} was recorded for another Repository")
    stage = _check_verify_tuple(bind, default_branch=default_branch, branch=str(branch), base_branch=str(base_branch),
                                unit=unit)
    return VerifyStage(stage, bind.revision, base_branch)


def route_problem(recorded: Mapping[str, Any], now: VerifyStage) -> Optional[str]:
    """Why a round or receipt that ``recorded`` its provenance is not of stage ``now`` under the current binding. One from
    before provenance was recorded can only be direct."""
    if recorded.get("stage") is None and not now.bound:
        return None
    if recorded.get("stage") != now.stage:
        return f"it proves stage {recorded.get('stage') or 'direct'}, not {now.stage}"
    if recorded.get("binding_revision") != now.binding_revision:
        return "the Workstream's integration branch changed since"
    return None


def proof_problem(recorded: Mapping[str, Any], now: VerifyStage) -> Optional[str]:
    """`route_problem`, or for a bound stage why it compared another base commit than the current one."""
    problem = route_problem(recorded, now)
    if problem is None and now.bound and (now.base_sha is None or recorded.get("base_sha") != now.base_sha):
        return f"base branch {now.base_branch!r} is no longer at the commit it compared"
    return problem
