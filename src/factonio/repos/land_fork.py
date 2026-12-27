"""Gating and landing one published Change of a bound Workstream (`verification.delivery_target`): a Unit on the owner's
integration fork (stage ``unit``), or the combined release upstream (stage ``release``), whose source only its recorded
publication names. The target's own Merge Gate, the pinned merge there, its live readback, the ``land_change`` row and the
local branch that follows.

The caller's lock (`delivery_held`) keeps bindings, registrations and other deliveries still meanwhile. The attempt is
recorded before the merge is requested (``started``), so one whose outcome never reaches the Trail is known at its exact head.
Only a Change the forge reports merged, from the published branch into exactly the route's base branch at the judged head,
settles the delivery. Anything else after the request is ``unconfirmed``, never merged. Landing again reads the live state
first, so a merged Change is only recorded and synchronized, never merged twice. The local integration branch follows
`integration_mirror`'s one rule: it is created or used, never moved. A release never touches it."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Optional

from ..foundation.ports import ChangeMerge, LandReq
from ..foundation.vocabulary import parse_iso, scrub_loosening_hints
from ..trail import log_decision_once, new_decision_id, query_decisions_in_append_order, record_transition
from ..trail.countersign import merged_landing
from ..verification.delivery_target import DeliveryDecision, DeliveryRefused, DeliveryRoute, route_facts
from ..verification.land_gate import SPECIALIST_CLEAR_STATES, approval_status, land_authorization, merge_gate_facts
from ..verification.rounds import SubjectClaim
from .bound_proof import (
    UNPROVEN, UPSTREAM_REMOTE as UPSTREAM_REMOTE, Proven, governing_round, owed_review as owed_review, release_hold,
    release_proof, unit_evidence as unit_evidence,
)
from .delivery_proof import retain_landing
from .forge import FORGE_ERRORS, entry_checkout, format_change_ref, repo_forge, repo_identity
from .git_ops import is_ancestor, sync_local_default_branch, verify_commit
from .integration_mirror import IntegrationRefused, fetch_commit, live_head, read_fork_default, refresh_local_mirror
from .land_evidence import deferral_gate, land_store_refusal
from .pr_gate import BoundChange, inspect_pr_gate, record_change_gate, split_conclusions
from .specialist_gate import specialist_row_evidence
from .worktrees import guarded_cleanup, housekeep_branch

_EVIDENCE_KEYS = (
    "change_id", "repo", "registered_repo", "head_sha", "expected_head_sha", "verified_head_sha", "landed_sha", "method",
    "delete_branch", "merged", "merged_at", "url", "target", "target_repo", "source_repo", "source_branch", "base_branch", "host",
    "workstream", "binding_revision", "base_sha", "verification", "local_synced", "local_sync_note", "reconciled",
    "unconfirmed", "attempt_id",
)
# Results of a ``land_change`` row that a landing writes once the Unit passed every check at the head it names.
_JUDGED = ("started", "unconfirmed", "merged")

Current = Callable[[DeliveryDecision], tuple[dict[str, Any], DeliveryRoute]]
Result = dict[str, Any]
Note = Callable[[str], bool]


class _Refused(Exception):
    def __init__(self, check: str, message: str) -> None:
        super().__init__(message)
        self.check = check


class _Fork(NamedTuple):
    """The registered ``entry``, the same one addressing the target repository, its checkout and the recorded
    ``publication``."""

    entry: dict[str, Any]
    target_entry: dict[str, Any]
    cwd: Path
    publication: Mapping[str, Any]


def recorded_publication(workstream: Optional[str], target: Any, repo: Optional[str], change: Any
                         ) -> Optional[Mapping[str, Any]]:
    """The newest successful ``publish_change`` evidence of ``workstream`` (``None``: of any) for ``change`` on exactly
    ``target`` and its Repository (two Repositories can hold the same Change number)."""
    try:
        rows = query_decisions_in_append_order(("publish_change",), workstream=workstream)
    except (sqlite3.Error, OSError) as exc:
        raise DeliveryRefused("state_unknown", "state_unknown: the recorded publications cannot be read") from exc
    want = (target, str(repo or "").lower(), change)
    found = [r["evidence"] for r in rows if r["result"] == "published" and isinstance(r["evidence"], Mapping)
             and (r["evidence"].get("target"), str(r["evidence"].get("target_repo") or "").lower(),
                  r["evidence"].get("change_id")) == want]
    return found[-1] if found else None


# --- the read-only gate -------------------------------------------------------------------------------------------------


def _releases(route: DeliveryRoute) -> bool:
    return route.stage == "release"


def _base_remote(route: DeliveryRoute) -> str:
    return UPSTREAM_REMOTE if _releases(route) else str(route.remote)


def _base_tip(cwd: Path, route: DeliveryRoute) -> str:
    """The live commit of the base branch on the target repository, brought into the object store; no ref moves."""
    remote, base = _base_remote(route), str(route.base_branch)
    tip = live_head(cwd, remote, base)
    if tip is None:
        raise IntegrationRefused("conflict", f"base branch {base!r} is not on {route.target_repo}")
    fetch_commit(cwd, remote, base, tip)
    return tip


def _checkout(entry: Mapping[str, Any]) -> Path:
    cwd = entry_checkout(entry)
    if cwd is None:
        raise IntegrationRefused("conflict", "the registered checkout is missing")
    return cwd


def _bound_change(entry: dict[str, Any], route: DeliveryRoute, tip: str, source: Optional[str], base_sha: Any) -> BoundChange:
    return BoundChange(entry, str(route.base_branch), tip, source, base_sha,
                       source_repo=route.source_repo if _releases(route) else None)


def _verified_base(route: DeliveryRoute, change: int, publication: Mapping[str, Any], verified: Optional[str]) -> Any:
    """The base commit that ``verified`` was verified against: that of the round governing a release when it is about that
    commit, as for a landing; else that of the ``publication``."""
    if _releases(route) and verified:
        _, head, base = governing_round(route, change, publication)
        if head == verified.lower():
            return base
    return publication.get("base_sha")


def inspect_change(entry: Mapping[str, Any], route: DeliveryRoute, change_id: int, *, verified_head_sha: Optional[str] = None,
                   source: Optional[str] = "change_gate", record_trail: bool = True, card_id: Optional[str] = None,
                   actor: Optional[str] = None, as_published: bool = False) -> dict[str, Any]:
    """The Merge Gate of ``change_id`` on the target repository for the Workstream of ``route``. It changes nothing there; a
    ready one still needs its proof and the target's merge policy to land. Only a published release has a gate.
    ``as_published``: one that went to an earlier integration branch is held against that one, which may be gone by now."""
    try:
        cwd = _checkout(entry)
        read_fork_default(entry)
        publication = recorded_publication(route.workstream, route.target, route.target_repo, change_id) or {}
        if _releases(route) and publication.get("binding_revision") != route.binding_revision:
            raise DeliveryRefused("publication", "no publication of this Change is recorded under the current integration branch")
        earlier = as_published and publication.get("base_branch") not in (None, route.base_branch)
        if earlier:
            route = replace(route, base_branch=publication["base_branch"])
        bound = _bound_change({**entry, "repo": route.target_repo}, route,
                              str(publication.get("base_sha")) if earlier else _base_tip(cwd, route),
                              publication.get("source_branch"),
                              _verified_base(route, change_id, publication, verified_head_sha))
    except (IntegrationRefused, DeliveryRefused) as exc:
        gate: dict[str, Any] = {"ok": False, "forge": route.forge, "repo": route.target_repo, "change_id": change_id,
                                "pr_number": change_id, "target": route.target, "target_repo": route.target_repo,
                                "ready_to_merge": False, "error": f"The {'release' if _releases(route) else 'fork'} cannot be inspected: {exc}."}
        if record_trail:
            record_change_gate(route.slug, change_id, gate, workstream=route.workstream, card_id=card_id, actor=actor)
        return gate
    return inspect_pr_gate(route.slug, change_id, verified_head_sha=verified_head_sha, remote=str(route.remote), source=source,
                           record_trail=record_trail, workstream=route.workstream, card_id=card_id,
                           actor=actor or "orchestrator", bound=bound)


# --- landing ------------------------------------------------------------------------------------------------------------


def land_bound(decision: DeliveryDecision, current: Current, *, card_id: Optional[str] = None,
               actor: Optional[str] = None) -> Result:
    """Land the Change of a cleared ``decision`` on its target repository. ``current`` resolves its registration and route again.
    ``merged`` is only what the forge confirms; ``ok`` also needs the ``land_change`` row. ``local_synced: false`` with a
    ``hold`` says what the owner still has to do for the local base branch, whose work is never touched."""
    route, terms = decision.route, dict(decision.terms)
    result: Result = {
        "ok": False, "merged": False, "queued": False, "refused": False, "unconfirmed": False, "reconciled": False,
        "forge": route.forge, "repo": route.target_repo, "registered_repo": route.registered_repo,
        "change_id": terms["change_id"], "head_sha": None, "expected_head_sha": decision.head_sha, "verified_head_sha": None,
        "landed_sha": None, "merged_at": None, "method": terms["method"], "delete_branch": terms["delete_branch"], "url": None,
        "error": None, "base_sha": None, "verification": None, "local_synced": False, "local_sync_note": None,
        "attempt_id": None, **route_facts(route)}

    def note(outcome: str) -> bool:
        return _record(result, outcome, route.slug, terms, card_id=card_id, actor=actor)

    try:
        return _land(decision, current, result, note)
    except (_Refused, IntegrationRefused, DeliveryRefused) as stop:
        check = "fork" if isinstance(stop, IntegrationRefused) else stop.check
        result.update(refused=True, check=check, error=f"Refused: {str(stop).rstrip('.')}.")
        if isinstance(stop, IntegrationRefused):
            result["kind"] = stop.kind
        if check not in ("state_unknown", "unrecorded"):
            note("refused")
        return result
    except Exception as exc:
        if not (result["unconfirmed"] or result["merged"]):
            raise
        if result["attempt_id"] is None:  # merged by somebody else: no landing of ours was judged, so no row says so
            result.update(refused=True, check="state_unknown", error=(
                f"Refused: state_unknown: {_ref(decision)} is already merged, but what verifies it could not be read or recorded "
                f"({type(exc).__name__}). Land it again to continue."))
            return result
        return _unconfirmed(result, note, f"The landing stopped after the merge was requested ({type(exc).__name__})")


def _unconfirmed(result: Result, note: Note, why: str) -> Result:
    ref, repo = format_change_ref(result["forge"], result["change_id"]), result["target_repo"]
    result.update(ok=False, unconfirmed=not result["merged"], check="unconfirmed",
                  error=f"{why.rstrip('.')}. " + ("" if result["merged"] else f"Whether {ref} is or will still be merged on {repo} "
                        "is not confirmed, so it does not count as landed. ")
                  + "Land it again to continue: that reads the live state first and never merges twice.")
    note("unconfirmed")
    return result


def _record(result: Result, outcome: str, slug: str, terms: Mapping[str, Any], *, card_id: Optional[str],
            actor: Optional[str]) -> bool:
    """Append one ``land_change`` row, a merged one at most once per Workstream and binding; whether the Trail has it. A
    direct landing of the same Change, by a registration of the fork itself, settles no Unit and does not count."""
    ref = format_change_ref(result["forge"], result["change_id"])
    said = f"{ref} on {result['target_repo']}: {outcome}"
    evidence = {k: result.get(k) for k in _EVIDENCE_KEYS}
    evidence["gate"] = {"check": result.get("check") or outcome, "merged": result["merged"]}
    evidence.update(specialist_row_evidence(result.get("specialist_review")))
    evidence.update({k: result[k] for k in ("worktree_cleanup",) if k in result})
    if terms["allow_patch_continuity"]:
        evidence["allow_patch_continuity"] = True
    row: dict[str, Any] = {
        "workstream": result["workstream"], "repo_slug": slug, "phase": "merge", "card_id": card_id or "",
        "actor": actor or "orchestrator", "why": scrub_loosening_hints(str(result["error"] or said), said)[:500],
        "evidence": evidence, "result": outcome}
    if outcome != "merged":
        return record_transition("land_change", **row) is not None
    try:
        log_decision_once("land_change", existing=lambda conn: (
            merged_landing(conn, result["target_repo"], result["change_id"], **{k: result[k] for k in (
                "target", "workstream", "binding_revision")}) or {}).get("id"), **row)
    except (sqlite3.Error, OSError, ValueError):
        return False
    return True


def _land(decision: DeliveryDecision, current: Current, result: Result, note: Note) -> Result:
    fork = _open(decision, current)
    live = _live(fork, decision.route, result["change_id"])
    result["url"] = live.url
    if live.state == "merged":
        return _reconcile(decision, fork, live, result, note)
    if live.state != "open":
        raise _Refused("change_closed", f"{_ref(decision)} is {live.state}, not open")
    head, tip = _judge(decision, fork, result)
    _recheck(decision, current, fork, head, tip)
    result["attempt_id"] = new_decision_id()
    if not note("started"):
        raise _Refused("unrecorded", "the Decision Trail cannot record this landing, so nothing was merged; land it again once "
                                     "it can")
    result["unconfirmed"] = True  # until the forge confirms it, whatever stops this call
    failure = _merge(decision, fork, head)
    try:
        after = _live(fork, decision.route, result["change_id"])
    except _Refused as exc:
        return _unconfirmed(result, note, f"{failure or 'The merge was requested'}; {exc}")
    if after.state != "merged":
        return _unconfirmed(result, note, failure or "The forge accepted the request, but does not report the Change merged")
    result.update(unconfirmed=False, merged=True)
    if _releases(decision.route) and _displaced(decision.route, after, head) is None:
        try:  # upstream can move after the last check: no forge pins a merge to a base commit
            _, unproven = _merged_proof(fork, decision.route, after, head, result["verified_head_sha"])
        except (IntegrationRefused, DeliveryRefused) as exc:
            return _unconfirmed(result, note, f"{_ref(decision)} is merged, but what verifies it cannot be read: {exc}")
        if unproven is not None:
            result["verification"] = {"verified": False, "reason": unproven}
            raise _unverified(decision, unproven)
    return _settle(decision, fork, after, head, result, note)


def _what(route: DeliveryRoute) -> str:
    return "release" if _releases(route) else "Unit"


def _ref(decision: DeliveryDecision) -> str:
    return f"{format_change_ref(decision.route.forge, dict(decision.terms)['change_id'])} on {decision.route.target_repo}"


def _unchanged(decision: DeliveryDecision, current: Current) -> dict[str, Any]:
    entry, now = current(decision)
    if now != decision.route:
        raise _Refused("terms_changed", "the registration, policy, publication or integration branch changed since this "
                                        "landing was cleared; request it again")
    return entry


def _open(decision: DeliveryDecision, current: Current) -> _Fork:
    route = decision.route
    entry = _unchanged(decision, current)
    cwd = _checkout(entry)
    if read_fork_default(entry) in (route.source_branch, None if _releases(route) else route.base_branch):
        raise _Refused("default_branch", "the fork's default branch is neither an integration nor a Unit branch")
    publication = recorded_publication(route.workstream, route.target, route.target_repo, dict(decision.terms)["change_id"])
    if publication is None:
        raise _Refused("publication", f"no publication of {_ref(decision)} is recorded")
    return _Fork(entry, {**entry, "repo": route.target_repo}, cwd, publication)


def _prove(fork: _Fork, route: DeliveryRoute, change: int, base: Optional[str], *, moved_base: bool,
           merged_on: Optional[date] = None) -> Proven:
    """What proves this delivery now. A Unit's proof is about the published commit, a release's about the commit its governing
    round judged. Only a Unit's base can be held to the verified commit: the Merge Gate judges how far upstream moved.
    ``base``: the upstream commit the journeys of a release must have been measured against, ``merged_on``: the day a merged
    Change merged (`release_hold`)."""
    if _releases(route):
        return release_proof(fork.entry, route, change, fork.publication, base, merged_on)
    verified = str(fork.publication.get("head_sha"))
    refusal, proof = unit_evidence(route, verified, moved_base=moved_base, landing=fork.cwd, merged_on=merged_on)
    # `unit_evidence` already holds the round to the Repository's rigor.
    return Proven(refusal, verified, proof, UNPROVEN if refusal else {**UNPROVEN, "verify_state": "pass"})


def _live(fork: _Fork, route: DeliveryRoute, change_id: int) -> ChangeMerge:
    try:
        return repo_forge(fork.target_entry).inspect_merge(repo_identity(fork.target_entry), change_id,
                                                         full=_releases(route))
    except FORGE_ERRORS:
        raise _Refused("change_check_failed", f"{format_change_ref(route.forge, change_id)} on {route.target_repo} cannot be "
                                              "read") from None


def _displaced(route: DeliveryRoute, live: ChangeMerge, head: str) -> Optional[str]:
    """How ``live`` is not the Change that was judged: its branches, its source repository or its head."""
    release = _releases(route)
    at_home = live.is_cross_repository is release and (
        not release or str(live.source_repo).lower() == route.source_repo.lower())
    if not at_home or (live.head_branch, live.base_branch) != (route.source_branch, route.base_branch):
        return (f"it goes from {live.head_branch!r} of {live.source_repo or 'an unconfirmed repository'} to {live.base_branch!r}, "
                f"not from {route.source_branch!r} of {route.source_repo} to {route.base_branch!r}")
    return None if live.head_sha == head else f"its head is {live.head_sha or 'unknown'}, not {head}"


def _judge(decision: DeliveryDecision, fork: _Fork, result: Result) -> tuple[str, str]:
    """``(live head, base branch commit)`` once every rule allows landing exactly that head now. Without
    ``allow_patch_continuity`` that is the verified commit, a Unit's on the base commit it was verified against. With it, only
    the patch must be the verified one: the head may be a clean rebase, and the drift rules judge a base that moved."""
    route, moved, change = decision.route, dict(decision.terms)["allow_patch_continuity"], result["change_id"]
    tip = _base_tip(fork.cwd, route)
    proven = _prove(fork, route, change, tip, moved_base=moved)
    unproven, proof, verified = proven.refusal, proven.record, proven.head
    result.update(verified_head_sha=verified, base_sha=proof.get("base_sha"),
                  verification=proof or {"verified": False, "reason": unproven})
    conclusions, gate = split_conclusions(inspect_pr_gate(
        route.slug, change, verified_head_sha=verified, remote=str(route.remote), record_trail=False,
        merge_pinned=True, source="land_change", raw_conclusions=True,
        bound=_bound_change(fork.target_entry, route, tip, route.source_branch, proof.get("base_sha"))))
    head = str(gate.get("head_sha"))
    result.update(gate=gate, head_sha=gate.get("head_sha"), url=gate.get("url") or result["url"])
    if not gate.get("ok"):
        raise _Refused("merge_gate", str(gate.get("error") or "the Merge Gate inspection failed"))
    facts = {**merge_gate_facts(gate), "head_status": "exact" if _head_fits(decision, gate, verified) else "stale",
             "merge_policy": route.policy, "approval": approval_status(decision.head_sha, head)}
    unproven = unproven or _unsettled(route, change, tip, head, proven, moved_base=moved)
    # The Behavior Checks judged the verified commit; the checks they deferred to are the live head's.
    target = _target(route, change)
    judged, unreadable = deferral_gate(facts, {**gate, "head_sha": verified}, route.registered_repo, target,
                                       forge=route.forge, conclusions=conclusions)
    unproven = unproven or unreadable or land_store_refusal(route.registered_repo, target, SubjectClaim(route.workstream))
    # Patch continuity carries no specialist review to another commit.
    state, blocked = owed_review(route, target, head, proof, result)
    allowed = land_authorization(**facts, **(proven.facts if unproven is None else UNPROVEN), specialist_state=state)
    if not allowed.allowed:
        raise _Refused(allowed.check, f"specialist review blocks landing: {blocked}" if allowed.check == "specialist_review" else
                       _why(allowed.check, allowed.reason, decision, judged, unproven, verified, head))
    return head, tip


def _target(route: DeliveryRoute, change: int) -> dict[str, Any]:
    """What the Verification records of this delivery are kept under. A Change number of the fork names none of them."""
    return {"pr_number": change} if _releases(route) else {"branch": str(route.source_branch)}


def _unsettled(route: DeliveryRoute, change: int, tip: Optional[str], head: str, proven: Proven, *, moved_base: bool,
               merged_on: Optional[date] = None) -> Optional[str]:
    """Why a passing round does not cover the live state: a Unit's base that moved, or what holds a release at a live head
    other than the verified one. ``tip``: the base commit its journeys are held to, ``merged_on`` the day (`release_hold`)."""
    if _releases(route):
        return None if head == proven.head else release_hold(route, change, head, proven.opened, tip, merged_on)
    if moved_base or tip == proven.record["base_sha"]:
        return None
    return (f"integration branch {route.base_branch!r} is at {tip} on {route.target_repo}, but this Unit was verified against "
            f"{proven.record['base_sha']}. Bring the local branch there and verify the Unit again")


def _head_fits(decision: DeliveryDecision, gate: Mapping[str, Any], verified: str) -> bool:
    """Whether the live head may land: the verified commit, or with ``allow_patch_continuity`` a proven clean rebase of it.
    The request always names the live head: an approval of an earlier commit covers no later one."""
    head, continuity = gate.get("head_sha"), gate.get("patch_continuity")
    if decision.head_sha != head:
        return False
    return head == verified or bool(dict(decision.terms)["allow_patch_continuity"] and isinstance(continuity, Mapping)
                                    and continuity.get("continuous") is True)


def _why(check: str, reason: str, decision: DeliveryDecision, gate: Mapping[str, Any], unproven: Optional[str], verified: str,
         head: str) -> str:
    if check == "head_mismatch":
        continuity = gate.get("patch_continuity") or {}
        patch = "" if head == verified else f" (patch continuity: {continuity.get('reason') or continuity.get('error') or 'unknown'})"
        return (f"HEAD mismatch: the landing names {decision.head_sha} and the verified commit is {verified}, but "
                f"{_ref(decision)} is at {head}{patch}")
    if check in ("merge_gate", "conflict"):
        return f"{_ref(decision)} failed the Merge Gate: " + "; ".join(gate.get("blockers") or [reason])
    return (unproven or reason) if check == "verify_state" else reason


def _recheck(decision: DeliveryDecision, current: Current, fork: _Fork, head: str, tip: str) -> None:
    """Right before the merge, which the forge can pin to a head only: the terms, both branches and the base commit."""
    route = decision.route
    _unchanged(decision, current)
    live = _live(fork, route, dict(decision.terms)["change_id"])
    moved = _displaced(route, live, head) or (None if live.state == "open" else f"it is {live.state}")
    if moved is None and live_head(fork.cwd, _base_remote(route), str(route.base_branch)) != tip:
        moved = f"{route.base_branch!r} is no longer at {tip}"
    if moved is not None:
        raise _Refused("changed", f"{_ref(decision)} changed meanwhile: {moved}")


def _merge(decision: DeliveryDecision, fork: _Fork, head: str) -> Optional[str]:
    """Request the merge, pinned to ``head``; what the forge said against it. Neither branch is ever asked to be deleted."""
    terms = dict(decision.terms)
    try:
        landed = repo_forge(fork.target_entry).land_change(LandReq(
            repo=repo_identity(fork.target_entry), change_id=terms["change_id"], expected_head_sha=head, method=terms["method"],
            base_branch=decision.route.base_branch, delete_branch=False, checkout=fork.cwd))
    except FORGE_ERRORS as exc:
        return f"The merge request failed: {exc}"
    return None if landed.merged else f"The forge did not confirm the merge: {landed.error}"


def _reconcile(decision: DeliveryDecision, fork: _Fork, live: ChangeMerge, result: Result, note: Note) -> Result:
    """A Change that is merged already: nothing is merged. It settles the delivery when its round still passes and that
    head is the verified commit, or one an earlier landing of this Workstream judged (a clean rebase). Only a landing recorded
    as merged needs no new look: a later rejection does not undo it."""
    route, head, change = decision.route, live.head_sha, result["change_id"]
    result.update(merged=True, reconciled=True, head_sha=head)
    judged, confirmed = _judged(route, change, head)
    proven, unproven = (None, None) if confirmed else _merged_proof(
        fork, route, live, head, str(judged["verified_head_sha"]) if judged else head)
    verified = str(proven.head if proven else judged["verified_head_sha"] if judged else head)
    result["verified_head_sha"] = verified
    if decision.head_sha not in (head, verified):
        raise _Refused("head_mismatch", f"{_ref(decision)} was merged at {head}, not {decision.head_sha}")
    if judged and confirmed:
        result.update({k: judged.get(k) for k in ("base_sha", "verification", "attempt_id")})
    elif proven is not None:
        result.update(base_sha=proven.record.get("base_sha"), verification=proven.record or {"verified": False, "reason": unproven})
        state, blocked = owed_review(route, _target(route, change), head, proven.record, result)
        unproven = unproven or (None if state in SPECIALIST_CLEAR_STATES else blocked)
        if unproven is not None:
            raise _unverified(decision, unproven)
        same = judged is not None and judged["verification"].get("round_id") == proven.record.get("round_id")
        result["attempt_id"] = judged["attempt_id"] if judged and same else None  # an attempt of another round proves nothing
    return _settle(decision, fork, live, head, result, note)


def _merged_proof(fork: _Fork, route: DeliveryRoute, live: ChangeMerge, head: str, verified: str
                  ) -> tuple[Proven, Optional[str]]:
    """What proves the merged Change ``live``, and why that does not cover its merge at ``head`` (``None``: it does), its
    journey ceilings on the day of the merge and for a release its journeys against the upstream base right before it.
    ``verified``: the commit judged before."""
    change, day = int(live.change_id), _merge_day(live.merged_at)
    before = _base_before(fork, route, live) if _releases(route) else None
    proven = _prove(fork, route, change, before, moved_base=True, merged_on=day)
    if proven.head not in (head, verified):
        return proven, f"it was merged at {head}, but the verified commit is {proven.head}"
    unproven = proven.refusal or _unsettled(route, change, before, head, proven, moved_base=True, merged_on=day)
    if unproven and before is not None and live.base_sha is None and "measured against base" in unproven:
        unproven += (". The forge does not list the upstream commit from before this merge, or not yet, so a later one may have "
                     "been compared: land it again to look again")
    return proven, unproven


def _merge_day(merged_at: Optional[str]) -> Optional[date]:
    """The UTC day of a forge's ``merged_at``; ``None`` when it names none."""
    try:
        return parse_iso(merged_at or "").date()
    except ValueError:
        return None


