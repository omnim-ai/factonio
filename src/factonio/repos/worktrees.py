"""Worktree audit and safety-gated cleanup: dirty inventory, safety buckets, recheck-before-removal."""

from __future__ import annotations

import collections
import contextlib
import errno
import hashlib
import json
import os
import shutil
import stat
import sys
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ..config.config import get_repo, list_repos
from ..foundation.git_cli import clean_git_env, git_err, parse_status_z, run_git, run_git_ro
from ..foundation.ports import CloseChangeReq, ForgeError
from ..foundation.validators import full_sha_or_none, validate_change_id, validate_full_sha
from ..foundation.vocabulary import WORKTREE_BUCKETS
from ..harness.audit import audit_regenerable_dirs
from .forge import FORGE_ERRORS, entry_checkout, repo_forge, repo_identity
from .registry import RepoNotFoundError
from .worktree_size import (
    SIZE_MAX_ENTRIES as SIZE_MAX_ENTRIES, SIZE_MAX_SECONDS as SIZE_MAX_SECONDS, SIZE_NOTE as SIZE_NOTE, SizeReport,
    dir_size_bytes as _dir_size_bytes, human_size, logical_size as logical_size,
    match_regenerable_ignored as _match_regenerable_ignored,
)
from .worktree_fs import (
    PartlyRemoved as _PartlyRemoved, ROOT_DIR_FLAGS as _ROOT_DIR_FLAGS, SUBDIR_FLAGS as _SUBDIR_FLAGS,
    dir_listing as _listing, inspected_size as _inspected_size, is_real_path_chain as _is_real_chain,
    leaf_ident as _leaf_ident, owner_rwx as _owner_rwx, parent_dir_fd as _parent_dir_fd,
    plain_subdirs as _plain_subdirs, remove_tree as _remove_tree, tree_at as _tree_at,
)
from .worktree_cards import (
    Recheck as _Recheck, STRIP_LOCKED as _STRIP_LOCKED, STRIP_REFUSAL, active_kanban_cards as _active_cards,
    bucket_for as _bucket_for, default_kanban_db_path as _default_kanban_db_path, is_within as _is_within,
    linked_worktree_admin_dir as _linked_worktree_admin_dir, live_worktree_entry as _live_worktree_entry,
    live_worktree_listing as _live_worktree_listing, lock_held as _lock_held, match_active_card as _match_active_card,
    nested_repo_refusal, origin_full_repo as _origin_full_repo, parse_worktree_porcelain,
    query_active_cards as _query_active_cards, release_board, strip_skip_reason as _strip_skip_reason,
    summarize_dirty_state as _summarize_dirty_state,
)
from .worktree_remote import (
    classify_remote as _classify_remote, list_prs_by_branch as _list_prs_by_branch,
    resolve_base_ref as _resolve_base_ref, worktree_age_days as _worktree_age_days,
)
from .worktree_release import (
    CHECKOUT_BATCH as _CHECKOUT_BATCH, STATUS_FAILED as _STATUS_FAILED, held_ignored as _held_ignored,
    hides_index_entries as _hides_index_entries, moved_during_scan as _moved_during_scan,
    open_tracked as _open_tracked, release_base_refusal as _release_base_refusal, release_decision,
    release_nested_repo_refusal as _release_nested_repo_refusal, release_owners as _release_owners,
    release_worktree as _release_worktree, smudged as _smudged, staged_entries as _staged_entries,
    status_hold as _status_hold,
)
from .worktree_prune import prune_single_candidate as _prune_single_candidate
from .worktree_housekeeping import (
    WorktreeCleanup as WorktreeCleanup, empty_cleanup as empty_cleanup,
    housekeep_branch as _housekeep_branch, housekeep_card_exit as _housekeep_card_exit,
    is_factonio_worker_branch as is_factonio_worker_branch, kanban_workspaces_root as kanban_workspaces_root,
    loose_scope as _loose_scope, metadata_prune_decision as metadata_prune_decision, note_error as _note_error,
    owned_worktree_label as owned_worktree_label, prune_missing_candidate as _prune_missing_candidate,
    prune_owned_worktree_metadata as prune_owned_worktree_metadata, scrub as _scrub,
    sweep_archived_cards as _sweep_archived_cards, workspace_roots as _workspace_roots,
)
from .worktree_release import TRIGGERS as TRIGGERS, Trigger as Trigger
# Public names importable from this module before the split (sourced via siblings to keep the import graph flat).
from .worktree_cards import (
    INACTIVE_CARD_STATUSES as INACTIVE_CARD_STATUSES, normalize_repo as normalize_repo,
    open_kanban_ro as open_kanban_ro, resolve_kanban_db_path as resolve_kanban_db_path,
)
from .worktree_size import pruned_path_filter as pruned_path_filter
from .worktree_remote import (
    gh_call_kwargs as gh_call_kwargs, gh_repo_arg as gh_repo_arg, is_github as is_github,
    is_local_only_repo as is_local_only_repo, repo_host as repo_host, validate_git_ref as validate_git_ref,
)

_nested_repo_refusal = nested_repo_refusal

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


_MAX_LISTED_PATHS = 50


def _size_fields(wt_path: Optional[Path], main_path: Path, head_sha: Optional[str]) -> dict[str, Any]:
    """The audit's logical size columns of ``wt_path`` (``None``: a missing worktree, zero bytes), classified with the
    ``regenerable_dirs`` of its committed manifest at ``head_sha``."""
    report, sha = SizeReport(0, 0, True), full_sha_or_none(head_sha)
    if wt_path is not None:
        report = _dir_size_bytes(wt_path, _manifest_regenerable_dirs(main_path, sha) if sha else [])
    total = report.local + report.regenerable
    return {"size_bytes": total, "size_human": human_size(total), "local_bytes": report.local,
            "regenerable_bytes": report.regenerable, "size_exact": report.exact, "size_basis": "logical"}


def _is_regenerable_ignored(rel: str, worktree_path: Optional[Path] = None, deep: bool = False) -> bool:
    if _match_regenerable_ignored(rel) is None:
        return False
    return worktree_path is None or (_is_real_tree if deep else _is_real_chain)(rel, worktree_path)


