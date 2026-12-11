"""Worktree audit and safety-gated cleanup: dirty inventory, safety buckets, recheck-before-removal."""

from __future__ import annotations

import collections
import contextlib
import errno
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import (Any, BinaryIO, Callable, Generator, Iterator, Literal, Mapping, NamedTuple, Optional, Sequence,
                    TypedDict, get_args)

from ..config.config import get_repo, list_repos
from ..foundation.git_cli import clean_git_env, git_err, parse_status_z, run_git, run_git_ro
from ..foundation.ports import CloseChangeReq
from ..foundation.store_kanban import get_root_hermes_home_path, open_kanban_ro, resolve_kanban_db_path
from ..foundation.validators import normalize_repo, validate_change_id, validate_full_sha
from ..foundation.vocabulary import INACTIVE_CARD_STATUSES, WORKTREE_BUCKETS
from ..harness.audit import audit_regenerable_dirs
from ..harness.schema import pruned_path_filter
from .forge import FORGE_ERRORS, entry_checkout, is_github, repo_forge, repo_identity
from .git_ops import gh_call_kwargs, gh_repo_arg, is_local_only_repo, repo_host, validate_git_ref
from .registry import RepoNotFoundError

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


# Ignored paths that tooling regenerates on demand. Any other ignored file (``.env``, local
# databases, data dumps) is unique local data and holds the worktree like a tracked edit.
# Only consulted for ignored (``!!``) entries, so a tracked ``uv.lock`` edit still holds.
_REGENERABLE_IGNORED_DIRS: tuple[str, ...] = (
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules", ".venv", "venv",
    "build", "dist", ".tox", ".eggs", "*.egg-info",
    "target", ".next", ".nuxt", ".turbo", ".gradle", ".kotlin", ".svelte-kit", ".parcel-cache", ".cache",
    "coverage", "htmlcov", ".nox", ".zig-cache", "zig-out", ".dart_tool", ".angular", ".vite",
)
_REGENERABLE_IGNORED_FILES: tuple[str, ...] = (
    "*.pyc", ".coverage", ".DS_Store", "uv.lock", "*.tsbuildinfo", ".eslintcache", ".stylelintcache",
)
_MAX_LISTED_PATHS = 50
_Refusal = tuple[Optional[tuple[str, str]], str, Optional[str]]

# Implicit housekeeping (`housekeep_branch`): the lifecycle event that runs it, and its always-six-list result.
Trigger = Literal["card_exit", "publish", "land", "close", "archive"]
TRIGGERS: tuple[str, ...] = get_args(Trigger)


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


def human_size(num_bytes: int) -> str:
    size = float(max(0, int(num_bytes)))
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TiB"



SIZE_MAX_ENTRIES = 250_000
SIZE_MAX_SECONDS = 3.0
SIZE_NOTE = ("sizes are logical (apparent) bytes; copy-on-write clones (btrfs/XFS/APFS) and hardlinks may share "
             "physical extents")


class SizeReport(NamedTuple):
    """Logical bytes below a directory: outside / inside regenerable directories, and whether the walk read everything
    within its budget (``False``: both are lower bounds)."""

    local: int
    regenerable: int
    exact: bool


class _SizeWalk:
    """The running totals and budget of one `logical_size` walk."""

    def __init__(self, is_regenerable: Callable[[str], bool], max_entries: int, max_seconds: float,
                 clock: Callable[[], float]) -> None:
        self.is_regenerable, self.max_entries, self.clock = is_regenerable, max_entries, clock
        self.deadline = clock() + max_seconds
        self.entries, self.totals, self.exact, self.spent = 0, [0, 0], True, False
        self.seen: set[tuple[int, int]] = set()

    def add(self, entry: os.DirEntry[str], rel: str, regen: int, stack: list[tuple[str, str, int]]) -> bool:
        """Count ``entry`` (queueing a directory); False once the budget is spent. The totals become lower bounds
        (``exact`` false) then and when ``entry`` cannot be ``lstat``ed."""
        if self.out_of_budget(1):
            return False
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            self.exact = False
            return True
        if stat.S_ISDIR(st.st_mode):
            child = f"{rel}/{entry.name}" if rel else entry.name
            stack.append((entry.path, child, regen or int(self.is_regenerable(child))))
        elif st.st_nlink <= 1 or self._first_link(st):
            self.totals[regen] += st.st_size
        return True

    def out_of_budget(self, entries: int = 0) -> bool:
        """Count ``entries`` more; whether the entry or time budget is spent (``exact`` false from then on)."""
        self.entries += entries
        if self.entries > self.max_entries or self.clock() > self.deadline:
            self.exact, self.spent = False, True
        return self.spent

    def _first_link(self, st: os.stat_result) -> bool:
        ident = (st.st_dev, st.st_ino)
        first = ident not in self.seen
        self.seen.add(ident)
        return first


