"""Publishing for a bound Workstream (`verification.delivery_target`), never a write to ``origin``. A verified Unit goes to the
owner's integration fork (stage ``unit``): the first creation of the fork's integration branch, the exact push of the Unit
and its Change there. The combined release (stage ``release``) pushes nothing at all: it opens one Change from that branch,
which must already be at the verified commit on the fork, into the upstream default branch.

Everything is read and judged again (`_read`) before each write and once after the last push, so a write only follows a
complete, current set of facts and its effect is confirmed by the next reading. The caller's lock (`delivery_held`) keeps
bindings, registrations and other publications still meanwhile. Until then each lookup of the integration branch is recorded
before it is made and answered right after it (`_base_tip`). Before the first write, and again before a
Change is requested, the attempt itself is recorded (`_begin`), so an outcome that never reaches the Trail leaves a possible
effect there, never silence. A write that the remote did not certainly refuse stays ``unconfirmed`` until its effect shows
up: that nothing is there yet proves nothing. Nothing here is ever undone: what a failed publication left on the fork is
named in ``residual_refs``, and the next attempt continues from it."""

from __future__ import annotations

import sqlite3
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, NamedTuple, NoReturn, Optional, Sequence

from ..foundation.ports import ChangeSummary
from ..foundation.vocabulary import BINDING_SEED_KEY, PUBLISH_INTENT_DECISION, StateUnknown
from ..trail import get_decision, new_decision_id, query_decisions_in_append_order
from ..trail.integration import branch_seen_in, branch_seen_on_fork, recorded_lookup
from ..verification.delivery_target import DeliveryDecision, DeliveryRefused, DeliveryRoute, route_facts
from ..verification.land_gate import approval_status, publish_authorization
from . import publish_rules as core
from .forge import FORGE_ERRORS, entry_checkout, format_change_ref, repo_forge, repo_identity
from .git_ops import is_ancestor, lookup_remote_branch
from .integration_mirror import IntegrationRefused, read_fork_default
from .land_fork import UPSTREAM_REMOTE, owed_review, unit_evidence
from .publish_change import (
    create_via_forge, finish_published, local_preconditions, new_result, record_publish, shadow_refusal,
)
from .publish_remote import LOOKUP_TIMEOUT_S, push_commit, push_destination

# Neither may follow the user's configuration to another ref or repository.
_ONLY_THIS_REF = ("--no-follow-tags", "--recurse-submodules=no")
# What in a recorded publication says that the integration branch was on the fork. ``unconfirmed`` does too: it is only ever
# set once the branch was there, or when its own creation got no answer.
_BASE_SIGNS = ("base_seen", "base_created", "published", "unconfirmed")

Current = Callable[[DeliveryDecision], tuple[dict[str, Any], DeliveryRoute]]
Result = dict[str, Any]


class _Stop(Exception):
    """``change``: the Change the refusal is about, when it is a known one of this branch."""

    def __init__(self, check: str, message: str, change: Optional[ChangeSummary] = None) -> None:
        super().__init__(message)
        self.check, self.change = check, change


def _stop(_outcome: str, check: str, message: str) -> NoReturn:
    """The ``finish`` of the shared checks while nothing is recorded yet."""
    raise _Stop(check, message)


class _Facts(NamedTuple):
    """One complete reading. ``entry`` addresses the target repository through the registered checkout; ``base_tip`` is what
    that has now and ``head_tip`` what the fork has (``None``: confirmed absent); ``change`` is the open Change of these
    branches, ``listed`` the number of every Change the target has from the source branch."""

    entry: dict[str, Any]
    cwd: Path
    destination: str
    body: str
    base_sha: str
    base_tip: Optional[str]
    head_tip: Optional[str]
    change: Optional[ChangeSummary]
    listed: frozenset[Any]


