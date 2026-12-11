"""Implicit worktree housekeeping engine: one fail-closed release path for every lifecycle `Trigger`.

`release_decision` decides per holder; this shell re-judges each one live, then runs `git worktree remove` (never
`--force`) or a compare-and-swap HEAD detach, and compare-and-deletes the worker branch (`worktree_ownership`).
An ignored-data worktree is detached only when its branch is about to be deleted; otherwise it is held. A holder's
cleanliness is judged by the caller's `HolderFn` (`worktrees._release_holder`), keeping this module below
`worktrees`.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Optional, Sequence

from .forge import entry_checkout
from .worktree_cards import MANAGED_WORKTREE_RE, live_worktree_entry, live_worktree_listing
from .worktree_ownership import (
    BRANCH_GONE, Scope, WorktreeCleanup, branch_owner_reason, default_branches, delete_worker_branch, empty_cleanup,
    housekeep_scope, is_factonio_worker_branch, note_held, owned_worktree_label,
    protected_branches, prune_owned, reattach_head, ref_reason, validate_target,
)
# The ownership boundary's public names, re-exported so `worktrees` reaches both modules through one import edge.
from .worktree_ownership import (
    kanban_workspaces_root as kanban_workspaces_root, loose_scope as loose_scope,
    metadata_prune_decision as metadata_prune_decision, note_error as note_error, scrub as scrub,
    prune_missing_candidate as prune_missing_candidate,
    prune_owned_worktree_metadata as prune_owned_worktree_metadata, workspace_roots as workspace_roots,
)
from .worktree_release import TRIGGERS, Trigger, moved_during_scan, release_decision, release_owners, release_worktree
from .worktree_remote import finished_change_heads, resolve_base_ref

# Patch seams (`factonio.repos._run_git`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]

_release_worktree = release_worktree  # test seam: one worktree's release failing
HolderFn = Callable[[Mapping[str, Any], str, Path], dict[str, Any]]  # (porcelain entry, sha, checkout) -> holder

_KEPT_IGNORED = "holds ignored data outside regenerable paths; kept with its branch"
_OTHER_HOLDER = "another worktree holding the branch is kept"
_BASE_BRANCH = "is the repository's base/default branch"
_DETACH_RAISED = "a holder's detach raised; the branch is kept"
_Settle = tuple[Optional[str], Optional[dict[str, Any]]]  # (worktree label, its `detached` entry or None)


class _Job(NamedTuple):
    branch: str
    sha: str
    trigger: Trigger
    facts: Mapping[str, Any]  # `pushed` (card_exit) / `merged` (archive) holder facts
    delete_branch: bool
    protected: frozenset[str]
    holder: HolderFn
    only: Optional[Path] = None  # card exit: the exiting card's resolved workspace, the one holder it may release


def _sha_pushed(root: Path, sha: str) -> bool:
    """Whether a local ``refs/remotes/origin/*`` ref contains ``sha`` (no fetch: card-exit hooks stay offline)."""
    proc = _facade._run_git_ro(["for-each-ref", "--count=1", "--contains", sha, "--format=%(refname)",
                                "refs/remotes/origin/"], cwd=root)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def _live_reason(scope: Scope, job: _Job, path: str) -> tuple[Optional[str], str, Optional[str]]:
    """``(hold reason, action, state detail)`` of ``path`` re-judged right before releasing it from a fresh porcelain
    entry, fresh cleanliness and fresh Kanban ownership; a worktree no longer holding ``job.branch`` holds."""
    current, err = live_worktree_entry(scope.root, path)
    if err:
        return f"could not be re-listed: {err}", "remove", None
    live = current if current and current.get("branch") == job.branch and not current.get("bare") else {"path": path}
    holder = {**job.holder(live, job.sha, scope.root), **job.facts}
    owners = release_owners([holder], job.branch, scope.board)
    ((_, reason, action),) = release_decision([holder], scope.root, job.sha, owners, job.trigger)
    return reason or moved_during_scan(scope.root, path, job.branch, job.sha), action, holder["detail"]


def _release_one(scope: Scope, job: _Job, path: str, reason: Optional[str], kept: Optional[str],
                 out: WorktreeCleanup) -> Optional[_Settle]:
    """Release one holder of ``job.branch`` unless ``reason`` (or its live re-judgment) holds it; an ignored-data
    holder is only detached when ``kept`` (why the branch stays) is ``None``, else it is held; a base/default
    branch's holders are never removed. What
    `_settle_detached` must reconcile when the branch is not deleted: its label and ``detached`` entry when it was
    detached, or ``None`` as the entry when its detach raised (the HEAD may or may not have moved)."""
    label = owned_worktree_label(path, scope.root, scope.workspaces)
    action, detail = "remove", None
    problem: Optional[str | Exception] = None
    try:
        if reason is None:
            reason, action, detail = _live_reason(scope, job, path)
            base = _BASE_BRANCH if job.branch in job.protected else None  # the base branch keeps its worktrees
            reason = reason or (kept if action == "detach" else base)
        problem = None if reason else _release_worktree(scope.root, path, job.branch, job.sha, action)
    except Exception as exc:  # one worktree's failure never stops the others
        reason, problem = None, exc
    if reason:
        note_held(out, scope, label, job.branch, reason)
    elif problem:
        note_error(out, scope, label, job.branch, problem)
        if action == "detach" and isinstance(problem, Exception):
            return label, None
    elif action == "detach":
        out["detached"].append({"worktree": label, "branch": job.branch, "sha": job.sha,
                                "reason": scrub(scope, detail)})
        return label, out["detached"][-1]
    else:
        out["removed"].append({"worktree": label, "branch": job.branch})
    return None


def _branch_block(job: _Job) -> Optional[str]:
    if not is_factonio_worker_branch(job.branch):
        return "is not a Factonio worker branch"
    if not job.protected:
        return "the repository's default branch could not be established"
    if job.branch in job.protected:
        return _BASE_BRANCH
    if job.trigger == "archive" and job.facts.get("merged") is not True:
        return "not merged into base and no merged/closed Change"
    return None


def _kept_reason(scope: Scope, job: _Job, decisions: Sequence[tuple[str, Optional[str], str]]) -> Optional[str]:
    """Why an ignored-data holder must be held rather than detached: its branch is not about to be deleted (not
    requested, a branch guard refuses it, another holder stays, an active card owns it, Kanban is unreadable or the
    ref moved); ``None`` only when the branch will be compare-and-deleted once its holders are released."""
    if not job.delete_branch:
        return _KEPT_IGNORED
    why = _branch_block(job) or (_OTHER_HOLDER if any(r for _, r, _a in decisions) else None) \
        or branch_owner_reason(scope, job.branch, job.sha)
    return f"{_KEPT_IGNORED} ({why})" if why else None


def _housekeep(scope: Scope, job: _Job, out: WorktreeCleanup) -> None:
    """Release every worktree holding ``job.branch`` that passes `release_decision` for ``job.trigger`` (each one
    re-judged live first; removals before detaches), then (``delete_branch``) compare-and-delete the branch."""
    validate_target(job.branch, job.sha)
    listing, err = live_worktree_listing(scope.root)
    if err:
        raise OSError(err)
    holders = [{**job.holder(e, job.sha, scope.root), **job.facts} for e in listing
               if e.get("branch") == job.branch and not e.get("bare")
               and (job.only is None or Path(str(e["path"])).resolve() == job.only)]
    owners = release_owners(holders, job.branch, scope.board) if holders else {}
    decisions = release_decision(holders, scope.root, job.sha, owners, job.trigger)
    kept = _kept_reason(scope, job, decisions) if decisions else None
    settled = len(out["held"]) + len(out["errors"])
    detached: list[tuple[str, _Settle]] = []
    try:
        for path, reason, _action in sorted(decisions, key=lambda d: d[2] == "detach"):
            if kept is None and len(out["held"]) + len(out["errors"]) != settled:
                kept = f"{_KEPT_IGNORED} ({_OTHER_HOLDER})"  # a holder kept on the way: the branch stays
            if (settle := _release_one(scope, job, path, reason, kept, out)) is not None:
                detached.append((path, settle))
        if job.delete_branch:
            raised = any(entry is None for _p, (_l, entry) in detached)
            delete_worker_branch(scope, job.branch, job.sha, job.trigger,
                                 _branch_block(job) or (_DETACH_RAISED if raised else None), out)
    except Exception as exc:  # a raising branch delete still reconciles every detached holder below
        note_error(out, scope, None, job.branch, exc)
    if {"branch": job.branch, "sha": job.sha} not in out["branches_deleted"]:
        for path, settle in detached:
            _settle_detached(scope, job, path, settle, out)


def _settle_detached(scope: Scope, job: _Job, path: str, settle: _Settle, out: WorktreeCleanup) -> None:
    """The branch delete did not commit after ``path`` was detached for it: put the worktree back on ``job.branch``
    when both are still exactly ``job.sha`` and report it ``held``; a branch gone meanwhile leaves it detached. A
    holder whose detach raised (no entry) is left alone while its HEAD is still symbolic. A raising git call here is
    reported in ``errors`` and leaves the holder's entry as it was."""
    label, entry = settle
    try:
        if entry is None and _facade._run_git_ro(["symbolic-ref", "-q", "HEAD"], cwd=Path(path)).returncode == 0:
            return
        why = ref_reason(scope, job.branch, job.sha)
        if why == BRANCH_GONE:
            return
        why = why or reattach_head(Path(path), job.branch, job.sha, job.trigger)
    except Exception as exc:  # one holder's failure never stops the others; its files were never touched
        note_error(out, scope, label, job.branch, exc)
        return
    if entry is not None:
        out["detached"].remove(entry)
    elif why is None:
        return  # the raising detach is undone; its error is already reported
    note_held(out, scope, label, job.branch,
              f"{_KEPT_IGNORED} (the branch delete did not commit)" if why is None else
              f"left detached at {job.sha[:12]}, its branch was kept: {why}")


def _prune_first(scope: Scope, out: WorktreeCleanup) -> None:
    """Prune dead owned registrations before releasing a branch, so a dead registration on it neither holds the
    branch nor its ignored-data siblings; a raising prune is reported and never blocks the release."""
    try:
        prune_owned(scope, out)
    except Exception as exc:  # pruning is best-effort; branch housekeeping still runs
        note_error(out, scope, None, None, exc)


def _checkout_of(entry_or_checkout: Mapping[str, Any] | str | Path) -> Path:
    checkout = entry_checkout(entry_or_checkout) if isinstance(entry_or_checkout, Mapping) else \
        Path(entry_or_checkout)
    if checkout is None or not checkout.is_dir():
        raise OSError("the repository checkout is missing")
    return checkout


def housekeep_branch(
    entry_or_checkout: Mapping[str, Any] | str | Path, branch: str, sha: str, *, trigger: Trigger,
    delete_branch: bool, kanban_db_path: Optional[str | Path] = None, board: Optional[str] = None,
    merged: Optional[bool] = None, holder: HolderFn,
) -> WorktreeCleanup:
    """Implicit housekeeping of ``branch`` at exactly ``sha`` after ``trigger`` succeeded: owned worktrees holding it
    are removed (clean) or detached (ignored data, only when the branch is about to be deleted, else held) per
    `release_decision`; with ``delete_branch`` a Factonio worker branch (`is_factonio_worker_branch`, never the
    default branch) no worktree or active card holds is compare-and-deleted at ``sha``, after dead owned
    registrations are pruned. ``merged`` is the ``archive`` trigger's merge fact. Never raises: every failure lands
    in ``errors``; re-running is a no-op."""
    out = empty_cleanup()
    scope = loose_scope(entry_or_checkout)
    try:
        if trigger not in TRIGGERS:
            raise ValueError(f"unknown housekeeping trigger {trigger!r}")
        validate_target(branch, sha)
        scope = housekeep_scope(_checkout_of(entry_or_checkout), kanban_db_path, board)
        facts: dict[str, Any] = {"pushed": _sha_pushed(scope.root, sha)} if trigger == "card_exit" else \
            {"merged": merged}
        protected = protected_branches(scope.root, entry_or_checkout) | default_branches(scope.root)
        _prune_first(scope, out)
        _housekeep(scope, _Job(branch, sha, trigger, facts, delete_branch, protected, holder), out)
    except Exception as exc:  # housekeeping never breaks the primary operation
        note_error(out, scope, None, None, exc)
    return out


def housekeep_card_exit(
    task_row: Mapping[str, Any], *, board: Optional[str] = None, kanban_db_path: Optional[str | Path] = None,
    holder: HolderFn,
) -> WorktreeCleanup:
    """Card exit of a ``done`` / ``archived`` card: its ``<checkout>/.worktrees/t_<hex>`` workspace (exactly that
    one, never another worktree on the same branch) is removed when clean and its exact HEAD is on an origin remote
    ref (the local branch is kept), then the checkout's dead owned registrations are pruned. Any other workspace is
    never touched (no git call at all). Never raises."""
    out = empty_cleanup()
    ws = task_row.get("workspace_path")
    if task_row.get("status") not in ("done", "archived") or not isinstance(ws, str) or not os.path.isabs(ws) \
            or Path(ws).parent.name != ".worktrees" or not MANAGED_WORKTREE_RE.fullmatch(Path(ws).name) \
            or not os.path.isdir(ws) or os.path.islink(ws):
        return out
    scope = loose_scope(str(Path(ws).parent.parent))
    try:
        scope = housekeep_scope(Path(ws), kanban_db_path, board)
        label = owned_worktree_label(ws, scope.root, ())
        if label is None:
            return out
        _card_exit_workspace(scope, Path(ws).resolve(), label, holder, out)
        prune_owned(scope, out)
    except Exception as exc:  # a card-exit hook never breaks a Kanban transition
        note_error(out, scope, None, None, exc)
    return out


def _card_exit_workspace(scope: Scope, real: Path, label: str, holder: HolderFn, out: WorktreeCleanup) -> None:
    listing, err = live_worktree_listing(scope.root)
    if err:
        raise OSError(err)
    entry = next((e for e in listing[1:] if Path(str(e["path"])).resolve() == real), None)
    if entry is None or not entry.get("branch") or entry.get("bare"):
        note_held(out, scope, label, None, "is not a registered worktree on a branch")
        return
    sha = str(entry.get("head_sha") or "")
    validate_target(str(entry["branch"]), sha)
    _housekeep(scope, _Job(str(entry["branch"]), sha, "card_exit", {"pushed": _sha_pushed(scope.root, sha)}, False,
                           frozenset(), holder, real), out)


def sweep_archived_cards(
    entry: Mapping[str, Any], cards: Sequence[Mapping[str, Any]], *, base_ref: Optional[str] = None,
    kanban_db_path: Optional[str | Path] = None, board: Optional[str] = None, holder: HolderFn,
) -> WorktreeCleanup:
    """After `archive_workstream`: for each ``archived`` card in ``cards`` (rows with ``status``,
    ``workspace_path``, ``branch_name``), release its live workspace worktree and compare-and-delete its Factonio
    worker branch only when its exact current SHA is an ancestor of the resolved base ref or is the recorded head
    of a ``MERGED`` / ``CLOSED`` Change for that branch (else ``held``), after pruning dead owned registrations.
    Never raises."""
    out = empty_cleanup()
    scope = loose_scope(entry)
    try:
        scope = housekeep_scope(_checkout_of(entry), kanban_db_path, board)
        default = str(entry.get("default_branch") or "main")
        base = (resolve_base_ref(scope.root, default, base_ref),
                protected_branches(scope.root, entry, base_ref) | default_branches(scope.root))
        _prune_first(scope, out)
        _sweep(scope, entry, cards, base, holder, out)
    except Exception as exc:  # archiving already happened: report only
        note_error(out, scope, None, None, exc)
    return out


def _sweep(scope: Scope, entry: Mapping[str, Any], cards: Sequence[Mapping[str, Any]],
           base: tuple[Optional[str], frozenset[str]], holder: HolderFn, out: WorktreeCleanup) -> None:
    listing, err = live_worktree_listing(scope.root)
    if err:
        raise OSError(err)
    by_path = {Path(str(e["path"])).resolve(): e for e in listing[1:] if e.get("branch") and not e.get("bare")}
    heads: dict[str, set[str]] = {}
    seen: set[str] = set()
    for card in cards:
        try:
            target = _archived_target(scope, card, by_path)
            if target is None or target[0] in seen:
                continue
            seen.add(target[0])
            merged = _landed(scope, entry, target, base[0], heads)
            _housekeep(scope, _Job(*target, "archive", {"merged": merged}, True, base[1], holder), out)
        except Exception as exc:  # one card's failure never stops the sweep
            note_error(out, scope, None, None, exc)


def _archived_target(scope: Scope, card: Mapping[str, Any], by_path: Mapping[Path, Mapping[str, Any]],
                     ) -> Optional[tuple[str, str]]:
    """``(branch, sha)`` an archived card left behind: its live workspace worktree's, else its still-present
    ``branch_name``; ``None`` when neither remains or the card is not archived."""
    if card.get("status") != "archived":
        return None
    ws = card.get("workspace_path")
    live = by_path.get(Path(ws).resolve()) if isinstance(ws, str) and os.path.isabs(ws) else None
    if live is not None:
        return str(live["branch"]), str(live.get("head_sha") or "")
    branch = card.get("branch_name")
    if not isinstance(branch, str) or not branch:
        return None
    validate_target(branch)
    ref = _facade._run_git_ro(["rev-parse", "--verify", "-q", f"refs/heads/{branch}"], cwd=scope.root)
    return (branch, ref.stdout.strip()) if ref.returncode == 0 else None


def _landed(scope: Scope, entry: Mapping[str, Any], target: tuple[str, str], base: Optional[str],
            heads: dict[str, set[str]]) -> bool:
    """Whether ``target``'s exact sha is in ``base``, or is the recorded head SHA of a ``MERGED`` / ``CLOSED``
    Change for its branch (`finished_change_heads` of that branch, looked up once; a failed or possibly truncated
    lookup finds none). A branch-name-only match never counts: new local commits on a branch whose earlier Change
    closed stay unmerged."""
    branch, sha = target
    if base and _facade._run_git_ro(["merge-base", "--is-ancestor", sha, base], cwd=scope.root).returncode == 0:
        return True
    if branch not in heads:
        heads[branch] = finished_change_heads(entry.get("repo"), [branch])[0].get(branch, set())
    return bool(sha) and sha.lower() in heads[branch]
