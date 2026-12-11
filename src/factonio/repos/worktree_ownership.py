"""Implicit housekeeping's ownership boundary: which worktrees, registrations and branches are Factonio's, the
`WorktreeCleanup` result shape, targeted pruning of dead owned registrations (never a repository-wide
`git worktree prune`) and the compare-and-delete of a worker branch at an exact SHA.

`owned_worktree_label`, `is_factonio_worker_branch` and `metadata_prune_decision` are pure; the rest gathers live
git / Kanban facts. The trigger engine that releases worktrees lives in `worktree_housekeeping`.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Optional, Sequence, TypedDict

from ..foundation.git_cli import git_err
from ..foundation.store_kanban import get_root_hermes_home_path, resolve_kanban_db_path
from ..foundation.validators import validate_change_id, validate_full_sha
from .worktree_cards import (
    MANAGED_WORKTREE_RE, default_kanban_db_path, live_worktree_listing, local_branch_names, match_active_card,
    query_active_cards, release_board,
)
from .worktree_size import human_size, is_real_dir

# Patch seams (`factonio.repos._run_git`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]

_TEXT_MAX = 200
_GITDIR_MAX = 4096
_WORKER_BRANCH_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]*/(?:t_[0-9a-f]+|retry-|stack-).*\Z")
BRANCH_GONE = "branch is already gone"


class WorktreeCleanup(TypedDict):
    """Entries name worktrees by path-free labels (`owned_worktree_label`); reasons / errors are bounded text."""
    removed: list[dict[str, Any]]
    detached: list[dict[str, Any]]
    pruned_metadata: list[dict[str, Any]]
    branches_deleted: list[dict[str, Any]]
    held: list[dict[str, Any]]
    errors: list[dict[str, Any]]


def empty_cleanup() -> WorktreeCleanup:
    return {"removed": [], "detached": [], "pruned_metadata": [], "branches_deleted": [], "held": [], "errors": []}


def _bounded(text: Any) -> str:
    out = str(text)
    return out if len(out) <= _TEXT_MAX else out[:_TEXT_MAX - 1] + "\u2026"


def is_factonio_worker_branch(name: Any) -> bool:
    """Pure: ``<one segment>/t_<hex>...``, ``<one segment>/retry-...`` or ``<one segment>/stack-...`` that is also a
    valid local branch name (`validate_change_id`); never ``main``, an unprefixed ``t_abc`` or ``a/b/t_abc``."""
    if not isinstance(name, str) or not _WORKER_BRANCH_RE.fullmatch(name):
        return False
    try:
        validate_change_id(name, forge="local", field="branch")
    except ValueError:
        return False
    return True


def _owned_rel(path: Path, lexical_root: Path, real_root: Path) -> Optional[tuple[str, ...]]:
    """``path``'s parts strictly below ``lexical_root`` or ``real_root`` when the first one is ``t_<hex>`` and
    ``path`` resolves to exactly those parts below ``real_root`` (no symlink escape), else ``None``."""
    for base in (lexical_root, real_root):
        if path != base and path.is_relative_to(base):
            rel = path.relative_to(base).parts
            if MANAGED_WORKTREE_RE.fullmatch(rel[0]) and Path(os.path.realpath(path)) == real_root.joinpath(*rel):
                return rel
    return None


def owned_worktree_label(
    path: Any, checkout: str | Path, workspaces_roots: Sequence[Optional[str | Path]],
) -> Optional[str]:
    """``.worktrees/t_<hex>[/rest]`` or ``kanban-workspaces/t_<hex>[/rest]`` when absolute ``path`` lies at or below
    ``<checkout>/.worktrees/t_<hex>`` or ``<workspaces root>/t_<hex>``, lexically (no ``..``) and once resolved (a
    symlinked ``.worktrees`` or ``t_<hex>`` escapes, so it is not owned); else ``None``. Labels carry no host path."""
    raw = os.fspath(path) if isinstance(path, (str, os.PathLike)) else None
    if not isinstance(raw, str) or "\0" in raw or not os.path.isabs(raw) or ".." in Path(raw).parts:
        return None
    roots = [(Path(checkout) / ".worktrees", Path(os.path.realpath(checkout)) / ".worktrees", ".worktrees")]
    roots += [(Path(r), Path(os.path.realpath(r)), "kanban-workspaces") for r in workspaces_roots if r]
    for lexical_root, real_root, prefix in roots:
        if lexical_root.is_absolute() and ".." not in lexical_root.parts:
            rel = _owned_rel(Path(raw), lexical_root, real_root)
            if rel:
                return "/".join((prefix, *rel))
    return None


def _gitdir_worktree(gitdir: Any) -> Optional[str]:
    return gitdir[:-len("/.git")] if isinstance(gitdir, str) and gitdir.endswith("/.git") else None


def metadata_prune_decision(
    admin_entry: Mapping[str, Any], roots: tuple[str | Path, Sequence[Optional[str | Path]]],
    owners: Optional[Mapping[str, str]],
) -> Optional[str]:
    """Pure: why the registration ``admin_entry`` (`_admin_entry`) must not be pruned, else ``None``. It is prunable
    only when its admin dir is a real directory, unlocked, its ``gitdir`` (read without following symlinks) names
    ``<path>/.git`` for a ``path`` owned under ``roots`` (``(checkout, workspaces roots)``, `owned_worktree_label`)
    that no longer exists (``target_exists is False``), and ``owners`` (``{path: active card id}``, ``None`` when
    Kanban is unreadable) shows no active card for it."""
    if admin_entry.get("real_dir") is not True:
        return "admin dir is not a real directory"
    if admin_entry.get("locked") is not False:
        return "is locked"
    worktree = _gitdir_worktree(admin_entry.get("gitdir"))
    if worktree is None or owned_worktree_label(worktree, *roots) is None:
        return "does not record an owned worktree path"
    if admin_entry.get("target_exists") is not False:
        return "worktree path still exists"
    if owners is None:
        return "ownership could not be verified (Kanban unreadable)"
    card = owners.get(worktree)
    return f"is the workspace of active card {card}" if card else None


def kanban_workspaces_root(board: Optional[str] = None) -> Optional[Path]:
    """Kanban's scratch workspace root: public ``hermes_cli.kanban_db.workspaces_root(board=)``, else
    ``HERMES_KANBAN_WORKSPACES_ROOT``, else ``<root HERMES_HOME>/kanban/workspaces``; ``None`` when unresolvable."""
    try:
        from hermes_cli.kanban_db import workspaces_root

        return Path(workspaces_root(board=board))
    except Exception:  # Hermes absent or older: fall back to its documented layout
        pinned = os.environ.get("HERMES_KANBAN_WORKSPACES_ROOT", "").strip()
        if pinned:
            return Path(pinned)
    try:
        return get_root_hermes_home_path() / "kanban" / "workspaces"
    except Exception:  # no resolvable HERMES_HOME: no workspace root is owned
        return None


def workspace_roots(board: Optional[str] = None) -> tuple[Path, ...]:
    root = kanban_workspaces_root(board)
    return (root,) if root is not None else ()


class Scope(NamedTuple):
    """Where one housekeeping run acts, resolved once."""
    root: Path  # the resolved main worktree; every git command runs there
    workspaces: tuple[Path, ...]
    board: tuple[Optional[Path], bool]


def _main_checkout(path: Path) -> Path:
    listing, err = live_worktree_listing(path)
    if err or not listing:
        raise OSError(err or "git worktree list returned no worktrees")
    return Path(str(listing[0]["path"])).resolve()


def housekeep_scope(checkout: Path, kanban_db_path: Optional[str | Path], board: Optional[str]) -> Scope:
    """The run's `Scope`. Implicit housekeeping always requires a readable resolved Kanban DB (named, ``board``,
    ``HERMES_KANBAN_DB`` or the default): a missing or vanished one fails closed, never reads as zero active cards."""
    if not Path(checkout).is_dir():
        raise OSError("the repository checkout is missing")
    db = kanban_db_path or (resolve_kanban_db_path(board) if board else None)
    return Scope(_main_checkout(checkout), workspace_roots(board),
                  release_board(Path(db) if db else default_kanban_db_path(), True))


def loose_scope(checkout: Any) -> Optional[Scope]:
    """A best-effort `Scope` naming only the caller's checkout argument, used to scrub errors raised before
    `housekeep_scope` resolved; ``None`` when ``checkout`` names no absolute path. Never raises."""
    raw: Any = checkout.get("path") if isinstance(checkout, Mapping) else checkout
    try:
        path = Path(os.path.expanduser(os.fspath(raw)))
        return Scope(path, workspace_roots(), (None, True)) if path.is_absolute() else None
    except Exception:  # unusable argument: only the home folds of `scrub` apply
        return None


def default_branches(root: Path) -> frozenset[str]:
    """The repository's default branch names known locally: ``refs/remotes/origin/HEAD``'s target and the main
    checkout's current branch (no network)."""
    names: set[str] = set()
    for ref, prefix in (("refs/remotes/origin/HEAD", "refs/remotes/origin/"), ("HEAD", "refs/heads/")):
        proc = _facade._run_git_ro(["symbolic-ref", "-q", ref], cwd=root)
        target = proc.stdout.strip() if proc.returncode == 0 else ""
        if target.startswith(prefix) and target[len(prefix):]:
            names.add(target[len(prefix):])
    return frozenset(names)