def publish_bound(decision: DeliveryDecision, current: Current, *, card_id: Optional[str] = None,
                  actor: Optional[str] = None) -> Result:
    """Publish the Unit or the release of a cleared ``decision`` and record the one ``publish_change`` row, after
    the ``publish_intent`` rows of what it may write. ``current`` resolves its registration and route again. ``refused`` means that nothing was
    written to a forge; ``published`` only that the Change was read back there at exactly the verified commit and recorded."""
    route, terms = decision.route, dict(decision.terms)
    result = {**new_result(decision.head_sha, decision.change, route.base_branch, terms["draft"]), **route_facts(route),
              "repo": route.target_repo, "remote": route.remote, "base_sha": None, "base_seen": None, "base_created": False,
              "reconciled": False, "unconfirmed": False, "residual_refs": [], "changes_before": None,
              "attempt_id": None, "from_integration": _releases(route)}

    def begin(facts: _Facts, *, creating: bool = False) -> None:
        _begin(result, facts, creating=creating, slug=route.slug, card_id=card_id, actor=actor)

    def finish(outcome: str, reason: str, error: Optional[str] = None) -> Result:
        return _finish(result, outcome, reason, error, slug=route.slug, card_id=card_id, actor=actor)

    try:
        return (_release if _releases(route) else _deliver)(decision, current, result, begin, finish)
    except _Stop as stop:
        return finish("error" if _wrote(result) else "refused", stop.check, str(stop))
    except BaseException as exc:
        if not _wrote(result):  # keep what it saw; an interrupted write is left to the intent row
            result.update(ok=False, published=False)
            finish("refused", "interrupted", f"The publication stopped before any write ({type(exc).__name__}).")
        elif isinstance(exc, Exception):  # whatever broke, what is already on the fork must be reported
            result["unconfirmed"] = True
            return finish("error", "interrupted", f"The publication stopped after its first write ({type(exc).__name__}).")
        raise


def _releases(route: DeliveryRoute) -> bool:
    return route.stage == "release"


def _wrote(result: Result) -> bool:
    return any(result[k] for k in ("base_created", "pushed", "created", "unconfirmed"))


def _begin(result: Result, facts: _Facts, *, creating: bool, slug: str, card_id: Optional[str],
           actor: Optional[str]) -> None:
    """Record what this call is about to do, as if it may already have happened (``unconfirmed``), or refuse: an effect that
    the Trail could not name later must not happen. Only the row of ``creating`` a Change holds ``changes_before``, so the one
    before the pushes never stands for a creation. The outcome row settles both (`_attempts`)."""
    result["attempt_id"] = result["attempt_id"] or new_decision_id()
    change = facts.change
    intent = {**result, "unconfirmed": True, "changes_before": sorted(facts.listed) if creating else None,
              "change_id": change and change.change_id, "url": change and change.url}
    if not record_publish(intent, outcome="started", reason="started", repo_slug=slug, workstream=result["workstream"],
                          card_id=card_id, actor=actor, decision=PUBLISH_INTENT_DECISION):
        result["recorded"] = False
        kept = "no Change was opened on" if creating else "nothing was written to"
        raise _Stop("unrecorded", f"The Decision Trail cannot record this publication, so {kept} {result['target_repo']}; "
                                  "publish again once it can.")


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
    if recorded or result.get("recorded") is False:  # the latter: the error already says so
        return result
    if outcome == "refused":
        result.update(recorded=False, error=f"{result['error']} The Decision Trail could not record this refusal.")
    else:
        what = result.get("error") or f"Change {result['change_id']} ({result['url']}) is open on {result['target_repo']}"
        result.update(ok=False, published=False, recorded=False, residual_refs=left, check=result.get("check", "unrecorded"),
                      error=f"{what} The Decision Trail could not record this, so it does not count as published; "
                            "publish again once it can.")
    return result


def _deliver(decision: DeliveryDecision, current: Current, result: Result, begin: Callable[..., None],
             finish: Callable[..., Result]) -> Result:
    route, sha = decision.route, str(decision.head_sha)

    def read(*, settled: bool = True) -> _Facts:
        found = _read(decision, current, result)
        if settled and found.base_tip is None:
            raise _Stop("base_missing", f"Base branch {route.base_branch!r} is not on {route.target_repo}.")
        return found

    facts = read(settled=False)
    if facts.base_tip is None and read(settled=False) != facts:
        raise _Stop("changed", f"The state of {route.target_repo} changed meanwhile; try again.")
    begin(facts)
    if facts.base_tip is None:
        _create_base(route, facts, result)
        facts = read()
    if facts.head_tip != sha:
        _push_head(route, facts, sha, result)
        facts = read()
    elif not result["pushed"]:
        _keep(result, decision.change, sha)
    if facts.head_tip != sha:
        raise _Stop("push_unconfirmed", f"Branch {decision.change!r} is not at {sha} on {route.target_repo} after the push.")
    return _reconcile_or_open(decision, facts, result, begin, finish)


