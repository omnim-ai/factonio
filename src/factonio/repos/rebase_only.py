"""Rebase-only update of one tracked, open, unstacked Change (`factonio_restack_change` with ``rebase_only: true``).

The shell of `verification.rebase_only`: it gathers the board's Build records, the Decision Trail's confirmed sends,
the forge's live Change, the remote's push destination and Git's history, replays the Change cleanly in an isolated
repository (`repos.rebase_replay`) and, only when every proof holds, pushes the proven tip once to the registered
remote's same head branch with a lease on the expected head. Just before that push it records a pending
``rebase_change`` attempt (so even an unconfirmed send requires exact-head Verify at landing); it reports a send only
after the registered Change reads back the exact new head, then records the one confirmed ``rebase_change`` decision. No Build Card, Retry, assessment, owner
decision, retarget, new Change or carried Verdict is ever created; a refusal sends nothing and grants nothing.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import time
from functools import partial
from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import get_repo
from ..foundation.git_cli import clean_git_env, run_git
from ..foundation.validators import is_full_sha, validate_default_branch
from ..foundation.vocabulary import StateUnknown
from ..trail import get_decision, log_decision_once, query_decisions_in_append_order
from ..verification import rebase_only as core
from ..verification.findings_ledger import unit_builds
from ..verification.panel import local_target_from_body, parse_unit_slug
from .build_records import readable_handoffs, recorded_target, require_workstream_cards
from .forge import FORGE_ERRORS, change_url, entry_checkout, repo_forge, repo_forge_id, repo_identity
from .generated import classify_restack_overlap
from .git_ops import fetch_refspec, is_local_only_repo, local_only_error, remote_branch_commit, verify_or_fetch_commit
from .pause_gate import forge_pause_refusal
from .pr_gate import inspect_pr_gate
from .rebase_replay import ReplayError, change_commits, history, isolated_replay, patch_id, replay, same_tree

UNKNOWN = "state_unknown"
# Seconds to wait before each forge readback of the Change head after an accepted push (the forge may lag).
READBACK_DELAYS = (0.0, 1.0, 3.0)
_REWRITE_KEYS = r"^url\..*\.(pushinsteadof|insteadof)$"


class Refused(Exception):
    """A rebase-only update that stops before anything is sent (``blocked_by``: why the state is unknown)."""

    def __init__(self, error: str, **extra: Any) -> None:
        super().__init__(error)
        self.error, self.extra = error, extra


def _initial(req: core.RebaseRequest, full_repo: str) -> dict[str, Any]:
    return {
        "ok": False, "rebase_only": True, "repo": full_repo, "pr_number": req.change_id, "change_id": req.change_id,
        "workstream": req.workstream, "impl_card_id": req.impl_card_id, "unit": None, "head_branch": None,
        "old_head_sha": req.expected_head_sha, "new_head_sha": None, "base_branch": None, "base_sha": None,
        "merge_base": None, "dry_run": req.dry_run, "pushed": False, "retargeted": False, "noop": False,
        "conflict": False, "conflicts": [], "verdict_continuous": False, "reverify_required": False,
        "before_patch_id": None, "after_patch_id": None,
    }


def _board(req: core.RebaseRequest) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return require_workstream_cards(req.workstream, lambda status: Refused(
        f"the board kanban.db is {status}; the Build cannot be bound", blocked_by=UNKNOWN))


def _repos(entry: Mapping[str, Any]) -> frozenset[str]:
    return frozenset({str(entry["repo"]).lower(), str(entry.get("slug") or "").lower()} - {""})


def _recorded(req: core.RebaseRequest, entry: Mapping[str, Any], card: Mapping[str, Any],
              runs: list[dict[str, Any]]) -> tuple[str, Optional[str]]:
    """The head and branch the Build's own newest completed run handed off (`core.recorded_change`), when the target
    resume and Verify project for the Card (`build_records.recorded_target`) is that same Change."""
    done = [r for r in runs if r.get("outcome") == "completed"]
    handoff = readable_handoffs(done[-1:])[0] if done else {}
    url = change_url(entry, req.change_id)
    try:
        target: Mapping[str, Any] = recorded_target(card, runs)[2]
    except (TypeError, ValueError):  # a target resume cannot parse names no Change: the sources disagree
        target = {"repo": None, "pr_number": None}
    error, head, branch = core.recorded_change(
        handoff, repos=_repos(entry), change_urls=frozenset({url.lower()} if url else ()),
        change_id=req.change_id, local_stamp=local_target_from_body(card.get("body")) is not None,
        projected=(target["repo"], target["pr_number"]))
    if error is not None or head is None:
        unreadable = {"blocked_by": UNKNOWN} if handoff is None else {}  # recorded, but it cannot be decoded
        raise Refused(f"Build Card {req.impl_card_id} does not bind to Change #{req.change_id}: {error}", **unreadable)
    return head, branch


def _lineage(entry: Mapping[str, Any], identity: Mapping[str, Any], head: str
             ) -> tuple[frozenset[str], list[dict[str, Any]]]:
    """``(proven heads, rows)``: the Build's `core.proven_heads` and the ``rebase_change`` / ``restack_change`` rows,
    in Decision Trail append order, they were read from. An own attempt without an outcome refuses: reconcile."""
    try:
        rows = query_decisions_in_append_order((core.LEGACY_DECISION, core.REBASE_DECISION), workstream="")
    except (sqlite3.Error, OSError, ValueError):
        raise Refused("the Decision Trail cannot be read; nothing was sent", blocked_by=UNKNOWN) from None
    unresolved = core.unresolved_attempt(rows, identity, _repos(entry))
    if unresolved is not None:
        raise Refused(f"{unresolved}; reconcile the branch and the Decision Trail (or route the work to an ordinary "
                      "Build Retry) before any rebase-only update", reconcile_required=True)
    return core.proven_heads(head, rows, identity, _repos(entry)), rows


def _bind(req: core.RebaseRequest, entry: Mapping[str, Any]) -> dict[str, Any]:
    """The Build, Unit, recorded branch and proven heads this request binds to (`Refused` otherwise)."""
    tasks, runs = _board(req)
    card = next((t for t in tasks if str(t.get("id")) == req.impl_card_id), None)
    if card is None:
        raise Refused(f"impl_card_id {req.impl_card_id} is not a Card of Workstream {req.workstream}")
    unit = parse_unit_slug(card.get("body"))
    error = core.bind_build(unit_builds(tasks, unit), req.impl_card_id, unit)
    if error is not None:
        raise Refused(error)
    head, branch = _recorded(req, entry, card, list(runs.get(req.impl_card_id) or []))
    identity = {"workstream": req.workstream, "repo": str(entry["repo"]).lower(), "change_id": req.change_id,
                "unit": unit, "build_card_id": req.impl_card_id}
    heads, rows = _lineage(entry, identity, head)
    return {"unit": unit, "branch": branch, "identity": identity, "heads": heads, "rows": rows}


def _paused(req: core.RebaseRequest, full_repo: str) -> None:
    paused = forge_pause_refusal(req.workstream, full_repo, req.change_id, "rebasing")
    if paused is not None:
        extra = {"blocked_by": paused["blocked_by"]} if "blocked_by" in paused else {}
        raise Refused(paused["error"], refused=True, **extra)


def _preflight(req: core.RebaseRequest, entry: Mapping[str, Any], result: dict[str, Any]
               ) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(facts, gate)``: pause, the Build binding (`_bind`, its Unit noted on ``result``) and the live Change
    (`_gate`), read afresh. Checked before the replay and again immediately before the push: one eligibility rule."""
    _paused(req, str(entry["repo"]))
    facts = _bind(req, entry)
    result["unit"] = facts["unit"]
    return facts, _gate(req, entry, facts)


