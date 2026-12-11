"""Landed-branch release rules: holder decisions, hidden-drift probes, and worktree detach/removal."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any, BinaryIO, Callable, Literal, Mapping, Optional, Sequence, get_args

from ..foundation.git_cli import clean_git_env, git_err, run_git, run_git_ro
from ..harness.schema import pruned_path_filter
from .worktree_cards import MANAGED_WORKTREE_RE, Refusal, live_worktree_entry, match_active_card, query_active_cards

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


STATUS_FAILED = "could not be inspected (git status failed)"
CHECKOUT_BATCH = 256  # raw-vs-blob mismatches re-checked per `git checkout-index` run

# Implicit housekeeping (`worktree_housekeeping`): the lifecycle event that runs it.
Trigger = Literal["card_exit", "publish", "land", "close", "archive"]
TRIGGERS: tuple[str, ...] = get_args(Trigger)


def _release_hold_reason(
    holder: Mapping[str, Any], managed_root: Path, sha: str, owners: Optional[Mapping[str, str]],
) -> Optional[str]:
    real = holder.get("real")
    if not real or Path(real).parent != managed_root or not MANAGED_WORKTREE_RE.fullmatch(Path(real).name):
        return "is not a managed .worktrees/<task> worktree"
    if holder.get("locked"):
        return "is locked"
    if str(holder.get("head_sha") or "").lower() != sha.lower():
        return f"is not at {sha[:12]}"
    if holder.get("state") not in ("clean", "ignored"):
        return str(holder.get("detail") or STATUS_FAILED)
    if owners is None:
        return "ownership could not be verified (Kanban unreadable)"
    card = owners.get(str(holder["path"]))
    return f"is the workspace of active card {card}" if card else None


def release_decision(
    holders: Sequence[Mapping[str, Any]], checkout_root: str | Path, sha: str,
    active_cards: Optional[Mapping[str, str]], trigger: Trigger = "land",
) -> list[tuple[str, Optional[str], str]]:
    """Pure (no I/O): ``(path, hold reason or None, action)`` for every worktree holding a landed branch.

    Each holder carries ``path`` (as git lists it), ``real`` (its resolved path when it is a real, non-symlink
    directory, else ``None``), ``locked``, ``head_sha`` and the `_release_state` ``state`` / ``detail``.
    ``checkout_root`` is the resolved main checkout; ``active_cards`` maps a holder ``path`` to the id of the active
    Kanban card owning it, or is ``None`` when Kanban ownership could not be read. Only an unlocked
    ``<checkout_root>/.worktrees/t_<hex>`` worktree at exactly ``sha`` that no active card owns may be released: a
    ``clean`` one is removed (``"remove"``), one holding non-regenerable ignored files is only detached
    (``"detach"``, nothing deleted); any other state holds with its ``detail``.

    ``trigger`` (`Trigger`) adds its own hold on top: ``card_exit`` needs ``pushed is True`` (HEAD on an origin
    remote ref) and, like ``publish``, keeps an ignored-data worktree until land / close; ``archive`` needs
    ``merged is True``; ``land`` and ``close`` add nothing."""
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown housekeeping trigger {trigger!r}")
    managed_root = Path(checkout_root) / ".worktrees"
    return [(str(h["path"]), _release_hold_reason(h, managed_root, sha, active_cards) or _trigger_hold_reason(h, trigger),
             "detach" if h.get("state") == "ignored" else "remove") for h in holders]


def _trigger_hold_reason(holder: Mapping[str, Any], trigger: Trigger) -> Optional[str]:
    if trigger == "card_exit" and holder.get("pushed") is not True:
        return "HEAD is not on any origin remote ref (local-only)"
    if trigger == "archive" and holder.get("merged") is not True:
        return "not merged into base and no merged/closed Change"
    if trigger in ("card_exit", "publish") and holder.get("state") == "ignored":
        return f"kept until land/close: it holds {holder.get('detail')}"
    return None


def _is_git_dir(dirs: list[str], files: list[str]) -> bool:
    """Git's own repository test: ``HEAD`` plus ``objects/`` and ``refs/`` (or a ``commondir`` pointer)."""
    return "HEAD" in files and ("commondir" in files or {"objects", "refs"} <= set(dirs))