def protected_branches(root: Path, entry_or_checkout: Any, *extra: Optional[str]) -> frozenset[str]:
    """Every local branch name the entry's ``default_branch`` and each ``extra`` ref (a ``base_ref``) may spell:
    raw, with qualified prefixes stripped for ``root``'s configured remotes (`local_branch_names`), and its
    ``rev-parse --symbolic-full-name`` resolution stripped the same way."""
    default = entry_or_checkout.get("default_branch") if isinstance(entry_or_checkout, Mapping) else None
    listed = _facade._run_git_ro(["remote"], cwd=root)
    remotes = {"origin", *(listed.stdout.split() if listed.returncode == 0 else ())}
    names: set[str] = set()
    for ref in (str(b) for b in (default, *extra) if b):
        names |= local_branch_names(ref, remotes)
        if not ref.startswith("-"):
            full = _facade._run_git_ro(["rev-parse", "--verify", "-q", "--symbolic-full-name", ref], cwd=root)
            names |= local_branch_names(full.stdout.strip(), remotes) if full.returncode == 0 else frozenset()
    return frozenset(names)


def _home_bases() -> list[tuple[Path, str]]:
    bases: list[tuple[Path, str]] = []
    for resolve, label in ((get_root_hermes_home_path, "<hermes-home>"), (Path.home, "~")):
        try:
            bases.append((resolve(), label))
        except Exception:  # unresolvable home: nothing to fold
            pass
    return bases