def _gate(req: core.RebaseRequest, entry: Mapping[str, Any], facts: Mapping[str, Any]) -> dict[str, Any]:
    """The live Change, eligible (`core.gate_refusal`); an unreadable forge answer is unknown state."""
    try:
        gate = inspect_pr_gate(req.repo, req.change_id, check_trunk_drift=False, record_trail=False, source=None)
    except Exception:  # any failure to read the live Change (its parser included) is unknown state, never permission
        gate = {"ok": False, "error": "the forge's answer for the Change cannot be read"}
    if not gate.get("ok"):
        raise Refused(f"{gate.get('error') or 'the Change cannot be read from its forge'}; nothing was sent",
                      blocked_by=UNKNOWN)
    error = core.gate_refusal(gate, facts["branch"], live_default=_live_default(entry, gate),
                              registered_default=str(entry.get("default_branch") or "main"))
    if error is not None:
        raise Refused(error)
    refusal = core.head_refusal(req.expected_head_sha, str(gate["head_sha"]).lower(), facts["heads"])
    if refusal is not None:
        raise Refused(refusal[0], already_applied=refusal[1])
    return gate


def _live_default(entry: Mapping[str, Any], gate: Mapping[str, Any]) -> str:
    """The forge's live default branch: GitHub's gate reads it with the Change; other forges' gates only repeat the
    registered one, so it is read from the repository itself."""
    live = gate.get("live_default_branch")
    if live is None and repo_forge_id(entry) != "github":
        try:
            live = repo_forge(entry).inspect_repo(repo_identity(entry), checkout=entry_checkout(entry)).default_branch
        except FORGE_ERRORS:
            live = None
    if not isinstance(live, str) or not live:
        raise Refused("the forge's live default branch cannot be read; nothing was sent", blocked_by=UNKNOWN)
    return live