def release_nested_repo_refusal(wt_path: Path) -> Optional[Refusal]:
    """Local-landing release only (the prune fallback keeps `_nested_repo_refusal`): refuse when any directory below
    ``wt_path`` holds ``.git`` or is itself a (bare) git directory, or cannot be listed (fail closed: it might hide
    one). Symlinked directories are never followed."""
    unreadable: list[OSError] = []
    for root, dirs, files in os.walk(wt_path, onerror=unreadable.append):
        if Path(root) != wt_path and (".git" in dirs or ".git" in files or _is_git_dir(dirs, files)):
            return (("review", f"contains nested repository {root}"), "", None)
    if unreadable:
        return (("review", f"cannot inspect {unreadable[0].filename} for nested repositories"), "", None)
    return None


def hides_index_entries(path: Path) -> bool:
    """Whether any index entry is not a plain cached (``H``) one, e.g. assume-unchanged (lowercase tag) or
    skip-worktree (``S``), or the index cannot be listed: `git status` and `git worktree remove` skip edits to
    such files."""
    proc = _facade._run_git_ro(["ls-files", "-v", "-z"], cwd=path)
    return proc.returncode != 0 or any(not e.startswith("H ") for e in proc.stdout.split("\0") if e)


def open_tracked(path: Path, mode: str) -> Optional[BinaryIO]:
    """``path`` opened for reading when it is a regular file (never a followed symlink) whose executable bit matches
    the index ``mode``, else ``None``; `OSError` when it cannot be opened."""
    fh = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    try:
        st = os.fstat(fh.fileno())
    except OSError:
        fh.close()
        raise
    if stat.S_ISREG(st.st_mode) and bool(st.st_mode & stat.S_IXUSR) == (mode == "100755"):
        return fh
    fh.close()
    return None


def smudged(path: Path, names: Sequence[str]) -> Optional[set[str]]:
    """The ``names`` with a ``filter`` attribute (a clean/smudge pair can store bytes its checkout rewrites, so a raw
    hash matching the blob proves nothing), or ``None`` when git cannot tell (fail closed)."""
    if not names:
        return set()
    attrs = run_git(["--no-optional-locks", "check-attr", "-z", "--stdin", "filter"], cwd=path,
                    input_text=b"".join(os.fsencode(n) + b"\0" for n in names), text=False, capture_errors=True,
                    timeout=120, env=clean_git_env())
    if attrs.returncode != 0:
        return None
    fields = attrs.stdout.split(b"\0")
    return {os.fsdecode(fields[i]) for i in range(0, len(fields) - 2, 3)
            if fields[i + 2] not in (b"unspecified", b"unset")}


def _gitlink_holds_data(path: Path) -> bool:
    """Whether a gitlink (submodule) path holds anything: a file or symlink in its place, an entry in its directory
    (an uninitialized submodule directory with local files passes `git status` and `git worktree remove` deletes
    them), or a directory that cannot be listed. A missing or empty directory holds nothing."""
    if not os.path.lexists(path):
        return False
    if path.is_symlink() or not path.is_dir():
        return True
    try:
        with os.scandir(path) as listing:
            return next(listing, None) is not None
    except OSError:
        return True


def staged_entries(path: Path) -> Optional[tuple[str, list[tuple[str, str, str, str]]]]:
    """``(object format, [(name, mode, oid, stage)])`` for every index entry but gitlinks, or ``None`` on any git
    error, unknown object format or a gitlink that is unmerged or holds data (`_gitlink_holds_data`)."""
    env = clean_git_env()
    fmt = run_git_ro(["rev-parse", "--show-object-format"], cwd=path, capture_errors=True, env=env)
    listing = run_git_ro(["ls-files", "--stage", "-z"], cwd=path, text=False, capture_errors=True, timeout=120, env=env)
    algo = fmt.stdout.strip()
    if fmt.returncode or listing.returncode or algo not in ("sha1", "sha256"):
        return None
    entries: list[tuple[str, str, str, str]] = []
    for entry in filter(None, listing.stdout.split(b"\0")):
        meta, _, raw_name = entry.partition(b"\t")
        mode, oid, stage = meta.decode("ascii").split(" ")
        name = os.fsdecode(raw_name)
        if mode != "160000":
            entries.append((name, mode, oid, stage))
        elif stage != "0" or _gitlink_holds_data(path / name):
            return None
    return algo, entries


