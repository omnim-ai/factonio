"""Publishing one verified Unit to the owner's integration fork (`verification.delivery_target` stage ``unit``): the first
creation of the fork's integration branch, the exact push of the Unit and its Change there, never a write to ``origin``.

Everything is read and judged again (`_read`) before each write and once after the last push, so a write only follows a
complete, current set of facts and its effect is confirmed by the next reading. The caller's lock (`delivery_held`) keeps
bindings, registrations and other publications still meanwhile. Nothing here is ever undone: what a failed publication
left on the fork is named in ``residual_refs``, and the next attempt continues from it."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, NoReturn, Optional

from ..foundation.ports import ChangeSummary
from ..foundation.vocabulary import BINDING_SEED_KEY
from ..trail import get_decision, query_decisions_in_append_order
from ..verification.delivery_target import DeliveryDecision, DeliveryRefused, DeliveryRoute, route_facts
from ..verification.land_gate import approval_status, publish_authorization
from . import publish_rules as core
from .forge import FORGE_ERRORS, entry_checkout, format_change_ref, repo_forge, repo_identity
from .git_ops import lookup_remote_branch
from .integration_mirror import IntegrationRefused, read_fork_default
from .publish_change import (
    create_via_forge, finish_published, local_preconditions, new_result, record_publish, shadow_refusal,
)
from .publish_remote import LOOKUP_TIMEOUT_S, push_commit, push_destination
from .publish_verify import unit_proof

# Patch seams (`factonio.repos._run_git`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]
# Neither may follow the user's configuration to another ref or repository.
_ONLY_THIS_REF = ("--no-follow-tags", "--recurse-submodules=no")

Current = Callable[[DeliveryDecision], tuple[dict[str, Any], DeliveryRoute]]
Result = dict[str, Any]


class _Stop(Exception):
    def __init__(self, check: str, message: str) -> None:
        super().__init__(message)
        self.check = check


def _stop(_outcome: str, check: str, message: str) -> NoReturn:
    """The ``finish`` of the shared checks while nothing is recorded yet."""
    raise _Stop(check, message)


class _Facts(NamedTuple):
    """One complete reading. ``fork_entry`` addresses the fork through the registered checkout; ``base_tip`` and
    ``head_tip`` are what the fork has now (``None``: confirmed absent); ``change`` is the open Change of these branches."""

    fork_entry: dict[str, Any]
    cwd: Path
    destination: str
    body: str
    base_sha: str
    base_tip: Optional[str]
    head_tip: Optional[str]
    change: Optional[ChangeSummary]


def publish_unit(decision: DeliveryDecision, current: Current, *, card_id: Optional[str] = None,
                 actor: Optional[str] = None) -> Result:
    """Publish the Unit of a cleared ``decision`` and record the one ``publish_change`` row. ``current`` resolves its
    registration and route again. ``refused`` means that nothing was written anywhere; ``published`` only that the Change
    was read back on the fork at exactly the verified commit and recorded."""
    route, terms = decision.route, dict(decision.terms)
    result = {**new_result(decision.head_sha, decision.change, route.base_branch, terms["draft"]), **route_facts(route),
              "repo": route.target_repo, "remote": route.remote, "base_sha": None, "base_created": False,
              "reconciled": False, "unconfirmed": False, "residual_refs": []}

    def finish(outcome: str, reason: str, error: Optional[str] = None) -> Result:
        return _finish(result, outcome, reason, error, slug=route.slug, card_id=card_id, actor=actor)

    try:
        return _deliver(decision, current, result, finish)
    except _Stop as stop:
        return finish("error" if _wrote(result) else "refused", stop.check, str(stop))
    except Exception as exc:  # whatever broke, what is already on the fork must be reported
        if not _wrote(result):
            raise
        result["unconfirmed"] = True
        return finish("error", "interrupted", f"The publication stopped after its first write ({type(exc).__name__}).")


def _wrote(result: Result) -> bool:
    return any(result[k] for k in ("base_created", "pushed", "created", "unconfirmed"))


def _finish(result: Result, outcome: str, reason: str, error: Optional[str], *, slug: str, card_id: Optional[str],
            actor: Optional[str]) -> Result:
    left = result["residual_refs"]
    if outcome == "published":
        result["residual_refs"] = []
    else:
        result["check"] = reason
        kept = ", ".join(f"{ref['branch']} at {ref['sha']}" for ref in left)
        result["error"] = f"{error} Left on {result['target_repo']}: {kept}." if kept else error
    result["refused"] = outcome == "refused"
    recorded = record_publish(result, outcome=outcome, reason=reason, repo_slug=slug, workstream=result["workstream"],
                              card_id=card_id, actor=actor)
    if not recorded and outcome != "refused":
        what = result.get("error") or f"Change {result['change_id']} ({result['url']}) is open on {result['target_repo']}"
        result.update(ok=False, published=False, recorded=False, residual_refs=left, check=result.get("check", "unrecorded"),
                      error=f"{what} The Decision Trail could not record this, so it does not count as published; "
                            "publish again once it can.")
    return result


def _deliver(decision: DeliveryDecision, current: Current, result: Result, finish: Callable[..., Result]) -> Result:
    route, terms, sha = decision.route, dict(decision.terms), str(decision.head_sha)

    def read(*, settled: bool = True) -> _Facts:
        found = _read(decision, current, result)
        if settled and found.base_tip is None:
            raise _Stop("base_missing", f"Base branch {route.base_branch!r} is not on {route.target_repo}.")
        return found

    facts = read(settled=False)
    if facts.base_tip is None:
        if read(settled=False) != facts:
            raise _Stop("changed", f"The state of {route.target_repo} changed meanwhile; try again.")
        _create_base(route, facts, result)
        facts = read()
    if facts.head_tip != sha:
        _push_head(route, facts, sha, result)
        facts = read()
    elif not result["pushed"]:
        _keep(result, decision.change, sha)
    if facts.head_tip != sha:
        raise _Stop("push_unconfirmed", f"Branch {decision.change!r} is not at {sha} on {route.target_repo} after the push.")
    if facts.change is not None:
        return _reconcile(facts, sha, terms["draft"], result, finish)
    return _open_change(decision, facts, result, finish)


def _open_change(decision: DeliveryDecision, facts: _Facts, result: Result, finish: Callable[..., Result]) -> Result:
    route, terms, sha = decision.route, dict(decision.terms), str(decision.head_sha)

    def created(outcome: str, reason: str, error: Optional[str] = None) -> Result:
        # A failed create may still have opened the Change (a timeout): only a listing without one says it did not.
        result["unconfirmed"] = outcome == "error" and (bool(result["created"]) or _maybe_opened(facts.fork_entry, route, sha))
        unknown = " Whether the Change was opened is not confirmed; publishing again picks it up." \
            if result["unconfirmed"] and not result["created"] else ""
        return finish(outcome, reason, f"{error}{unknown}" if error else error)

    return create_via_forge(created, result, facts.body, facts.fork_entry, target_base=str(route.base_branch),
                            clean_branch=decision.change, clean_title=terms["title"], draft=terms["draft"], sha=sha)


def _maybe_opened(fork_entry: Mapping[str, Any], route: DeliveryRoute, sha: str) -> bool:
    try:
        return _existing_change(fork_entry, route, sha) is not None
    except _Stop:
        return True


def _reconcile(facts: _Facts, sha: str, draft: bool, result: Result, finish: Callable[..., Result]) -> Result:
    """Record the Change that is already open for these branches instead of opening a second one."""
    change = facts.change
    assert change is not None
    result.update(change_id=change.change_id, url=change.url, draft=change.draft, state="OPEN", reconciled=True)
    if change.head_sha != sha or (draft and not change.draft):
        return finish("error", "readback_mismatch",
                      f"Change {change.change_id} is already open for this branch, but its forge reports head "
                      f"{change.head_sha or '?'} (draft={change.draft}), not {sha} (draft={draft}). Publish again once it does.")
    return finish_published(finish, result, facts.fork_entry, change.head_branch, sha)


# --- reading ------------------------------------------------------------------------------------------------------------


def _read(decision: DeliveryDecision, current: Current, result: Result) -> _Facts:
    """Every fact the next write depends on, read now; `_Stop` when one of them forbids or does not prove it."""
    route, terms, sha = decision.route, dict(decision.terms), str(decision.head_sha)
    try:
        entry, now = current(decision)
    except DeliveryRefused as exc:
        raise _Stop(exc.check, f"Refused before any further write: {exc}.") from None
    if now != route:
        raise _Stop("terms_changed", "The registration, policy or integration branch changed since this publication was "
                                     "cleared; request it again.")
    cwd, base = entry_checkout(entry), str(route.base_branch)
    if cwd is None:
        raise _Stop("missing_checkout", "The registered checkout is missing.")
    consent = {"publish_policy": route.policy, "approval": approval_status(decision.head_sha, sha)}
    body, _, _ = local_preconditions(_stop, result, entry, cwd, title=terms["title"], body=terms["body"], body_file=None,
                                     branch=decision.change, base=base, remote=str(route.remote), sha=sha, consent=consent)
    shadow_refusal(_stop, cwd, sha)
    refusal, proof = unit_proof(route.registered_repo, decision.change, sha, base, str(route.workstream))
    result["verification"] = proof or {"verified": False, "reason": refusal}
    # A Unit owes no specialist review: those judge the combined branch.
    allowed = publish_authorization(head_status="exact", local_verified=refusal is None, specialist_state="not_applicable",
                                    **consent)
    if not allowed.allowed:
        raise _Stop(allowed.check, refusal or allowed.reason)
    result["base_sha"] = base_sha = str(proof["base_sha"])
    _refuse_fork_default(entry, decision.change, base)
    fork_entry = {**entry, "repo": route.target_repo}
    destination = push_destination(fork_entry, cwd, str(route.remote))
    if destination is None:
        raise _Stop("fork", f"Remote {route.remote!r} does not push to exactly {route.target_repo}.")
    change = _existing_change(fork_entry, route, sha)
    base_tip = _tip(cwd, destination, base, route)
    if base_tip is None:
        _refuse_disappeared(route)
    elif base_tip != base_sha:
        raise _Stop("base_moved", f"Base branch {base!r} is at {base_tip} on {route.target_repo}, but this Unit was verified "
                                  f"against {base_sha}. Bring the local branch there and verify the Unit again.")
    head_tip = _tip(cwd, destination, decision.change, route)
    if head_tip not in (None, sha) and not _is_ancestor(cwd, str(head_tip), sha):
        raise _Stop("branch_conflict", f"Branch {decision.change!r} on {route.target_repo} is at {head_tip}, which {sha} does "
                                       "not contain; it is never overwritten.")
    return _Facts(fork_entry, cwd, destination, body, base_sha, base_tip, head_tip, change)


def _refuse_fork_default(entry: Mapping[str, Any], branch: str, base: str) -> None:
    try:
        default = read_fork_default(entry)
    except IntegrationRefused as exc:
        raise _Stop("fork", f"Refused: {exc}.") from None
    if default in (branch, base):
        raise _Stop("default_branch", f"{default!r} is the fork's default branch: a Unit is never published to it.")


def _tip(cwd: Path, destination: str, branch: str, route: DeliveryRoute) -> Optional[str]:
    """The commit of ``branch`` on the fork now; ``None`` only when the fork positively has no such branch."""
    state, sha = lookup_remote_branch(cwd, destination, branch, LOOKUP_TIMEOUT_S)
    if state not in (core.PRESENT, core.MISSING):
        raise _Stop("base_check_failed" if branch == route.base_branch else "branch_check_failed",
                    f"Branch {branch!r} cannot be read on {route.target_repo}, so whether it exists is unknown.")
    return sha


def _is_ancestor(cwd: Path, old: str, new: str) -> bool:
    """Whether ``new`` contains ``old``; a commit this checkout does not have is not contained."""
    try:
        return bool(_facade._run_git(["merge-base", "--is-ancestor", old, new], cwd=cwd).returncode == 0)
    except (OSError, subprocess.SubprocessError):
        return False


def _refuse_disappeared(route: DeliveryRoute) -> None:
    """Only the fork's first integration branch is created. One that was there when the Workstream was bound, or that an
    earlier publication saw there, was removed since; a binding that does not say so leaves it unknown."""
    try:
        binding = get_decision(str(route.binding_revision))
        rows = query_decisions_in_append_order(("publish_change",), workstream=None)
    except (sqlite3.Error, OSError):
        raise _Stop("state_unknown", "state_unknown: the recorded publications cannot be read.") from None
    if binding is None or binding["evidence"].get(BINDING_SEED_KEY) != "upstream":
        raise _Stop("base_disappeared", f"Base branch {route.base_branch!r} is not on {route.target_repo}, and the binding of "
                                        "this Workstream does not show that it never was. Restore it there, or clear and "
                                        "set the integration branch again.")
    where = (route.slug, route.target_repo, route.base_branch)
    for row in rows:
        ev = row["evidence"] if isinstance(row["evidence"], Mapping) else {}
        if (row["repo_slug"], ev.get("target_repo"), ev.get("base_branch")) == where \
                and (row["result"] == "published" or ev.get("base_created") is True):
            raise _Stop("base_disappeared", f"Base branch {route.base_branch!r} was on {route.target_repo} before and is gone. "
                                            "It is not created again: restore it there, then publish again.")


def _existing_change(fork_entry: Mapping[str, Any], route: DeliveryRoute, sha: str) -> Optional[ChangeSummary]:
    """The one open Change from the Unit's branch to the integration branch, both on the fork. One of this very commit that
    is closed or merged refuses: opening another would deliver it twice."""
    try:
        listed = repo_forge(fork_entry).list_changes(repo_identity(fork_entry), checkout=entry_checkout(fork_entry),
                                                     head_branch=route.source_branch)
    except FORGE_ERRORS:
        raise _Stop("change_check_failed", f"The Changes of {route.target_repo} cannot be read, so whether this one "
                                           "exists is unknown.") from None
    mine = [c for c in listed if c.is_cross_repository is not True
            and (c.head_branch, c.base_branch) == (route.source_branch, route.base_branch)]
    fork = route.target_repo.lower()
    if any((str(c.source_repo).lower(), str(c.target_repo).lower()) != (fork, fork) for c in mine):
        raise _Stop("change_unidentified", f"A Change of this branch on {route.target_repo} does not name both of its "
                                           "repositories, so whether it is this one is unknown.")
    done = next((c for c in mine if c.state != "open" and c.head_sha == sha), None)
    if done is not None:
        raise _Stop("change_settled", f"{format_change_ref(route.forge, done.change_id)} on {route.target_repo} already "
                                      f"delivered this commit and is {done.state}; no second Change is opened.")
    live = [c for c in mine if c.state == "open"]
    if len(live) > 1:
        raise _Stop("change_ambiguous", f"Several Changes of this branch are open on {route.target_repo}.")
    return live[0] if live else None


# --- writing ------------------------------------------------------------------------------------------------------------


def _keep(result: Result, branch: str, sha: str) -> None:
    result["residual_refs"].append({"repo": result["target_repo"], "branch": branch, "sha": sha})


def _seen(facts: _Facts, branch: str) -> tuple[str, Optional[str]]:
    return lookup_remote_branch(facts.cwd, facts.destination, branch, LOOKUP_TIMEOUT_S)


def _create_base(route: DeliveryRoute, facts: _Facts, result: Result) -> None:
    """Create the fork's integration branch at the verified base commit, leased on its absence: whoever creates it first
    wins, even at the same commit."""
    base, sha = str(route.base_branch), facts.base_sha
    error, printed = push_commit(facts.cwd, facts.destination, str(route.remote), sha, base, "--porcelain", *_ONLY_THIS_REF,
                                 f"--force-with-lease=refs/heads/{base}:{'0' * len(sha)}")
    if error is None and any(line.startswith("*\t") for line in printed.splitlines()):  # Git's mark of a new ref
        result["base_created"] = True
        _keep(result, base, sha)
        return
    state, tip = _seen(facts, base)
    if state == core.MISSING:
        raise _Stop("base_create_failed", f"Base branch {base!r} was not created on {route.target_repo}. {error}")
    if state == core.PRESENT and (error is None or tip != sha):
        raise _Stop("base_race", f"Base branch {base!r} was created on {route.target_repo} by somebody else meanwhile, at "
                                 f"{tip}. It was left as it is.")
    result["unconfirmed"] = True
    raise _Stop("base_unconfirmed", f"Whether this created base branch {base!r} on {route.target_repo} is not confirmed. {error}")


def _push_head(route: DeliveryRoute, facts: _Facts, sha: str, result: Result) -> None:
    """Push the verified commit to the Unit's branch. Never forced: Git refuses anything but a fast-forward."""
    branch = str(route.source_branch)
    error, _ = push_commit(facts.cwd, facts.destination, str(route.remote), sha, branch, *_ONLY_THIS_REF)
    state, tip = (core.PRESENT, sha) if error is None else _seen(facts, branch)
    if tip == sha:
        result["pushed"] = True
        _keep(result, branch, sha)
    if error is not None:
        result["unconfirmed"] = state == core.UNKNOWN
        unknown = " Whether the commit arrived is not confirmed." if state == core.UNKNOWN else ""
        raise _Stop("push_failed", f"{error}{unknown}")