def _base_tip(cwd: Path, url: str, branch: str, pinned: Optional[str], moved: str) -> str:
    """The live tip of ``branch`` at ``url`` (unreadable: unknown state), refused with ``moved`` (formatted with the
    ``pinned`` SHA and the live one) when a ``pinned`` SHA no longer matches: one rule for preview and pre-push."""
    sha = remote_branch_commit(cwd, url, branch)
    if sha is None:
        raise Refused(f"cannot read the live tip of {branch}; nothing was sent", blocked_by=UNKNOWN)
    if pinned is not None and pinned != sha:
        raise Refused(moved.format(pinned=pinned, live=sha), base_sha=sha)
    return sha


def _pin(cwd: Path, url: str, req: core.RebaseRequest, base_branch: str, head: str) -> str:
    """The live base SHA of the registered repository at ``url`` (`_endpoint`), with it and the head available
    locally (fetched by id from that same repository: no ref of the checkout moves)."""
    base_sha = _base_tip(cwd, url, base_branch, req.expected_base_sha,
                         "the base moved from the pinned {pinned} to {live}; preview again")
    for sha in (base_sha, head):
        if not verify_or_fetch_commit(cwd, sha, partial(fetch_refspec, cwd, url, sha)):
            raise Refused(f"commit {sha} cannot be fetched from the registered remote; nothing was sent",
                          blocked_by=UNKNOWN)
    return base_sha


def _proof(run: Any, cwd: Path, result: dict[str, Any], *, base_sha: str, head: str, merge_base: str,
           out: Mapping[str, Any]) -> None:
    """Verify the outgoing history and the generated-file safeguard, and record diagnostic patch-ids on ``result``."""
    tip = out["tip"]
    refusal = core.outgoing_refusal(base_sha, out["planned"], history(run, base_sha, tip))
    if refusal is not None:
        raise Refused(refusal)
    _nonempty(run, tip, base_sha)
    overlap, checked = classify_restack_overlap(cwd, base_sha, head, merge_base)
    if overlap or not checked:
        raise Refused("generated files changed on both the Change and its base (or that cannot be checked); they "
                      "need a rebuild, which only an ordinary Build Retry may supply; nothing was sent")
    result.update(new_head_sha=tip, before_patch_id=patch_id(run, merge_base, head),
                  after_patch_id=patch_id(run, base_sha, tip), commits=len(out["planned"]), proof="clean_replay")


