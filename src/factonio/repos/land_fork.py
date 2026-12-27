"""Gating and landing one published Unit on the owner's integration fork (`verification.delivery_target` stage ``unit``):
the fork's own Merge Gate, the pinned merge there, its live readback, the ``land_change`` row and the local mirror.

The caller's lock (`delivery_held`) keeps bindings, registrations and other deliveries still meanwhile. The attempt is
recorded before the merge is requested (``started``), so one whose outcome never reaches the Trail is known at its exact head.
Only a Change the forge reports merged, from the published branch into exactly the integration branch at the judged head,
settles the Unit. Anything else after the request is ``unconfirmed``, never merged. Landing again reads the live state
first, so a merged Change is only recorded and synchronized, never merged twice. The local integration branch follows
`integration_mirror`'s one rule: it is created or used, never moved."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Optional

from ..foundation.ports import ChangeMerge, LandReq
from ..foundation.vocabulary import scrub_loosening_hints
from ..trail import log_decision_once, new_decision_id, query_decisions_in_append_order, record_transition
from ..trail.countersign import merged_landing
from ..verification.delivery_target import DeliveryDecision, DeliveryRefused, DeliveryRoute, route_facts
from ..verification.land_gate import approval_status, land_authorization, merge_gate_facts
from ..verification.rounds import SubjectClaim
from .forge import FORGE_ERRORS, entry_checkout, format_change_ref, repo_forge, repo_identity
from .git_ops import is_ancestor
from .integration_mirror import IntegrationRefused, fetch_commit, live_head, read_fork_default, refresh_local_mirror
from .land_evidence import deferral_gate, land_store_refusal
from .pr_gate import BoundChange, inspect_pr_gate, record_change_gate, split_conclusions
from .publish_verify import journey_receipt_refusal, unit_proof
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
    """The registered ``entry``, the same one addressing the fork, its checkout and the Unit's recorded ``publication``."""

    entry: dict[str, Any]
    fork_entry: dict[str, Any]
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


def unit_evidence(route: DeliveryRoute, sha: str, *, moved_base: bool = False, landing: Optional[Path] = None
                  ) -> tuple[Optional[str], dict[str, Any]]:
    """`unit_proof` of the Unit of ``route`` at ``sha``. ``landing`` (the checkout) also asks for what only a landing owes: no
    stale journey receipt at ``sha``."""
    source, base = str(route.source_branch), str(route.base_branch)
    refusal, proof = unit_proof(route.registered_repo, source, sha, base, str(route.workstream), moved_base=moved_base)
    if refusal is None and landing is not None:
        refusal = journey_receipt_refusal(route.registered_repo, source, [sha], base, landing)
    return refusal, proof


# --- the read-only gate -------------------------------------------------------------------------------------------------


def _base_tip(cwd: Path, route: DeliveryRoute) -> str:
    """The live commit of the integration branch on the fork, brought into the object store; no ref moves."""
    remote, base = str(route.remote), str(route.base_branch)
    tip = live_head(cwd, remote, base)
    if tip is None:
        raise IntegrationRefused("conflict", f"integration branch {base!r} is not on {route.target_repo}")
    fetch_commit(cwd, remote, base, tip)
    return tip


def _checkout(entry: Mapping[str, Any]) -> Path:
    cwd = entry_checkout(entry)
    if cwd is None:
        raise IntegrationRefused("conflict", "the registered checkout is missing")
    return cwd