def _unverified(decision: DeliveryDecision, unproven: str) -> _Refused:
    return _Refused("verify_state", f"{_ref(decision)} is already merged, but not by a verified landing: {unproven}. It does not "
                                    f"settle the {_what(decision.route)}")


def _base_before(fork: _Fork, route: DeliveryRoute, live: ChangeMerge) -> str:
    """The upstream base commit that the merge of ``live`` landed on, whoever asked for it: the one the forge names, else the
    first parent of the commit it landed as. The commits alone never tell which of them upstream already had. Without either
    it is the live tip. Both fallbacks can only be later than the true base, so in doubt earlier journeys count as stale.
    shortcut: a rebase or fast-forward of several commits that the forge names no base for (merge queue, not recorded yet)
    stays unsettled until it does; read another record of its branch history if that turns up."""
    tip = _base_tip(fork.cwd, route)  # brings the merge into the object store
    return live.base_sha or (verify_commit(fork.cwd, f"{live.merge_sha}^1") if live.merge_sha else None) or tip


def _judged(route: DeliveryRoute, change_id: int, head: str) -> tuple[Optional[Mapping[str, Any]], bool]:
    """``(evidence, whether it is recorded as merged)`` of the landing of this Workstream that judged the Change at exactly
    ``head`` under the current binding: a merged one, else the newest. A row that does not show the passing round and the
    attempt it belongs to proves nothing, whatever its result; only a recorded merge by somebody else has no attempt."""
    try:
        rows = query_decisions_in_append_order(("land_change",), workstream=route.workstream)
    except (sqlite3.Error, OSError):
        raise _Refused("state_unknown", "state_unknown: the recorded landings cannot be read") from None
    want = {"target": route.target, "target_repo": route.target_repo, "workstream": route.workstream,
            "binding_revision": route.binding_revision, "change_id": change_id, "head_sha": head}
    found = [(row["result"] == "merged", ev) for row in rows for ev in (row["evidence"],)
             if row["result"] in _JUDGED and isinstance(ev, Mapping) and all(ev.get(k) == v for k, v in want.items())
             and _passed(ev, merged=row["result"] == "merged")]
    confirmed, evidence = max(reversed(found), key=lambda f: f[0], default=(False, None))
    return evidence, confirmed