def scrub(scope: Optional[Scope], text: Any) -> str:
    """``text`` with the checkout, workspace roots, Hermes home and user home folded into path-free labels (most
    specific first), bounded to 200 chars."""
    out = str(text)
    bases = [(scope.root / ".worktrees", ".worktrees"), *((w, "kanban-workspaces") for w in scope.workspaces),
             (scope.root, "<checkout>")] if scope is not None else []
    forms = {(form, label) for base, label in (*bases, *_home_bases())
             for form in (str(base), os.path.realpath(base)) if form != os.sep}
    for form, label in sorted(forms, key=lambda f: len(f[0]), reverse=True):
        out = out.replace(form, label)
    return _bounded(out)


def note_held(out: WorktreeCleanup, scope: Optional[Scope], worktree: Optional[str], branch: Optional[str],
          reason: Any) -> None:
    out["held"].append({"worktree": worktree, "branch": branch, "reason": scrub(scope, reason)})


def note_error(out: WorktreeCleanup, scope: Optional[Scope], worktree: Optional[str], branch: Optional[str],
           error: Any) -> None:
    text = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else error
    out["errors"].append({"worktree": worktree, "branch": branch, "error": scrub(scope, text)})


def _read_nofollow(path: Path) -> Optional[str]:
    """A small regular file's UTF-8 text minus trailing newlines, never read through a symlink; ``None`` when it is
    missing, another file type, oversized or undecodable."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    with os.fdopen(fd, "rb") as fh:
        try:
            data = fh.read(_GITDIR_MAX + 1) if stat.S_ISREG(os.fstat(fh.fileno()).st_mode) else b""
        except OSError:
            data = b""
    try:
        return data.decode("utf-8").rstrip("\n") if 0 < len(data) <= _GITDIR_MAX else None
    except UnicodeDecodeError:
        return None


def _admin_entry(admin_root: Path, name: str) -> dict[str, Any]:
    admin = admin_root / name
    real_dir = is_real_dir(admin)
    gitdir = _read_nofollow(admin / "gitdir") if real_dir else None
    worktree = _gitdir_worktree(gitdir)
    head = _read_nofollow(admin / "HEAD") if real_dir else None
    branch = head[len("ref: refs/heads/"):] if head and head.startswith("ref: refs/heads/") else None
    return {"name": name, "real_dir": real_dir, "locked": os.path.lexists(admin / "locked"), "gitdir": gitdir,
            "worktree": worktree, "branch": branch,
            "target_exists": os.path.lexists(worktree) if worktree else True}


def _admin_root(main: Path) -> Path:
    common = _facade._run_git_ro(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=main)
    if common.returncode != 0 or not common.stdout.strip():
        raise OSError(f"cannot resolve the git common dir: {git_err(common, 'rev-parse')}")
    return Path(common.stdout.strip()) / "worktrees"


def _admin_entries(main: Path) -> list[dict[str, Any]]:
    """Every ``<common dir>/worktrees/<name>`` registration of ``main``'s repository (`_admin_entry`)."""
    admin_root = _admin_root(main)
    if not is_real_dir(admin_root):
        return []
    return [_admin_entry(admin_root, name) for name in sorted(os.listdir(admin_root))]