def inspect_unit(entry: Mapping[str, Any], route: DeliveryRoute, change_id: int, *, verified_head_sha: Optional[str] = None,
                 source: Optional[str] = "change_gate", record_trail: bool = True, card_id: Optional[str] = None,
                 actor: Optional[str] = None) -> dict[str, Any]:
    """The Merge Gate of fork Change ``change_id`` for the Workstream of ``route``. It reads the fork and changes nothing
    there; a ready one still needs the Unit's proof and the integration merge policy to land."""
    fork_entry = {**entry, "repo": route.target_repo}
    try:
        cwd = _checkout(entry)
        read_fork_default(entry)
        publication = recorded_publication(route.workstream, route.target, route.target_repo, change_id) or {}
        bound = BoundChange(fork_entry, str(route.base_branch), _base_tip(cwd, route), publication.get("source_branch"),
                            publication.get("base_sha"))
    except (IntegrationRefused, DeliveryRefused) as exc:
        gate: dict[str, Any] = {"ok": False, "forge": route.forge, "repo": route.target_repo, "change_id": change_id,
                                "pr_number": change_id, "target": route.target, "target_repo": route.target_repo,
                                "ready_to_merge": False, "error": f"The fork cannot be inspected: {exc}."}
        if record_trail:
            record_change_gate(route.slug, change_id, gate, workstream=route.workstream, card_id=card_id, actor=actor)
        return gate
    return inspect_pr_gate(route.slug, change_id, verified_head_sha=verified_head_sha, remote=str(route.remote), source=source,
                           record_trail=record_trail, workstream=route.workstream, card_id=card_id,
                           actor=actor or "orchestrator", bound=bound)


# --- landing ------------------------------------------------------------------------------------------------------------


def land_unit(decision: DeliveryDecision, current: Current, *, card_id: Optional[str] = None,
              actor: Optional[str] = None) -> Result:
    """Land the Unit's Change of a cleared ``decision`` on the fork. ``current`` resolves its registration and route again.
    ``merged`` is only what the forge confirms; ``ok`` also needs the ``land_change`` row. ``local_synced: false`` with a
    ``hold`` says what the owner still has to do for the local integration branch, whose work is never touched."""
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
    result["unconfirmed"] = False
    return _settle(decision, fork, after, head, result, note)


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
    if read_fork_default(entry) in (route.base_branch, route.source_branch):
        raise _Refused("default_branch", "the fork's default branch is neither an integration nor a Unit branch")
    publication = recorded_publication(route.workstream, route.target, route.target_repo, dict(decision.terms)["change_id"])
    if publication is None:
        raise _Refused("publication", f"no publication of {_ref(decision)} is recorded")
    return _Fork(entry, {**entry, "repo": route.target_repo}, cwd, publication)


def _live(fork: _Fork, route: DeliveryRoute, change_id: int) -> ChangeMerge:
    try:
        return repo_forge(fork.fork_entry).inspect_merge(repo_identity(fork.fork_entry), change_id)
    except FORGE_ERRORS:
        raise _Refused("change_check_failed", f"{format_change_ref(route.forge, change_id)} on {route.target_repo} cannot be "
                                              "read") from None


def _displaced(route: DeliveryRoute, live: ChangeMerge, head: str) -> Optional[str]:
    """How ``live`` is not the Change that was judged: its branches, its repository or its head."""
    if live.is_cross_repository is not False or (live.head_branch, live.base_branch) != (route.source_branch, route.base_branch):
        return (f"it goes from {live.head_branch!r} to {live.base_branch!r}, not from the fork's {route.source_branch!r} to "
                f"{route.base_branch!r}")
    return None if live.head_sha == head else f"its head is {live.head_sha or 'unknown'}, not {head}"