def _passed(evidence: Mapping[str, Any], *, merged: bool) -> bool:
    """Whether a ``land_change`` row names the attempt it belongs to (``merged`` by somebody else, it has none), the verified
    commit and the round that passed it."""
    proof, attempt = evidence.get("verification"), evidence.get("attempt_id")
    by_somebody_else = merged and evidence.get("reconciled") is True and attempt is None
    named = [evidence.get("verified_head_sha"), *([] if by_somebody_else else [attempt])]
    return isinstance(proof, Mapping) and proof.get("verified") is True and all(isinstance(v, str) and v for v in named)


def _settle(decision: DeliveryDecision, fork: _Fork, live: ChangeMerge, head: str, result: Result, note: Note) -> Result:
    route = decision.route
    result.update(merged=True, landed_sha=live.merge_sha or live.head_sha, merged_at=live.merged_at)
    displaced = _displaced(route, live, head)
    if displaced is not None:
        result.update(check="readback_mismatch", error=f"{_ref(decision)} was merged, but {displaced}. It does not settle the "
                                                       f"{_what(route)}; do not land it again.")
        note("error")
        return result
    _sync(fork, route, result)
    if result["delete_branch"] and not _releases(route):  # the Unit's local branch only: every other branch stays
        result["worktree_cleanup"] = guarded_cleanup(fork.entry, route.source_branch, lambda: housekeep_branch(
            fork.entry, str(route.source_branch), result["verified_head_sha"], trigger="land", delete_branch=True))
    if _kept(fork, result, note):
        result["ok"] = True
    else:
        result.update(trail_recorded=False, check="unrecorded", error=(
            f"{_ref(decision)} is merged, but the Decision Trail could not record it, so the {_what(route)} is not settled. Land it "
            "again once it can: that only records it."))
    return result