def _release(decision: DeliveryDecision, current: Current, result: Result, begin: Callable[..., None],
             finish: Callable[..., Result]) -> Result:
    """Open the release, or record the one that is open, which never changes what proves it (`round_scope`). `_read` held
    the fork to the verified commit; nothing is pushed."""
    return _reconcile_or_open(decision, _read(decision, current, result), result, begin, finish)


def _reconcile_or_open(decision: DeliveryDecision, facts: _Facts, result: Result, begin: Callable[..., None],
                       finish: Callable[..., Result]) -> Result:
    if facts.change is not None:
        return _reconcile(facts, str(decision.head_sha), dict(decision.terms)["draft"], result, finish)
    begin(facts, creating=True)
    return _open_change(decision, facts, result, finish)


def _open_change(decision: DeliveryDecision, facts: _Facts, result: Result, finish: Callable[..., Result]) -> Result:
    route, terms, sha = decision.route, dict(decision.terms), str(decision.head_sha)
    # From here on, until the forge answers, this call may have opened a Change (`_unsettled`).
    result.update(changes_before=sorted(facts.listed), unconfirmed=True)

    def created(outcome: str, reason: str, error: Optional[str] = None) -> Result:
        if outcome == "error":
            return finish(outcome, reason, f"{error}{_unanswered(facts, route, sha, result)}")
        result["unconfirmed"] = False
        return finish(outcome, reason, error)

    return create_via_forge(created, result, facts.body, facts.entry, target_base=str(route.base_branch),
                            clean_branch=decision.change, clean_title=terms["title"], draft=terms["draft"], sha=sha,
                            source=repo_identity({**facts.entry, "repo": route.source_repo}) if _releases(route) else None)


def _unanswered(facts: _Facts, route: DeliveryRoute, sha: str, result: Result) -> str:
    """What to add to the error of a failed creation. A new Change is kept in ``result`` by number and URL, whatever became
    of it. A listing without one settles nothing: unless the forge refused the request, it may still open it."""
    if result["created"]:
        return ""
    try:
        found = _existing_change(_list_changes(facts.entry, route), route, sha)
    except _Stop as stop:
        found = stop.change
    if found is not None:
        result.update(change_id=found.change_id, url=found.url, unconfirmed=True)
        return (f" {format_change_ref(route.forge, found.change_id)} ({found.url}) of this branch is on {route.target_repo} "
                "since, but that this call opened it is not confirmed; publishing again continues from it.")
    return " Whether the Change was opened is not confirmed; publishing again looks for it." if result["unconfirmed"] else ""


def _reconcile(facts: _Facts, sha: str, draft: bool, result: Result, finish: Callable[..., Result]) -> Result:
    """Record the Change that is already open for these branches instead of opening a second one."""
    change = facts.change
    assert change is not None
    result.update(change_id=change.change_id, url=change.url, draft=change.draft, state="OPEN", reconciled=True)
    if change.head_sha != sha or (draft and not change.draft):
        return finish("error", "readback_mismatch",
                      f"Change {change.change_id} is already open for this branch, but its forge reports head "
                      f"{change.head_sha or '?'} (draft={change.draft}), not {sha} (draft={draft}). Publish again once it does.")
    return finish_published(finish, result, facts.entry, change.head_branch, sha)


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
    target_entry = {**entry, "repo": route.target_repo}
    upstream_tip = _upstream_tip(target_entry, cwd, route, result) if _releases(route) else None
    base_sha = _proven_base(route, sha, consent, result, upstream_tip)
    shadow_refusal(_stop, cwd, base_sha)
    _refuse_fork_default(entry, decision.change, None if _releases(route) else base, result)
    destination = push_destination({**entry, "repo": route.source_repo}, cwd, str(route.remote))
    if destination is None:
        raise _Stop("fork", f"Remote {route.remote!r} does not push to exactly {route.source_repo}.")
    base_tip = upstream_tip or _base_tip(cwd, destination, route, result)
    listed = _list_changes(target_entry, route)
    change = _existing_change(listed, route, sha)
    if base_tip is None:
        _refuse_disappeared(route)
    elif base_tip != base_sha:
        raise _Stop("base_moved", f"Base branch {base!r} is at {base_tip} on {route.target_repo}, but this commit was verified "
                                  f"against {base_sha}. Bring the local branch there and verify it again.")
    head_tip = _tip(cwd, destination, decision.change, route, result)
    _judge_head(cwd, route, sha, head_tip)
    _refuse_pending(change, listed, route)
    return _Facts(target_entry, cwd, destination, body, base_sha, base_tip, head_tip, change,
                  frozenset(c.change_id for c in listed))