def logical_size(path: Path, is_regenerable: Callable[[str], bool] = lambda rel: False, *,
                 max_entries: int = SIZE_MAX_ENTRIES, max_seconds: float = SIZE_MAX_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> SizeReport:
    """Iterative ``scandir`` walk (never following a symlink) summing every non-directory's ``st_size``; an inode
    with ``st_nlink > 1`` counts once. A directory whose ``/``-separated relative path ``is_regenerable`` (and all
    below it) counts as regenerable. Stops after ``max_entries`` entries or ``max_seconds`` of ``clock``; an unreadable
    directory or entry is skipped and makes the report inexact."""
    walk = _SizeWalk(is_regenerable, max_entries, max_seconds, clock)
    walk.exact = _is_real_dir(path)  # a symlinked root is never walked
    stack: list[tuple[str, str, int]] = [(str(path), "", 0)] if walk.exact else []
    while stack and not walk.out_of_budget():
        current, rel, regen = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if not walk.add(entry, rel, regen, stack):
                        break
        except OSError:
            walk.exact = False
    return SizeReport(walk.totals[0], walk.totals[1], walk.exact)


def _is_real_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _dir_size_bytes(path: Path, regenerable: Sequence[str] = ()) -> SizeReport:
    """`logical_size` of a worktree: a directory is regenerable when `_match_regenerable_ignored` accepts its name or
    the Repository's effective ``regenerable_dirs`` (`pruned_path_filter`) cover it."""
    pruned = pruned_path_filter((), regenerable)
    return logical_size(path, lambda rel: _match_regenerable_ignored(rel + "/") is not None or pruned(rel + "/"))


def _size_fields(wt_path: Optional[Path], main_path: Path, head_sha: Optional[str]) -> dict[str, Any]:
    """The audit's logical size columns of ``wt_path`` (``None``: a missing worktree, zero bytes), classified with the
    ``regenerable_dirs`` of its committed manifest at ``head_sha``."""
    report, sha = SizeReport(0, 0, True), _full_sha(head_sha)
    if wt_path is not None:
        report = _dir_size_bytes(wt_path, _manifest_regenerable_dirs(main_path, sha) if sha else [])
    total = report.local + report.regenerable
    return {"size_bytes": total, "size_human": human_size(total), "local_bytes": report.local,
            "regenerable_bytes": report.regenerable, "size_exact": report.exact, "size_basis": "logical"}


def _full_sha(value: Optional[str]) -> Optional[str]:
    """``value`` as a full commit id (`validate_full_sha`), else None: only one reaches ``git show`` as a revision."""
    try:
        return validate_full_sha(value, "head_sha")
    except ValueError:
        return None


def _apply_porcelain_line(current: dict[str, Any], key: str, value: str) -> None:
    if key == "HEAD":
        current["head_sha"] = value
    elif key == "branch":
        current["branch"] = value[len("refs/heads/"):] if value.startswith("refs/heads/") else value
    elif key in ("detached", "bare"):
        current[key] = True
    elif key in ("locked", "prunable"):
        current[key] = value or True


def parse_worktree_porcelain(text: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in text.splitlines():
        blank = not line.strip()
        key, _, value = line.partition(" ")
        if blank or key == "worktree":
            if current:
                entries.append(current)
            current = {} if blank else {"path": value}
        else:
            _apply_porcelain_line(current, key, value)
    if current:
        entries.append(current)
    return entries


def _matches_any(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(name, pat) for pat in patterns)


def _match_regenerable_ignored(rel: str) -> Optional[tuple[str, tuple[str, ...]]]:
    """Pure path classifier: ``("dir" | "file", matched_parts)`` or ``None``.

    Git reports an opaque ignored directory with a trailing "/" but an ignored symlink (even one
    pointing at a directory) without it, so directory patterns only match directory segments and
    file patterns only match a non-directory leaf (an ignored ``uv.lock/`` can hold unique data).
    """
    is_dir = rel.endswith("/")
    parts = tuple(p for p in rel.strip("/").split("/") if p)
    if not parts or any(p in (".", "..") for p in parts):
        return None
    dir_parts = parts if is_dir else parts[:-1]
    for i, part in enumerate(dir_parts):
        if _matches_any(part, _REGENERABLE_IGNORED_DIRS):
            return "dir", parts[: i + 1]
    if not is_dir and _matches_any(parts[-1], _REGENERABLE_IGNORED_FILES):
        return "file", parts
    return None


def _is_real_entry(path: Path, want_dir: bool) -> bool:
    if path.is_symlink():
        return False
    return path.is_dir() if want_dir else path.is_file()


def _is_regenerable_ignored(rel: str, worktree_path: Optional[Path] = None, deep: bool = False) -> bool:
    if _match_regenerable_ignored(rel) is None:
        return False
    return worktree_path is None or (_is_real_tree if deep else _is_real_chain)(rel, worktree_path)


def _is_real_chain(rel: str, worktree_path: Path) -> bool:
    """Never follow symlinks: validate the FULL reported path (not just a matched prefix). Every ancestor must be a
    real directory and the reported leaf a real directory ("/"-suffixed) or regular file, so a symlink anywhere in
    the path never authorizes removal."""
    parts = [p for p in rel.strip("/").split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        return False
    leaf_is_dir = rel.endswith("/")
    current = worktree_path
    for i, part in enumerate(parts):
        current = current / part
        if not _is_real_entry(current, want_dir=(leaf_is_dir or i < len(parts) - 1)):
            return False
    return True


_ROOT_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
_SUBDIR_FLAGS = _ROOT_DIR_FLAGS | getattr(os, "O_NOFOLLOW", 0)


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


def _plain_subdirs(fd: int) -> Optional[list[str]]:
    """Subdirectory names of the directory ``fd``; None when it holds a symlink or special file."""
    subdirs: list[str] = []
    with os.scandir(fd) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                subdirs.append(entry.name)
            elif not entry.is_file(follow_symlinks=False):
                return None
    return subdirs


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


def _summarize_dirty_state(tracked: list[str], ignored_data: list[str], scratch: list[str]) -> tuple[str, str]:
    wip = len(tracked) + len(ignored_data)
    if wip:
        dirty = f"wip:{wip}"
        parts = []
        if tracked:
            parts.append(f"{len(tracked)} tracked edit(s)")
        if ignored_data:
            parts.append(f"{len(ignored_data)} ignored local data file(s), e.g. {ignored_data[0]}")
        return dirty, f"uncommitted work ({dirty}: {', '.join(parts)})"
    if scratch:
        return f"scratch:{len(scratch)}", ""
    return "clean", ""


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


def _classify_remote(wt_path: Path, branch: Optional[str]) -> str:
    if not branch:
        return "detached"
    upstream = _facade._run_git_ro(["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], cwd=wt_path)
    remote_ref = upstream.stdout.strip() if upstream.returncode == 0 else ""
    if not remote_ref:
        candidate = f"refs/remotes/origin/{branch}"
        if _facade._run_git_ro(["rev-parse", "--verify", "--quiet", candidate], cwd=wt_path).returncode == 0:
            remote_ref = candidate
    if not remote_ref:
        return "no-remote"
    ahead = _facade._run_git_ro(["rev-list", "--count", f"{remote_ref}..HEAD"], cwd=wt_path)
    if ahead.returncode != 0 or not ahead.stdout.strip().isdigit():
        return "no-remote"
    count = int(ahead.stdout.strip())
    return "pushed" if count == 0 else f"ahead:{count}"


def _worktree_age_days(wt_path: Path, now_ts: float) -> Optional[float]:
    stamps: list[float] = []
    ct = _facade._run_git_ro(["log", "-1", "--format=%ct"], cwd=wt_path)
    if ct.returncode == 0 and ct.stdout.strip().isdigit():
        stamps.append(float(ct.stdout.strip()))
    git_dir = _facade._run_git_ro(["rev-parse", "--absolute-git-dir"], cwd=wt_path)
    if git_dir.returncode == 0 and git_dir.stdout.strip():
        try:
            stamps.append((Path(git_dir.stdout.strip()) / "index").stat().st_mtime)
        except OSError:
            pass
    if not stamps:
        try:
            stamps.append(wt_path.stat().st_mtime)
        except OSError:
            return None
    return round(max(0.0, now_ts - max(stamps)) / 86400.0, 1)


def _default_kanban_db_path() -> Optional[Path]:
    try:
        return resolve_kanban_db_path()
    except Exception:
        return None


def _resolve_kanban_db(kanban_db_path: Optional[str | Path]) -> Optional[Path]:
    return Path(kanban_db_path) if kanban_db_path else _default_kanban_db_path()


def _query_active_cards(
    kanban_db_path: Optional[Path], *, required: bool = False
) -> tuple[list[dict[str, Any]], Optional[str]]:
    """Read-only list of non-terminal Kanban cards plus an error when ownership cannot be verified.

    A missing DB only means "no cards" when ``required`` is false; destructive callers pass
    ``required=True`` whenever the DB is expected to exist, so a vanished/unreadable DB fails closed.
    """
    if kanban_db_path is None:
        return [], ("cannot resolve kanban.db path" if required else None)
    if not Path(kanban_db_path).is_file():
        if required:
            return [], f"{kanban_db_path} is missing or not a regular file"
        return [], None
    try:
        conn = open_kanban_ro(kanban_db_path)
    except (sqlite3.Error, OSError) as exc:
        return [], f"cannot open {kanban_db_path}: {exc}"
    if conn is None:  # vanished between the check above and the open
        return [], (f"{kanban_db_path} is missing or not a regular file" if required else None)
    try:
        with closing(conn):
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if not {"id", "status"} <= cols:
                return [], f"{kanban_db_path} has no tasks(id, status) table"
            select = ", ".join(c if c in cols else f"NULL AS {c}" for c in ("id", "status", "workspace_path", "branch_name"))
            placeholders = ", ".join("?" for _ in INACTIVE_CARD_STATUSES)
            rows = conn.execute(
                f"SELECT {select} FROM tasks WHERE status NOT IN ({placeholders})",
                INACTIVE_CARD_STATUSES,
            ).fetchall()
            return [dict(r) for r in rows], None
    except sqlite3.Error as exc:
        return [], f"cannot query {kanban_db_path}: {exc}"


def _active_cards(kanban_db_path: Optional[Path]) -> list[dict[str, Any]]:
    return _query_active_cards(kanban_db_path)[0]


def _path_forms(path: str | Path) -> set[Path]:
    """Lexically-normalized absolute path plus its symlink-resolved real path."""
    lexical = Path(os.path.abspath(os.path.expanduser(str(path))))
    forms = {lexical}
    try:
        forms.add(lexical.resolve())
    except (OSError, RuntimeError):
        pass
    return forms


def _is_within(inner: str | Path, outer: str | Path, *, strict: bool = False) -> bool:
    """Whether ``inner`` is (strictly, if asked) inside ``outer``, comparing lexical and real paths."""
    outer_forms, inner_forms = _path_forms(outer), _path_forms(inner)
    if strict and outer_forms & inner_forms:
        return False
    return any(i.is_relative_to(o) for i in inner_forms for o in outer_forms)


def _match_active_card(cards: list[dict[str, Any]], wt_path: Path, branch: Optional[str]) -> Optional[dict[str, Any]]:
    """Active card whose workspace is ``wt_path`` or lies anywhere inside it (else matching branch)."""
    nested: Optional[dict[str, Any]] = None
    for card in cards:
        ws = card.get("workspace_path")
        if ws and _is_within(str(ws), wt_path):
            if not _is_within(str(ws), wt_path, strict=True):
                return card
            nested = nested or card
    if nested is not None:
        return nested
    if branch:
        for card in cards:
            if card.get("branch_name") and str(card["branch_name"]) == branch:
                return card
    return None


_PR_STATE_RANK = {"OPEN": 0, "MERGED": 1, "CLOSED": 2}


def _gh_pr_list(full_repo: str) -> tuple[Any, Optional[str]]:
    """``gh pr list`` JSON for ``full_repo`` (routed to its GitHub Enterprise host), or the error message."""
    entry = get_repo(full_repo) or {"repo": full_repo}
    if is_local_only_repo(entry):
        return None, "local-only repository: no pull requests to look up"
    if not is_github(entry):
        return _forge_change_list(entry)
    try:
        host = repo_host(entry)
        proc = _facade._run_gh(
            ["pr", "list", "--repo", gh_repo_arg(full_repo, host), "--state", "all",
             "--json", "number,state,isDraft,headRefName,url", "--limit", "200"],
            **gh_call_kwargs(host, timeout=30),
        )
    except ValueError as exc:
        return None, str(exc)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"gh pr list failed: {exc}"
    if proc.returncode != 0:
        return None, f"gh pr list failed: {(proc.stderr or proc.stdout or '').strip()[:200]}"
    try:
        return json.loads(proc.stdout or "[]"), None
    except ValueError:
        return None, "gh pr list returned invalid JSON"


def _forge_change_list(entry: dict[str, Any]) -> tuple[Any, Optional[str]]:
    """Open Changes of a non-GitHub forge in ``gh pr list`` shape (`ForgeAdapter.list_open_changes`).

    shortcut: only open Changes are listed (no merged / closed history), so a worktree whose Change already landed
    reports no Change; upgrade when the Forge Adapter port grows a state-filtered listing."""
    try:
        changes = repo_forge(entry).list_open_changes(repo_identity(entry))
    except FORGE_ERRORS as exc:
        return None, f"change listing failed: {exc}"
    return [{"number": c.change_id, "state": "OPEN", "isDraft": c.draft, "headRefName": c.head_branch, "url": c.url}
            for c in changes], None


def _list_prs_by_branch(full_repo: Optional[str]) -> tuple[dict[str, dict[str, Any]], Optional[str]]:
    if not full_repo:
        return {}, "no GitHub repository known"
    items, error = _gh_pr_list(full_repo)
    if error is not None:
        return {}, error
    by_branch: dict[str, dict[str, Any]] = {}
    for pr in items if isinstance(items, list) else []:
        if not isinstance(pr, dict) or not pr.get("headRefName"):
            continue
        head = str(pr["headRefName"])
        state = str(pr.get("state") or "").upper()
        best = by_branch.get(head)
        key = (_PR_STATE_RANK.get(state, 3), -int(pr.get("number") or 0))
        if best is None or key < (_PR_STATE_RANK.get(str(best.get("state") or "").upper(), 3), -int(best.get("number") or 0)):
            by_branch[head] = pr
    return by_branch, None


def _resolve_base_ref(main_path: Path, default_branch: str, base_ref: Optional[str]) -> Optional[str]:
    if base_ref:
        ref = validate_git_ref(base_ref, "base_ref")
        probe = _facade._run_git_ro(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=main_path)
        if probe.returncode == 0:
            return ref
        raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {main_path}")
    for candidate in (f"origin/{default_branch}", default_branch):
        probe = _facade._run_git_ro(["rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"], cwd=main_path)
        if probe.returncode == 0:
            return candidate
    return None


def _origin_full_repo(main_path: Path) -> Optional[str]:
    proc = _facade._run_git_ro(["remote", "get-url", "origin"], cwd=main_path)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return normalize_repo(proc.stdout.strip())[0]
    except ValueError:
        return None


def _hold_bucket_for(entry: dict[str, Any], dirty: str, pr_state: str) -> Optional[tuple[str, str]]:
    if dirty.startswith("wip:"):
        return "hold-wip", str(entry.get("dirty_reason") or f"uncommitted work ({dirty})")
    if entry.get("active_card"):
        where = f" via nested workspace {entry['active_card_workspace']}" if entry.get("active_card_workspace") else ""
        return "hold-active-card", f"active card {entry['active_card']} ({entry.get('active_card_status') or 'active'}){where}"
    if pr_state in ("OPEN", "DRAFT"):
        return "hold-open-pr", f"open PR {entry['pr'].split('/')[0]}"
    return None


def _structural_review_bucket(entry: dict[str, Any]) -> Optional[tuple[str, str]]:
    nested = entry.get("nested") or []
    if nested:
        more = f" (+{len(nested) - 1} more)" if len(nested) > 1 else ""
        return "review", f"contains nested worktree/repository {nested[0]}{more}; removal would delete it"
    if entry.get("locked"):
        return "review", "worktree is locked"
    if entry.get("prunable") or entry.get("exists") is False:
        return "review", "worktree directory is missing or prunable"
    return None


def _merge_bucket(entry: dict[str, Any], dirty: str, pr_state: str) -> tuple[str, str]:
    clean = dirty == "clean" or dirty.startswith("scratch:")
    if clean and (entry.get("merged") is True or pr_state in ("MERGED", "CLOSED")):
        return "safe", ""
    if entry.get("merged") is None:
        return "review", "merge state unknown (base ref unresolved)"
    return "review", "not merged into base and no merged/closed PR"


def _bucket_for(entry: dict[str, Any], owned_missing: bool = False) -> tuple[str, str]:
    """``owned_missing``: the registration's path is gone and owned (`owned_worktree_label`), so only its admin dir
    remains; unless locked or owned by an active card it is ``safe`` to prune (`_prune_registration`)."""
    if owned_missing and not entry.get("active_card") and not entry.get("locked"):
        return "safe", ""
    dirty = str(entry.get("dirty") or "")
    pr_state = str(entry.get("pr_state") or "").upper()
    return (
        _hold_bucket_for(entry, dirty, pr_state)
        or _structural_review_bucket(entry)
        or _merge_bucket(entry, dirty, pr_state)
    )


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


def _linked_worktree_admin_dir(wt_path: Path, main_path: Path) -> Optional[Path]:
    """Admin dir named by ``wt_path/.git`` if it lies under ``main_path``'s ``worktrees/``; else ``None``."""
    marker = wt_path / ".git"
    if marker.is_symlink() or not marker.is_file():
        return None
    try:
        text = marker.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    admin = Path(text[len("gitdir:"):].strip())
    if not admin.is_absolute():
        admin = (wt_path / admin)
    common = _facade._run_git_ro(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=main_path)
    if common.returncode != 0 or not common.stdout.strip():
        return None
    worktrees_root = Path(common.stdout.strip()).resolve() / "worktrees"
    try:
        admin.resolve().relative_to(worktrees_root)
    except ValueError:
        return None
    return admin


def _live_worktree_listing(main_path: Path) -> tuple[list[dict[str, Any]], Optional[str]]:
    listing = _facade._run_git_ro(["worktree", "list", "--porcelain"], cwd=main_path)
    if listing.returncode != 0:
        return [], git_err(listing, "worktree list")
    return parse_worktree_porcelain(listing.stdout), None


def _live_worktree_entry(main_path: Path, wt_path_str: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Current porcelain entry for ``wt_path_str`` (``None`` if unregistered) or an error string."""
    entries, err = _live_worktree_listing(main_path)
    if err:
        return None, err
    return next((e for e in entries if e.get("path") == wt_path_str), None), None


def _recheck_before_removal(
    wt: dict[str, Any],
    main_path: Path,
    *,
    repo_out: dict[str, Any],
    prs: dict[str, dict[str, Any]],
    db_path: Optional[Path],
    db_required: bool,
) -> tuple[Optional[tuple[str, str]], list[str], Optional[str]]:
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


def _is_lock_refusal(proc: subprocess.CompletedProcess[str]) -> bool:
    text = f"{proc.stderr or ''}\n{proc.stdout or ''}".lower()
    return "locked" in text or "lock reason" in text


def _handle_still_registered(
    wt: dict[str, Any],
    main_path: Path,
    proc: subprocess.CompletedProcess[str],
    list_err: Optional[str],
    recheck: dict[str, Any],
    *,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    errors: list[dict[str, Any]],
) -> None:
    """Git refused (or the listing failed): report why, never override it."""
    held_as, _, kanban_error = (None, [], None) if list_err else _recheck_before_removal(wt, main_path, **recheck)
    note_kanban_error(kanban_error)
    if held_as is not None:
        hold(wt, *held_as)
    else:
        errors.append({"path": wt["path"], "error": list_err or git_err(proc, "worktree remove")})


def _apply_fallback_refusal(
    wt: dict[str, Any],
    proc: subprocess.CompletedProcess[str],
    refusal: _Refusal,
    *,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    errors: list[dict[str, Any]],
) -> None:
    note_kanban_error(refusal[2])
    if refusal[0] is not None:
        hold(wt, *refusal[0])
    else:
        errors.append({"path": wt["path"], "error": f"{git_err(proc, 'worktree remove')}; {refusal[1]}"})


def _remove_deregistered_leftover(
    wt: dict[str, Any],
    wt_path: Path,
    main_path: Path,
    proc: subprocess.CompletedProcess[str],
    *,
    db_path: Optional[Path],
    db_required: bool,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    errors: list[dict[str, Any]],
) -> Optional[str]:
    refusal = _fallback_refusal(wt_path, main_path, wt["branch"], db_path, db_required)
    if refusal is not None:
        _apply_fallback_refusal(wt, proc, refusal, hold=hold, note_kanban_error=note_kanban_error, errors=errors)
        return None
    shutil.rmtree(wt_path, ignore_errors=True)
    if wt_path.exists():
        errors.append({"path": wt["path"], "error": git_err(proc, "worktree remove")})
        return None
    return "fallback rmtree"


def _handle_failed_removal(
    wt: dict[str, Any],
    wt_path: Path,
    main_path: Path,
    proc: subprocess.CompletedProcess[str],
    recheck: dict[str, Any],
    *,
    db_path: Optional[Path],
    db_required: bool,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    errors: list[dict[str, Any]],
) -> Optional[str]:
    """Handle a refused/incomplete ``git worktree remove``; return the removal method or ``None`` to skip."""
    if _is_lock_refusal(proc):
        hold(wt, "review", "worktree is locked (git refused removal)")
        return None
    sinks: dict[str, Any] = {"hold": hold, "note_kanban_error": note_kanban_error, "errors": errors}
    current, list_err = _live_worktree_entry(main_path, wt["path"])
    if list_err or current is not None:
        _handle_still_registered(wt, main_path, proc, list_err, recheck, **sinks)
        return None
    if wt_path.exists():
        return _remove_deregistered_leftover(
            wt, wt_path, main_path, proc, db_path=db_path, db_required=db_required, **sinks
        )
    return "git worktree remove"


def _prune_single_candidate(
    wt: dict[str, Any],
    main_path: Path,
    recheck: dict[str, Any],
    *,
    hold: Callable[..., None],
    note_kanban_error: Callable[[Optional[str]], None],
    removed: list[dict[str, Any]],
    errors: list[dict[str, Any]],
) -> bool:
    """Re-check and remove one ``safe`` candidate; returns whether ``git worktree remove`` was attempted."""
    wt_path = Path(wt["path"])
    held_as, dropped_scratch, kanban_error = _recheck_before_removal(wt, main_path, **recheck)
    note_kanban_error(kanban_error)
    if held_as is not None:
        hold(wt, *held_as)
        return False
    if not os.path.lexists(wt_path):  # only the admin dir is left: targeted prune, never --force
        _prune_missing_candidate(wt, main_path, hold=hold, removed=removed, errors=errors)
        return True
    proc = _facade._run_git(["worktree", "remove", "--force", str(wt_path)], cwd=main_path, timeout=120)
    method: Optional[str] = "git worktree remove"
    if proc.returncode != 0 or wt_path.exists():
        method = _handle_failed_removal(
            wt, wt_path, main_path, proc, recheck, db_path=recheck["db_path"], db_required=recheck["db_required"],
            hold=hold, note_kanban_error=note_kanban_error, errors=errors,
        )
    if method is not None:
        removed.append({
            "path": wt["path"], "branch": wt["branch"], "size_bytes": wt["size_bytes"],
            "size_human": wt["size_human"], "size_exact": wt["size_exact"], "method": method,
            "dropped_scratch": dropped_scratch,
        })
    return True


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
    touched = False
    for wt in candidates:
        if db_path is not None and db_path.exists():
            db_required = True
        recheck = dict(repo_out=repo_out, prs=prs, db_path=db_path, db_required=db_required)
        attempted = _prune_single_candidate(
            wt, main_path, recheck, hold=hold, note_kanban_error=note_kanban_error, removed=removed, errors=errors
        )
        touched = touched or attempted
    if touched:  # never a repository-wide `git worktree prune`: it also drops held (`review`) registrations
        _prune_leftover_registrations(main_path, (db_path, db_required), removed, errors)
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


def _checkout_layout_refusal(wt_path: Path, main_path: Path) -> Optional[_Refusal]:
    wt_resolved, main_resolved = wt_path.resolve(), main_path.resolve()
    if wt_resolved == main_resolved or main_resolved.is_relative_to(wt_resolved):
        return None, "refusing rmtree: path is or contains the main checkout", None
    admin = _linked_worktree_admin_dir(wt_path, main_path)
    if admin is None:
        return None, "refusing rmtree: not a linked worktree of this repository", None
    if admin.exists():
        # Admin dir (and any lock file in it) still present: git did not release this worktree.
        return None, f"refusing rmtree: worktree admin dir still exists ({admin})", None
    return None


def _nested_worktree_refusal(registered: list[dict[str, Any]], wt_path: Path) -> Optional[_Refusal]:
    for other in registered:
        if other.get("path") and _is_within(other["path"], wt_path, strict=True):
            return (("review", f"contains nested worktree {other['path']}; removal would delete it"), "", None)
    return None


def _nested_repo_refusal(wt_path: Path) -> Optional[_Refusal]:
    for root, dirs, files in os.walk(wt_path):
        if Path(root) != wt_path and (".git" in dirs or ".git" in files):
            return (("review", f"contains nested repository {root}; removal would delete it"), "", None)
    return None


def _nested_path_refusal(wt_path: Path, main_path: Path) -> Optional[_Refusal]:
    registered, list_err = _live_worktree_listing(main_path)
    if list_err:
        return None, f"refusing rmtree: {list_err}", None
    return _nested_worktree_refusal(registered, wt_path) or _nested_repo_refusal(wt_path)


def _kanban_leftover_refusal(
    wt_path: Path, branch: Optional[str], db_path: Optional[Path], db_required: bool
) -> Optional[_Refusal]:
    cards, kanban_err = _query_active_cards(db_path, required=db_required)
    if kanban_err:
        return (
            ("hold-active-card", f"active-card ownership could not be verified (fail closed): {kanban_err}"),
            "", kanban_err,
        )
    card = _match_active_card(cards, wt_path, branch)
    if card:
        return (("hold-active-card", f"active card {card.get('id')} claimed leftover directory"), "", None)
    return None


def _fallback_refusal(
    wt_path: Path, main_path: Path, branch: Optional[str], db_path: Optional[Path], db_required: bool
) -> Optional[_Refusal]:
    """Why leftover files of a git-de-registered worktree must NOT be rmtree'd, or ``None`` if allowed.

    Returns ``(hold, error_text, kanban_error)``.
    """
    return (
        _checkout_layout_refusal(wt_path, main_path)
        or _nested_path_refusal(wt_path, main_path)
        or _kanban_leftover_refusal(wt_path, branch, db_path, db_required)
    )


# --- Strip regenerable ignored entries from idle linked worktrees --------------------------------------------------

STRIP_REFUSAL = ("refusing --strip-regenerable: shutil.rmtree is not protected against symlink attacks on this "
                 "platform")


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


_STRIP_LOCKED = "locked (git worktree lock)"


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


def _lock_held(lock: Path) -> bool:
    """Whether the ``git worktree lock`` file ``lock`` exists (fail closed: one that cannot be checked counts)."""
    try:
        os.lstat(lock)
    except FileNotFoundError:
        return False
    except OSError:
        pass
    return True


def _strip_skip_reason(raw: dict[str, Any], admin: Optional[Path], registered: set[Path],
                       board: tuple[Optional[Path], bool], kanban_errors: list[str]) -> Optional[str]:
    """Why a listed worktree (its `_linked_worktree_admin_dir` ``admin``) is never stripped, else ``None``."""
    wt_path = Path(raw["path"])
    if raw.get("bare") or wt_path.is_symlink() or not wt_path.is_dir():
        return "missing, bare or not a real directory"
    if wt_path.resolve() in registered:
        return "registered checkout"
    if raw.get("prunable") or admin is None or not admin.is_dir():
        # Without its own ``.git`` file git status walks up to an enclosing (or reads a standalone) repository.
        return "not a live linked worktree of this checkout"
    if _lock_held(admin / "locked"):  # taken since the listing
        return _STRIP_LOCKED
    cards, err = _query_active_cards(board[0], required=board[1])
    if err:
        kanban_errors.extend([err] if err not in kanban_errors else [])
        return "active-card ownership could not be verified (fail closed)"
    card = _match_active_card(cards, wt_path, raw.get("branch"))
    return f"active card {card.get('id')}" if card else None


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


@contextlib.contextmanager
def _parent_dir_fd(wt_path: Path, parts: Sequence[str]) -> Iterator[int]:
    """The directory holding ``parts[-1]``, every component from ``wt_path`` down opened ``O_NOFOLLOW`` relative to
    its parent (`OSError` on a symlink, a missing component or one on another filesystem than ``wt_path``)."""
    fd = os.open(wt_path, _SUBDIR_FLAGS)
    try:
        wt_dev = os.fstat(fd).st_dev
        for name in parts[:-1]:
            child = os.open(name, _SUBDIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            _same_device(os.fstat(fd), wt_dev)
        yield fd
    finally:
        os.close(fd)


def _leaf_ident(dir_fd: int, name: str, is_dir: bool) -> tuple[int, int, int]:
    """``(st_dev, st_ino, st_size)`` of ``name`` (never followed); `OSError` unless a real directory (``is_dir``) or a
    regular file on the filesystem of ``dir_fd``."""
    st = os.lstat(name, dir_fd=dir_fd)
    if not (stat.S_ISDIR if is_dir else stat.S_ISREG)(st.st_mode):
        raise OSError(errno.EPERM, "not a real directory or regular file")
    _same_device(st, os.fstat(dir_fd).st_dev)
    return st.st_dev, st.st_ino, st.st_size


def _same_device(st: os.stat_result, dev: int) -> None:
    """`OSError` (``EXDEV``) unless ``st`` lies on the filesystem ``dev``: a strip never crosses into a mount."""
    if st.st_dev != dev:
        raise OSError(errno.EXDEV, "it crosses a filesystem mount boundary")


def _holds_bare_repo(dir_fd: int) -> bool:
    """Whether the directory ``dir_fd`` is a bare Git repository: a regular ``HEAD`` beside real ``objects/`` and
    ``refs/`` directories (none followed)."""
    try:
        return all(kind(os.lstat(entry, dir_fd=dir_fd).st_mode)
                   for entry, kind in (("HEAD", stat.S_ISREG), ("objects", stat.S_ISDIR), ("refs", stat.S_ISDIR)))
    except FileNotFoundError:
        return False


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


class _PartlyRemoved(OSError):
    """An `OSError` raised after a directory's deletion began: unlike a refusal, part of it may already be gone."""


_O_PATH = getattr(os, "O_PATH", 0)
_PIN_FLAGS = _O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC if _O_PATH else _SUBDIR_FLAGS
_NESTED_GIT = ".git"


def _pin_dir(parent_fd: int, name: str, ident: tuple[int, int], flags: int) -> int:
    """``name`` of ``parent_fd`` opened with ``flags`` (never followed) once it is the real directory ``ident``;
    `OSError` (``ESTALE``) otherwise."""
    fd = os.open(name, flags, dir_fd=parent_fd)
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or (st.st_dev, st.st_ino) != ident:
        os.close(fd)
        raise OSError(errno.ESTALE, "it changed since it was scanned")
    return fd


def _keep_mode(parent_fd: int, name: str, ident: tuple[int, int]) -> None:
    """The `_tree_at` ``prepare`` of a read-only walk."""


def _owner_rwx(parent_fd: int, name: str, ident: tuple[int, int]) -> None:
    """``chmod u+rwx`` the directory ``name`` of ``parent_fd`` once it is ``ident`` (`_pin_dir`; ``O_PATH`` where
    available, so an unreadable directory can be changed too)."""
    pin = _pin_dir(parent_fd, name, ident, _PIN_FLAGS)
    try:
        mode = stat.S_IMODE(os.fstat(pin).st_mode)
        if mode & 0o700 != 0o700:
            os.chmod(f"/proc/self/fd/{pin}" if _O_PATH else pin, mode | 0o700)
    finally:
        os.close(pin)


def _tree_at(parent_fd: int, name: str, ident: tuple[int, int],
             prepare: Callable[[int, str, tuple[int, int]], None]) -> Generator[os.stat_result, None, None]:
    """The ``lstat`` of every entry below the real directory ``name`` of ``parent_fd`` (only while it is ``ident``),
    depth-first, each directory ``prepare``d and then opened ``O_NOFOLLOW`` relative to its verified parent (one
    descriptor per depth level; a symlink is never followed). `OSError` on any entry it cannot read or verify, on
    one on another filesystem, and on a nested ``.git`` or bare repository (Git reports a repository inside an
    ignored directory as that one directory)."""
    stack: list[tuple[int, Iterator[str]]] = []

    def push(dir_fd: int, child: str, child_ident: tuple[int, int]) -> None:
        prepare(dir_fd, child, child_ident)
        stack.append(_listing(dir_fd, child, child_ident))
        if _holds_bare_repo(stack[-1][0]):
            raise OSError(errno.EEXIST, "it holds a nested bare Git repository")

    try:
        push(parent_fd, name, ident)
        while stack:
            fd, names = stack[-1]
            child = next(names, None)
            if child is None:
                os.close(stack.pop()[0])
                continue
            if child == _NESTED_GIT:
                raise OSError(errno.EEXIST, "it holds a nested .git repository")
            st = os.lstat(child, dir_fd=fd)
            _same_device(st, ident[0])
            yield st
            if stat.S_ISDIR(st.st_mode):
                push(fd, child, (st.st_dev, st.st_ino))
    finally:
        for fd, _ in stack:
            os.close(fd)


def _inspected_size(parent_fd: int, name: str, ident: tuple[int, int]) -> int:
    """Exact logical bytes below the verified directory ``name`` of ``parent_fd`` (an inode with several links
    counts once), read entirely through `_tree_at`: `OSError` when any of it cannot be read or it holds a nested
    ``.git``, so such an entry is never stripped."""
    total, seen = 0, set()
    with contextlib.closing(_tree_at(parent_fd, name, ident, _keep_mode)) as entries:
        for st in entries:
            if stat.S_ISDIR(st.st_mode) or (st.st_nlink > 1 and (st.st_dev, st.st_ino) in seen):
                continue
            seen.add((st.st_dev, st.st_ino))
            total += st.st_size
    return total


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


def _listing(parent_fd: int, name: str, ident: tuple[int, int]) -> tuple[int, Iterator[str]]:
    """The `_pin_dir` descriptor of ``name`` (``ident``) and its entry names; nothing left open on `OSError`."""
    fd = _pin_dir(parent_fd, name, ident, _SUBDIR_FLAGS)
    try:
        return fd, iter(os.listdir(fd))
    except OSError:
        os.close(fd)
        raise


def _remove_tree(parent_fd: int, name: str, ident: tuple[int, int], listed: tuple[int, Iterator[str]]) -> None:
    """Delete the directory ``name`` of ``parent_fd`` (``ident``, its `_listing` ``listed``, closed here), all of it
    already made writable. Every entry is unlinked relative to a descriptor pinned to its verified directory, never
    by re-resolving a path, and each directory is re-checked right before its own ``rmdir``: one swapped in meanwhile
    is refused (``ESTALE``) and never touched."""
    stack = [(parent_fd, name, ident, *listed)]
    try:
        while stack:
            up, own, own_ident, fd, names = stack[-1]
            child = next(names, None)
            if child is None:
                os.close(stack.pop()[3])
                if _leaf_ident(up, own, True)[:2] != own_ident:
                    raise OSError(errno.ESTALE, "it changed since it was scanned")
                os.rmdir(own, dir_fd=up)
                continue
            st = os.lstat(child, dir_fd=fd)
            _same_device(st, ident[0])
            if stat.S_ISDIR(st.st_mode):
                stack.append((fd, child, (st.st_dev, st.st_ino), *_listing(fd, child, (st.st_dev, st.st_ino))))
            else:
                os.unlink(child, dir_fd=fd)
    finally:
        for entry in stack:
            os.close(entry[3])


# --- Local-forge landing: release the landed branch's managed Build worktree, then delete the branch ---------------

_MANAGED_WORKTREE_RE = re.compile(r"\At_[0-9a-f]+\Z")
_STATUS_FAILED = "could not be inspected (git status failed)"
_CHECKOUT_BATCH = 256  # raw-vs-blob mismatches re-checked per `git checkout-index` run
_READ_CHUNK = 64 * 1024  # tracked files are hashed and compared in bounded chunks, never read whole


def _release_hold_reason(
    holder: Mapping[str, Any], managed_root: Path, sha: str, owners: Optional[Mapping[str, str]],
) -> Optional[str]:
    real = holder.get("real")
    if not real or Path(real).parent != managed_root or not _MANAGED_WORKTREE_RE.fullmatch(Path(real).name):
        return "is not a managed .worktrees/<task> worktree"
    if holder.get("locked"):
        return "is locked"
    if str(holder.get("head_sha") or "").lower() != sha.lower():
        return f"is not at {sha[:12]}"
    if holder.get("state") not in ("clean", "ignored"):
        return str(holder.get("detail") or _STATUS_FAILED)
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


def _release_nested_repo_refusal(wt_path: Path) -> Optional[_Refusal]:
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


def _hides_index_entries(path: Path) -> bool:
    """Whether any index entry is not a plain cached (``H``) one, e.g. assume-unchanged (lowercase tag) or
    skip-worktree (``S``), or the index cannot be listed: `git status` and `git worktree remove` skip edits to
    such files."""
    proc = _facade._run_git_ro(["ls-files", "-v", "-z"], cwd=path)
    return proc.returncode != 0 or any(not e.startswith("H ") for e in proc.stdout.split("\0") if e)


def _open_tracked(path: Path, mode: str) -> Optional[BinaryIO]:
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


def _smudged(path: Path, names: Sequence[str]) -> Optional[set[str]]:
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


def _staged_entries(path: Path) -> Optional[tuple[str, list[tuple[str, str, str, str]]]]:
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


def _held_ignored(ignored: Sequence[str], is_real_chain: Callable[[str], bool], dirs: Sequence[str]) -> list[str]:
    """Pure: the ``ignored`` entries (already outside the built-in regenerable list) NOT under a manifest
    ``regenerable_dirs`` path (`pruned_path_filter`) that passes ``is_real_chain``."""
    pruned = pruned_path_filter((), dirs)
    return [rel for rel in ignored if not (pruned(rel) and is_real_chain(rel))]


def _status_hold(path: Path, tracked: list[str], untracked: list[str], nested: list[str]) -> Optional[str]:
    if tracked:
        return f"has {len(tracked)} uncommitted tracked change(s), e.g. {tracked[0]}"
    if untracked:
        return f"has {len(untracked)} untracked file(s), e.g. {untracked[0]}"
    return f"contains nested repository {path / nested[0]}" if nested else None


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
    db_path = _resolve_kanban_db(kanban_db_path)
    return db_path, bool(kanban_db_path) or db_path is None or os.path.lexists(db_path)


def _release_owners(
    holders: list[dict[str, Any]], branch: str, board: tuple[Optional[Path], bool],
) -> Optional[dict[str, str]]:
    """``{holder path: active card id}``, or ``None`` when a Kanban board that should exist cannot be read."""
    db_path, required = board
    cards, err = _query_active_cards(db_path, required=required)
    if err:
        return None
    owners: dict[str, str] = {}
    for holder in holders:
        card = _match_active_card(cards, Path(holder["path"]), branch)
        if card:
            owners[holder["path"]] = str(card.get("id"))
    return owners


def _live_release_reason(
    checkout: Path, path: str, branch: str, sha: str, root: Path, board: tuple[Optional[Path], bool],
    trigger: Trigger = "land", facts: Optional[Mapping[str, Any]] = None,
) -> tuple[Optional[str], str, Optional[str]]:
    """``(hold reason, action, state detail)`` of ``path`` re-judged right before releasing it, from a fresh porcelain
    entry (HEAD, lock, branch), fresh cleanliness and fresh Kanban ownership; nothing from the first scan is reused.
    A worktree that is no longer listed or no longer holds ``branch`` has no verified HEAD, so it holds as not at
    ``sha``."""
    current, err = _live_worktree_entry(checkout, path)
    if err:
        return f"could not be re-listed: {err}", "remove", None
    live = current if current and current.get("branch") == branch and not current.get("bare") else {"path": path}
    holder = {**_release_holder(live, sha, checkout), **(facts or {})}
    ((_, reason, action),) = release_decision([holder], root, sha, _release_owners([holder], branch, board), trigger)
    return reason or _moved_during_scan(checkout, path, branch, sha), action, holder["detail"]


def _moved_during_scan(checkout: Path, path: str, branch: str, sha: str) -> Optional[str]:
    """HEAD, branch and lock re-read after the slow cleanliness scan, right before the removal. ``git worktree
    remove`` takes no expected HEAD, so a commit landing between this read and the removal is the residual window."""
    current, err = _live_worktree_entry(checkout, path)
    if err:
        return f"could not be re-listed: {err}"
    if not current or current.get("branch") != branch or current.get("bare") \
            or str(current.get("head_sha") or "").lower() != sha.lower():
        return f"is not at {sha[:12]}"
    return "is locked" if current.get("locked") else None


def _release_base_refusal(checkout: Path, branch: str, base_branch: str, landed: str) -> Optional[str]:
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
    kept = f"branch {branch!r} was kept"  # repr: an invalid name is echoed escaped
    notes: list[str] = []
    try:  # fail closed before any git call
        validate_full_sha(sha, "sha")
        landed = validate_full_sha(landed_sha, "landed_sha") if landed_sha is not None else sha
        validate_change_id(branch, forge="local", field="branch")
        base = str(validate_change_id(base_branch, forge="local", field="base_branch"))
    except ValueError as exc:
        return f"{kept}: {exc}", notes
    try:
        return _release_local_branch(entry, branch, sha, (base, landed), kanban_db_path, kept, notes), notes
    except FORGE_ERRORS as exc:  # the landing already happened: report, never lose its trail row
        return f"{kept}: {exc}", notes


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


def _release_worktree(checkout: Path, path: str, branch: str, sha: str, action: str) -> Optional[str]:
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
    return None if closed.ok else f"{kept}: {closed.error}"


# --- Implicit housekeeping: owned worktrees, dead registrations and finished worker branches ------------------------
# One fail-closed engine for every lifecycle `Trigger`: the pure core (`owned_worktree_label`,
# `is_factonio_worker_branch`, `release_decision`, `metadata_prune_decision`) decides; the shell below only gathers
# live git / Kanban facts and runs `git worktree remove` (never `--force`), a compare-and-swap HEAD detach or a
# compare-and-delete `update-ref -d`. It never runs a repository-wide `git worktree prune`.

_TEXT_MAX = 200
_GITDIR_MAX = 4096
_WORKER_BRANCH_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]*/(?:t_[0-9a-f]+|retry-|stack-).*\Z")
_BRANCH_GONE = "branch is already gone"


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
            if _MANAGED_WORKTREE_RE.fullmatch(rel[0]) and Path(os.path.realpath(path)) == real_root.joinpath(*rel):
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


def _workspace_roots(board: Optional[str] = None) -> tuple[Path, ...]:
    root = kanban_workspaces_root(board)
    return (root,) if root is not None else ()


class _Scope(NamedTuple):
    root: Path  # the resolved main worktree; every git command runs there
    workspaces: tuple[Path, ...]
    board: tuple[Optional[Path], bool]


class _Job(NamedTuple):
    branch: str
    sha: str
    trigger: Trigger
    facts: Mapping[str, Any]  # `pushed` (card_exit) / `merged` (archive) holder facts
    delete_branch: bool
    protected: frozenset[str]


def _main_checkout(path: Path) -> Path:
    listing, err = _live_worktree_listing(path)
    if err or not listing:
        raise OSError(err or "git worktree list returned no worktrees")
    return Path(str(listing[0]["path"])).resolve()


def _housekeep_scope(checkout: Path, kanban_db_path: Optional[str | Path], board: Optional[str]) -> _Scope:
    db = kanban_db_path or (resolve_kanban_db_path(board) if board else None)
    return _Scope(_main_checkout(checkout), _workspace_roots(board), _release_board(db))


def _scrub(scope: Optional[_Scope], text: Any) -> str:
    """``text`` with the checkout and workspace roots folded into path-free labels, bounded to 200 chars."""
    out = str(text)
    if scope is not None:
        bases = [(scope.root / ".worktrees", ".worktrees"), *((w, "kanban-workspaces") for w in scope.workspaces),
                 (scope.root, "<checkout>")]
        for base, label in bases:
            for form in sorted({str(base), os.path.realpath(base)}, key=len, reverse=True):
                out = out.replace(form, label)
    return _bounded(out)


def _held(out: WorktreeCleanup, scope: Optional[_Scope], worktree: Optional[str], branch: Optional[str],
          reason: Any) -> None:
    out["held"].append({"worktree": worktree, "branch": branch, "reason": _scrub(scope, reason)})


def _error(out: WorktreeCleanup, scope: Optional[_Scope], worktree: Optional[str], branch: Optional[str],
           error: Any) -> None:
    text = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else error
    out["errors"].append({"worktree": worktree, "branch": branch, "error": _scrub(scope, text)})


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
    real_dir = _is_real_dir(admin)
    gitdir = _read_nofollow(admin / "gitdir") if real_dir else None
    worktree = _gitdir_worktree(gitdir)
    return {"name": name, "real_dir": real_dir, "locked": os.path.lexists(admin / "locked"), "gitdir": gitdir,
            "worktree": worktree, "target_exists": os.path.lexists(worktree) if worktree else True}


def _admin_entries(main: Path) -> list[dict[str, Any]]:
    """Every ``<common dir>/worktrees/<name>`` registration of ``main``'s repository (`_admin_entry`)."""
    common = _facade._run_git_ro(["rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=main)
    if common.returncode != 0 or not common.stdout.strip():
        raise OSError(f"cannot resolve the git common dir: {git_err(common, 'rev-parse')}")
    admin_root = Path(common.stdout.strip()) / "worktrees"
    if not _is_real_dir(admin_root):
        return []
    return [_admin_entry(admin_root, name) for name in sorted(os.listdir(admin_root))]


def _registration_owners(paths: Sequence[str], board: tuple[Optional[Path], bool]) -> Optional[dict[str, str]]:
    """``{path: active card id}`` (fail closed: ``None`` when a board that should exist cannot be read)."""
    cards, err = _query_active_cards(board[0], required=board[1])
    if err:
        return None
    return {p: str(card.get("id")) for p in paths if (card := _match_active_card(cards, Path(p), None))}


def _prune_registration(main: Path, admin: Mapping[str, Any]) -> Optional[str]:
    """``git worktree remove <recorded path>`` (never ``--force``: git still refuses a locked registration) right
    after re-checking that the path is absent; why the registration was not pruned, else ``None``."""
    worktree = str(admin["worktree"])
    if os.path.lexists(worktree):
        return "worktree path reappeared before pruning"
    proc = _facade._run_git(["worktree", "remove", worktree], cwd=main, timeout=120)
    return None if proc.returncode == 0 else f"could not be pruned: {git_err(proc, 'worktree remove')}"


def _prune_owned(scope: _Scope, out: WorktreeCleanup) -> list[str]:
    """Prune every dead owned registration that passes `metadata_prune_decision`; the pruned recorded paths."""
    roots = (scope.root, scope.workspaces)
    candidates = [a for a in _admin_entries(scope.root)
                  if a["worktree"] and a["target_exists"] is False and owned_worktree_label(a["worktree"], *roots)]
    owners = _registration_owners([a["worktree"] for a in candidates], scope.board) if candidates else {}
    pruned: list[str] = []
    for admin in candidates:
        label = owned_worktree_label(admin["worktree"], *roots)
        reason = metadata_prune_decision(admin, roots, owners)
        problem = None if reason else _prune_registration(scope.root, admin)
        if reason:
            _held(out, scope, label, None, reason)
        elif problem:
            _error(out, scope, label, None, problem)
        else:
            out["pruned_metadata"].append({"worktree": label, "admin": _bounded(admin["name"])})
            pruned.append(admin["worktree"])
    return pruned


def prune_owned_worktree_metadata(
    checkout: str | Path, *, board: Optional[str] = None, kanban_db_path: Optional[str | Path] = None,
    out: WorktreeCleanup,
) -> WorktreeCleanup:
    """Prune ``checkout``'s dead owned registrations into ``out`` (`metadata_prune_decision`), one targeted
    ``git worktree remove <missing path>`` each, never a repository-wide prune. Never raises: failures land in
    ``out["errors"]``."""
    try:
        _prune_owned(_housekeep_scope(Path(checkout), kanban_db_path, board), out)
    except Exception as exc:  # housekeeping never breaks its caller
        _error(out, None, None, None, exc)
    return out


def _metadata_removed(path: str, branch: Optional[str]) -> dict[str, Any]:
    return {"path": path, "branch": branch, "size_bytes": 0, "size_human": human_size(0), "size_exact": True,
            "method": "metadata prune", "dropped_scratch": []}


def _prune_missing_candidate(
    wt: dict[str, Any], main_path: Path, *, hold: Callable[..., None], removed: list[dict[str, Any]],
    errors: list[dict[str, Any]],
) -> None:
    """`--prune-safe` of a re-checked ``safe`` missing owned registration through the targeted pruner."""
    try:
        admin = next((a for a in _admin_entries(main_path) if a["worktree"] == wt["path"]), None)
        reason = "no admin dir records this path" if admin is None else \
            metadata_prune_decision(admin, (main_path, _workspace_roots()), {})
        problem = None if reason or admin is None else _prune_registration(main_path, admin)
    except OSError as exc:
        reason, problem = None, str(exc)
    if reason:
        hold(wt, "review", reason)
    elif problem:
        errors.append({"path": wt["path"], "error": problem})
    else:
        removed.append(_metadata_removed(wt["path"], wt["branch"]))


def _prune_leftover_registrations(
    main_path: Path, board: tuple[Optional[Path], bool], removed: list[dict[str, Any]], errors: list[dict[str, Any]],
) -> None:
    """`--prune-safe`'s closing step: the targeted pruner over the remaining dead owned registrations (each pruned
    one is reported in ``removed``), instead of a repository-wide `git worktree prune`."""
    out = empty_cleanup()
    try:
        paths = _prune_owned(_Scope(_main_checkout(main_path), _workspace_roots(), board), out)
    except Exception as exc:  # report, never lose the removals already made
        errors.append({"path": str(main_path), "error": _bounded(f"{type(exc).__name__}: {exc}")})
        return
    removed.extend(_metadata_removed(p, None) for p in paths)
    errors.extend({"path": e["worktree"], "error": e["error"]} for e in out["errors"])


def _sha_pushed(root: Path, sha: str) -> bool:
    """Whether a local ``refs/remotes/origin/*`` ref contains ``sha`` (no fetch: card-exit hooks stay offline)."""
    proc = _facade._run_git_ro(["for-each-ref", "--count=1", "--contains", sha, "--format=%(refname)",
                                "refs/remotes/origin/"], cwd=root)
    return proc.returncode == 0 and bool(proc.stdout.strip())


def _kept_ignored(action: str, delete_branch: bool) -> Optional[str]:
    return "holds ignored data outside regenerable paths; kept with its branch" \
        if action == "detach" and not delete_branch else None


def _release_one(scope: _Scope, job: _Job, path: str, reason: Optional[str], out: WorktreeCleanup) -> None:
    """Release one holder of ``job.branch`` unless ``reason`` (or its live re-judgment) holds it."""
    label = owned_worktree_label(path, scope.root, scope.workspaces)
    action, detail = "remove", None
    problem: Optional[str | Exception] = None
    try:
        if reason is None:
            reason, action, detail = _live_release_reason(scope.root, path, job.branch, job.sha, scope.root,
                                                          scope.board, job.trigger, job.facts)
            reason = reason or _kept_ignored(action, job.delete_branch)
        problem = None if reason else _release_worktree(scope.root, path, job.branch, job.sha, action)
    except Exception as exc:  # one worktree's failure never stops the others
        reason, problem = None, exc
    if reason:
        _held(out, scope, label, job.branch, reason)
    elif problem:
        _error(out, scope, label, job.branch, problem)
    elif action == "detach":
        out["detached"].append({"worktree": label, "branch": job.branch, "sha": job.sha,
                                "reason": _scrub(scope, detail)})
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


def _branch_live_reason(scope: _Scope, job: _Job) -> Optional[str]:
    """Why ``job.branch`` must stay, from a live re-list and Kanban re-read; `_BRANCH_GONE` when it is already gone."""
    listing, err = _live_worktree_listing(scope.root)
    if err:
        return f"could not be re-listed: {err}"
    if any(e.get("branch") == job.branch for e in listing):
        return "is still checked out in a worktree"
    cards, kanban_err = _query_active_cards(scope.board[0], required=scope.board[1])
    card = next((c for c in cards if str(c.get("branch_name") or "") == job.branch), None)
    if kanban_err or card:
        return f"is the branch of active card {card.get('id')}" if card else \
            "ownership could not be verified (Kanban unreadable)"
    ref = _facade._run_git_ro(["rev-parse", "--verify", "-q", f"refs/heads/{job.branch}"], cwd=scope.root)
    if ref.returncode != 0:
        return _BRANCH_GONE
    return None if ref.stdout.strip().lower() == job.sha.lower() else f"moved off {job.sha[:12]}"


def _delete_worker_branch(scope: _Scope, job: _Job, out: WorktreeCleanup) -> None:
    """Compare-and-delete ``refs/heads/<branch>`` at exactly ``job.sha`` once nothing holds it."""
    reason = _branch_block(job) or _branch_live_reason(scope, job)
    if reason == _BRANCH_GONE:
        return
    if reason:
        _held(out, scope, None, job.branch, reason)
        return
    proc = _facade._run_git(["update-ref", "-m", f"factonio: housekeeping ({job.trigger})", "-d",
                             f"refs/heads/{job.branch}", job.sha], cwd=scope.root, timeout=120)
    if proc.returncode != 0:
        _error(out, scope, None, job.branch, f"could not be deleted: {git_err(proc, 'update-ref')}")
    else:
        out["branches_deleted"].append({"branch": job.branch, "sha": job.sha})


def _housekeep(scope: _Scope, job: _Job, out: WorktreeCleanup) -> None:
    """Release every worktree holding ``job.branch`` that passes `release_decision` for ``job.trigger`` (each one
    re-judged live first), then (``delete_branch``) compare-and-delete the branch."""
    validate_full_sha(job.sha, "sha")
    validate_change_id(job.branch, forge="local", field="branch")
    listing, err = _live_worktree_listing(scope.root)
    if err:
        raise OSError(err)
    holders = [{**_release_holder(e, job.sha, scope.root), **job.facts}
               for e in listing if e.get("branch") == job.branch and not e.get("bare")]
    owners = _release_owners(holders, job.branch, scope.board) if holders else {}
    for path, reason, action in release_decision(holders, scope.root, job.sha, owners, job.trigger):
        _release_one(scope, job, path, reason or _kept_ignored(action, job.delete_branch), out)
    if job.delete_branch:
        _delete_worker_branch(scope, job, out)


def _housekeep_checkout(entry_or_checkout: Mapping[str, Any] | str | Path) -> Path:
    if isinstance(entry_or_checkout, Mapping):
        checkout = entry_checkout(entry_or_checkout)
        if checkout is None:
            raise OSError("the repository checkout is missing")
        return checkout
    return Path(entry_or_checkout)


def _protected_branches(entry_or_checkout: Any, *extra: Optional[str]) -> frozenset[str]:
    default = entry_or_checkout.get("default_branch") if isinstance(entry_or_checkout, Mapping) else None
    return frozenset(str(b) for b in (default, *extra) if b)


def housekeep_branch(
    entry_or_checkout: Mapping[str, Any] | str | Path, branch: str, sha: str, *, trigger: Trigger,
    delete_branch: bool, kanban_db_path: Optional[str | Path] = None, board: Optional[str] = None,
    merged: Optional[bool] = None,
) -> WorktreeCleanup:
    """Implicit housekeeping of ``branch`` at exactly ``sha`` after ``trigger`` succeeded: owned worktrees holding it
    are removed (clean) or detached (ignored data, only when the branch is deleted) per `release_decision`; with
    ``delete_branch`` a Factonio worker branch (`is_factonio_worker_branch`, never the default branch) no worktree
    or active card holds is compare-and-deleted at ``sha``; dead owned registrations are pruned. ``merged`` is the
    ``archive`` trigger's merge fact. Never raises: every failure lands in ``errors``; re-running is a no-op."""
    out = empty_cleanup()
    scope: Optional[_Scope] = None
    try:
        if trigger not in TRIGGERS:
            raise ValueError(f"unknown housekeeping trigger {trigger!r}")
        scope = _housekeep_scope(_housekeep_checkout(entry_or_checkout), kanban_db_path, board)
        facts: dict[str, Any] = {"pushed": _sha_pushed(scope.root, sha)} if trigger == "card_exit" else \
            {"merged": merged}
        _housekeep(scope, _Job(branch, sha, trigger, facts, delete_branch, _protected_branches(entry_or_checkout)), out)
        _prune_owned(scope, out)
    except Exception as exc:  # housekeeping never breaks the primary operation
        _error(out, scope, None, None, exc)
    return out


def housekeep_card_exit(
    task_row: Mapping[str, Any], *, board: Optional[str] = None, kanban_db_path: Optional[str | Path] = None,
) -> WorktreeCleanup:
    """Card exit of a ``done`` / ``archived`` card: its ``<checkout>/.worktrees/t_<hex>`` workspace is removed when
    clean and its exact HEAD is on an origin remote ref (the local branch is kept), then the checkout's dead owned
    registrations are pruned. Any other workspace is never touched. Never raises."""
    out = empty_cleanup()
    scope: Optional[_Scope] = None
    try:
        ws = task_row.get("workspace_path")
        if task_row.get("status") not in ("done", "archived") or not isinstance(ws, str) or not _is_real_dir(Path(ws)):
            return out
        scope = _housekeep_scope(Path(ws), kanban_db_path, board)
        label = owned_worktree_label(ws, scope.root, ())
        if label is None:
            return out
        _card_exit_workspace(scope, Path(ws).resolve(), label, out)
        _prune_owned(scope, out)
    except Exception as exc:  # a card-exit hook never breaks a Kanban transition
        _error(out, scope, None, None, exc)
    return out


def _card_exit_workspace(scope: _Scope, real: Path, label: str, out: WorktreeCleanup) -> None:
    listing, err = _live_worktree_listing(scope.root)
    if err:
        raise OSError(err)
    entry = next((e for e in listing[1:] if Path(str(e["path"])).resolve() == real), None)
    if entry is None or not entry.get("branch") or entry.get("bare"):
        _held(out, scope, label, None, "is not a registered worktree on a branch")
        return
    sha = str(entry.get("head_sha") or "")
    _housekeep(scope, _Job(str(entry["branch"]), sha, "card_exit", {"pushed": _sha_pushed(scope.root, sha)}, False,
                           frozenset()), out)


def sweep_archived_cards(
    entry: Mapping[str, Any], cards: Sequence[Mapping[str, Any]], *, base_ref: Optional[str] = None,
    kanban_db_path: Optional[str | Path] = None, board: Optional[str] = None,
) -> WorktreeCleanup:
    """After `archive_workstream`: for each ``archived`` card in ``cards`` (rows with ``status``,
    ``workspace_path``, ``branch_name``), release its live workspace worktree and compare-and-delete its Factonio
    worker branch only when its HEAD is an ancestor of the resolved base ref or its branch's Change is ``MERGED`` /
    ``CLOSED`` (else ``held``); then prune dead owned registrations. Never raises."""
    out = empty_cleanup()
    scope: Optional[_Scope] = None
    try:
        scope = _housekeep_scope(_housekeep_checkout(entry), kanban_db_path, board)
        default = str(entry.get("default_branch") or "main")
        _sweep(scope, entry, cards, (_resolve_base_ref(scope.root, default, base_ref),
                                     _protected_branches(entry, base_ref)), out)
        _prune_owned(scope, out)
    except Exception as exc:  # archiving already happened: report only
        _error(out, scope, None, None, exc)
    return out


def _sweep(scope: _Scope, entry: Mapping[str, Any], cards: Sequence[Mapping[str, Any]],
           base: tuple[Optional[str], frozenset[str]], out: WorktreeCleanup) -> None:
    listing, err = _live_worktree_listing(scope.root)
    if err:
        raise OSError(err)
    by_path = {Path(str(e["path"])).resolve(): e for e in listing[1:] if e.get("branch") and not e.get("bare")}
    prs: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for card in cards:
        try:
            target = _archived_target(scope, card, by_path)
            if target is None or target[0] in seen:
                continue
            seen.add(target[0])
            merged = _landed(scope, entry, target, base[0], prs)
            _housekeep(scope, _Job(*target, "archive", {"merged": merged}, True, base[1]), out)
        except Exception as exc:  # one card's failure never stops the sweep
            _error(out, scope, None, None, exc)


def _archived_target(scope: _Scope, card: Mapping[str, Any], by_path: Mapping[Path, Mapping[str, Any]],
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
    validate_change_id(branch, forge="local", field="branch_name")
    ref = _facade._run_git_ro(["rev-parse", "--verify", "-q", f"refs/heads/{branch}"], cwd=scope.root)
    return (branch, ref.stdout.strip()) if ref.returncode == 0 else None


def _landed(scope: _Scope, entry: Mapping[str, Any], target: tuple[str, str], base: Optional[str],
            prs: dict[str, dict[str, Any]]) -> bool:
    """Whether ``target``'s sha is in ``base`` or its branch's Change is ``MERGED`` / ``CLOSED`` (looked up once)."""
    if base and _facade._run_git_ro(["merge-base", "--is-ancestor", target[1], base], cwd=scope.root).returncode == 0:
        return True
    if "by_branch" not in prs:
        prs["by_branch"] = _list_prs_by_branch(entry.get("repo"))[0]
    state = str((prs["by_branch"].get(target[0]) or {}).get("state") or "").upper()
    return state in ("MERGED", "CLOSED")