def held_ignored(ignored: Sequence[str], is_real_chain: Callable[[str], bool], dirs: Sequence[str]) -> list[str]:
    """Pure: the ``ignored`` entries (already outside the built-in regenerable list) NOT under a manifest
    ``regenerable_dirs`` path (`pruned_path_filter`) that passes ``is_real_chain``."""
    pruned = pruned_path_filter((), dirs)
    return [rel for rel in ignored if not (pruned(rel) and is_real_chain(rel))]


def status_hold(path: Path, tracked: list[str], untracked: list[str], nested: list[str]) -> Optional[str]:
    if tracked:
        return f"has {len(tracked)} uncommitted tracked change(s), e.g. {tracked[0]}"
    if untracked:
        return f"has {len(untracked)} untracked file(s), e.g. {untracked[0]}"
    return f"contains nested repository {path / nested[0]}" if nested else None


def release_owners(
    holders: list[dict[str, Any]], branch: str, board: tuple[Optional[Path], bool],
) -> Optional[dict[str, str]]:
    """``{holder path: active card id}``, or ``None`` when a Kanban board that should exist cannot be read."""
    db_path, required = board
    cards, err = query_active_cards(db_path, required=required)
    if err:
        return None
    owners: dict[str, str] = {}
    for holder in holders:
        card = match_active_card(cards, Path(holder["path"]), branch)
        if card:
            owners[holder["path"]] = str(card.get("id"))
    return owners


def moved_during_scan(checkout: Path, path: str, branch: str, sha: str) -> Optional[str]:
    """HEAD, branch and lock re-read after the slow cleanliness scan, right before the removal. ``git worktree
    remove`` takes no expected HEAD, so a commit landing between this read and the removal is the residual window."""
    current, err = live_worktree_entry(checkout, path)
    if err:
        return f"could not be re-listed: {err}"
    if not current or current.get("branch") != branch or current.get("bare") \
            or str(current.get("head_sha") or "").lower() != sha.lower():
        return f"is not at {sha[:12]}"
    return "is locked" if current.get("locked") else None


def release_base_refusal(checkout: Path, branch: str, base_branch: str, landed: str) -> Optional[str]:
    """Why ``branch`` must not be deleted as landed on ``base_branch``: it is the base, or the base no
    longer contains ``landed`` (the landing commit, or ``sha`` itself when it was merged)."""
    if base_branch == branch:
        return f"base branch {base_branch!r} is not another branch"
    proc = run_git_ro(["merge-base", "--is-ancestor", landed, f"refs/heads/{base_branch}"], cwd=checkout,
                      capture_errors=True, env=clean_git_env())
    if proc.returncode == 1:
        return f"'{base_branch}' no longer contains {landed[:12]}"
    return None if proc.returncode == 0 else f"could not confirm '{base_branch}' contains {landed[:12]}: " \
        f"{git_err(proc, 'merge-base')}"


def release_worktree(checkout: Path, path: str, branch: str, sha: str, action: str) -> Optional[str]:
    """``git worktree remove`` (never ``--force``) or `_detach_worktree`; why it failed, else ``None``."""
    if action == "detach":
        return _detach_worktree(Path(path), branch, sha)
    proc = _facade._run_git(["worktree", "remove", path], cwd=checkout, timeout=120)
    return None if proc.returncode == 0 else f"could not be removed: {git_err(proc, 'worktree remove')}"


def _detach_worktree(wt: Path, branch: str, sha: str) -> Optional[str]:
    """Detach ``wt``'s HEAD at ``sha`` only while it still resolves to ``sha`` (compare-and-swap; no file is touched),
    then confirm HEAD is detached at exactly ``sha``; why not, else ``None``."""
    proc = _facade._run_git(["update-ref", "--no-deref", "-m", f"factonio: release landed branch {branch}", "HEAD",
                             sha, sha], cwd=wt, timeout=120)
    if proc.returncode != 0:
        return f"could not be detached: {git_err(proc, 'update-ref')}"
    env = clean_git_env()
    symbolic = run_git_ro(["symbolic-ref", "-q", "HEAD"], cwd=wt, capture_errors=True, env=env)
    head = run_git_ro(["rev-parse", "--verify", "-q", "HEAD"], cwd=wt, capture_errors=True, env=env)
    if symbolic.returncode != 1 or head.returncode != 0 or head.stdout.strip().lower() != sha.lower():
        return f"could not be confirmed detached at {sha[:12]}"
    return None