def _proven_base(route: DeliveryRoute, sha: str, consent: dict[str, Any], result: Result, upstream_tip: Optional[str]) -> str:
    """The base commit ``sha`` was verified against, once its proof and the ``consent`` facts allow publishing it. A release
    also owes journey evidence that is current today against ``upstream_tip``, as its landing does."""
    refusal, proof = unit_evidence(route, sha, upstream_tip=upstream_tip)
    result["verification"] = proof if refusal is None else {**proof, "verified": False, "reason": refusal}
    state, blocked = owed_review(route, {"branch": route.source_branch}, sha, proof, result)
    allowed = publish_authorization(head_status="exact", local_verified=refusal is None, specialist_state=state, **consent)
    if not allowed.allowed:
        raise _Stop(allowed.check, refusal or (f"Specialist review blocks publishing: {blocked}"
                                               if allowed.check == "specialist_review" else allowed.reason))
    result["base_sha"] = str(proof["base_sha"])
    return str(proof["base_sha"])


def _upstream_tip(entry: Mapping[str, Any], cwd: Path, route: DeliveryRoute, result: Result) -> str:
    """The commit of the upstream base branch now. A missing one is never created."""
    destination = push_destination(entry, cwd, UPSTREAM_REMOTE)
    if destination is None:
        raise _Stop("remote", f"Remote {UPSTREAM_REMOTE!r} does not reach exactly {route.target_repo}.")
    tip = _tip(cwd, destination, str(route.base_branch), route, result)
    if tip is None:
        raise _Stop("base_missing", core.base_missing_error(str(route.base_branch), route.target_repo))
    return tip


def _judge_head(cwd: Path, route: DeliveryRoute, sha: str, tip: Optional[str]) -> None:
    where = f"Branch {route.source_branch!r} on {route.source_repo}"
    if _releases(route):
        if tip != sha:
            raise _Stop("fork_head", f"{where} is {f'at {tip}' if tip else 'missing'}, not at the verified commit {sha}. A release "
                                     "never pushes it: bring the local branch to the fork's commit and verify that one.")
    elif tip not in (None, sha) and not is_ancestor(cwd, str(tip), sha):
        raise _Stop("branch_conflict", f"{where} is at {tip}, which {sha} does not contain; it is never overwritten.")


def _refuse_fork_default(entry: Mapping[str, Any], branch: str, base: Optional[str], result: Result) -> None:
    try:
        default = read_fork_default(entry)
    except IntegrationRefused as exc:
        result["kind"] = exc.kind
        raise _Stop("fork", f"Refused: {exc}.") from None
    if default in (branch, base):
        raise _Stop("default_branch", f"{default!r} is the fork's default branch: nothing is published to or from it.")


def _look(cwd: Path, destination: str, branch: str, result: Result) -> tuple[str, Optional[str]]:
    """`lookup_remote_branch` at ``destination``. ``result`` keeps what it showed: that the integration branch was there
    (``base_seen``, which `_refuse_disappeared` reads later), and where a branch left behind really is now."""
    state, tip = lookup_remote_branch(cwd, destination, branch, LOOKUP_TIMEOUT_S)
    if tip is not None and branch == result["base_branch"]:
        result["base_seen"] = tip
    if state in (core.PRESENT, core.MISSING):
        result["residual_refs"] = [{**ref, "sha": tip} if ref["branch"] == branch else ref
                                   for ref in result["residual_refs"] if tip is not None or ref["branch"] != branch]
    return state, tip


def _tip(cwd: Path, destination: str, branch: str, route: DeliveryRoute, result: Result) -> Optional[str]:
    """The commit of ``branch`` at ``destination`` now; ``None`` only when that positively has no such branch."""
    state, sha = _look(cwd, destination, branch, result)
    if state not in (core.PRESENT, core.MISSING):
        check, repo = ("base_check_failed", route.target_repo) if branch == route.base_branch else \
            ("branch_check_failed", route.source_repo)
        raise _Stop(check, f"Branch {branch!r} cannot be read on {repo}, so whether it exists is unknown.")
    return sha


