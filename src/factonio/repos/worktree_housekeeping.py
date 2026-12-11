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
from .worktree_cards import live_worktree_entry, live_worktree_listing
from .worktree_ownership import (
    Scope, WorktreeCleanup, branch_owner_reason, delete_worker_branch, empty_cleanup, housekeep_scope,
    is_factonio_worker_branch, note_error, note_held, owned_worktree_label, protected_branches, prune_owned, scrub,
    validate_target,
)
# The ownership boundary's public names, re-exported so `worktrees` reaches both modules through one import edge.
from .worktree_ownership import (
    kanban_workspaces_root as kanban_workspaces_root, metadata_prune_decision as metadata_prune_decision,
    prune_leftover_registrations as prune_leftover_registrations, prune_missing_candidate as prune_missing_candidate,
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


class _Job(NamedTuple):
    branch: str
    sha: str
    trigger: Trigger
    facts: Mapping[str, Any]  # `pushed` (card_exit) / `merged` (archive) holder facts
    delete_branch: bool
    protected: frozenset[str]
    holder: HolderFn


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
                 out: WorktreeCleanup) -> None:
    """Release one holder of ``job.branch`` unless ``reason`` (or its live re-judgment) holds it; an ignored-data
    holder is only detached when ``kept`` (why the branch stays) is ``None``, else it is held."""
    label = owned_worktree_label(path, scope.root, scope.workspaces)
    action, detail = "remove", None
    problem: Optional[str | Exception] = None
    try:
        if reason is None:
            reason, action, detail = _live_reason(scope, job, path)
            reason = reason or (kept if action == "detach" else None)
        problem = None if reason else _release_worktree(scope.root, path, job.branch, job.sha, action)
    except Exception as exc:  # one worktree's failure never stops the others
        reason, problem = None, exc
    if reason:
        note_held(out, scope, label, job.branch, reason)
    elif problem:
        note_error(out, scope, label, job.branch, problem)
    elif action == "detach":
        out["detached"].append({"worktree": label, "branch": job.branch, "sha": job.sha,
                                "reason": scrub(scope, detail)})
    else:
        out["removed"].append({"worktree": label, "branch": job.branch})


def _branch_block(job: _Job) -> Optional[str]:
    if not is_factonio_worker_branch(job.branch):
        return "is not a Factonio worker branch"
    if job.branch in job.protected:
        return "is the repository's base/default branch"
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
    holders = [{**job.holder(e, job.sha, scope.root), **job.facts}
               for e in listing if e.get("branch") == job.branch and not e.get("bare")]
    owners = release_owners(holders, job.branch, scope.board) if holders else {}
    decisions = release_decision(holders, scope.root, job.sha, owners, job.trigger)
    kept = _kept_reason(scope, job, decisions) if decisions else None
    settled = len(out["held"]) + len(out["errors"])
    for path, reason, _action in sorted(decisions, key=lambda d: d[2] == "detach"):
        if kept is None and len(out["held"]) + len(out["errors"]) != settled:
            kept = f"{_KEPT_IGNORED} ({_OTHER_HOLDER})"  # a holder kept on the way: the branch stays
        _release_one(scope, job, path, reason, kept, out)
    if job.delete_branch:
        delete_worker_branch(scope, job.branch, job.sha, job.trigger, _branch_block(job), out)


def _checkout_of(entry_or_checkout: Mapping[str, Any] | str | Path) -> Path:
    if isinstance(entry_or_checkout, Mapping):
        checkout = entry_checkout(entry_or_checkout)
        if checkout is None:
            raise OSError("the repository checkout is missing")
        return checkout
    return Path(entry_or_checkout)