def _is_real_tree(rel: str, worktree_path: Path) -> bool:
    """`_is_real_chain`, plus every descendant of a reported (opaque) directory is a real directory or regular
    file: git lists an ignored directory as one entry and never reveals a symlink inside it. Each component is
    opened ``O_NOFOLLOW`` relative to its parent's descriptor, so a directory swapped for a symlink mid-scan
    raises `OSError` (False) instead of being followed."""
    parts = [p for p in rel.strip("/").split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return False
    is_dir = rel.endswith("/")
    try:
        fd = os.open(worktree_path, _ROOT_DIR_FLAGS)
    except OSError:
        return False
    try:
        for name in parts if is_dir else parts[:-1]:
            child = os.open(name, _SUBDIR_FLAGS, dir_fd=fd)
            fd, parent = child, fd
            os.close(parent)
        return _is_plain_tree_at(fd) if is_dir else stat.S_ISREG(os.lstat(parts[-1], dir_fd=fd).st_mode)
    except OSError:
        return False
    finally:
        os.close(fd)


def _is_plain_tree_at(root_fd: int) -> bool:
    """Depth-first walk below ``root_fd`` (caller keeps ownership) holding one descriptor per open level; False on
    any symlink, special file or unopenable/unlistable directory."""
    fds: list[int] = []  # owned; fds[k] is the directory whose pending subdirectories are levels[k + 1]
    try:
        top = _plain_subdirs(root_fd)
        levels = [] if top is None else [top]
        while levels and levels[-1]:
            fds.append(os.open(levels[-1].pop(), _SUBDIR_FLAGS, dir_fd=fds[-1] if fds else root_fd))
            subdirs = _plain_subdirs(fds[-1])
            if subdirs is None:
                return False
            levels.append(subdirs)
            while len(levels) > 1 and not levels[-1]:
                levels.pop()
                os.close(fds.pop())
        return top is not None
    except OSError:
        return False
    finally:
        for fd in fds:
            os.close(fd)


def _classify_status_entries(
    wt_path: Path, stdout: str, deep: bool = False, regenerable: Optional[list[str]] = None,
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Split ``git status -z`` output into ``(tracked, ignored_data, scratch, nested_repos)``; ``deep`` also
    walks regenerable ignored directories (`_is_real_tree`). The regenerable ignored entries are appended to
    ``regenerable`` when given."""
    tracked: list[str] = []
    ignored_data: list[str] = []
    scratch: list[str] = []
    nested_repos: list[str] = []
    for code, rel in parse_status_z(stdout):
        if code in ("??", "!!") and rel.endswith("/") and (wt_path / rel / ".git").exists():
            # Nested repository/worktree: git lists it as one opaque entry, but it holds its own history.
            nested_repos.append(rel.rstrip("/"))
        elif code == "??":
            scratch.append(rel)
        elif code == "!!":
            if not _is_regenerable_ignored(rel, wt_path, deep):
                ignored_data.append(rel)
            elif regenerable is not None:
                regenerable.append(rel)
        else:
            tracked.append(rel)
    return tracked, ignored_data, scratch, nested_repos


def _status_z(path: Path) -> Optional[str]:
    """``git status -z`` (ignored and every untracked file) of ``path`` read as bytes and decoded losslessly
    (`os.fsdecode`, so a CR in a name is never turned into a LF), or ``None`` when git failed or timed out."""
    proc = run_git_ro(["status", "--porcelain=v1", "-z", "--ignored=matching", "--untracked-files=all"], cwd=path,
                      text=False, capture_errors=True, env=clean_git_env())
    return os.fsdecode(proc.stdout) if proc.returncode == 0 else None


def dirty_inventory(wt_path: Path) -> dict[str, Any]:
    """Classify a worktree's local state, including ignored files.

    ``wip:N`` counts tracked edits plus ignored files outside the regenerable allowlist;
    ``scratch:N`` counts untracked (non-ignored) files when nothing protected exists; ``regenerable`` lists every
    (uncapped) ignored entry the regenerable classifier accepts, none below a symlink.
    """
    status = _status_z(wt_path)
    if status is None:
        # Unknown state must never look prunable.
        return {"dirty": "wip:?", "tracked": [], "ignored_data": [], "scratch": [], "regenerable": [],
                "hold_reason": "git status failed"}
    regenerable: list[str] = []
    tracked, ignored_data, scratch, nested_repos = _classify_status_entries(wt_path, status, regenerable=regenerable)
    dirty, reason = _summarize_dirty_state(tracked, ignored_data, scratch)
    return {
        "regenerable": regenerable,
        "dirty": dirty,
        "tracked": tracked[:_MAX_LISTED_PATHS],
        "ignored_data": ignored_data[:_MAX_LISTED_PATHS],
        "scratch": scratch[:_MAX_LISTED_PATHS],
        "nested_repos": nested_repos,
        "hold_reason": reason,
    }


def _resolve_kanban_db(kanban_db_path: Optional[str | Path]) -> Optional[Path]:
    return Path(kanban_db_path) if kanban_db_path else _default_kanban_db_path()


def _resolve_audit_targets(repo_spec: Optional[str]) -> list[dict[str, Any]]:
    if repo_spec:
        entry = get_repo(repo_spec)
        if entry is not None:
            return [entry]
        path = Path(repo_spec).expanduser()
        if path.is_dir():
            return [{"slug": path.name, "repo": None, "path": str(path.resolve()), "default_branch": None}]
        raise RepoNotFoundError(f"Repository {repo_spec!r} is not registered and is not a local directory")
    repos = list_repos()
    return [dict(info, slug=info.get("slug") or slug) for slug, info in sorted(repos.items()) if isinstance(info, dict)]


def _audit_one_repo(
    target: dict[str, Any],
    *,
    base_ref: Optional[str],
    cards: list[dict[str, Any]],
    check_pr: bool,
    now_ts: float,
) -> dict[str, Any]:
    main_path = Path(str(target.get("path") or "")).expanduser()
    result: dict[str, Any] = {
        "slug": target.get("slug"),
        "repo": target.get("repo"),
        "path": str(main_path),
        "base_ref": None,
        "worktrees": [],
        "pr_error": None,
        "error": None,
    }
    if not main_path.is_dir():
        result["error"] = f"local checkout not found: {main_path}"
        return result
    listing = _facade._run_git_ro(["worktree", "list", "--porcelain"], cwd=main_path)
    if listing.returncode != 0:
        result["error"] = git_err(listing, "worktree list")
        return result

    entries = parse_worktree_porcelain(listing.stdout)
    main_entry = entries[0] if entries else None
    full_repo = target.get("repo") or _origin_full_repo(main_path)
    result["repo"] = full_repo
    default_branch = str(target.get("default_branch") or (main_entry or {}).get("branch") or "main")
    resolved_base = _resolve_base_ref(main_path, default_branch, base_ref)
    result["base_ref"] = resolved_base

    prs: dict[str, dict[str, Any]] = {}
    if check_pr:
        prs, result["pr_error"] = _list_prs_by_branch(full_repo)

    main_resolved = Path(main_entry["path"]).resolve() if main_entry else main_path.resolve()
    for raw in entries[1:]:
        if raw.get("bare"):
            continue
        wt_path = Path(raw["path"])
        if wt_path.exists() and wt_path.resolve() == main_resolved:
            continue
        entry = _inspect_worktree(
            raw, main_path=main_path, full_repo=full_repo, slug=target.get("slug"),
            resolved_base=resolved_base, prs=prs, cards=cards, now_ts=now_ts, registered=entries,
        )
        entry.pop("scratch_paths", None)
        result["worktrees"].append(entry)
    return result


def _inspect_worktree(
    raw: dict[str, Any],
    *,
    main_path: Path,
    full_repo: Optional[str],
    slug: Optional[str],
    resolved_base: Optional[str],
    prs: dict[str, dict[str, Any]],
    cards: list[dict[str, Any]],
    now_ts: float,
    registered: list[dict[str, Any]],
    measure: bool = True,
) -> dict[str, Any]:
    """Classify one ``git worktree list --porcelain`` entry.

    The single source of truth for bucket safety, shared by the audit and the pre-removal
    recheck so the two can never drift. ``measure=False`` skips size/age/remote (informational only).
    ``registered`` is the full live porcelain listing: a worktree that contains any other registered
    worktree (or the main checkout) or a nested repository is never ``safe``, because removing it
    would recursively delete the nested one.
    """
    wt_path = Path(raw["path"])
    branch = raw.get("branch")
    exists = wt_path.is_dir()
    head_sha = raw.get("head_sha")
    entry: dict[str, Any] = {
        "path": str(wt_path),
        "repo": full_repo,
        "slug": slug,
        "branch": branch,
        "head_sha": head_sha,
        "exists": exists,
        "locked": bool(raw.get("locked")),
        "prunable": bool(raw.get("prunable")),
    }
    if measure:
        entry.update(_size_fields(wt_path if exists else None, main_path, head_sha))
        entry["age_days"] = _worktree_age_days(wt_path, now_ts) if exists else None

    merged: Optional[bool] = None
    if resolved_base and head_sha:
        probe = _facade._run_git_ro(["merge-base", "--is-ancestor", head_sha, resolved_base], cwd=main_path)
        merged = True if probe.returncode == 0 else (False if probe.returncode == 1 else None)
    entry["merged"] = merged
    inventory = _facade._dirty_inventory(wt_path) if exists else {"dirty": "clean", "scratch": [], "hold_reason": ""}
    entry["dirty"] = inventory["dirty"]
    entry["scratch_paths"] = list(inventory.get("scratch") or [])
    if inventory.get("hold_reason"):
        entry["dirty_reason"] = inventory["hold_reason"]
    nested = [
        str(other["path"]) for other in registered
        if other.get("path") and other["path"] != raw["path"] and _is_within(other["path"], wt_path, strict=True)
    ]
    nested += [str(wt_path / rel) for rel in inventory.get("nested_repos") or [] if str(wt_path / rel) not in nested]
    entry["nested"] = nested
    if measure:
        entry["remote"] = _classify_remote(wt_path, branch) if exists else ("detached" if not branch else "no-remote")

    pr = prs.get(branch) if branch else None
    if pr:
        state = str(pr.get("state") or "").upper()
        if state == "OPEN" and pr.get("isDraft"):
            state = "DRAFT"
        entry["pr"] = f"#{pr.get('number')}/{state.lower()}"
        entry["pr_state"] = state
        entry["pr_url"] = pr.get("url")
    else:
        entry["pr"] = "-"
        entry["pr_state"] = None
        entry["pr_url"] = None

    card = _match_active_card(cards, wt_path, branch)
    entry["active_card"] = card.get("id") if card else None
    entry["active_card_status"] = card.get("status") if card else None
    if card and card.get("workspace_path") and _is_within(str(card["workspace_path"]), wt_path, strict=True):
        entry["active_card_workspace"] = str(card["workspace_path"])

    owned_missing = not os.path.lexists(wt_path) and owned_worktree_label(wt_path, main_path, _workspace_roots())
    entry["bucket"], entry["hold_reason"] = _bucket_for(entry, owned_missing=bool(owned_missing))
    return entry


def audit_worktrees(
    repo_spec: Optional[str] = None,
    *,
    base_ref: Optional[str] = None,
    kanban_db_path: Optional[str | Path] = None,
    check_pr: bool = True,
) -> dict[str, Any]:
    """Read-only audit of every linked git worktree (never the main checkout).

    Each worktree is classified into a priority-ordered bucket:
    ``hold-wip`` > ``hold-active-card`` > ``hold-open-pr`` > ``safe`` > ``review``.
    """
    targets = _resolve_audit_targets(repo_spec)
    cards = _active_cards(_resolve_kanban_db(kanban_db_path))
    now_ts = time.time()

    repos_out = [
        _audit_one_repo(t, base_ref=base_ref, cards=cards, check_pr=check_pr, now_ts=now_ts) for t in targets
    ]
    worktrees = [wt for r in repos_out for wt in r["worktrees"]]
    by_bucket = {b: 0 for b in WORKTREE_BUCKETS}
    for wt in worktrees:
        by_bucket[wt["bucket"]] += 1
    total = sum(int(wt["size_bytes"]) for wt in worktrees)
    safe_bytes = sum(int(wt["size_bytes"]) for wt in worktrees if wt["bucket"] == "safe")
    return {
        "ok": all(not r.get("error") for r in repos_out),
        "repos": repos_out,
        "worktrees": worktrees,
        "summary": {
            "count": len(worktrees),
            "by_bucket": by_bucket,
            "total_bytes": total,
            "total_human": human_size(total),
            "safe_bytes": safe_bytes,
            "safe_human": human_size(safe_bytes),
            "safe_exact": all(wt["size_exact"] for wt in worktrees if wt["bucket"] == "safe"),
            "regenerable_bytes": sum(int(wt["regenerable_bytes"]) for wt in worktrees),
            "size_exact": all(wt["size_exact"] for wt in worktrees),
            "size_basis": "logical",
        },
    }


def _recheck_before_removal(
    wt: dict[str, Any],
    main_path: Path,
    *,
    repo_out: dict[str, Any],
    prs: dict[str, dict[str, Any]],
    db_path: Optional[Path],
    db_required: bool,
) -> _Recheck:
    """Re-verify a ``safe`` candidate immediately before deletion.

    Re-runs the exact audit classifier (``_inspect_worktree`` -> ``_bucket_for``) on the live
    porcelain entry, so lock/prunable/HEAD/merge/dirty/PR/card invariants cannot drift from the
    audit. Returns ``(hold, dropped_scratch, kanban_error)``; ``hold`` is ``(bucket, reason)``.
    Kanban ownership fails closed.
    """
    registered, err = _live_worktree_listing(main_path)
    if err:
        return ("review", f"worktree changed since audit: {err}"), [], None
    current = next((e for e in registered if e.get("path") == wt["path"]), None)
    if current is None:
        return ("review", "worktree changed since audit: no longer registered"), [], None
    if current.get("branch") != wt["branch"] or current.get("head_sha") != wt["head_sha"]:
        return ("review", "worktree changed since audit: branch or HEAD moved"), [], None
    if current.get("locked"):
        return ("review", "worktree is locked"), [], None

    cards, kanban_err = _query_active_cards(db_path, required=db_required)
    if kanban_err:
        return (
            ("hold-active-card", f"active-card ownership could not be verified (fail closed): {kanban_err}"),
            [],
            kanban_err,
        )
    fresh = _inspect_worktree(
        current, main_path=main_path, full_repo=repo_out.get("repo"), slug=repo_out.get("slug"),
        resolved_base=repo_out.get("base_ref"), prs=prs, cards=cards, now_ts=time.time(),
        registered=registered, measure=False,
    )
    if fresh["bucket"] != "safe":
        return (fresh["bucket"], f"changed since audit: {fresh['hold_reason']}"), [], None
    return None, list(fresh["scratch_paths"]), None


def _prune_repo_candidates(
    repo_out: dict[str, Any],
    *,
    db_path: Optional[Path],
    db_required: bool,
    check_pr: bool,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    removed: list[dict[str, Any]],
    errors: list[dict[str, Any]],
) -> bool:
    """Prune one repository's ``safe`` worktrees; returns the (monotonic) updated ``db_required``."""
    main_path = Path(repo_out["path"])
    candidates = [wt for wt in repo_out["worktrees"] if wt["bucket"] == "safe"]
    for wt in repo_out["worktrees"]:
        if wt["bucket"] != "safe":
            hold(wt, wt["bucket"], wt["hold_reason"])
    if not candidates:
        return db_required
    # PR state is re-read too; a lookup failure only demotes closed-PR candidates to review.
    prs = _list_prs_by_branch(repo_out.get("repo"))[0] if check_pr else {}
    for wt in candidates:  # never a closing repository-wide `git worktree prune`: it drops held registrations too
        if db_path is not None and db_path.exists():
            db_required = True
        recheck = partial(_recheck_before_removal, repo_out=repo_out, prs=prs, db_path=db_path, db_required=db_required)
        _prune_single_candidate(
            wt, main_path, recheck, db_path=db_path, db_required=db_required, hold=hold,
            note_kanban_error=note_kanban_error, removed=removed, errors=errors, prune_missing=_prune_missing_candidate,
        )
    return db_required


def prune_safe_worktrees(
    repo_spec: Optional[str] = None,
    *,
    base_ref: Optional[str] = None,
    kanban_db_path: Optional[str | Path] = None,
    check_pr: bool = True,
) -> dict[str, Any]:
    """Remove ONLY worktrees that are ``safe`` both in the audit and on a live re-check.

    Fail-closed rules:
    - Kanban ownership is *required* when ``kanban_db_path`` is explicit, when the default DB path
      cannot be resolved, or once the default DB has been seen to exist (before the audit or at any
      later candidate). A required DB that is missing/non-file/unreadable holds every candidate.
    - ``shutil.rmtree`` never overrides a ``git worktree remove`` refusal: it only runs when git has
      already de-registered the worktree (so no lock can remain), its admin dir is gone, the output
      carries no lock refusal, and Kanban ownership re-verifies.
    """
    db_path = _resolve_kanban_db(kanban_db_path)
    db_required = bool(kanban_db_path) or db_path is None or db_path.exists()
    audit = _facade.audit_worktrees(repo_spec, base_ref=base_ref, kanban_db_path=kanban_db_path, check_pr=check_pr)
    kanban_errors: list[str] = []
    removed: list[dict[str, Any]] = []
    held: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    def hold(wt: dict[str, Any], bucket: str, reason: str) -> None:
        held.append({
            "path": wt["path"], "branch": wt["branch"], "bucket": bucket,
            "hold_reason": reason, "size_bytes": wt["size_bytes"],
        })

    def note_kanban_error(err: Optional[str]) -> None:
        if err and err not in kanban_errors:
            kanban_errors.append(err)

    for repo_out in audit["repos"]:
        db_required = _prune_repo_candidates(
            repo_out, db_path=db_path, db_required=db_required, check_pr=check_pr, hold=hold,
            note_kanban_error=note_kanban_error, removed=removed, errors=errors,
        )

    reclaimed = sum(int(r["size_bytes"]) for r in removed)
    return {
        "ok": audit["ok"] and not errors and not kanban_errors,
        "removed": removed,
        "held": held,
        "errors": errors,
        "kanban_errors": kanban_errors,
        "reclaimed_bytes": reclaimed,
        "reclaimed_human": human_size(reclaimed),
        "reclaimed_exact": all(r["size_exact"] for r in removed),
        "audit": audit["summary"],
    }


# --- Strip regenerable ignored entries from idle linked worktrees --------------------------------------------------


def strip_regenerable_worktrees(
    repo_spec: Optional[str] = None, *, dry_run: bool = False, kanban_db_path: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Remove (``dry_run``: only list) the ignored entries `dirty_inventory` classifies as regenerable from every
    linked worktree that is not the registered checkout, not ``git worktree lock``ed and not owned by an active Kanban
    card (ownership re-read per worktree; an unreadable board that should exist skips every worktree). Tracked,
    untracked and other ignored files are never touched. Each entry is reached through ``O_NOFOLLOW`` directory
    descriptors and its ``(st_dev, st_ino)`` re-checked right before deletion; ``ValueError`` (`STRIP_REFUSAL`)
    before anything runs when ``shutil.rmtree`` could follow a swapped-in symlink."""
    if not getattr(shutil.rmtree, "avoids_symlink_attacks", False):
        raise ValueError(STRIP_REFUSAL)
    board = _release_board(kanban_db_path)
    out: dict[str, Any] = {"dry_run": dry_run, "stripped": [], "skipped": [], "errors": [], "kanban_errors": []}
    for target in _resolve_audit_targets(repo_spec):
        _strip_repo(Path(str(target.get("path") or "")).expanduser(), board, dry_run, out)
    reclaimed = sum(int(item["bytes"]) for item in out["stripped"])
    return {"ok": not out["errors"] and not out["kanban_errors"], **out, "reclaimed_bytes": reclaimed,
            "reclaimed_human": human_size(reclaimed)}


def _strip_repo(main_path: Path, board: tuple[Optional[Path], bool], dry_run: bool, out: dict[str, Any]) -> None:
    entries, err = _live_worktree_listing(main_path) if main_path.is_dir() else ([], "local checkout not found")
    if err or not entries:
        out["errors"].append({"path": str(main_path), "entry": None, "error": err or "no worktrees listed"})
        return
    registered = {main_path.resolve(), Path(entries[0]["path"]).resolve()}
    for raw in entries[1:]:
        lock, reason = _strip_target(raw, main_path, registered, board, out["kanban_errors"])
        if lock is None:
            out["skipped"].append({"path": raw["path"], "reason": reason})
        else:
            _strip_worktree(Path(raw["path"]), lock, dry_run, out)


def _strip_target(raw: dict[str, Any], main_path: Path, registered: set[Path],
                  board: tuple[Optional[Path], bool], kanban_errors: list[str]) -> tuple[Optional[Path], str]:
    """``(its git worktree lock file, "")`` for a listed worktree to strip, else ``(None, <why it never is>)``; one
    whose inspection fails is refused, never aborting the run."""
    if raw.get("locked"):
        return None, _STRIP_LOCKED
    try:
        admin = _linked_worktree_admin_dir(Path(raw["path"]), main_path)
        reason = _strip_skip_reason(raw, admin, registered, board, kanban_errors)
    except OSError as exc:
        return None, f"could not be inspected ({exc.strerror or type(exc).__name__})"
    if reason or admin is None:
        return None, reason or ""
    return admin / "locked", ""


def _strip_worktree(wt_path: Path, lock: Path, dry_run: bool, out: dict[str, Any]) -> None:
    """Strip every regenerable entry of ``wt_path``; stop as soon as its ``git worktree lock`` file ``lock`` exists."""
    inventory = _facade._dirty_inventory(wt_path)
    if inventory.get("dirty") == "wip:?":
        out["skipped"].append({"path": str(wt_path), "reason": "git status failed"})
        return
    for rel in inventory.get("regenerable") or []:
        if _lock_held(lock):
            out["skipped"].append({"path": str(wt_path), "reason": _STRIP_LOCKED})
            return
        size, error = _strip_entry(wt_path, rel, dry_run)
        if error:
            out["errors"].append({"path": str(wt_path), "entry": rel, "error": error})
        else:
            out["stripped"].append({"path": str(wt_path), "entry": rel, "bytes": size})


def _strip_entry(wt_path: Path, rel: str, dry_run: bool) -> tuple[int, Optional[str]]:
    """``(logical bytes, None)`` once the regenerable entry ``rel`` is removed (``dry_run``: measured only), else
    ``(0, refusal)``: a symlink on its path, a changed type, or a different ``(st_dev, st_ino)`` right before the
    removal; ``(0, failure)`` once a directory's deletion began and failed (some of it may be gone)."""
    parts = [p for p in rel.strip("/").split("/") if p]
    is_dir = rel.endswith("/")
    try:
        with _parent_dir_fd(wt_path, parts) as fd:
            ident = _leaf_ident(fd, parts[-1], is_dir)
            size = _inspected_size(fd, parts[-1], ident[:2]) if is_dir else ident[2]
        if not dry_run:
            _remove_unchanged(wt_path, parts, is_dir, ident[:2])
    except _PartlyRemoved as exc:
        return 0, f"removal failed, entry may be partly deleted: {exc.strerror or type(exc).__name__}"
    except OSError as exc:
        return 0, f"refused: {exc.strerror or type(exc).__name__}"
    return size, None


def _remove_unchanged(wt_path: Path, parts: Sequence[str], is_dir: bool, ident: tuple[int, int]) -> None:
    """Remove ``parts`` below ``wt_path`` once its ancestors are reached ``O_NOFOLLOW`` and it is still ``ident``
    (a directory made writable by `_tree_at`, then deleted by `_remove_tree`: a failure there is `_PartlyRemoved`)."""
    with _parent_dir_fd(wt_path, parts) as fd:
        if _leaf_ident(fd, parts[-1], is_dir)[:2] != ident:
            raise OSError(errno.ESTALE, "it changed since it was scanned")
        if is_dir:
            with contextlib.closing(_tree_at(fd, parts[-1], ident, _owner_rwx)) as entries:
                collections.deque(entries, maxlen=0)  # every directory made writable, none holding a .git
            listed = _listing(fd, parts[-1], ident)
            try:
                _remove_tree(fd, parts[-1], ident, listed)
            except OSError as exc:
                raise _PartlyRemoved(exc.errno, exc.strerror) from exc
        else:
            os.unlink(parts[-1], dir_fd=fd)


# --- Local-forge landing: release the landed branch's managed Build worktree, then delete the branch ---------------

_READ_CHUNK = 64 * 1024  # tracked files are hashed and compared in bounded chunks, never read whole


def _tracked_oid(path: Path, mode: str, algo: str) -> Optional[str]:
    """The object id git computes when hashing ``path`` raw as an index entry of ``mode`` (a symlink's target, or a
    regular file's content streamed in `_READ_CHUNK` pieces), else ``None`` (missing, another file type, unreadable,
    or changed size while being read)."""
    try:
        if mode == "120000":
            target = os.fsencode(os.readlink(path))
            return hashlib.new(algo, b"blob %d\0" % len(target) + target).hexdigest()
        fh = _open_tracked(path, mode)
        if fh is None:
            return None
        with fh:
            size = os.fstat(fh.fileno()).st_size
            digest, seen = hashlib.new(algo, b"blob %d\0" % size), 0
            while chunk := fh.read(_READ_CHUNK):
                digest.update(chunk)
                seen += len(chunk)
            return digest.hexdigest() if seen == size else None
    except OSError:
        return None


def _same_as_checkout(path: Path, mode: str, written: Path) -> bool:
    """Whether regular file ``path`` (of index ``mode``) holds exactly the bytes of ``written``, compared in
    `_READ_CHUNK` pieces; any read error is a difference."""
    try:
        fh = _open_tracked(path, mode)
        if fh is None:
            return False
        with fh, open(written, "rb") as out:
            while True:
                mine, theirs = fh.read(_READ_CHUNK), out.read(_READ_CHUNK)
                if mine != theirs:
                    return False
                if not mine:
                    return True
    except OSError:
        return False


def _differs_from_checkout(path: Path, suspects: Sequence[tuple[str, str]]) -> bool:
    """Whether any ``(name, mode)`` file's raw bytes differ from what checking out its index entry writes (smudge,
    eol, ident applied). The checkout goes to a throwaway directory, never the worktree; any git error differs."""
    with _facade.tempfile.TemporaryDirectory(prefix="factonio-checkout-") as tmp:
        out = run_git(["--no-optional-locks", "checkout-index", f"--prefix={tmp}{os.sep}", "-z", "--stdin"], cwd=path,
                      input_text=b"".join(os.fsencode(name) + b"\0" for name, _ in suspects), text=False,
                      capture_errors=True, timeout=120, env=clean_git_env())
        return out.returncode != 0 or not all(_same_as_checkout(path / name, mode, Path(tmp) / name)
                                              for name, mode in suspects)


def _raw_tracked_drift(path: Path) -> bool:
    """Whether any tracked file's raw bytes differ from what checking out its index entry would write.

    `git status` and `git worktree remove` trust cached stat data (``core.trustctime``/``core.checkStat`` config, or a
    same-size rewrite with restored mtime inside the cached ctime's second) and compare through clean filters, so
    they can miss a real edit. This trusts neither: every tracked file is hashed raw (streamed) and compared with its
    index blob; every mismatch, and every filtered file (`_smudged`) even when its raw hash matches, is re-checked
    against its checkout bytes in batches of ``_CHECKOUT_BATCH``, stopping at the first real difference. Fails closed on any git error, unmerged entry, changed file type or changed symlink."""
    staged = _staged_entries(path)
    if staged is None:
        return True
    algo, entries = staged
    smudged = _smudged(path, [name for name, mode, _, _ in entries if mode != "120000"])
    if smudged is None:
        return True
    suspects: list[tuple[str, str]] = []
    for name, mode, oid, stage in entries:
        raw_oid = _tracked_oid(path / name, mode, algo)
        if stage != "0" or raw_oid is None:
            return True
        if raw_oid != oid or name in smudged:
            if mode == "120000":
                return True
            suspects.append((name, mode))
            if len(suspects) == _CHECKOUT_BATCH:
                if _differs_from_checkout(path, suspects):
                    return True
                suspects = []
    return bool(suspects) and _differs_from_checkout(path, suspects)


def _manifest_regenerable_dirs(checkout: Path, sha: str) -> list[str]:
    """The effective ``regenerable_dirs`` of ``.factonio/harness.json`` at ``sha``, read from the main checkout's
    object store; ``[]`` on any read or parse error (fewer paths count as regenerable, never more)."""
    proc = run_git_ro(["show", f"{sha}:.factonio/harness.json"], cwd=checkout, capture_errors=True, env=clean_git_env())
    if proc.returncode != 0:
        return []
    try:
        manifest = json.loads(proc.stdout)
    except (ValueError, RecursionError):
        return []
    return audit_regenerable_dirs(manifest) if isinstance(manifest, dict) else []


def _hidden_hold(path: Path) -> Optional[str]:
    """A nested repository at any depth, a hidden-flag index entry or a tracked edit `git status` misses."""
    nested = _release_nested_repo_refusal(path)
    if nested is not None and nested[0] is not None:
        return nested[0][1]
    if _hides_index_entries(path):
        return "has index entries hidden from git status (assume-unchanged or skip-worktree)"
    return "has tracked edits hidden from git status" if _raw_tracked_drift(path) else None


def _release_state(path: Path, sha: str, checkout: Path) -> tuple[str, Optional[str]]:
    """The only cleanliness source for a release: ``("clean", None)``, ``("ignored", <what>)`` when the worktree's
    only local data is ignored files outside regenerable paths (it may be detached, never removed), or ``("held",
    <reason>)``. Judged on the full ``git status`` list (never a capped one) in this order: status failure, tracked,
    untracked, nested repository, hidden index entry, raw drift, then ignored."""
    status = _status_z(path)
    if status is None:
        return "held", _STATUS_FAILED
    tracked, ignored, untracked, nested = _classify_status_entries(path, status, deep=True)
    reason = _status_hold(path, tracked, untracked, nested) or _hidden_hold(path)
    if reason:
        return "held", reason
    kept = _held_ignored(ignored, lambda rel: _is_real_tree(rel, path), _manifest_regenerable_dirs(checkout, sha)) \
        if ignored else []
    if kept:
        return "ignored", f"{len(kept)} ignored file(s) outside regenerable paths, e.g. {kept[0]}"
    return "clean", None


def _release_holder(raw: Mapping[str, Any], sha: str, checkout: Path) -> dict[str, Any]:
    path = Path(str(raw["path"]))
    real_dir = path.is_dir() and not path.is_symlink()
    state, detail = _release_state(path, sha, checkout) if real_dir else ("held", None)
    return {"path": str(path), "real": str(path.resolve()) if real_dir else None, "locked": bool(raw.get("locked")),
            "head_sha": raw.get("head_sha"), "state": state, "detail": detail}


def _release_board(kanban_db_path: Optional[str | Path]) -> tuple[Optional[Path], bool]:
    """``(board path, required)``, resolved once per release: a board that existed (even as a dangling symlink) or
    was named explicitly stays required, so its later disappearance fails closed instead of reading as empty."""
    return release_board(_resolve_kanban_db(kanban_db_path), bool(kanban_db_path))


def _live_release_reason(
    checkout: Path, path: str, branch: str, sha: str, root: Path, board: tuple[Optional[Path], bool],
) -> tuple[Optional[str], str, Optional[str]]:
    """``(hold reason, action, state detail)`` of ``path`` re-judged right before releasing it, from a fresh porcelain
    entry (HEAD, lock, branch), fresh cleanliness and fresh Kanban ownership; nothing from the first scan is reused.
    A worktree that is no longer listed or no longer holds ``branch`` has no verified HEAD, so it holds as not at
    ``sha``."""
    current, err = _live_worktree_entry(checkout, path)
    if err:
        return f"could not be re-listed: {err}", "remove", None
    live = current if current and current.get("branch") == branch and not current.get("bare") else {"path": path}
    holder = _release_holder(live, sha, checkout)
    ((_, reason, action),) = release_decision([holder], root, sha, _release_owners([holder], branch, board))
    return reason or _moved_during_scan(checkout, path, branch, sha), action, holder["detail"]


def release_local_branch(
    entry: Mapping[str, Any], branch: str, sha: str, *, base_branch: Any, landed_sha: Optional[str] = None,
    kanban_db_path: Optional[str | Path] = None,
) -> tuple[Optional[str], list[str]]:
    """After a local-forge landing onto ``base_branch``, delete ``branch`` (compare-and-delete at ``sha``) once no
    worktree holds it. Each holder must pass `release_decision`: a clean one is removed with ``git worktree remove``
    (never ``--force``, so git re-refuses a worktree that became dirty or locked); one holding ignored files outside
    regenerable paths is kept and only detached at ``sha`` (compare-and-swap of its HEAD, no file touched).
    ``branch`` equal to the base, or a base no longer containing ``landed_sha`` (default ``sha``) before the releases
    and again right before the deletion, keeps it. Returns ``(why the branch was kept or None, release notes)``, one
    note per detached worktree (nothing is touched when any holder is held). Re-running after a crash, or with the
    branch already gone, succeeds."""
    warning, notes, _ = _release_local(entry, branch, sha, base_branch, landed_sha, kanban_db_path)
    return warning, notes


def _release_local(
    entry: Mapping[str, Any], branch: str, sha: str, base_branch: Any, landed_sha: Optional[str],
    kanban_db_path: Optional[str | Path],
) -> tuple[Optional[str], list[str], Optional[BaseException]]:
    """`release_local_branch`'s ``(warning, notes)`` plus the operational exception it caught into that warning
    (``None`` for a success or a safety refusal)."""
    kept = f"branch {branch!r} was kept"  # repr: an invalid name is echoed escaped
    notes: list[str] = []
    try:  # fail closed before any git call
        validate_full_sha(sha, "sha")
        landed = validate_full_sha(landed_sha, "landed_sha") if landed_sha is not None else sha
        validate_change_id(branch, forge="local", field="branch")
        base = str(validate_change_id(base_branch, forge="local", field="base_branch"))
    except ValueError as exc:
        return f"{kept}: {exc}", notes, None
    try:
        return _release_local_branch(entry, branch, sha, (base, landed), kanban_db_path, kept, notes), notes, None
    except FORGE_ERRORS as exc:  # the landing already happened: report, never lose its trail row
        return f"{kept}: {exc}", notes, exc


def _remove_holders(
    checkout: Path, branch: str, sha: str, board: tuple[Optional[Path], bool], notes: list[str],
) -> Optional[str]:
    """Release every worktree holding ``branch`` once all of them pass `release_decision`, each re-judged live right
    before it is removed or detached (a note appended per detached one); why one was held or could not be released,
    else ``None``."""
    listing, err = _live_worktree_listing(checkout)
    if err or not listing:
        return err or "git worktree list returned no worktrees"
    holders = [_release_holder(e, sha, checkout) for e in listing if e.get("branch") == branch and not e.get("bare")]
    owners = _release_owners(holders, branch, board) if holders else {}
    root = Path(str(listing[0]["path"])).resolve()
    for path, reason, _ in release_decision(holders, root, sha, owners):
        if reason:
            return f"worktree '{path}' {reason}"
    for holder in holders:
        reason, action, detail = _live_release_reason(checkout, holder["path"], branch, sha, root, board)
        problem = reason or _release_worktree(checkout, holder["path"], branch, sha, action)
        if problem:
            return f"worktree '{holder['path']}' {problem}"
        if action == "detach":
            notes.append(f"worktree '{holder['path']}' was kept, detached at {sha[:12]}: it holds {detail}")
    return None


def _release_local_branch(
    entry: Mapping[str, Any], branch: str, sha: str, base: tuple[str, str], kanban_db_path: Optional[str | Path],
    kept: str, notes: list[str],
) -> Optional[str]:
    checkout = entry_checkout(entry)
    if checkout is None:
        return f"{kept}: the repository checkout is missing"
    # The base is re-checked after the releases to narrow (not close) a base move right before the deletion.
    problem = _release_base_refusal(checkout, branch, *base) or \
        _remove_holders(checkout, branch, sha, _release_board(kanban_db_path), notes) or \
        _release_base_refusal(checkout, branch, *base)
    if problem:
        return f"{kept}: {problem}"
    # The local adapter ignores the reason; "superseded" is the closest `CLOSE_CHANGE_REASONS` value for a landing.
    closed = repo_forge(entry).close_change(CloseChangeReq(
        repo=repo_identity(entry), change_id=branch, reason="superseded", delete_branch=True,
        expected_head_sha=sha, checkout=checkout,
    ))
    if not closed.ok:
        # Safety holds returned above are final; failure of the actual deletion is retryable.
        raise ForgeError(closed.error or "could not delete the branch")
    return None


# Implicit housekeeping (`worktree_housekeeping`), judging holders with this module's `_release_holder`.
housekeep_branch: partial[WorktreeCleanup] = partial(_housekeep_branch, holder=_release_holder)
housekeep_card_exit = partial(_housekeep_card_exit, holder=_release_holder)
sweep_archived_cards = partial(_sweep_archived_cards, holder=_release_holder)


def guarded_cleanup(entry_or_checkout: Any, branch: Any, run: Callable[[], WorktreeCleanup]) -> WorktreeCleanup:
    """``run()``'s cleanup, or one scrubbed, bounded ``errors`` entry when it raised: the operation that triggered
    it already succeeded, so cleanup can never flip that result."""
    try:
        return run()
    except Exception as exc:  # cleanup never breaks the primary operation
        out = empty_cleanup()
        _note_error(out, _loose_scope(entry_or_checkout), None, branch if isinstance(branch, str) else None, exc)
        return out


_BranchState = tuple[dict[str, Optional[str]], Optional[str]]  # ({worktree path: its branch}, branch tip or None)


def _branch_state(checkout: Path, branch: str) -> _BranchState:
    listing, err = _live_worktree_listing(checkout)
    if err:
        raise OSError(err)
    ref = _facade._run_git_ro(["rev-parse", "--verify", "-q", f"refs/heads/{branch}"], cwd=checkout)
    return ({str(e["path"]): e.get("branch") for e in listing if not e.get("bare")},
            ref.stdout.strip().lower() if ref.returncode == 0 else None)


def release_local_cleanup(
    entry: Mapping[str, Any], branch: str, sha: str, *, base_branch: Any, landed_sha: Optional[str] = None,
    kanban_db_path: Optional[str | Path] = None,
) -> tuple[Optional[str], list[str], WorktreeCleanup]:
    """`release_local_branch` (unchanged semantics) after a targeted prune of the checkout's dead owned
    registrations, with its outcome folded into a `WorktreeCleanup`: holders gone afterwards are ``removed``, holders
    left off the branch ``detached``, a branch kept by a safety refusal ``held`` (its scrubbed warning), one kept by
    an operational failure (an exception, even one the release caught) ``errors``, and a branch at ``sha`` before
    and gone after ``branches_deleted``. Returns ``(warning, release notes, cleanup)``; never raises."""
    out, scope, checkout = empty_cleanup(), _loose_scope(entry), entry_checkout(entry)
    before: Optional[_BranchState] = None
    try:
        validate_change_id(branch, forge="local", field="branch")  # fail closed before any git call
        if checkout is not None:
            prune_owned_worktree_metadata(checkout, kanban_db_path=kanban_db_path, out=out)
            before = _branch_state(checkout, branch)
    except Exception as exc:  # the landing already happened: the release below still decides alone
        _note_error(out, scope, None, None, exc)
    try:
        warning, notes, failure = _release_local(entry, branch, sha, base_branch, landed_sha, kanban_db_path)
    except Exception as exc:  # an unexpected failure keeps the branch and never loses the landing's trail row
        warning, notes, failure = _scrub(scope, f"branch {branch!r} was kept: {type(exc).__name__}: {exc}"), [], exc
    if failure is not None:  # an operational failure is an error; only a safety refusal is held
        _note_error(out, scope, None, branch, failure)
    refusal = None if failure is not None else warning
    try:
        if before is not None and checkout is not None:
            _fold_release(out, scope, branch, sha, before, _branch_state(checkout, branch), notes, refusal)
        elif refusal:
            out["held"].append({"worktree": None, "branch": branch, "reason": _scrub(scope, refusal)})
    except Exception as exc:  # reporting only
        _note_error(out, scope, None, branch, exc)
    return warning, notes, out


def _fold_release(out: WorktreeCleanup, scope: Any, branch: str, sha: str, before: _BranchState,
                  after: _BranchState, notes: Sequence[str], warning: Optional[str]) -> None:
    root = next(iter(before[0]), None)  # the main worktree is listed first
    for path in (p for p, b in before[0].items() if b == branch):
        label = owned_worktree_label(path, root, _workspace_roots()) if root else None
        if path not in after[0]:
            out["removed"].append({"worktree": label, "branch": branch})
        elif after[0][path] != branch:
            note = next((n for n in notes if n.startswith(f"worktree '{path}'")), "")
            out["detached"].append({"worktree": label, "branch": branch, "sha": sha,
                                    "reason": _scrub(scope, note.partition(": it holds ")[2] or "detached")})
    if warning:
        out["held"].append({"worktree": None, "branch": branch, "reason": _scrub(scope, warning)})
    elif before[1] == sha and after[1] is None:
        out["branches_deleted"].append({"branch": branch, "sha": sha})