def _base_tip(cwd: Path, destination: str, route: DeliveryRoute, result: Result) -> Optional[str]:
    """`_tip` of the integration branch, kept by the Trail whatever becomes of this call. Once the attempt itself is
    recorded (`_begin`), that row already counts as a sighting until its outcome names what was seen."""
    branch = str(route.base_branch)
    look = partial(_tip, cwd, destination, branch, route, result)
    if result["attempt_id"]:
        return look()
    try:
        return recorded_lookup(look, _Stop, repo_slug=route.slug, branch=branch, workstream=route.workstream,
                               fork={"forge": route.forge, "host": route.host, "remote": route.remote, "repo": route.target_repo})
    except StateUnknown:
        result["recorded"] = False
        raise _Stop("unrecorded", f"The Decision Trail cannot record a lookup of base branch {branch!r}, so {route.target_repo} "
                                  "was not asked for it and nothing was written there; publish again once it can.") from None


def _attempts(route: DeliveryRoute) -> list[Mapping[str, Any]]:
    """`_attempts_in` every publication recorded now."""
    try:
        rows = query_decisions_in_append_order(("publish_change", PUBLISH_INTENT_DECISION), workstream=None)
    except (sqlite3.Error, OSError):
        raise _Stop("state_unknown", "state_unknown: the recorded publications cannot be read.") from None
    return _attempts_in((row for row in rows if row["repo_slug"] == route.slug), str(route.base_branch), route.target_repo)


def _attempts_in(rows: Iterable[Mapping[str, Any]], base: str, fork_repo: str) -> list[Mapping[str, Any]]:
    """The evidence of every publication among ``rows`` of one Repository, failed and refused ones included, against this
    integration branch on this fork, whichever Workstream asked for it. What an intent (``intent``) saw always counts; what
    it may have done only until its outcome is recorded."""
    known = [(row, row["evidence"]) for row in rows if row["decision"] in ("publish_change", PUBLISH_INTENT_DECISION)
             and isinstance(row["evidence"], Mapping)]
    outcomes = {ev.get("attempt_id") for row, ev in known if row["decision"] != PUBLISH_INTENT_DECISION}
    found = [{**ev, "published": row["result"] == "published", "intent": intent,
              "unconfirmed": ev.get("unconfirmed") and not (intent and ev.get("attempt_id") in outcomes)}
             for row, ev in known for intent in (row["decision"] == PUBLISH_INTENT_DECISION,)]
    return [ev for ev in found if ev.get("base_branch") == base and str(ev.get("target_repo")).lower() == fork_repo.lower()]


def _refuse_disappeared(route: DeliveryRoute) -> None:
    """Only the fork's first integration branch is created. One that any binding, other request or earlier publication
    saw there, or may have seen or created there, was removed since; a binding that does not say where it was read from
    leaves it unknown."""
    base, fork_repo, attempts = str(route.base_branch), route.target_repo, _attempts(route)
    try:
        binding = get_decision(str(route.binding_revision))
        seen = branch_seen_on_fork(route.slug, base, fork_repo)
    except (sqlite3.Error, OSError):
        raise _Stop("state_unknown", "state_unknown: the recorded integration branches cannot be read.") from None
    why = first_base_refusal(base, fork_repo, seen or _shows_base(attempts), None if binding is None else binding["evidence"])
    if why is not None:
        raise _Stop("base_disappeared", why)


def _shows_base(attempts: Iterable[Mapping[str, Any]]) -> bool:
    return any(ev.get(sign) for ev in attempts for sign in _BASE_SIGNS)


def fork_base_seen(rows: Sequence[Mapping[str, Any]], base: str, fork_repo: str) -> bool:
    """Whether ``rows`` (`reserved_rows.fork_base_rows_on` of one Repository) say that ``base`` was on ``fork_repo`` or may
    have been."""
    return branch_seen_in(rows, base, fork_repo) or _shows_base(_attempts_in(rows, base, fork_repo))