def housekeep_branch(
    entry_or_checkout: Mapping[str, Any] | str | Path, branch: str, sha: str, *, trigger: Trigger,
    delete_branch: bool, kanban_db_path: Optional[str | Path] = None, board: Optional[str] = None,
    merged: Optional[bool] = None, holder: HolderFn,
) -> WorktreeCleanup:
    """Implicit housekeeping of ``branch`` at exactly ``sha`` after ``trigger`` succeeded: owned worktrees holding it
    are removed (clean) or detached (ignored data, only when the branch is about to be deleted, else held) per
    `release_decision`; with ``delete_branch`` a Factonio worker branch (`is_factonio_worker_branch`, never the
    default branch) no worktree or active card holds is compare-and-deleted at ``sha``; dead owned registrations
    are pruned. ``merged`` is the ``archive`` trigger's merge fact. Never raises: every failure lands in ``errors``;
    re-running is a no-op."""
    out = empty_cleanup()
    scope: Optional[Scope] = None
    try:
        if trigger not in TRIGGERS:
            raise ValueError(f"unknown housekeeping trigger {trigger!r}")
        scope = housekeep_scope(_checkout_of(entry_or_checkout), kanban_db_path, board)
        facts: dict[str, Any] = {"pushed": _sha_pushed(scope.root, sha)} if trigger == "card_exit" else \
            {"merged": merged}
        _housekeep(scope, _Job(branch, sha, trigger, facts, delete_branch, protected_branches(entry_or_checkout),
                               holder), out)
        prune_owned(scope, out)
    except Exception as exc:  # housekeeping never breaks the primary operation
        note_error(out, scope, None, None, exc)
    return out


def housekeep_card_exit(
    task_row: Mapping[str, Any], *, board: Optional[str] = None, kanban_db_path: Optional[str | Path] = None,
    holder: HolderFn,
) -> WorktreeCleanup:
    """Card exit of a ``done`` / ``archived`` card: its ``<checkout>/.worktrees/t_<hex>`` workspace is removed when
    clean and its exact HEAD is on an origin remote ref (the local branch is kept), then the checkout's dead owned
    registrations are pruned. Any other workspace is never touched. Never raises."""
    out = empty_cleanup()
    scope: Optional[Scope] = None
    try:
        ws = task_row.get("workspace_path")
        if task_row.get("status") not in ("done", "archived") or not isinstance(ws, str) or not os.path.isdir(ws) \
                or os.path.islink(ws):
            return out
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
    _housekeep(scope, _Job(str(entry["branch"]), sha, "card_exit", {"pushed": _sha_pushed(scope.root, sha)}, False,
                           frozenset(), holder), out)


def sweep_archived_cards(
    entry: Mapping[str, Any], cards: Sequence[Mapping[str, Any]], *, base_ref: Optional[str] = None,
    kanban_db_path: Optional[str | Path] = None, board: Optional[str] = None, holder: HolderFn,
) -> WorktreeCleanup:
    """After `archive_workstream`: for each ``archived`` card in ``cards`` (rows with ``status``,
    ``workspace_path``, ``branch_name``), release its live workspace worktree and compare-and-delete its Factonio
    worker branch only when its exact current SHA is an ancestor of the resolved base ref or is the recorded head
    of a ``MERGED`` / ``CLOSED`` Change for that branch (else ``held``); then prune dead owned registrations.
    Never raises."""
    out = empty_cleanup()
    scope: Optional[Scope] = None
    try:
        scope = housekeep_scope(_checkout_of(entry), kanban_db_path, board)
        default = str(entry.get("default_branch") or "main")
        _sweep(scope, entry, cards, (resolve_base_ref(scope.root, default, base_ref),
                                     protected_branches(entry, base_ref)), holder, out)
        prune_owned(scope, out)
    except Exception as exc:  # archiving already happened: report only
        note_error(out, scope, None, None, exc)
    return out


def _sweep(scope: Scope, entry: Mapping[str, Any], cards: Sequence[Mapping[str, Any]],
           base: tuple[Optional[str], frozenset[str]], holder: HolderFn, out: WorktreeCleanup) -> None:
    listing, err = live_worktree_listing(scope.root)
    if err:
        raise OSError(err)
    by_path = {Path(str(e["path"])).resolve(): e for e in listing[1:] if e.get("branch") and not e.get("bare")}
    heads: dict[str, dict[str, set[str]]] = {}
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
            heads: dict[str, dict[str, set[str]]]) -> bool:
    """Whether ``target``'s exact sha is in ``base``, or is the recorded head SHA of a ``MERGED`` / ``CLOSED``
    Change for its branch (`finished_change_heads`, looked up once). A branch-name-only match never counts: new
    local commits on a branch whose earlier Change closed stay unmerged."""
    branch, sha = target
    if base and _facade._run_git_ro(["merge-base", "--is-ancestor", sha, base], cwd=scope.root).returncode == 0:
        return True
    if "by_branch" not in heads:
        heads["by_branch"] = finished_change_heads(entry.get("repo"))[0]
    return bool(sha) and sha.lower() in heads["by_branch"].get(branch, set())