def _kept(fork: _Fork, result: Result, note: Note) -> bool:
    """Whether the Trail has the merged row, and before it what this landing shows of the releases that contain it, or that it
    contains: without that the row waits too, so landing again records both."""
    try:
        with retain_landing(fork.entry, result):
            return note("merged")
    except (sqlite3.Error, OSError):
        return False


def _sync(fork: _Fork, route: DeliveryRoute, result: Result) -> None:
    """Bring the local integration branch to the fork's tip where that needs no move; else ``hold`` says why not. After a
    release the local default branch is fast-forwarded as after any other landing upstream."""
    base = str(route.base_branch)
    if _releases(route):
        synced, note = sync_local_default_branch(fork.cwd, base)
        result.update(local_synced=synced, local_sync_note=note)
        return
    try:
        tip = _base_tip(fork.cwd, route)
        if is_ancestor(fork.cwd, result["landed_sha"], tip):
            synced, note, _ = refresh_local_mirror(fork.cwd, base, tip)
        else:
            synced, note = False, f"local branch {base!r} was not updated: the fork does not show the landed commit yet"
    except IntegrationRefused as exc:
        synced, note = False, f"local branch {base!r} was not updated: {exc}"
    result.update(local_synced=synced, local_sync_note=note)
    if not synced:
        result["hold"] = (f"The Unit is merged on {route.target_repo}, but {note}. Landing it again after that only checks the "
                          "local branch and merges nothing.")