def _nonempty(run: Any, tip: str, base_sha: str) -> None:
    """Refuse an empty overall Change (its commits cancel out, or trunk already holds them), replayed or not."""
    if same_tree(run, tip, base_sha):
        raise Refused("the Change is empty on its base (its commits cancel out or trunk already holds them); "
                      "nothing was sent")


def names_registered_repo(entry: Mapping[str, Any], url: str) -> bool:
    """Whether push ``url`` identifies the registered repository on its forge host (`ForgeAdapter.parse_origin_url`)."""
    adapter = repo_forge(entry)
    try:
        ident, registered = adapter.parse_origin_url(url), repo_identity(entry)
        return ident is not None and str(adapter.repo_url(ident)).lower() == str(adapter.repo_url(registered)).lower()
    except (KeyError, ValueError):
        return False


def _git_lines(args: list[str], *, cwd: Path, env: Optional[Mapping[str, str]] = None, sep: str = "\n"
               ) -> Optional[list[str]]:
    """Non-empty output records of a read-only ``git`` call (``[]`` for exit 1: nothing set), ``None`` on failure."""
    proc = run_git(args, cwd=cwd, env=env, capture_errors=True)
    if proc.returncode not in (0, 1):
        return None
    return [] if proc.returncode == 1 else [r for r in str(proc.stdout or "").split(sep) if r.strip()]


def _destination(cwd: Path, remote: str, entry: Mapping[str, Any], git_dir: str) -> str:
    """The one effective push URL of ``remote``, proven to be the registered repository (`core.destination_refusal`).
    Rewrites are read where the push runs (the replay repository with the operator's global config)."""
    urls = _git_lines(["remote", "get-url", "--push", "--all", "--", remote], cwd=cwd)
    mirror = _git_lines(["config", "--get", "--type=bool", f"remote.{remote}.mirror"], cwd=cwd)
    rewrites = _git_lines([f"--git-dir={git_dir}", "config", "-z", "--get-regexp", _REWRITE_KEYS], cwd=cwd,
                          env=clean_git_env(), sep="\0")
    if urls is None or mirror is None or rewrites is None:
        raise Refused("the remote's push destination cannot be read; nothing was sent", blocked_by=UNKNOWN)
    url = urls[0].strip() if len(urls) == 1 else ""
    error = core.destination_refusal(
        urls, mirror=mirror == ["true"], rewritten=any(url.startswith(r.partition("\n")[2]) for r in rewrites),
        registered=bool(url) and names_registered_repo(entry, url))
    if error is not None:
        raise Refused(f"{error}; nothing was sent")
    return url


def _endpoint(cwd: Path, remote: str, entry: Mapping[str, Any], git_dir: str) -> str:
    """The registered repository's one URL that both reads the base and receives the push: the effective push URL
    (`_destination`), when ``remote``'s fetch source is that same registered repository (`core.source_refusal`)."""
    url = _destination(cwd, remote, entry, git_dir)
    fetch = _git_lines(["remote", "get-url", "--all", "--", remote], cwd=cwd)
    if fetch is None:
        raise Refused("the remote's fetch source cannot be read; nothing was sent", blocked_by=UNKNOWN)
    error = core.source_refusal(fetch, [names_registered_repo(entry, u.strip()) for u in fetch])
    if error is not None:
        raise Refused(f"{error}; nothing was sent")
    return url