def _registration_owners(registrations: Sequence[Mapping[str, Any]], board: tuple[Optional[Path], bool],
                         ) -> Optional[dict[str, str]]:
    """``{recorded path: active card id}`` matching each registration's path and checked-out branch
    (`match_active_card`); fail closed: ``None`` when a board that should exist cannot be read."""
    cards, err = query_active_cards(board[0], required=board[1])
    if err:
        return None
    return {a["worktree"]: str(card.get("id")) for a in registrations
            if (card := match_active_card(cards, Path(a["worktree"]), a.get("branch")))}


def _prune_registration(main: Path, admin: Mapping[str, Any]) -> Optional[str]:
    """``git worktree remove <recorded path>`` (never ``--force``: git still refuses a locked registration) right
    after re-checking that the path is absent; why the registration was not pruned, else ``None``."""
    worktree = str(admin["worktree"])
    if os.path.lexists(worktree):
        return "worktree path reappeared before pruning"
    proc = _facade._run_git(["worktree", "remove", worktree], cwd=main, timeout=120)
    return None if proc.returncode == 0 else f"could not be pruned: {git_err(proc, 'worktree remove')}"


def prune_owned(scope: Scope, out: WorktreeCleanup) -> None:
    """Prune every dead owned registration that passes `metadata_prune_decision` into ``out``, each judged on its
    admin files and Kanban ownership re-read right before its own removal (never a snapshot from before the loop).
    """
    roots = (scope.root, scope.workspaces)
    candidates = [a for a in _admin_entries(scope.root)
                  if a["worktree"] and a["target_exists"] is False and owned_worktree_label(a["worktree"], *roots)]
    admin_root = _admin_root(scope.root) if candidates else scope.root
    for candidate in candidates:
        label = owned_worktree_label(candidate["worktree"], *roots)
        reason: Optional[str] = None
        try:
            admin = _admin_entry(admin_root, str(candidate["name"]))
            owners = _registration_owners([admin], scope.board) if admin["worktree"] else {}
            reason = "changed since it was listed" if admin["worktree"] != candidate["worktree"] else \
                metadata_prune_decision(admin, roots, owners)
            problem: Optional[str | Exception] = None if reason else _prune_registration(scope.root, admin)
        except Exception as exc:  # one registration's failure never stops the others
            problem = exc
        if reason:
            note_held(out, scope, label, None, reason)
        elif problem:
            note_error(out, scope, label, None, problem)
        else:
            out["pruned_metadata"].append({"worktree": label, "admin": _bounded(admin["name"])})


def prune_owned_worktree_metadata(
    checkout: str | Path, *, board: Optional[str] = None, kanban_db_path: Optional[str | Path] = None,
    out: WorktreeCleanup,
) -> WorktreeCleanup:
    """Prune ``checkout``'s dead owned registrations into ``out`` (`metadata_prune_decision`), one targeted
    ``git worktree remove <missing path>`` each, never a repository-wide prune. Never raises: failures land in
    ``out["errors"]``."""
    scope = loose_scope(checkout)
    try:
        scope = housekeep_scope(Path(checkout), kanban_db_path, board)
        prune_owned(scope, out)
    except Exception as exc:  # housekeeping never breaks its caller
        note_error(out, scope, None, None, exc)
    return out


def _metadata_removed(path: str, branch: Optional[str]) -> dict[str, Any]:
    return {"path": path, "branch": branch, "size_bytes": 0, "size_human": human_size(0), "size_exact": True,
            "method": "metadata prune", "dropped_scratch": []}


def prune_missing_candidate(
    wt: dict[str, Any], main_path: Path, *, hold: Callable[..., None], removed: list[dict[str, Any]],
    errors: list[dict[str, Any]],
) -> None:
    """`--prune-safe` of a re-checked ``safe`` missing owned registration through the targeted pruner."""
    try:
        admin = next((a for a in _admin_entries(main_path) if a["worktree"] == wt["path"]), None)
        reason = "no admin dir records this path" if admin is None else \
            metadata_prune_decision(admin, (main_path, workspace_roots()), {})
        problem = None if reason or admin is None else _prune_registration(main_path, admin)
    except OSError as exc:
        reason, problem = None, str(exc)
    if reason:
        hold(wt, "review", reason)
    elif problem:
        errors.append({"path": wt["path"], "error": problem})
    else:
        removed.append(_metadata_removed(wt["path"], wt["branch"]))