def first_base_refusal(base: str, fork_repo: str, seen: bool, binding: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Why a publication does not create the missing integration branch ``base`` on the fork, else ``None``. ``seen``: it was
    there or may have been; ``binding``: the evidence of the Workstream's binding."""
    if seen:
        return (f"Base branch {base!r} is not on {fork_repo}, but was there before or may have been (a lookup or creation "
                "without a recorded answer, or a binding that does not say where it was read from). It is not created again: "
                "restore it there, then publish again, or have the owner set an integration branch with a new name.")
    if binding is None or binding.get(BINDING_SEED_KEY) != "upstream":
        return (f"Base branch {base!r} is not on {fork_repo}, and the binding of this Workstream does not show that it never "
                "was. Restore it there, then publish again, or have the owner set an integration branch with a new name.")
    return None


def _numbers(ev: Mapping[str, Any]) -> set[int]:
    """The number of the Change a recorded publication opened or found; a failed readback may have recorded only the URL."""
    number = str(ev.get("change_id") or str(ev.get("url") or "").rpartition("/")[2])
    return {int(number)} if number.isdecimal() else set()


def _unit_attempts(route: DeliveryRoute) -> list[Mapping[str, Any]]:
    return [ev for ev in _attempts(route) if ev.get("source_branch") == route.source_branch
            and str(ev.get("source_repo")).lower() == route.source_repo.lower()]


def _unsettled(attempts: list[Mapping[str, Any]]) -> list[set[int]]:
    """For each creation whose outcome was never learned, the Changes that were there before it: any other may be the one
    it opened. Only a Change that an outcome names, and that was not there before, accounts for it."""
    named = set[int]().union(*(_numbers(ev) for ev in attempts if not ev["intent"]))
    tries = [set(ev["changes_before"]) for ev in attempts if ev.get("unconfirmed") and isinstance(ev.get("changes_before"), list)]
    return [before for before in tries if named <= before]


def _refuse_pending(change: Optional[ChangeSummary], listed: list[ChangeSummary], route: DeliveryRoute) -> None:
    """While a creation got no answer and its Change is not listed, the forge may still open it: no second request. An open
    ``change`` needs none."""
    if change is None and any(before.issuperset(c.change_id for c in listed) for before in _unsettled(_unit_attempts(route))):
        raise _Stop("change_unconfirmed", f"An earlier publication asked {route.target_repo} for the Change of this branch and "
                                          "got no answer. It is not listed yet, but may still be opened, so no second one is "
                                          "requested. Publish again once it is there. If it never appears, open one from "
                                          f"{route.source_branch!r} to {route.base_branch!r} there, then publish again.")


def _list_changes(entry: Mapping[str, Any], route: DeliveryRoute) -> list[ChangeSummary]:
    """Every Change of the target repository from the fork's source branch, in any state and to any base. Upstream, other
    forks can use the same branch name: theirs are left out, but an open one whose fork is unknown is not."""
    try:
        listed = repo_forge(entry).list_changes(repo_identity(entry), checkout=entry_checkout(entry),
                                                head_branch=route.source_branch, name_sources=_releases(route))
    except FORGE_ERRORS:
        raise _Stop("change_check_failed", f"The Changes of {route.target_repo} cannot be read, so whether this one "
                                           "exists is unknown.") from None
    named = [c for c in listed if c.head_branch == route.source_branch]
    if _releases(route):
        return [c for c in named if str(c.source_repo).lower() == route.source_repo.lower()
                or c.source_repo is None and c.state == "open"]
    return [c for c in named if c.is_cross_repository is not True]


def _own_changes(listed: list[ChangeSummary], route: DeliveryRoute) -> list[ChangeSummary]:
    """Those of ``listed`` that may be this delivery: every open one, whatever its base, those to the route's base
    branch or recorded by an earlier publication, and those that an unanswered creation may have opened (`_unsettled`, the
    one of this very call included). A recorded one that is gone from there refuses."""
    attempts = _unit_attempts(route)
    recorded = set[int]().union(*map(_numbers, attempts))
    lost = sorted(recorded.difference(c.change_id for c in listed))
    if lost:
        raise _Stop("change_unidentified", f"{format_change_ref(route.forge, lost[0])} was recorded for this branch, but "
                                           f"{route.target_repo} does not list it as one of its own; no second Change is opened.")
    tries = _unsettled(attempts)
    return [c for c in listed if c.state == "open" or c.base_branch == route.base_branch or c.change_id in recorded
            or any(c.change_id not in known for known in tries)]


def _existing_change(listed: list[ChangeSummary], route: DeliveryRoute, sha: str) -> Optional[ChangeSummary]:
    """The one open Change from exactly the route's source branch to its base branch; ``None`` only when opening
    one repeats none that is listed. An open one to another base, or one of this very commit that is closed or merged,
    refuses: it is never changed, and another would deliver the commit twice."""
    mine, base, ends = _own_changes(listed, route), route.base_branch, (route.source_repo.lower(), route.target_repo.lower())
    if any((str(c.source_repo).lower(), str(c.target_repo).lower()) != ends for c in mine):
        raise _Stop("change_unidentified", f"A Change of this branch on {route.target_repo} does not name both of its "
                                           "repositories, so whether it is this one is unknown.")
    done = next((c for c in mine if c.state != "open" and c.head_sha == sha), None)
    if done is not None:
        raise _Stop("change_settled", f"{format_change_ref(route.forge, done.change_id)} on {route.target_repo} already "
                                      f"delivered this commit and is {done.state}; no second Change is opened.", done)
    live = sorted((c for c in mine if c.state == "open"), key=lambda c: c.base_branch == base)
    if live and live[0].base_branch != base:
        raise _Stop("change_conflict", f"{format_change_ref(route.forge, live[0].change_id)} of this branch is open on "
                                       f"{route.target_repo} against {live[0].base_branch!r}, not {base!r}. It is left as it is "
                                       f"and no second Change is opened: point it at {base!r}, then publish again.", live[0])
    if len(live) > 1:
        raise _Stop("change_ambiguous", f"Several Changes of this branch are open on {route.target_repo}.", live[0])
    return live[0] if live else None


# --- writing ------------------------------------------------------------------------------------------------------------


def _keep(result: Result, branch: str, sha: str) -> None:
    result["residual_refs"].append({"repo": result["target_repo"], "branch": branch, "sha": sha})


def _create_base(route: DeliveryRoute, facts: _Facts, result: Result) -> None:
    """Create the fork's integration branch at the verified base commit, leased on its absence: whoever creates it first
    wins, even at the same commit."""
    base, sha = str(route.base_branch), facts.base_sha
    result["unconfirmed"] = True  # until the fork answers, whatever stops this call
    pushed = push_commit(facts.cwd, facts.destination, str(route.remote), sha, base, "--porcelain", *_ONLY_THIS_REF,
                         f"--force-with-lease=refs/heads/{base}:{'0' * len(sha)}")
    if pushed.error is None and any(line.startswith("*\t") for line in pushed.printed.splitlines()):  # Git's mark of a new ref
        result.update(base_created=True, unconfirmed=False)
        _keep(result, base, sha)
        _look(facts.cwd, facts.destination, base, result)
        return
    state, tip = _look(facts.cwd, facts.destination, base, result)
    if state == core.MISSING and pushed.refused:
        result["unconfirmed"] = False
        raise _Stop("base_create_failed", f"Base branch {base!r} was not created on {route.target_repo}. {pushed.error}")
    if state == core.PRESENT and (pushed.error is None or tip != sha):
        result["unconfirmed"] = False
        raise _Stop("base_race", f"Base branch {base!r} was created on {route.target_repo} by somebody else meanwhile, at "
                                 f"{tip}. It was left as it is.")
    if tip is not None:  # there at this commit, whoever created it
        _keep(result, base, tip)
    raise _Stop("base_unconfirmed", f"Whether this created base branch {base!r} on {route.target_repo} is not confirmed. "
                                    f"{pushed.error or 'Git reported no new branch.'}")


def _push_head(route: DeliveryRoute, facts: _Facts, sha: str, result: Result) -> None:
    """Push the verified commit to the Unit's branch. Never forced: Git refuses anything but a fast-forward."""
    branch = str(route.source_branch)
    result["unconfirmed"] = True  # until the fork answers, whatever stops this call
    pushed = push_commit(facts.cwd, facts.destination, str(route.remote), sha, branch, *_ONLY_THIS_REF)
    state, tip = _look(facts.cwd, facts.destination, branch, result)
    result["unconfirmed"] = pushed.error is not None and not pushed.refused and tip != sha
    if pushed.error is None or tip == sha:
        result["pushed"] = True
        if state != core.MISSING:
            _keep(result, branch, tip or sha)
    if pushed.error is not None:
        unknown = " Whether the commit arrived is not confirmed." if result["unconfirmed"] else ""
        raise _Stop("push_failed", f"{pushed.error}{unknown}")