def _push(cwd: Path, git_dir: str, url: str, branch: str, old: str, new: str) -> Optional[bool]:
    """One lease-guarded push of ``new`` to ``url``'s ``branch`` from the replay's own repository (``git_dir``: it has
    no remote or remote-tracking ref, so no ref of the checkout names an object only the replay held), as
    `core.push_outcome` reads it (``None`` also when it timed out or could not run). Git's output and argv are never
    surfaced."""
    try:
        proc = run_git([f"--git-dir={git_dir}", "push", "--porcelain", f"--force-with-lease=refs/heads/{branch}:{old}",
                        "--", url, f"{new}:refs/heads/{branch}"], cwd=cwd, timeout=180, env=clean_git_env())
    except (OSError, subprocess.SubprocessError):
        return None
    return core.push_outcome(proc.returncode, str(proc.stdout or ""), branch)


def _readback(req: core.RebaseRequest, push_ok: Optional[bool], new: str) -> Optional[str]:
    """The registered Change's head as its forge reports it after the push (``None``: unreadable)."""
    head: Optional[str] = None
    for delay in READBACK_DELAYS if push_ok else READBACK_DELAYS[:1]:
        time.sleep(delay)
        gate = inspect_pr_gate(req.repo, req.change_id, check_trunk_drift=False, record_trail=False, source=None)
        raw = gate.get("head_sha") if gate.get("ok") else None
        head = str(raw).lower() if is_full_sha(raw) else None
        if head == new:
            break
    return head