def validate_target(branch: Any, sha: Any = None) -> None:
    """Fail closed before any git call: ``branch`` a valid local branch name, ``sha`` (when given) a full SHA."""
    validate_change_id(branch, forge="local", field="branch")
    if sha is not None:
        validate_full_sha(sha, "sha")


def ref_reason(scope: Scope, branch: str, sha: str) -> Optional[str]:
    """`BRANCH_GONE`, ``is a symbolic ref``, ``moved off <sha>`` or ``None`` when ``refs/heads/<branch>`` is a
    direct ref at exactly ``sha``."""
    ref = _facade._run_git_ro(["rev-parse", "--verify", "-q", f"refs/heads/{branch}"], cwd=scope.root)
    if ref.returncode != 0:
        return BRANCH_GONE
    if _facade._run_git_ro(["symbolic-ref", "-q", f"refs/heads/{branch}"], cwd=scope.root).returncode == 0:
        return "is a symbolic ref"
    return None if ref.stdout.strip().lower() == sha.lower() else f"moved off {sha[:12]}"


def branch_owner_reason(scope: Scope, branch: str, sha: str) -> Optional[str]:
    """Why ``branch`` must stay per a fresh Kanban read (an active card owns it, or the board is unreadable) or its
    live ref (`ref_reason`)."""
    cards, kanban_err = query_active_cards(scope.board[0], required=scope.board[1])
    card = next((c for c in cards if branch in local_branch_names(c.get("branch_name"))), None)
    if kanban_err or card:
        return f"is the branch of active card {card.get('id')}" if card else \
            "ownership could not be verified (Kanban unreadable)"
    return ref_reason(scope, branch, sha)


def _branch_live_reason(scope: Scope, branch: str, sha: str) -> Optional[str]:
    """Why ``branch`` must stay, from a live re-list and Kanban re-read; `BRANCH_GONE` when it is already gone."""
    listing, err = live_worktree_listing(scope.root)
    if err:
        return f"could not be re-listed: {err}"
    if any(e.get("branch") == branch for e in listing):
        return "is still checked out in a worktree"
    return branch_owner_reason(scope, branch, sha)


def reattach_head(path: Path, branch: str, sha: str, trigger: str) -> Optional[str]:
    """Put the detached worktree ``path`` back on ``refs/heads/<branch>`` when its HEAD is still exactly ``sha``;
    why it was not, else ``None``."""
    head = _facade._run_git_ro(["rev-parse", "--verify", "-q", "HEAD"], cwd=path)
    if _facade._run_git_ro(["symbolic-ref", "-q", "HEAD"], cwd=path).returncode == 0 or \
            head.stdout.strip().lower() != sha.lower():
        return "its HEAD moved since it was detached"
    proc = _facade._run_git(["symbolic-ref", "-m", f"factonio: housekeeping ({trigger}) reattach", "HEAD",
                             f"refs/heads/{branch}"], cwd=path, timeout=120)
    return None if proc.returncode == 0 else f"could not be reattached: {git_err(proc, 'symbolic-ref')}"


def delete_worker_branch(scope: Scope, branch: str, sha: str, trigger: str, block: Optional[str],
                         out: WorktreeCleanup) -> None:
    """Compare-and-delete ``refs/heads/<branch>`` at exactly ``sha`` once nothing holds it, unless ``block`` (a
    branch guard's refusal) holds it; a branch that moved off ``sha`` (before or during the delete) is kept and
    held."""
    reason = block or _branch_live_reason(scope, branch, sha)
    if reason == BRANCH_GONE:
        return
    if reason:
        note_held(out, scope, None, branch, reason)
        return
    proc = _facade._run_git(["update-ref", "--no-deref", "-m", f"factonio: housekeeping ({trigger})", "-d",
                             f"refs/heads/{branch}", sha], cwd=scope.root, timeout=120)
    if proc.returncode == 0:
        out["branches_deleted"].append({"branch": branch, "sha": sha})
        return
    after = ref_reason(scope, branch, sha)  # the compare-and-delete lost a race: the ref moved or vanished meanwhile
    if after and after != BRANCH_GONE:
        note_held(out, scope, None, branch, after)
    elif after is None:
        note_error(out, scope, None, branch, f"could not be deleted: {git_err(proc, 'update-ref')}")
