"""One landing at the reviewed head. Admission pins the destination; only the claimed action can move it."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from typing import Any, Callable

from .. import ledger
from ..config.config import get_repo, resolve_land_method, resolve_merge_policy
from ..config.config.settings import private_digest
from ..foundation import host_bindings
from ..foundation.ports import LandReq
from ..foundation.store_kanban import resolve_kanban_db_path
from .build_title import query_local_build_title
from ..foundation.validators import is_full_sha, normalize_repo, validate_change_id, validate_full_sha, validate_pr_number
from ..foundation.vocabulary import StateUnknown
from ..ledger import Event, New
from ..verification.decision_host import Caller
from ..verification.land_gate import (
    GATE_CHECKS, UNREAD_VERIFY, VerifyOutcome as VerifyOutcome, approval_status, decision_refusal, forge_gate_facts,
    gate_refusal, held_refusal, land_authorization, merge_refusal, pr_gate_facts, stacked_refusal, verify_facts,
)
from .absorbed_stack import parent_landing, settle_absorbed_children
from .forge import FORGE_ERRORS, entry_checkout, repo_forge, repo_forge_id, repo_identity
from .git_ops import gh_api_args, gh_call_kwargs, gh_repo_arg, repo_host, sync_local_default_branch, verify_commit
from .land_children import Inventory, list_children, local_protection, protect_children
from .land_evidence import deferral_gate, land_store_refusal
from .pause_gate import delivery_held, forge_pause_refusal, live_head_refusal, newer_plan_refusal
from .pr_gate import (
    enqueue_gate_hold, inspect_forge_gate, inspect_pr_gate, pin_refusal, record_change_gate, report_retarget,
    split_conclusions, validate_pins,
)
from .publish_body import read_confined_body_file

from .publish_verify import (
    VerificationUnavailable, exact_head_proof, local_gate_refusal,
    local_verification_refusal as local_verification_refusal, local_verify_gate, local_verify_outcome as local_verify_outcome,
    verify_gate, verify_state_outcome as verify_state_outcome, verify_state_refusal as verify_state_refusal,
)
from .round_scope import landing_claim, read_landing_round
from .specialist_clearance import SpecialistClearance, changed_review
from .specialist_gate import review_applies, specialist_review, specialist_row_evidence
from .worktrees import WorktreeCleanup, guarded_cleanup, housekeep_branch, release_local_cleanup

_read_confined_body_file = read_confined_body_file
_facade = sys.modules[__package__]
Row = dict[str, Any]


def _resolve_merge_trail_context(repo_spec: str, pr_number: int, *, workstream: str | None,
                                 card_id: str | None) -> tuple[str | None, str | None]:
    if workstream and workstream.strip():
        return workstream, card_id
    repo = (get_repo(repo_spec) or {}).get("repo") or normalize_repo(repo_spec)[0]
    found = read_landing_round(repo, {"pr_number": pr_number}, landing_claim(None, card_id))
    if not found.review or found.refusal:
        return workstream, card_id
    review = found.review
    return review.opened.stream, card_id or review.opened.data["parent"] or review.checks[0].card


def inspect_change_gate(repo_spec: str, change_id: Any, *, verified_head_sha: str | None = None, fetch: bool = False,
                        record_trail: bool = True, workstream: str | None = None, card_id: str | None = None,
                        actor: str = "orchestrator") -> Row:
    entry = get_repo(repo_spec)
    forge = repo_forge_id(entry)
    cid = validate_change_id(change_id, forge=forge)
    if forge != "local":
        return inspect_pr_gate(repo_spec, int(cid), verified_head_sha=verified_head_sha, fetch=fetch,
                               record_trail=record_trail, workstream=workstream, card_id=card_id, actor=actor)
    assert entry is not None
    gate = inspect_forge_gate(repo_spec, entry, cid, verified_head_sha=verified_head_sha, check_trunk_drift=False,
                              fetch=False, remote="origin", merge_pinned=bool(verified_head_sha))
    if record_trail:
        record_change_gate(repo_spec, cid, gate, workstream=workstream, card_id=card_id, actor=actor)
    return gate


def _refusal(res: Row, error: str, **fields: Any) -> Row:
    res.update(ok=False, merged=False, queued=False, refused=True, error=error, **fields)
    return res


def _bind_local_workstream(res: Row, entry: Row, gate: Row, sha: str, card_id: str | None) -> str | None:
    if res.get("workstream"):
        return None
    full_repo, branch, base = str(entry["repo"]), str(gate["change_id"]), gate.get("base_branch")
    from .round_scope import reviewing_streams
    candidates = sorted(reviewing_streams(full_repo, branch))
    verified = [ws for ws in candidates if local_gate_refusal(full_repo, branch, sha, base, ws, card_id) is None]
    if len(verified) > 1:
        return (f"{branch!r} at {sha} is verified in several workstreams ({', '.join(verified)}); "
                "pass workstream explicitly to choose the delivery unit this landing settles")
    if verified:
        res["workstream"] = verified[0]
    elif candidates:
        lone = local_gate_refusal(full_repo, branch, sha, base, None, card_id) if card_id or len(candidates) == 1 else None
        return lone or f"{branch!r} at {sha} is not verified within any single workstream; pass workstream explicitly"
    return None


def _verify_outcome(entry: Row, gate: Row, sha: str, workstream: str | None, card_id: str | None = None,
                    continuity: bool = False) -> tuple[str | None, VerifyOutcome]:
    repo, base = str(entry["repo"]), gate.get("base_branch")
    if gate.get("forge") == "local":
        return local_verify_gate(repo, str(gate["change_id"]), sha, base, workstream, card_id)
    return verify_gate(repo, int(gate["change_id"]), live_head=sha, allow_patch_continuity=continuity,
                       cwd=entry_checkout(entry), base_branch=base, claim=landing_claim(workstream, card_id))


def _authorization_refusal(res: Row, entry: Row, gate: Row, sha: str, facts: Row,
                           card_id: str | None = None, clearance: SpecialistClearance | None = None) -> str | None:
    claim = landing_claim(res["workstream"], card_id)
    continuity = res.get("allow_patch_continuity", False)
    accepted, outcome = _verify_outcome(entry, gate, sha, res["workstream"], card_id, continuity)
    res["verified_head_sha"] = exact_head_proof(str(entry["repo"]), gate["change_id"], outcome,
                                                head_sha=gate.get("head_sha"), base_branch=gate.get("base_branch"),
                                                countersigned=bool(accepted), allow_patch_continuity=continuity, claim=claim)
    target = _target(gate["change_id"])
    review = (clearance or SpecialistClearance()).decide(lambda: specialist_review(
        str(entry["repo"]), target, live_head=gate.get("head_sha"), target_base=gate.get("base_branch"),
        verify_round_id=outcome.round_id, claim=claim))
    if isinstance(outcome, VerificationUnavailable) or review.get("unreadable"):
        res["blocked_by"] = "state_unknown"
    if review_applies(review):
        res["specialist_review"] = review
    checked = verify_facts(outcome, countersigned=bool(accepted))
    decision = land_authorization(**facts, **checked, specialist_state=review["state"])
    if accepted and decision.allowed:
        res.update(countersigned=True, countersign_decision_id=accepted)
    if decision.allowed:
        res.update(authorization={**facts, **checked, "specialist_state": review["state"], "round": outcome.round_id,
                                  "checks": (gate.get("checks") or {}).get("passed", []), "review": gate.get("review_decision")})
        return None
    reason = f"specialist review blocks landing: {review['reason']}" if review else None
    if res.get("forge") == "github":
        refused = merge_refusal(decision, gate, gate["change_id"], expected_head_sha=res.get("expected_head_sha"),
                                allow_patch_continuity=continuity, verify_refusal=held_refusal(outcome), specialist_reason=reason)
        assert refused
        res.update(refused)
        return str(refused["error"])
    if decision.check == "specialist_review":
        res["check"] = "specialist_review"
    return decision_refusal(decision, held_refusal(outcome), reason)


def _target(cid: Any) -> Row:
    return {"branch": cid} if isinstance(cid, str) else {"pr_number": cid}


def _pin(entry: Row) -> str:
    return private_digest({k: entry.get(k) for k in ("slug", "repo", "forge", "host", "path", "default_branch")})


def _inspect(d: Row, entry: Row) -> tuple[Any, Row]:
    args = dict(verified_head_sha=d["expected"], check_trunk_drift=d["check_trunk_drift"], fetch=d["fetch"],
                merge_pinned=bool(d["expected"]), source="land_change", raw_conclusions=True)
    gate = (inspect_pr_gate(d["spec"], d["change_id"], record_trail=False, **args) if d["forge"] == "github" else
            inspect_forge_gate(d["spec"], entry, d["change_id"], remote="origin", **args))
    return split_conclusions(gate)


def _check(d: Row, r: Row, entry: Row, clearance: SpecialistClearance) -> Row:
    """The same live rule before offering a choice and immediately before sending the merge."""
    cid = d["change_id"]
    r.pop("authorization", None)
    claim = landing_claim(d["claimed_stream"], d["claimed_card"])
    if lost := land_store_refusal(d["repo"], _target(cid), claim):
        return _refusal(r, f"Change {cid} failed the Verify gate: {lost}", check="verify_state", blocked_by="state_unknown")
    if paused := forge_pause_refusal(claim.workstream, d["repo"], cid, "landing", claim=claim):
        r.update(paused)
        return _refusal(r, paused["error"], check=paused.get("blocked_by", "workstream_paused"))
    if d["agent"] and (newer := newer_plan_refusal(d["repo"], cid, claim)):
        return _refusal(r, newer, check="plan")
    conclusions, gate = _inspect(d, entry)
    r.update(gate=gate)
    if not gate.get("ok"):
        r.update(gate, merged=False, queued=False, refused=bool(gate.get("local_only") or d["forge"] == "local"))
        return r
    gate.setdefault("change_id", cid)
    sha = str(gate.get("head_sha") or "")
    r.update({k: gate.get(k) for k in ("url", "head_sha", "head_branch", "head_repository", "is_cross_repository",
                                       "base_branch", "default_branch", "is_stacked", "pr_number")})
    if not is_full_sha(sha) or not gate.get("base_branch") or (d.get("branch") and not gate.get("head_branch")):
        return _refusal(r, "Cannot confirm the commit or branches. Try again later.", blocked_by="state_unknown")
    if moved := pin_refusal(gate, d.get("base"), d.get("branch")):
        return _refusal(r, moved)
    if d["forge"] == "local" and cid == gate.get("base_branch"):
        return _refusal(r, f"cannot land {cid!r} onto itself")
    if stale := live_head_refusal(claim, cid, None, gate):
        r.update(stale)
        return _refusal(r, stale["error"])
    if d["expected"] and sha != d["expected"]:
        r["patch_continuity"] = gate.get("patch_continuity")
    return _authorize_gate(d, r, entry, clearance, sha, conclusions)


def _authorize_gate(d: Row, r: Row, entry: Row, clearance: SpecialistClearance, sha: str, conclusions: Any) -> Row:
    cid, expected, github = d["change_id"], d["expected"], d["forge"] == "github"
    gate = r["gate"]
    claim = landing_claim(d["claimed_stream"], d["claimed_card"])
    if gate.get("state") == "MERGED" and (not expected or sha == expected):
        r.update(already_merged=True, ok=True)
        return r
    if github and (blocked := stacked_refusal(gate, cid, d["allow_stacked_merge"])):
        return {**r, **blocked}
    continuity = d["allow_patch_continuity"]
    facts = (pr_gate_facts(gate, expected_head_sha=expected, allow_patch_continuity=continuity) if github else
             forge_gate_facts(gate, expected, landed=False))
    facts.update(d["consent"])
    if d.get("approved"):
        facts["approval"] = approval_status(d["approved"], sha)
    gate, unreadable = deferral_gate(facts, gate, d["repo"], _target(cid), forge=d["forge"], conclusions=conclusions)
    r["gate"] = gate
    decision = land_authorization(**facts, **UNREAD_VERIFY)
    if github and decision.check in GATE_CHECKS:
        if refusal := merge_refusal(decision, gate, cid, expected_head_sha=expected, allow_patch_continuity=continuity):
            return {**r, **refusal}
    if not github and (why := gate_refusal(decision, gate, sha, d["allow_stacked_merge"])):
        return _refusal(r, why)
    if d["forge"] == "local" and (why := _bind_local_workstream(r, entry, gate, sha, d["claimed_card"])):
        return _refusal(r, why)
    if unreadable or (why := _authorization_refusal(r, entry, gate, sha, facts, d["claimed_card"], clearance)):
        return _refusal(r, unreadable or str(why), **({"blocked_by": "state_unknown"} if unreadable else {}))
    if lost := land_store_refusal(d["repo"], _target(cid), claim):
        return _refusal(r, f"Change {cid} failed the Verify gate: {lost}", check="verify_state", blocked_by="state_unknown")
    r.update(ok=True, refused=False)
    return r


def _base(entry: Row, gate: Row) -> str | None:
    if gate.get("forge") != "local":
        return gate.get("base_sha")
    cwd = entry_checkout(entry)
    if not cwd or not (sha := verify_commit(cwd, f"refs/heads/{gate['base_branch']}")):
        raise OSError("Cannot confirm the target branch.")
    return sha


def _prepare(d: Row, entry: Row, method: Any, approved: str | None) -> Row:
    r: Row = dict(ok=False, merged=False, queued=False, refused=False, forge=d["forge"], repo=d["repo"],
                  change_id=d["change_id"], head_sha=None, landed_sha=None, method=None, delete_branch=d["delete_branch"],
                  url=None, error=None, workstream=d["claimed_stream"])
    for key in ("allow_stacked_merge", "allow_patch_continuity"):
        if d[key]:
            r[key] = True
    try:
        if d["expected"] is not None:
            try:
                d["expected"] = r["expected_head_sha"] = validate_full_sha(d["expected"])
            except ValueError as exc:
                d["expected"] = r["expected_head_sha"] = None
                return _refusal(r, str(exc), check="expected_head_sha")
        elif d["forge"] != "github":
            raise ValueError(f"expected_head_sha is required to land a {d['forge']} change (exact verified HEAD)")
        validate_pins(d["base"], d["branch"])
        d["method"] = r["method"] = resolve_land_method(forge=d["forge"], repo_slug=d["slug"], override=method)
        if d["allow_patch_continuity"] and d["forge"] != "github":
            raise ValueError(f"allow_patch_continuity is not supported on the {d['forge']} forge; re-verify the live head")
        d["consent"]["approval"] = approval_status(approved, d["expected"])
        d["approved"] = approved
        r = _check(d, r, entry, SpecialistClearance())
        if not r["ok"]:
            return r
        _pin_checked_change(d, r, entry)
    except ValueError as exc:
        return _refusal(r, str(exc))
    except OSError:
        return _refusal(r, "Cannot check the landing now. Try again later.", blocked_by="state_unknown")
    return r


def _pin_checked_change(d: Row, r: Row, entry: Row) -> None:
    gate = r.pop("gate")
    d.update(head=r["head_sha"], base=r["base_branch"], branch=r["head_branch"], base_sha=_base(entry, gate),
             source=gate.get("head_repository"), workstream=r.get("workstream") or d["workstream"])
    if any(ledger.events.stored_text(name, "system") != name for name in (d["base"], d["branch"]) if name):
        raise ValueError(f"Cannot land: {ledger.events.private_location({'target branch': d['base'], 'source branch': d['branch']})}. Rename that branch first.")
    if d["agent"]:
        if not d["branch"] or any(c in d["branch"] + d["base"] for c in "\r\n\t"):
            raise ValueError("The source and target branches cannot be read.")
        validate_pins(d["base"], d["branch"])
    r.update(ok=False)


def merge_pr(repo_spec: str, pr_number: int, **kwargs: Any) -> Row:
    if not isinstance(pr_number, int):
        raise ValueError(f"pr_number must be a positive integer; got {pr_number!r}")
    if repo_forge_id(get_repo(repo_spec)) == "local":
        return _refusal({}, "A local-only repository has no pull requests.")
    return land_change(repo_spec, validate_pr_number(pr_number), **kwargs)


def land_change(repo_spec: str, change_id: Any, *, expected_head_sha: str | None = None, method: str | None = None,
                delete_branch: bool = True, workstream: str | None = None, allow_patch_continuity: bool = False,
                allow_stacked_merge: bool = False, check_trunk_drift: bool = True, fetch: bool = False,
                card_id: str | None = None, actor: str = "orchestrator", expected_base_branch: str | None = None,
                expected_source_branch: str | None = None, merge_policy: str = "auto", approved_head_sha: str | None = None,
                caller: Caller | None = None, agent: bool = False, session: str | None = None) -> Row:
    entry = get_repo(repo_spec)
    forge = repo_forge_id(entry)
    cid = validate_change_id(change_id, forge=forge)
    if entry is None and (caller or agent):
        return _refusal({}, "Repository is not registered.")
    entry = entry or {"repo": normalize_repo(repo_spec)[0], "slug": normalize_repo(repo_spec)[1]}
    if isinstance(workstream, str):
        workstream = workstream.strip() or None
    ws, card = workstream, card_id
    if isinstance(cid, int):
        ws, card = _resolve_merge_trail_context(repo_spec, cid, workstream=workstream, card_id=card_id)
    d: Row = dict(kind="land", slug=entry["slug"], spec=repo_spec, repo=entry["repo"], change_id=cid, forge=forge,
                  target=_pin(entry), host=repo_host(entry) or forge, expected=expected_head_sha, agent=agent,
                  workstream=ws or "", card_id=card or "", claimed_stream=workstream, claimed_card=card_id,
                  surface="orchestrator" if agent else actor, delete_branch=delete_branch, fetch=fetch,
                  allow_stacked_merge=allow_stacked_merge, allow_patch_continuity=allow_patch_continuity,
                  check_trunk_drift=check_trunk_drift, branch=expected_source_branch, base=expected_base_branch,
                  consent={"merge_policy": "auto" if agent else merge_policy})
    try:
        with delivery_held(None) as stale:
            if stale:
                return {**_refusal({}, stale["error"]), **stale}
            from ..ledger.landings import previous
            if prior := previous(d):
                return _resume(d, method, prior, caller, session)
            r = _prepare(d, entry, method, approved_head_sha)
            if not r["refused"] and not d.get("head"):
                r.pop("refused")  # an unreachable forge is not a gate refusal
                return r
            if r.get("check") == "workstream_paused":
                d["workstream"] = r["workstream"]
            if r["refused"] and isinstance(cid, int):
                enqueue_gate_hold(repo_spec, {**(r.get("gate") or {}), "repo": d["repo"], "pr_number": cid},
                                  decision="land_change", result="refused", reason=r["error"])
            return host_bindings.submit_delivery({**d, "initial": r}, caller, session)
    except (StateUnknown, ValueError, PermissionError) as exc:
        reason = dict(blocked_by=exc.blocked_by, workstream=exc.workstream or ws) if isinstance(exc, StateUnknown) else {}
        return _refusal({}, f"Could not record landing: {exc}", check="record_failed", recorded=False, **reason)


def _resume(new: Row, method: str | None, prior: tuple[Event, Row | None], caller: Caller | None, session: str | None) -> Row:
    if prior[1] is None:
        new["method"] = resolve_land_method(forge=new["forge"], repo_slug=new["slug"], override=method)
        if mismatch := _different_options(prior[0].data, new):
            return _refusal({}, mismatch, check="landing_mismatch")
    return host_bindings.submit_delivery(new, caller, session, prior)


def _different_options(old: Row, new: Row) -> str | None:
    changes = []
    if old["method"] != new["method"]:
        changes.append(f"use {old['method']} instead of {new['method']}")
    for key, yes, no in (
        ("delete_branch", "release the local source branch", "keep the local source branch"),
        ("allow_stacked_merge", "allow landing into a parent branch", "block landing into a parent branch"),
        ("allow_patch_continuity", "allow a proven identical patch", "require the exact commit"),
    ):
        if old[key] != new[key]:
            changes.append(yes if old[key] else no)
    if changes:
        return f"The unfinished landing will {' and '.join(changes)}. Wait for it or repeat the original command."
    return None


def _github_queued(d: Row, host: str | None) -> bool | None:
    owner, name = d["repo"].split("/")
    query = """query($owner:String!, $name:String!, $number:Int!) {
      repository(owner:$owner, name:$name) { pullRequest(number:$number) {
        state headRefOid mergeQueueEntry { id } autoMergeRequest { enabledAt }
      } }
    }"""
    args = ["api", "graphql", "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={d['change_id']}"]
    proc = _facade._run_gh(gh_api_args(args, host), **gh_call_kwargs(host))
    if proc.returncode:
        return None
    try:
        answer = json.loads(proc.stdout)
        pr = answer["data"]["repository"]["pullRequest"]
        if answer.get("errors") or pr["state"] != "OPEN" or pr["headRefOid"] != d["head"]:
            return None
        return pr["mergeQueueEntry"] is not None or pr["autoMergeRequest"] is not None
    except (ValueError, KeyError, TypeError):
        return None


# Only these merge-specific refusals supplement the same transport and permission rules as publishing.
_MERGE_REFUSALS = (
    "permission denied", "base branch policy prohibits the merge", "pull request is closed", "pull request is not open",
    "pull request is not mergeable", "head branch was modified", "head commit does not match",
    "squash merges are not allowed on this repository", "merge commits are not allowed on this repository",
    "rebase merges are not allowed on this repository",
)


def _merge_refused(code: int, reply: str, *, repeats: int = 1) -> bool:
    from .publish_rules import merge_failure

    text = " ".join(reply.lower().split())
    cause = merge_failure(code, reply)
    if cause in ("uncertain", "rate_limited"):
        return False
    return repeats >= 3 or cause in ("denied", "signed_out", "not_found", "rejected") or any(reason in text for reason in _MERGE_REFUSALS)


def _forge_text(reply: str) -> str:
    clean = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", reply.strip())
    clean = ledger.events.stored_text(clean, "system")
    return re.sub(r"[a-fA-F0-9]{40,64}", lambda m: m[0][:8], clean)[:300]


def _run_gh_merge(gate: Row, pr_number: int, method: str, host: str | None = None) -> subprocess.CompletedProcess[str]:
    verified_sha = validate_full_sha(gate.get("head_sha"), "live head_sha")
    flag = {"squash": "--squash", "merge": "--merge", "rebase": "--rebase"}[method]
    args = ["pr", "merge", str(int(pr_number)), "--repo", gh_repo_arg(str(gate["repo"]), host), flag]
    args.extend(["--match-head-commit", verified_sha])
    return _facade._run_gh(args, **gh_call_kwargs(host, timeout=60))


def _land_with_adapter(res: Row, entry: Row, cid: Any, sha: str, method: str, gate: Row, local: bool,
                       clearance: SpecialistClearance, refuse_live: Callable[[Row], Row | None],
                       before_update: Callable[[str, str], None] | None = None) -> bool:
    title = query_local_build_title(resolve_kanban_db_path(), repo=str(entry["repo"]), branch=str(cid)) if local else None
    try:
        with clearance.held() as moved:
            if review_applies(clearance.review):
                res["specialist_review"] = clearance.review
            if stale := refuse_live(gate):
                _refusal(res, "").update(stale)
                return False
            if moved is not None:
                _refusal(res, moved).update(check="specialist_review", countersigned=False, countersign_decision_id=None)
                return False
            landed = repo_forge(entry).land_change(LandReq(
                repo=repo_identity(entry), change_id=cid, expected_head_sha=sha, method=method, before_update=before_update,
                base_branch=gate.get("base_branch"), delete_branch=False, commit_title=title, checkout=entry_checkout(entry)))
    except FORGE_ERRORS as exc:
        res.update(ok=False, merged=False, error=f"land failed: {exc}", refused=False)
        return False
    error = landed.error
    if landed.state == "UNKNOWN":
        error = "The forge did not confirm the merge. Factonio will check again."
    res.update(ok=landed.ok, merged=landed.merged, queued=landed.state == "QUEUED", refused=landed.refused,
               landed_sha=landed.landed_sha, url=landed.url or res["url"], error=error, merged_at=landed.merged_at,
               merged_base_branch=landed.merged_base_branch, merge_commit_sha=landed.merge_commit_sha)
    return True


def _current(d: Row) -> Row:
    registered = get_repo(d["spec"])
    entry = registered or {"repo": d["repo"], "slug": d["slug"]}
    if _pin(entry) != d["target"]:
        if not registered:
            raise OSError("Cannot confirm the registered destination.")
        raise _Changed("The registered destination changed.")
    return entry


class _Changed(ValueError):
    """Read and found different. Any other failure to read decides nothing: the change may have landed already."""


def _held(r: Row) -> bool:
    return bool(r.get("blocked_by") or r.get("check") in ("state_unknown", "workstream_paused"))


class Landing:
    question: Row | None = None

    def __init__(self, request: Event, events: list[Event]):
        self.request, self.d = request, request.data
        self.result = dict(self.d["initial"])
        self.sent = False
        self.queue_unknown = False
        self.prepared: Row = {}
        self.reply: Row = {}
        for e in events:
            if e.cause == request.id and e.type == "observation.recorded":
                if e.data["kind"] == "landing":
                    self.prepared = e.data
                elif e.data["kind"] == "merge_reply":
                    self.reply = e.data
                elif e.data.get("progress", {}).get("queued"):
                    self.result.update(queued=True, ok=True)

    def _stop(self, error: str) -> str:
        _refusal(self.result, error)
        return "refused"

    def _local(self, entry: Row) -> str:
        d, r = self.d, self.result
        cwd = entry_checkout(entry)
        if not cwd or _facade._run_git_ro(["rev-parse", "--git-dir"], cwd=cwd).returncode:  # it may have landed: this says nothing
            r.update(ok=False, error="The repository's checkout cannot be read. Factonio looks again when it can.")
            return "wait"
        if not (tip := verify_commit(cwd, f"refs/heads/{d['base']}")):
            return "wait"
        landed = self.prepared.get("commit") or r.get("landed_sha") or d["head"]
        proc = _facade._run_git_ro(["--no-replace-objects", "merge-base", "--is-ancestor", landed, tip], cwd=cwd)
        if proc.returncode == 0:
            r.update(landed_sha=landed, merged=True, ok=True, refused=False)
            return "done"
        if proc.returncode != 1:
            return "wait"
        if not (source := verify_commit(cwd, f"refs/heads/{d['branch']}")):
            return "wait"
        if tip != d["base_sha"] or source != d["head"]:
            return self._stop("The source or target branch moved.")
        return "merge"

    def _github(self, entry: Row) -> str:
        d, r = self.d, self.result
        host = repo_host(entry)
        read = _facade._run_gh(["pr", "view", str(d["change_id"]), "--repo", gh_repo_arg(d["repo"], host),
                                "--json", "state,mergedAt,baseRefName,mergeCommit,headRefOid,headRefName"], **gh_call_kwargs(host))
        try:
            live = json.loads(read.stdout) if not read.returncode else None
        except ValueError:
            live = None
        if not isinstance(live, dict):
            message = _forge_text(read.stderr or "invalid JSON")
            r.update(ok=False, forge_message=message, error=f"GitHub could not confirm the merge: {message}\nFactonio will check again.")
            return "wait"
        state = str(live.get("state") or "").upper()
        if state == "CLOSED":
            return self._stop("The pull request is CLOSED without landing. Reopen it before trying again.")
        if (not self.sent or "headRefOid" in live) and not is_full_sha(live.get("headRefOid")):
            return "wait"
        if live.get("headRefOid", d["head"]) != d["head"]:
            return self._stop("The pull request head changed.")
        if state == "MERGED" and live.get("mergedAt"):
            commit = live.get("mergeCommit")
            oid = commit.get("oid") if isinstance(commit, dict) else None
            landed = str(oid).lower() if is_full_sha(oid) else None
            r.update(merged=True, ok=True, queued=False, refused=False, landed_sha=landed, state=state,
                     merged_at=live["mergedAt"], merged_base_branch=live.get("baseRefName") or None, merge_commit_sha=landed)
            return "done"
        if state != "OPEN":
            return "wait"
        return self._github_open(live, host)

    def _github_open(self, live: Row, host: str | None) -> str:
        d, r = self.d, self.result
        if not self.sent and not all(live.get(k) for k in ("headRefOid", "baseRefName", "headRefName")):
            return "wait"
        if live.get("baseRefName", d["base"]) != d["base"] or live.get("headRefName", d["branch"]) != d["branch"]:
            return self._stop("The pull request branches changed.")
        queued = self.sent or _github_queued(d, host)
        self.queue_unknown = queued is None and bool(self.reply.get("uncertain"))
        if r["queued"] and queued is False:
            return self._stop("The pull request left the merge queue without landing. Check it and try landing again.")
        if queued or r["queued"]:
            r.update(ok=True, queued=True, state="OPEN", local_synced=False, local_sync_note="skipped: PR queued or not yet merged")
            return "wait"
        if message := self.reply.get("refusal"):
            r["forge_message"] = message
            return self._stop(f"GitHub refused the merge: {message}\nFix the problem, then ask to land again.")
        return "merge"

    def look(self) -> str:
        d, r = self.d, self.result
        try:
            entry = _current(d)
            if d["forge"] == "local":
                return self._local(entry)
            if d["forge"] == "github" and (self.sent or self.prepared or r.get("already_merged") or r["queued"]):
                return self._github(entry)
            if r["queued"]:
                return self._confirmed_merge(entry)
            _, gate = _inspect(d, entry)
            if (not gate.get("ok") or not is_full_sha(gate.get("head_sha")) or not gate.get("base_branch")
                    or (d["branch"] and not gate.get("head_branch"))):
                return "wait"
            if gate.get("head_sha") != d["head"] or pin_refusal(gate, d["base"], d["branch"]):
                return self._stop("The change or its target moved.")
            if gate.get("state") == "MERGED":
                return self._github(entry) if d["forge"] == "github" else self._confirmed_merge(entry)
            if gate.get("state") == "CLOSED":
                return self._stop("The change closed without merging.")
            return "merge"
        except _Changed as exc:
            return self._stop(str(exc))
        except FORGE_ERRORS:
            return "wait"

    def _confirmed_merge(self, entry: Row) -> str:
        adapter = repo_forge(entry)
        # A forge without this lookup cannot say whether the change is still queued. It can still confirm the merge.
        inspect = getattr(adapter, "inspect_landing", adapter.inspect_merge)
        merge = inspect(repo_identity(entry), self.d["change_id"])
        if not is_full_sha(merge.head_sha) or not merge.base_branch or not merge.head_branch:
            return "wait"
        if merge.head_sha != self.d["head"] or merge.state == "closed":
            return self._stop("The merge request changed or closed. Check it before landing again.")
        if merge.state == "open":
            if merge.queued is True:
                self.result.update(queued=True, ok=True)
            if merge.queued is not False:
                return "wait"
            if self.result["queued"]:
                return self._stop("The merge request left the merge queue without landing. Check it and try landing again.")
            return "merge"
        if merge.state != "merged" or not merge.merged_at:
            return "wait"
        self.result.update(merged=True, ok=True, queued=False, landed_sha=merge.merge_sha, merged_at=merge.merged_at,
                           merged_base_branch=merge.base_branch, merge_commit_sha=merge.merge_sha)
        return "done"

    def _remember(self, kind: str = "landing", **facts: Any) -> None:
        prior = self.prepared if kind == "landing" else self.reply
        data = ledger.events.recorded(dict(kind=kind, **facts), "system")
        if data == prior:
            return
        event = New("observation.recorded", "system", data, cause=self.request.id)
        if not ledger.append(self.request.stream, lambda history: [event] if self.request in ledger.outstanding(history) else []):
            raise StateUnknown("The action is no longer outstanding.")
        if kind == "landing":
            self.prepared = data
        else:
            self.reply = data

    def _update(self, base: str, commit: str) -> None:
        if base != self.d["base_sha"]:
            raise ValueError("The target branch moved.")
        self._remember(commit=commit)

    def _stale(self, gate: Row) -> Row | None:
        d = self.d
        entry = _current(d)
        if d["agent"] and resolve_merge_policy(repo=entry) != d["consent"]["merge_policy"]:
            return {"check": "merge_policy", "error": "Landing policy changed."}
        claim = landing_claim(d["claimed_stream"], d["claimed_card"])
        return live_head_refusal(claim, d["change_id"], d["head"], gate)

    def _changed(self, entry: Row, clearance: SpecialistClearance) -> str | None:
        d, r = self.d, self.result
        if clearance.review and review_applies(clearance.review):
            if changed := changed_review(d["initial"].get("specialist_review"), clearance.review):
                r.update(check="specialist_review", countersigned=False, countersign_decision_id=None)
                return changed
        base = _base(entry, r["gate"])
        if (d["base_sha"] and not base) or (d["source"] and not r["head_repository"]):
            raise OSError("Cannot confirm the landing target.")
        if (r["head_sha"] != d["head"] or r["head_repository"] != d["source"] or base != d["base_sha"]
                or r.get("authorization", {}).get("round") != d["initial"]["authorization"]["round"]):
            return "The change, destination or review round changed."
        return None

    def perform(self, step: str) -> str | None:
        d, cid = self.d, self.d["change_id"]
        try:
            entry = _current(d)
            clearance = SpecialistClearance()
            r = self.result = _check(d, dict(d["initial"]), entry, clearance)
            if _held(r):
                r.update(ok=False, refused=False)
                return "wait"
            if not r["ok"]:
                return "refused" if r["refused"] else "wait"
            if r.get("already_merged"):
                return None
            if changed := self._changed(entry, clearance):
                return self._stop(changed)
            if self.prepared and d["forge"] == "gitlab" and (state := self._confirmed_merge(entry)) != "merge":
                return state
            gate = r["gate"]
            local = d["forge"] == "local"
            if not local:
                before = list_children(entry, parent_landing(cid, r, d["repo"]))
                self._remember(children=list(before.rows), complete=before.complete, protected=before.source_protected)
            if d["forge"] != "github":
                _land_with_adapter(r, entry, cid, d["head"], d["method"], gate, local, clearance, self._stale,
                                   self._update if local else None)
                return self._adapter_result(local)
            return self._send_github(gate, entry, clearance)
        except _Changed as exc:
            return self._stop(str(exc))
        except FORGE_ERRORS:
            self.result.update(ok=False, refused=False, error="The landing could not be confirmed. Factonio will check again.")
            return "wait"

    def _adapter_result(self, local: bool) -> str | None:
        if _held(self.result):
            self.result.update(ok=False, refused=False)
            return "wait"
        if self.result.get("refused"):
            return "refused"
        if local:
            self.result.update(merged=False, ok=False)
            return None
        return "done" if self.result["merged"] else "wait"

    def _send_github(self, gate: Row, entry: Row, clearance: SpecialistClearance) -> str | None:
        with clearance.held() as moved:
            if moved:
                return self._stop(moved)
            if stale := self._stale(gate):
                self.result.update(stale, ok=False)
                if _held(self.result):
                    return "wait"
                return self._stop(stale["error"])
            if self.queue_unknown:
                self.result.update(ok=False, error="GitHub could not confirm the merge queue. Factonio will check again.")
                return "wait"
            try:
                proc = _run_gh_merge(gate, self.d["change_id"], self.d["method"], repo_host(entry))
            except FORGE_ERRORS:
                self._remember("merge_reply", uncertain=True)
                raise
        self.result.update(ok=False)
        if proc.returncode:
            return self._failed_github(proc.returncode, f"{proc.stderr or ''}\n{proc.stdout or ''}".strip())
        self.sent = True
        return None

    def _failed_github(self, code: int, reply: str) -> str:
        from .publish_rules import merge_failure
        message = _forge_text(reply)
        cause = merge_failure(code, reply)
        if cause in ("uncertain", "rate_limited"):
            self._remember("merge_reply", uncertain=cause == "uncertain")
        else:
            # Compare the complete reply, not the shortened words the owner sees.
            pin = private_digest(reply)
            count = self.reply["count"] + 1 if self.reply.get("pin") == pin else 1
            final = _merge_refused(code, reply, repeats=count)
            self._remember("merge_reply", pin=pin, count=count, refusal=message if final else None)
            if final:
                return self.look()
        self.result["forge_message"] = message
        self.result.update(error=f"GitHub did not confirm the merge: {message or 'no reply'}.\nFactonio will check again.")
        return "wait"

    def confirmed(self) -> None:
        r = self.result
        if not self.prepared and not self.sent:  # Factonio notes what it is about to merge before it does
            r.update(external=True, method=None, delete_branch=False)
            r.pop("authorization", None)
        r["specialist_evidence"] = specialist_row_evidence(r.get("specialist_review"))
        report_retarget(r, self.d["base"])

    def told(self) -> str:
        return "The change landed." if self.result["merged"] else str(self.result.get("error") or "Landing was refused.")

    @staticmethod
    def recheck(d: Row) -> None:
        try:
            entry = _current(d)
            proposal = dict(d, consent={"merge_policy": "auto", "approval": "none"})
            r = _check(proposal, dict(d["initial"]), entry, SpecialistClearance())
            _check_question_target(d, r, entry)
            if resolve_merge_policy(repo=entry) != "ask":
                raise _Changed("The landing policy changed. Check the policy before landing.")
            shown, now = (ledger.events.recorded(facts) for facts in (d["initial"]["authorization"], r.get("authorization") or {}))
            if not r["ok"] or now != shown:  # a check can have a name that the record withholds
                raise _Changed("The reviews or checks changed. Review the change again.")
        except _Changed:
            raise
        except FORGE_ERRORS as exc:
            raise StateUnknown("Cannot check the landing now. Try again later.", d["workstream"]) from exc


def _check_question_target(d: Row, r: Row, entry: Row) -> None:
    gate = r.get("gate") or {}
    if r.get("check") == "plan":
        raise _Changed("A newer plan was requested. Review it before landing.")
    if _held(r) or not gate.get("ok") or gate.get("state") not in ("OPEN", "CLOSED", "MERGED"):
        raise OSError("Cannot confirm the change state.")
    if gate["state"] != "OPEN":
        raise _Changed("The change has already landed." if gate["state"] == "MERGED" else "The change was closed without landing.")
    if not is_full_sha(r.get("head_sha")) or not r.get("base_branch") or not r.get("head_branch"):
        raise OSError("Cannot confirm the branches.")
    if r["head_sha"] != d["head"]:
        raise _Changed("The source branch now points to a different commit. Review it before landing.")
    base = _base(entry, gate)
    if (d["base_sha"] and not base) or (d["source"] and not r["head_repository"]) or gate.get("mergeable") == "UNKNOWN":
        raise OSError("Cannot confirm the landing target.")
    if base != d["base_sha"] or r["head_repository"] != d["source"] or r["base_branch"] != d["base"] or r["head_branch"] != d["branch"]:
        raise _Changed("The landing target changed. Review the change again.")


def _release_landed(res: Row, entry: Row, cid: Any, sha: str, gate: Row) -> None:
    if res["forge"] != "local":
        branch = gate.get("head_branch")
        res["worktree_cleanup"] = guarded_cleanup(entry, branch, lambda: housekeep_branch(
            entry, branch, sha, trigger="land", delete_branch=True))
        return
    released: Row = {}

    def run() -> WorktreeCleanup:
        released["warning"], released["notes"], cleanup = release_local_cleanup(
            entry, str(cid), sha, base_branch=gate.get("base_branch"), landed_sha=res["landed_sha"])
        return cleanup

    res["worktree_cleanup"] = guarded_cleanup(entry, str(cid), run)
    warning, notes = released.get("warning"), released.get("notes")
    if notes:
        res["release_notes"] = notes
    if warning:
        res["error"] = f"{res['error']}; {warning}" if res["error"] else f"landed, but {warning}"


class FinishLand:
    """Owed only after the receipt. Never allowed to move the target."""
    question: Row | None = None

    def __init__(self, request: Event, events: list[Event]):
        self.receipt = next(e for e in events if e.id == request.cause)
        self.d = next(e.data for e in events if e.id == self.receipt.cause)
        self.before = next((e.data for e in reversed(events) if e.cause == self.receipt.cause and e.data.get("kind") == "landing"), {})
        self.result: Row = {}

    def look(self) -> str:
        return "cleanup"

    def perform(self, step: str) -> str:
        d, r = self.d, dict(self.receipt.data["result"])
        try:
            entry = _current(d)
            cid, delete = d["change_id"], r["delete_branch"]
            if delete:
                _release_landed(r, entry, cid, d["head"], r)
            if d["forge"] == "local":
                r["child_protection"] = local_protection(entry, cid, r, delete_requested=delete)
            else:
                before = Inventory(dict.fromkeys(self.before.get("children", [])), self.before.get("complete", False), self.before.get("protected"))
                r["child_protection"] = protect_children(entry, parent_landing(cid, r, d["repo"]), before, delete_requested=delete)
                settle_absorbed_children(entry, d["spec"], cid, r, {"id": self.receipt.id, "result": "merged"}, actor=d["surface"])
            if d["forge"] == "github":
                cwd = entry_checkout(entry)
                synced, note = (sync_local_default_branch(cwd, r.get("merged_base_branch") or d["base"]) if cwd else
                                (False, "skipped: local checkout not registered or missing"))
                r.update(local_synced=synced, local_sync_note=note)
        except Exception:
            logging.getLogger(__name__).exception("Landing confirmed; cleanup incomplete")
            r.update(warning="The change landed. Check the source branch and stacked changes.")
        self.result = {k: v for k, v in r.items() if self.receipt.data["result"].get(k) != v or k not in self.receipt.data["result"]}
        # A safety hold is a completed decision to keep the branch, not a transient failure.
        retry = d["forge"] == "local" and self.result.get("worktree_cleanup", {}).get("errors")
        return "wait" if retry else "done"

    def confirmed(self) -> None:
        pass

    def told(self) -> str:
        return ""