def _evidence(result: Mapping[str, Any], facts: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("repo", "change_id", "unit", "head_branch", "old_head_sha", "new_head_sha", "merge_base", "base_branch",
            "base_sha", "proof", "commits", "before_patch_id", "after_patch_id", "pushed", "verdict_continuous",
            "reverify_required", "dry_run")
    evidence = {**{k: result.get(k) for k in keys}, "build_card_id": facts["identity"]["build_card_id"]}
    return {**evidence, "occurrence": core.next_occurrence(facts["rows"], str(result["workstream"]), evidence)}


def _log(result: Mapping[str, Any], evidence: Mapping[str, Any], entry: Mapping[str, Any], outcome: str, why: str,
         *, card_id: Optional[str], actor: Optional[str]) -> Optional[str]:
    """Append (or find) the system ``rebase_change`` row of ``outcome`` under its provenance id: that id once the
    stored row reads back as Factonio's own (`core.is_factonio_row`), else ``None`` (not recorded or not provable)."""
    row_id = core.provenance_id(result["workstream"], evidence, outcome)

    def existing(conn: sqlite3.Connection) -> Optional[str]:
        return row_id if conn.execute("SELECT 1 FROM decisions WHERE id = ?", (row_id,)).fetchone() else None

    try:
        row = log_decision_once(
            core.REBASE_DECISION, existing=existing, row_id=row_id, workstream=result["workstream"],
            repo_slug=str(entry["slug"]), phase="gate", card_id=card_id or "", actor=actor, why=why,
            evidence=evidence, result=outcome)[0]
        stored = get_decision(row_id) if row.get("id") == row_id else None
    except Exception:  # best effort like every system transition; each caller fails closed on None
        stored = None
    return row_id if stored is not None and stored.get("result") == outcome and core.is_factonio_row(stored) else None


def _attempt(result: dict[str, Any], evidence: Mapping[str, Any], entry: Mapping[str, Any], *,
             card_id: Optional[str], actor: Optional[str]) -> None:
    """Record the pending attempt before the push: unrecordable (or unprovable) refuses, so no send is ever
    unaccounted for."""
    why = f"pushing {result['new_head_sha']} to Change #{result['change_id']}; landing needs exact-head Verify"
    row_id = _log(result, {**evidence, "pushed": None}, entry, core.PENDING_RESULT, why, card_id=card_id, actor=actor)
    if row_id is None:
        raise Refused("the Decision Trail cannot record the attempt verifiably; nothing was sent", blocked_by=UNKNOWN)
    result["attempt_decision_id"] = row_id


def _record(result: dict[str, Any], evidence: Mapping[str, Any], entry: Mapping[str, Any], *,
            card_id: Optional[str], actor: Optional[str]) -> None:
    """Record the one system ``rebase_change`` row of a confirmed send under its provenance id."""
    why = (f"Change #{result['change_id']} cleanly rebased onto {result['base_branch']} {str(result['base_sha'])[:12]}; "
           "no Build or Retry spent; fresh Verify required at the new head")
    row_id = _log(result, {**evidence, "pushed": True}, entry, core.SENT_RESULT, why, card_id=card_id, actor=actor)
    if row_id is None:
        result.update(reconcile_required=True, error=(
            f"sent {result['new_head_sha']} to {result['head_branch']}, but the rebase_change decision could not be "
            "recorded; reconcile the Decision Trail before any further update of this Change"))
        return
    result.update(ok=True, error=None, trail_decision_id=row_id, verify_handoff={
        "tool": "factonio_spawn_verify", "repo": result["repo"], "workstream": result["workstream"],
        "change_id": result["change_id"], "head_sha": result["new_head_sha"], "impl_card_id": result["impl_card_id"],
        "unit": result["unit"]})


def _reject(result: dict[str, Any], evidence: Mapping[str, Any], entry: Mapping[str, Any], *,
            card_id: Optional[str], actor: Optional[str]) -> None:
    """Report (and record as the attempt's outcome) a push the Change shows did not take effect."""
    why = f"the push of {result['new_head_sha']} to Change #{result['change_id']} was rejected; nothing was sent"
    recorded = _log(result, {**evidence, "pushed": False}, entry, core.NOT_SENT_RESULT, why, card_id=card_id,
                    actor=actor)
    result["error"] = ("the push was rejected (the lease on the expected head failed or the remote refused it); "
                       f"nothing was sent. Its attempt stays recorded as Decision Trail row "
                       f"{result['attempt_decision_id']}, so landing this Change needs exact-head Verify")
    if recorded is None:
        result.update(reconcile_required=True, error=result["error"] + (
            "; the rejection itself could not be recorded: reconcile the Decision Trail before resuming"))


def _send(ctx: Mapping[str, Any], result: dict[str, Any], git_dir: str, *, card_id: Optional[str],
          actor: Optional[str]) -> None:
    """Recheck pause, eligibility, the live target, base and destination, then push once, confirm and record. Once
    the attempt is recorded nothing proves a non-send but a rejection the Change confirms: every other outcome,
    an exception included, is unknown (``pushed: null``, ``reconcile_required``) and is never pushed again."""
    req, entry, cwd = ctx["req"], ctx["entry"], ctx["cwd"]
    facts, gate = _preflight(req, entry, result)
    url = _endpoint(cwd, ctx["remote"], entry, git_dir)
    if gate.get("base_branch") != result["base_branch"]:
        raise Refused("the Change's base moved while it was being replayed; preview again")
    _base_tip(cwd, url, result["base_branch"], result["base_sha"],
              "the Change's base moved from {pinned} to {live} while it was being replayed; preview again")
    new, evidence = result["new_head_sha"], _evidence({**result, "reverify_required": True}, facts)
    _attempt(result, evidence, entry, card_id=card_id, actor=actor)
    result["reverify_required"] = True  # from here on a send may have happened: only a proven non-send clears it
    try:
        push_ok = _push(cwd, git_dir, url, result["head_branch"], req.expected_head_sha, new)
        pushed = core.confirmed_send(push_ok, _readback(req, push_ok, new), new)
    except Exception:  # after the push was attempted, a failed confirmation proves nothing: unknown, never pre-send
        pushed = None
    result["pushed"] = pushed
    if pushed is None:
        result.update(reconcile_required=True, error=(
            f"whether {new} was sent is unknown (the push did not complete cleanly or the Change does not show it); "
            "reconcile the branch and the Decision Trail; it is never pushed again automatically"))
    elif pushed is False:
        result["reverify_required"] = False
        _reject(result, evidence, entry, card_id=card_id, actor=actor)
    else:
        _record(result, evidence, entry, card_id=card_id, actor=actor)


def _replay_and_send(ctx: Mapping[str, Any], result: dict[str, Any], *, card_id: Optional[str],
                     actor: Optional[str]) -> dict[str, Any]:
    req, cwd, head = ctx["req"], ctx["cwd"], ctx["req"].expected_head_sha
    with isolated_replay(cwd) as (run, objects):
        git_dir = os.path.dirname(objects)
        url = _endpoint(cwd, ctx["remote"], ctx["entry"], git_dir)
        base_sha = result["base_sha"] = _pin(cwd, url, req, str(result["base_branch"]), head)
        merge_base, commits = change_commits(run, base_sha, head)
        result["merge_base"] = merge_base
        error = core.linear_commits(merge_base, commits)
        if error is not None:
            raise Refused(error)
        if merge_base == base_sha:
            _nonempty(run, head, base_sha)
            result.update(ok=True, noop=True, new_head_sha=head, error=None)
            return result
        out = replay(run, base_sha, commits)
        if "stopped" in out:
            paths = ", ".join(c["path"] for c in out["conflicts"]) or "its files"
            result.update(conflict=True, conflicts=out["conflicts"], error=(
                f"rebase conflict at commit {out['stopped']} in {paths}: {core.CONFLICT_GUIDANCE}"))
            return result
        _proof(run, cwd, result, base_sha=base_sha, head=head, merge_base=merge_base, out=out)
        if req.dry_run:
            result.update(ok=True, error=None)
            return result
        _send(ctx, result, git_dir, card_id=card_id, actor=actor)
    return result


def rebase_only_change(args: Mapping[str, Any], *, card_id: Optional[str] = None, actor: Optional[str] = None,
                       remote: str = "origin") -> dict[str, Any]:
    """Cleanly rebase one tracked, open, unstacked Change onto the current tip of its base without a Build (see the
    module).

    ``args`` is the strict request (`verification.rebase_only.parse_request`; ``ValueError`` for an invalid one).
    Returns the restack-shaped result: ``ok``, ``pushed``, ``old_head_sha``, ``new_head_sha``, ``base_sha``,
    ``verdict_continuous`` (always false) and ``reverify_required``; a sent update adds ``verify_handoff``. A conflict
    is ``conflict: true`` with ``conflicts`` (``commit_sha``, ``path``) and Build Retry guidance. Every refusal is
    ``ok: false`` with an actionable, sanitized ``error`` (``blocked_by: state_unknown`` when a store, the live Change,
    its default branch or base cannot be read; ``reconcile_required: true`` when a send is uncertain or was not
    recorded)."""
    req = core.parse_request(args)
    entry = get_repo(req.repo)
    if entry is None:
        raise ValueError(f"Repository {req.repo!r} is not registered with Factonio")
    result = _initial(req, str(entry["repo"]))
    if is_local_only_repo(entry):
        return {**result, "local_only": True, "error": local_only_error(entry, "rebase")}
    try:
        gate = _preflight(req, entry, result)[1]
        cwd = entry_checkout(entry)
        if cwd is None:
            raise Refused("local checkout not registered or missing")
        result.update(head_branch=validate_default_branch(str(gate["head_branch"])),
                      base_branch=validate_default_branch(str(gate["base_branch"])))
        ctx = {"req": req, "entry": entry, "cwd": cwd, "remote": remote}
        return _replay_and_send(ctx, result, card_id=card_id, actor=actor)
    except Refused as refused:
        result.update(refused.extra, error=refused.error)
    except (ReplayError, StateUnknown, ValueError) as exc:
        result.update(error=str(exc), **({"blocked_by": UNKNOWN} if isinstance(exc, StateUnknown) else {}))
    except (OSError, subprocess.SubprocessError):
        result["error"] = "rebase-only update failed before anything was sent (a local Git or file operation failed)"
    return result