def _judge(decision: DeliveryDecision, fork: _Fork, result: Result) -> tuple[str, str]:
    """``(live head, integration branch commit)`` once every rule allows landing exactly that head now. Without
    ``allow_patch_continuity`` that is the published, verified commit on the base commit it was verified against. With it, only
    the patch must be the verified one: the head may be a clean rebase, and the drift rules judge a base that moved."""
    route, moved = decision.route, dict(decision.terms)["allow_patch_continuity"]
    source, base, verified = str(route.source_branch), str(route.base_branch), str(fork.publication.get("head_sha"))
    tip = _base_tip(fork.cwd, route)
    unproven, proof = unit_evidence(route, verified, moved_base=moved, landing=fork.cwd)
    result.update(verified_head_sha=verified, base_sha=proof.get("base_sha"),
                  verification=proof or {"verified": False, "reason": unproven})
    conclusions, gate = split_conclusions(inspect_pr_gate(
        route.slug, result["change_id"], verified_head_sha=verified, remote=str(route.remote), record_trail=False,
        merge_pinned=True, source="land_change", raw_conclusions=True,
        bound=BoundChange(fork.fork_entry, base, tip, source, proof.get("base_sha"))))
    head = str(gate.get("head_sha"))
    result.update(gate=gate, head_sha=gate.get("head_sha"), url=gate.get("url") or result["url"])
    if not gate.get("ok"):
        raise _Refused("merge_gate", str(gate.get("error") or "the Merge Gate inspection failed"))
    facts = {**merge_gate_facts(gate), "head_status": "exact" if _head_fits(decision, gate, verified) else "stale",
             "merge_policy": route.policy, "approval": approval_status(decision.head_sha, head)}
    if unproven is None and not moved and tip != proof["base_sha"]:
        unproven = (f"integration branch {base!r} is at {tip} on {route.target_repo}, but this Unit was verified against "
                    f"{proof['base_sha']}. Bring the local branch there and verify the Unit again")
    # The Behavior Checks judged the verified commit; the checks they deferred to are the live head's.
    judged, unreadable = deferral_gate(facts, {**gate, "head_sha": verified}, route.registered_repo, {"branch": source},
                                       forge=route.forge, conclusions=conclusions)
    unproven = unproven or unreadable or land_store_refusal(route.registered_repo, {"branch": source}, SubjectClaim(route.workstream))
    # `unit_evidence` already holds the round to the Repository's rigor; specialists judge only the combined branch.
    allowed = land_authorization(**facts, verify_state="pass" if unproven is None else "missing", rigor="standard",
                                 panel_consensus="none", specialist_state="not_applicable")
    if not allowed.allowed:
        raise _Refused(allowed.check, _why(allowed.check, allowed.reason, decision, judged, unproven, verified, head))
    return head, tip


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
        return (f"HEAD mismatch: the landing names {decision.head_sha} and the published, verified commit is {verified}, but "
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
    if moved is None and live_head(fork.cwd, str(route.remote), str(route.base_branch)) != tip:
        moved = f"{route.base_branch!r} is no longer at {tip}"
    if moved is not None:
        raise _Refused("changed", f"{_ref(decision)} changed meanwhile: {moved}")


def _merge(decision: DeliveryDecision, fork: _Fork, head: str) -> Optional[str]:
    """Request the merge, pinned to ``head``; what the forge said against it. Neither branch is ever asked to be deleted."""
    terms = dict(decision.terms)
    try:
        landed = repo_forge(fork.fork_entry).land_change(LandReq(
            repo=repo_identity(fork.fork_entry), change_id=terms["change_id"], expected_head_sha=head, method=terms["method"],
            base_branch=decision.route.base_branch, delete_branch=False, checkout=fork.cwd))
    except FORGE_ERRORS as exc:
        return f"The merge request failed: {exc}"
    return None if landed.merged else f"The forge did not confirm the merge: {landed.error}"


def _reconcile(decision: DeliveryDecision, fork: _Fork, live: ChangeMerge, result: Result, note: Note) -> Result:
    """A Change that is merged already: nothing is merged. It settles the Unit when its round still passes and that
    head is the published commit, or one an earlier landing of this Workstream judged (a clean rebase). Only a landing recorded
    as merged needs no new look: a later rejection does not undo it."""
    route, head = decision.route, live.head_sha
    result.update(merged=True, reconciled=True, head_sha=head)
    judged, confirmed = _judged(route, result["change_id"], head)
    verified = str(judged["verified_head_sha"] if judged else fork.publication.get("head_sha"))
    result["verified_head_sha"] = verified
    if decision.head_sha not in (head, verified):
        raise _Refused("head_mismatch", f"{_ref(decision)} was merged at {head}, not {decision.head_sha}")
    if judged and confirmed:
        result.update({k: judged.get(k) for k in ("base_sha", "verification", "attempt_id")})
    else:
        unproven, proof = unit_evidence(route, verified, moved_base=True, landing=fork.cwd)
        if judged is None and head != verified:
            unproven = f"it was merged at {head}, but the published, verified commit is {verified}"
        result.update(base_sha=proof.get("base_sha"), verification=proof or {"verified": False, "reason": unproven})
        if unproven is not None:
            raise _Refused("verify_state", f"{_ref(decision)} is already merged, but not by a verified landing: {unproven}. It "
                                           "does not settle the Unit")
        result["attempt_id"] = judged["attempt_id"] if judged else None
    return _settle(decision, fork, live, head, result, note)


def _judged(route: DeliveryRoute, change_id: int, head: str) -> tuple[Optional[Mapping[str, Any]], bool]:
    """``(evidence, whether it is recorded as merged)`` of the landing of this Workstream that judged the Change at exactly
    ``head`` under the current binding: a merged one, else the newest. A row that does not show the passing round and the
    attempt it belongs to proves nothing, whatever its result."""
    try:
        rows = query_decisions_in_append_order(("land_change",), workstream=route.workstream)
    except (sqlite3.Error, OSError):
        raise _Refused("state_unknown", "state_unknown: the recorded landings cannot be read") from None
    want = {"target": route.target, "target_repo": route.target_repo, "workstream": route.workstream,
            "binding_revision": route.binding_revision, "change_id": change_id, "head_sha": head}
    found = [(row["result"] == "merged", ev) for row in rows for ev in (row["evidence"],)
             if row["result"] in _JUDGED and isinstance(ev, Mapping) and all(ev.get(k) == v for k, v in want.items())
             and _passed(ev)]
    confirmed, evidence = max(reversed(found), key=lambda f: f[0], default=(False, None))
    return evidence, confirmed


def _passed(evidence: Mapping[str, Any]) -> bool:
    """Whether a ``land_change`` row names the attempt it belongs to, the verified commit and the round that passed it."""
    proof = evidence.get("verification")
    return (isinstance(proof, Mapping) and proof.get("verified") is True
            and all(isinstance(evidence.get(k), str) and evidence[k] for k in ("attempt_id", "verified_head_sha")))


def _settle(decision: DeliveryDecision, fork: _Fork, live: ChangeMerge, head: str, result: Result, note: Note) -> Result:
    route = decision.route
    result.update(merged=True, landed_sha=live.merge_sha or live.head_sha, merged_at=live.merged_at)
    displaced = _displaced(route, live, head)
    if displaced is not None:
        result.update(check="readback_mismatch", error=f"{_ref(decision)} was merged, but {displaced}. It does not settle the "
                                                       "Unit; do not land it again.")
        note("error")
        return result
    _sync(fork, route, result)
    if result["delete_branch"]:  # the Unit's local branch only: the integration branch and both remote ones stay
        result["worktree_cleanup"] = guarded_cleanup(fork.entry, route.source_branch, lambda: housekeep_branch(
            fork.entry, str(route.source_branch), result["verified_head_sha"], trigger="land", delete_branch=True))
    if note("merged"):
        result["ok"] = True
    else:
        result.update(trail_recorded=False, check="unrecorded", error=(
            f"{_ref(decision)} is merged, but the Decision Trail could not record it, so the Unit is not settled. Land it "
            "again once it can: that only records it."))
    return result


def _sync(fork: _Fork, route: DeliveryRoute, result: Result) -> None:
    """Bring the local integration branch to the fork's tip where that needs no move; else ``hold`` says why not."""
    base = str(route.base_branch)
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
