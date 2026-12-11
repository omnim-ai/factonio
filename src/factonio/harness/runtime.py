"""Harness runtime primitives: read-only git, filesystem walks, discovery, hook execution and tree snapshots.

Patchable seams (`_git_ro`, `_run_command`, `_run_doctor`, `_MAX_LIVE_SCAN`, `run_git`, `shutil`, `subprocess`, ...)
are read from the `harness` package facade at call time (`facade()`), so `mock.patch("factonio.harness.<name>")`
reaches every module of the package.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Callable, Collection, Iterator, Mapping, NamedTuple, Optional, Sequence

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11: TOML manifests are skipped
    tomllib = None  # type: ignore[assignment]

from ..foundation.git_cli import (
    GIT_LOCATION_ENV_VARS,
    SUBPROCESS_ENV_ALLOWLIST as SUBPROCESS_ENV_ALLOWLIST,
    clean_git_env,
    minimal_subprocess_env as minimal_subprocess_env,
    run_git as run_git,
    run_git_ro,
    run_process_captured,
)
from .profiles import detect_stack_profiles, merge_stack_pack_metadata, stack_packs
from ..foundation.ports import QUARANTINED_TESTS_ENV, EnvRunnerConfig, EnvRunnerError, EnvSession
from ..foundation.registries import (
    ENV_RUNNER_REGISTRY, manifest_cache_env_opt_outs, pack_dep_trees, validate_runtime_config,
)
from ..config.config import PLUGIN_ID, get_root_hermes_home_path, registered_repo_for_path
from ..foundation.validators import effective_opt_ins
from .approval import (
    HarnessApprovalError,
    dep_cache_identity,
    enforce_harness_approval,
    find_worktree_owner,
    require_harness_approved,
    resolve_approval_key,
)
from .markdown import effective_hooks_and_phases, split_sections
from .reports import active_quarantined_tests, check_preexisting_report, gate_report, report_config
from .schema import (
    DEFAULT_HOOK_TIMEOUT,
    DEFAULT_SETUP_TIMEOUT,
    HARNESS_DIR_NAME,
    HARNESS_JSON_NAME,
    HOOK_KINDS,
    INVARIANT_SKIP_DIRS,
    MAX_DEPTH,
    MAX_FILE_BYTES,
    MAX_OUTPUT_CHARS,
    MAX_SCAN_FILES,
    REQUIRED_SECTIONS,
    SKIP_DIRS,
    SUPPORTED_HARNESS_SCHEMA_VERSIONS,
    CONTAINER_CACHE_PREFIX,
    VERIFY_MD_NAME,
    cache_env_subpaths,
    glob_matches,
    hook_report_version_errors,
    is_v3_plus_manifest as is_v3_plus_manifest,
    is_str_list,
    normalize_setup_receipt,
    normalize_setup_steps,
    pruned_path_filter,
    schema_deprecation_error,
    str_list,
    validate_hooks,
    resolve_container_cache_env as resolve_container_cache_env,
    resolve_dead_globs,
    validate_manifest,
    validate_ref,
    validate_sensitivity_probes,
    validate_setup_timeout,
    sanitize_mutation_paths,
    setup_command_errors,
    version_key_errors,
)

logger = logging.getLogger(__name__)


def facade() -> ModuleType:
    """The `harness` package module, where every patchable seam is looked up at call time."""
    return sys.modules[__name__.rpartition(".")[0]]


GITHUB_REMOTE_RE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?\Z")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def location_free_env() -> Optional[dict[str, str]]:
    """`git_cli.clean_git_env()` when any inherited `GIT_LOCATION_ENV_VARS` entry could redirect a git command away
    from its ``cwd``, else ``None`` (inherit unchanged)."""
    return clean_git_env() if GIT_LOCATION_ENV_VARS.intersection(os.environ) else None


def git_ro_default(repo_path: Path, args: list[str], *, timeout: int = 30, text: bool = True,
                   input_bytes: Optional[bytes] = None) -> subprocess.CompletedProcess[Any]:
    """Read-only git probe: never refreshes/rewrites the index or takes optional locks; never raises. ``text=False``
    returns raw ``bytes``. Text mode decodes those bytes itself (UTF-8, ``surrogateescape``, so a path round-trips
    through `os.fsencode`) instead of subprocess's universal newlines, which would turn a filename's ``\\r`` or
    ``\\r\\n`` in a ``-z`` listing into ``\\n`` and collapse distinct paths. Inherited `GIT_LOCATION_ENV_VARS`
    (a caller's Git hook environment) are stripped, so the probe always reads ``repo_path``."""
    proc = run_git_ro(args, cwd=repo_path, input_text=input_bytes, timeout=timeout, text=False, capture_errors=True,
                      env=location_free_env())
    if not text:
        return proc
    return facade().subprocess.CompletedProcess(proc.args, proc.returncode,
                                                proc.stdout.decode("utf-8", "surrogateescape"),
                                                proc.stderr.decode("utf-8", "replace"))


def is_git_repo_path(repo_path: Path) -> bool:
    proc = run_git_ro(["rev-parse", "--is-inside-work-tree"], cwd=repo_path, capture_errors=True, env=location_free_env())
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def head_commit(repo_path: Path) -> Optional[str]:
    proc = facade()._git_ro(repo_path, ["rev-parse", "--verify", "-q", "HEAD^{commit}"])
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else None


def resolve_commit(repo_path: Path, ref: str) -> Optional[str]:
    proc = facade()._git_ro(repo_path, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"])
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else None


def read_text(path: Path, limit: int = MAX_FILE_BYTES) -> str:
    try:
        with path.open("rb") as fh:
            data = fh.read(limit)
    except OSError:
        return ""
    return data.decode("utf-8", errors="replace")


def tail(text: Optional[str], limit: int = MAX_OUTPUT_CHARS) -> str:
    text = text or ""
    return text if len(text) <= limit else "..." + text[-limit:]


def harness_paths(repo_path: Path) -> tuple[Path, Path, Path]:
    hdir = repo_path / HARNESS_DIR_NAME
    return hdir, hdir / VERIFY_MD_NAME, hdir / HARNESS_JSON_NAME


def origin_full_repo(repo_path: Path) -> Optional[str]:
    proc = facade()._git_ro(repo_path, ["remote", "get-url", "origin"])
    m = GITHUB_REMOTE_RE.search(proc.stdout.strip()) if proc.returncode == 0 else None
    return f"{m.group(1)}/{m.group(2)}" if m else None


def resolve_repo(repo_spec: Any) -> dict[str, Any]:
    """Resolve a registered repo (slug / owner/repo) or a local directory path."""
    spec = str(repo_spec or "").strip()
    if not spec:
        raise ValueError("repo is required (registered slug, 'owner/repo', or a local path)")
    try:
        from ..config.config import get_repo

        entry = get_repo(spec)
    except Exception:
        entry = None
    if entry and entry.get("path"):
        path = Path(str(entry["path"])).expanduser()
        if not path.is_dir():
            raise ValueError(f"Registered repo {spec!r} has no local checkout at {path}")
        return {"path": path.resolve(), "repo": str(entry.get("repo") or spec), "slug": str(entry.get("slug") or "")}
    path = Path(spec).expanduser()
    if path.is_dir():
        path = path.resolve()
        return {"path": path, "repo": origin_full_repo(path) or path.name, "slug": ""}
    raise ValueError(
        f"Repository {spec!r} is neither registered with Factonio nor an existing local directory."
    )


def registered_opt_ins(root: Path) -> dict[str, str]:
    """The `effective_opt_ins` of the Repository registered at exactly ``root`` (`registered_repo_for_path`); both
    ``off`` when none is."""
    return effective_opt_ins(registered_repo_for_path(root))


def walk_files(
    repo_path: Path, skip_dirs: frozenset[str] = SKIP_DIRS, *, regenerable_dirs: Sequence[str] = (),
) -> tuple[list[str], bool]:
    """Bounded walk (`MAX_SCAN_FILES` / `MAX_DEPTH`) returning POSIX relative paths, pruning vendored / cache dirs
    and ``regenerable_dirs`` (`pruned_path_filter`)."""
    files: list[str] = []
    truncated = False
    pruned = pruned_path_filter(skip_dirs, regenerable_dirs)
    root_depth = len(repo_path.parts)
    for dirpath, dirnames, filenames in os.walk(repo_path):
        here = Path(dirpath)
        depth = len(here.parts) - root_depth
        prefix = "" if depth == 0 else here.relative_to(repo_path).as_posix() + "/"
        eligible = sorted(d for d in dirnames if not pruned(f"{prefix}{d}/") and not d.endswith(".egg-info"))
        if depth >= MAX_DEPTH:
            truncated = truncated or bool(eligible)
            eligible = []
        dirnames[:] = eligible
        for name in sorted(filenames):
            if len(files) >= MAX_SCAN_FILES:
                return files, True
            files.append(f"{prefix}{name}")
    return files, truncated


def list_repo_files(
    repo_path: Path, skip_dirs: frozenset[str] = SKIP_DIRS, *, regenerable_dirs: Sequence[str] = (),
    walk: Callable[..., tuple[list[str], bool]] = walk_files,
) -> tuple[list[str], bool]:
    """Every tracked + untracked (non-ignored) existing file of a Git repository, uncapped (never truncated), outside
    ``skip_dirs`` and ``regenerable_dirs`` (`pruned_path_filter`); a non-git tree, or a failing read-only
    ``git ls-files``, falls back to the bounded ``walk`` (default `walk_files`)."""
    if is_git_repo_path(repo_path):
        proc = facade()._git_ro(repo_path, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], timeout=60)
        if proc.returncode == 0:
            pruned = pruned_path_filter(skip_dirs, regenerable_dirs)
            listed = {rel for rel in proc.stdout.split("\0") if rel and not pruned(rel)}
            return sorted(rel for rel in listed if path_exists(repo_path / rel)), False
    return walk(repo_path, skip_dirs, regenerable_dirs=regenerable_dirs)


def verify_unmatched_globs_git(
    repo_path: Path, patterns: Sequence[str], skip_dirs: frozenset[str] = SKIP_DIRS,
) -> tuple[set[str], bool]:
    """Which of ``patterns`` match an existing tracked or untracked non-ignored file anywhere in the repository.

    Read-only and unbounded (no `MAX_SCAN_FILES` slice); stops once every pattern matched. ``(matched, True)`` when
    the full inventory was read, ``(set(), False)`` when git could not list it.
    """
    proc = facade()._git_ro(repo_path, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], timeout=60)
    if proc.returncode != 0:
        return set(), False
    pending = list(dict.fromkeys(patterns))
    matched: set[str] = set()
    for rel in proc.stdout.split("\0"):
        if not pending:
            break
        if not rel or any(part in skip_dirs for part in rel.split("/")[:-1]):
            continue
        hits = [p for p in pending if glob_matches(p, rel)]
        if hits and path_exists(repo_path / rel):
            matched.update(hits)
            pending = [p for p in pending if p not in matched]
    return matched, True


def find_dead_globs(root: Path, manifest: Optional[dict[str, Any]]) -> dict[str, Any]:
    """`resolve_dead_globs` verdict for ``manifest``'s feature_map: ``{dead, unverified, scan_truncated, warnings}``.

    Globs unmatched by the bounded `list_repo_files` scan are re-checked against the full git inventory only when
    that scan was truncated."""
    if not manifest or not isinstance(manifest.get("feature_map"), list):
        return resolve_dead_globs([], scan_truncated=False, verified_complete=True)
    files, truncated = list_repo_files(root)
    candidates = dead_globs(manifest, files)
    matched: set[str] = set()
    verified = not truncated
    if truncated and candidates and is_git_repo_path(root):
        matched, verified = verify_unmatched_globs_git(root, [c["glob"] for c in candidates])
    return resolve_dead_globs(candidates, scan_truncated=truncated, verified_complete=verified, matched_globs=matched)


def invariant_files(root: Path) -> list[str]:
    return list_repo_files(root, INVARIANT_SKIP_DIRS)[0]


def load_toml(path: Path) -> dict[str, Any]:
    if tomllib is None or not path_is_file(path):
        return {}
    try:
        return tomllib.loads(read_text(path))
    except Exception:
        return {}


def load_json(path: Path) -> dict[str, Any]:
    if not path_is_file(path):
        return {}
    try:
        data = json.loads(read_text(path))
    except (ValueError, OSError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def atomic_write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    data = content.encode("utf-8") if isinstance(content, str) else content
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


TreeSnapshot = Optional[dict[str, tuple[Any, ...]]]


def lstat_entry(path: Path, strict: bool) -> tuple[Any, ...]:
    """One path's exact `lstat` state (never following a symlink). ``strict`` raises on an unreadable file or
    a special file (FIFO, socket, device); otherwise those become ``("error",)`` / ``("other", ...)``."""
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        return ("link", os.readlink(path))
    if stat.S_ISDIR(st.st_mode):
        return ("dir", stat.S_IMODE(st.st_mode))
    if stat.S_ISREG(st.st_mode):
        try:
            return ("file", path.read_bytes(), stat.S_IMODE(st.st_mode))
        except OSError:
            if strict:
                raise
            return ("error",)
    if strict:
        raise OSError(f"cannot snapshot special file {path}")
    return ("other", stat.S_IFMT(st.st_mode))


def raise_walk_error(exc: OSError) -> None:
    raise exc


def snapshot_tree(top: Path, *, strict: bool = True) -> TreeSnapshot:
    """Exact `lstat` state of ``top`` itself (key ``""``) and everything under it (dirs + mode, regular-file
    bytes + mode, symlink targets; never following a symlink), or None when ``top`` does not exist.

    ``strict`` (the pre-proof snapshot) raises ``OSError`` on any unreadable directory, file, or special file:
    an incomplete snapshot would make `restore_tree` delete the entries it could not see."""
    if not os.path.lexists(top):
        return None
    if strict and (top.is_symlink() or not top.is_dir()):
        raise OSError(f"{top} is a symlink or non-directory")
    snap: dict[str, tuple[Any, ...]] = {"": lstat_entry(top, strict)}
    if snap[""][0] != "dir":
        return snap
    onerror = raise_walk_error if strict else None
    for dirpath, dirnames, filenames in os.walk(top, onerror=onerror, followlinks=False):
        for name in [*dirnames, *filenames]:
            path = Path(dirpath) / name
            snap[path.relative_to(top).as_posix()] = lstat_entry(path, strict)
    return snap


STRICT_STAT_CONFIG = ("-c", "core.checkStat=default", "-c", "core.trustctime=true", "-c", "core.fsmonitor=false",
                      *(("-c", "core.filemode=true") if os.name == "posix" else ()))


def strict_git_probe(work: Path, args: list[str]) -> Optional[str]:
    """Read-only git stdout in ``work`` with stat checks pinned strict (setup may rewrite the shared git config to
    hide content changes behind a lax stat), or ``None`` when git fails."""
    proc = facade()._git_ro(work, [*STRICT_STAT_CONFIG, *args], timeout=120)
    return proc.stdout if proc.returncode == 0 else None


_LIVE_STATE_PROBES: tuple[tuple[str, ...], ...] = (
    ("rev-parse", "--verify", "-q", "HEAD^{commit}"),
    ("ls-files", "-s", "-v", "-z"),
    ("ls-files", "-z"),
    ("for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)"),
    ("rev-parse", "--symbolic-full-name", "HEAD"),
)


def _hashed_entry(path: Path) -> tuple[Any, ...]:
    """`lstat_entry` of ``path`` (``("missing",)`` only when absent: an unsearchable parent raises) with a regular
    file's bytes as their SHA-256."""
    try:
        entry = lstat_entry(path, True)
    except (FileNotFoundError, NotADirectoryError):
        return ("missing",)
    return (entry[0], hashlib.sha256(entry[1]).hexdigest(), *entry[2:]) if entry[0] == "file" else entry


def _git_meta_entry(path: Path) -> tuple[Any, ...]:
    """`_hashed_entry` of a git-dir entry, except a socket or FIFO (e.g. an fsmonitor IPC socket) is its type only."""
    mode = os.lstat(path).st_mode
    if stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode):
        return _hashed_entry(path)
    return ("other", stat.S_IFMT(mode))


# Content-addressed object stores (new objects there change no history) and, at the top of the common dir, the
# private state of the OTHER linked worktrees (this checkout's own git dir is walked on its own).
_UNHASHED_GIT_DIRS = re.compile(r"(?:.+/)?objects/(?:[0-9a-f]{2}|pack)|worktrees")
_UNHASHED_GIT_FILES = frozenset({"index"})
# The private throwaway clone's own git state setup may write (Husky's core.hooksPath, `hooks/`, `info/exclude`):
# it vanishes with the clone and moves no ref, history or tracked content.
PRIVATE_CLONE_GIT_STATE = re.compile(r"config|hooks(?:/.*)?|info|info/exclude")


def git_meta_snapshot(git_dirs: Sequence[Path]) -> dict[str, tuple[Any, ...]]:
    """Every file, symlink and directory under each of ``git_dirs`` (`_git_meta_entry`: hashed bytes + mode, never
    following a symlink) except `_UNHASHED_GIT_DIRS`: ``HEAD``, ``index``, ``config``, ``packed-refs``, ``shallow``,
    ``refs/``, ``logs/``, ``hooks/``, ``info/`` (``grafts``, ``exclude``, ``attributes``), ``objects/info/``
    (``commit-graph``, ``alternates``) and anything else git may consult. `OSError` on any unreadable entry."""
    snap: dict[str, tuple[Any, ...]] = {}
    for idx, top in enumerate(dict.fromkeys(git_dirs)):
        for dirpath, dirnames, filenames in os.walk(top, onerror=raise_walk_error, followlinks=False):
            rel = Path(dirpath).relative_to(top)
            dirnames[:] = [d for d in dirnames if not _UNHASHED_GIT_DIRS.fullmatch((rel / d).as_posix())]
            for name in [*dirnames, *filenames]:
                key = (rel / name).as_posix()
                if key not in _UNHASHED_GIT_FILES:
                    snap[f"{idx}:{key}"] = _git_meta_entry(Path(dirpath) / name)
    return snap


def setup_state_snapshot(root: Path, is_git: bool, *, private_clone: bool = False) -> Optional[tuple[Any, ...]]:
    """What setup (and a runtime session's startup) must leave untouched in a live checkout that may already carry
    the developer's own edits: the exact ``.factonio/`` tree (untracked files included) and, in a git repository,
    ``HEAD`` and the ref it is attached to, every ref (`git for-each-ref`), the strict index listing (blob ids, modes
    and flags), the hashed bytes and mode of every tracked file (`git ls-files`, so an ``assume-unchanged`` or
    ``skip-worktree`` file is covered too) and the whole git dir and common git dir (`git_meta_snapshot`: shallow,
    grafts, commit-graph, config, hooks, ...; a ``private_clone`` minus `PRIVATE_CLONE_GIT_STATE`). Compared before
    vs after setup, so a pre-existing edit setup left alone passes; ``None`` (fail closed) when git or the
    filesystem cannot be read. The raw ``index`` file is left to the strict index listing: a read-only `git status`
    rewrites its stat cache without changing any entry."""
    try:
        harness = snapshot_tree(root / HARNESS_DIR_NAME)
        if not is_git:
            return (harness,)
        probes = [strict_git_probe(root, list(args)) for args in _LIVE_STATE_PROBES]
        own, common = git_dir(root), git_common_dir(root)
        if None in probes or own is None or common is None:
            return None
        head, index, tracked, refs, head_ref = probes
        files = {rel: _hashed_entry(root / rel) for rel in (tracked or "").split("\0") if rel}
        git_meta = {key: entry for key, entry in git_meta_snapshot((own, common)).items()
                    if not (private_clone and PRIVATE_CLONE_GIT_STATE.fullmatch(key.split(":", 1)[1]))}
    except OSError:
        return None
    return harness, head, index, files, git_meta, refs, head_ref


def setup_state_changed(root: Path, is_git: bool, before: Optional[tuple[Any, ...]]) -> bool:
    """Whether setup or a runtime session's startup (e.g. devcontainer lifecycle commands on the bind-mounted
    checkout) changed the `setup_state_snapshot` ``before`` taken just before it; an unreadable snapshot fails
    closed."""
    return before is None or setup_state_snapshot(root, is_git) != before


SETUP_MUTATION_ERROR = (f"setup modified tracked files, the git index, HEAD, a git ref or other git metadata, or "
                        f"{HARNESS_DIR_NAME}/ (setup must only add untracked or ignored files such as dependencies)")
# Every setup run's env defaults (an argv ``env KEY=...`` prefix or a manifest ``cache_env`` entry overrides them):
# Husky's ``prepare`` script would otherwise write ``core.hooksPath`` into the checkout's git config.
SETUP_ENV_DEFAULTS: dict[str, str] = {"HUSKY": "0"}


def _index_records(listing: str) -> Optional[dict[str, tuple[str, ...]]]:
    """The `git ls-files -s -v -z` ``listing`` records (``<tag> <mode> <oid> <stage>``) by path, or None when a
    record is unparsable."""
    out: dict[str, list[str]] = {}
    for record in listing.split("\0"):
        meta, sep, path = record.partition("\t")
        if record and not (sep and path):
            return None
        if record:
            out.setdefault(path, []).append(meta)
    return {path: tuple(sorted(meta)) for path, meta in out.items()}


def _changed_keys(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    return [k for k in sorted(before.keys() | after.keys()) if before.get(k, ()) != after.get(k, ())]


def setup_state_changes(before: tuple[Any, ...], after: tuple[Any, ...],
                        git_dir_labels: Sequence[str] = (".git",)) -> list[str]:
    """What differs between two `setup_state_snapshot` tuples, as repo-relative names: ``.factonio/<rel>``, ``HEAD``
    (commit or attached ref), ``<path> (index)`` (``git index`` when a listing is unparsable), tracked file paths,
    ``refs/...`` and git-meta ``<git_dir_labels[idx]>/<rel>`` (``.git`` for an index past the labels)."""
    changes = [f"{HARNESS_DIR_NAME}/{rel}" if rel else HARNESS_DIR_NAME
               for rel in _changed_keys(before[0] or {}, after[0] or {})]
    if len(before) < 7 or len(after) < 7:
        return changes
    if (before[1], before[6]) != (after[1], after[6]):
        changes.append("HEAD")
    if before[2] != after[2]:
        old, new = _index_records(before[2]), _index_records(after[2])
        paths = [f"{p} (index)" for p in _changed_keys(old, new)] if old is not None and new is not None else []
        changes.extend(paths or ["git index"])
    changes.extend(_changed_keys(before[3], after[3]))
    refs = [{line.split("\0", 1)[0]: line for line in snap[5].splitlines() if line} for snap in (before, after)]
    changes.extend(_changed_keys(*refs))
    for key in _changed_keys(before[4], after[4]):
        idx, _, rel = key.partition(":")
        label = git_dir_labels[int(idx)] if idx.isdigit() and int(idx) < len(git_dir_labels) else ".git"
        changes.append(f"{label}/{rel}")
    return changes


def setup_mutation_message(changes: Sequence[str]) -> str:
    """`SETUP_MUTATION_ERROR` followed by the sorted, deduplicated, capped and sanitized `sanitize_mutation_paths` of
    ``changes`` (the bare constant when there are none)."""
    return f"{SETUP_MUTATION_ERROR}: {sanitize_mutation_paths(changes)}" if changes else SETUP_MUTATION_ERROR


def git_dir_labels(root: Path) -> tuple[str, ...]:
    """The `git_meta_snapshot` index labels of ``root``: ``.git`` for an ordinary checkout, else
    ``(.git/worktrees/<name>, .git)`` for a linked worktree's own and common git dirs."""
    own, common = git_dir(root), git_common_dir(root)
    if own is None or common is None or own == common:
        return (".git",)
    return (f".git/worktrees/{own.name}", ".git")


def setup_mutation(root: Path, is_git: bool, before: tuple[Any, ...], *, private_clone: bool = False
                   ) -> Optional[str]:
    """`setup_mutation_message` of what setup changed in ``root`` since its `setup_state_snapshot` ``before`` (one
    post-setup snapshot serves both the equality test and the diff), or None when nothing changed; an unreadable
    post-setup snapshot fails closed with the bare `SETUP_MUTATION_ERROR`."""
    after = setup_state_snapshot(root, is_git, private_clone=private_clone)
    if after == before:
        return None
    if after is None:
        return SETUP_MUTATION_ERROR
    return setup_mutation_message(setup_state_changes(before, after, git_dir_labels(root) if is_git else ()))


def private_clone_snapshot(root: Path) -> Optional[tuple[Any, ...]]:
    """`setup_state_snapshot` of the private throwaway git clone ``root``, taken before its setup runs."""
    return setup_state_snapshot(root, True, private_clone=True)


def private_clone_setup_error(root: Path, before: Optional[tuple[Any, ...]]) -> Optional[str]:
    """`SETUP_MUTATION_ERROR` when setup changed (or left unreadable) the private clone's `private_clone_snapshot`
    ``before`` (e.g. planted a ref or wrote ``shallow`` / ``info/grafts`` / ``objects/info/commit-graph``), else None."""
    return SETUP_MUTATION_ERROR if before is None else setup_mutation(root, True, before, private_clone=True)


def remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        facade().shutil.rmtree(path)
    else:
        path.unlink()


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIR_FLAGS = (getattr(os, "O_PATH", 0) or os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0) | _NOFOLLOW


def _open_dir_chain(anchor: str | Path, parts: list[str]) -> int:
    """Descriptor of ``anchor/parts...`` opened one component at a time relative to its parent's descriptor with
    ``O_DIRECTORY | O_NOFOLLOW``: a symlink or non-directory ancestor raises `OSError`, never leads outside."""
    fd = os.open(anchor, _DIR_FLAGS)
    try:
        for comp in parts:
            child = os.open(comp, _DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


def _chmod_leaf_at(parent_fd: int, name: str, mode: int, directory: bool, add: bool) -> None:
    """Change the real directory / regular file ``name`` in the pinned ``parent_fd`` (symlinks and type mismatches
    are left untouched). Without ``O_PATH`` (macOS/BSD) a ``chmod 000`` entry cannot be opened: fall back to a
    ``dir_fd``-relative `os.lstat` type check plus ``follow_symlinks=False`` `os.chmod`."""
    o_path = getattr(os, "O_PATH", 0)
    want = stat.S_ISDIR if directory else stat.S_ISREG
    try:
        fd = os.open(name, (o_path or os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)) | _NOFOLLOW, dir_fd=parent_fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return
        if o_path or exc.errno not in (errno.EACCES, errno.EPERM):
            raise
        st = os.lstat(name, dir_fd=parent_fd)
        if want(st.st_mode):
            new = (stat.S_IMODE(st.st_mode) | mode) if add else mode
            os.chmod(name, new, dir_fd=parent_fd, follow_symlinks=False)
        return
    try:
        st = os.fstat(fd)
        if not want(st.st_mode):
            return
        new = (stat.S_IMODE(st.st_mode) | mode) if add else mode
        if o_path:
            os.chmod(f"/proc/self/fd/{fd}", new)
        else:
            os.fchmod(fd, new)
    finally:
        os.close(fd)


def fchmod_nofollow(top: str | Path, rel: str, mode: int, *, directory: bool, add: bool = False) -> None:
    """``chmod`` the real directory / regular file ``top/rel`` (``rel == ""`` is ``top`` itself). The parent of
    ``top`` is realpath-resolved (symlinked ancestors such as macOS ``/tmp`` are fine) and pinned; ``top`` and every
    ancestor below it is opened relative to its validated parent descriptor with
    ``O_DIRECTORY | O_NOFOLLOW``, so a directory swapped for a symlink after an `lstat` (TOCTOU) raises instead of
    redirecting the change outside ``top``; a leaf symlink or type mismatch is left untouched. ``add`` ORs
    ``mode`` into the current permission bits."""
    top_abs = os.path.abspath(top)
    parts = [os.path.basename(top_abs), *(rel.split("/") if rel else [])]
    parent_fd = _open_dir_chain(os.path.realpath(os.path.dirname(top_abs)), parts[:-1])
    try:
        _chmod_leaf_at(parent_fd, parts[-1], mode, directory, add)
    finally:
        os.close(parent_fd)


def make_tree_writable(top: Path) -> None:
    """``chmod u+rwx`` ``top`` and every real directory below it (symlinks are never followed or chmodded)."""
    fchmod_nofollow(top, "", 0o700, directory=True, add=True)
    for dirpath, dirnames, _ in os.walk(top, followlinks=False):
        for name in dirnames:
            path = os.path.join(dirpath, name)
            if stat.S_ISDIR(os.lstat(path).st_mode):
                fchmod_nofollow(top, Path(path).relative_to(top).as_posix(), 0o700, directory=True, add=True)


def restore_entry(top: Path, rel: str, want: tuple[Any, ...], current: Optional[tuple[Any, ...]]) -> None:
    path = top / rel if rel else top
    if want[0] == "dir":
        path.mkdir(exist_ok=True)
    elif want[0] == "link" and not os.path.lexists(path):
        os.symlink(want[1], path)
    elif want[0] == "file":
        if current != want:
            atomic_write(path, want[1])
        fchmod_nofollow(top, rel, want[2], directory=False)


def restore_tree(top: Path, snap: TreeSnapshot) -> None:
    """Restore ``top`` byte-for-byte to `snapshot_tree` state ``snap`` (removing it when ``snap`` is None). A
    ``top`` replaced by a symlink or file is unlinked, never followed."""
    _prepare_restore_root(top)
    if snap is None or snap[""][0] != "dir":
        if os.path.lexists(top):
            facade().shutil.rmtree(top)
        if snap is not None:
            restore_entry(top, "", snap[""], None)
        return
    current = snapshot_tree(top, strict=False) or {}
    _prune_unexpected_entries(top, current, snap)
    top.mkdir(exist_ok=True)
    for rel in sorted((r for r in snap if r), key=lambda r: r.count("/")):
        restore_entry(top, rel, snap[rel], current.get(rel))
    _restore_dir_modes(top, snap)


def _prepare_restore_root(top: Path) -> None:
    """Unlink a ``top`` replaced by a symlink or file (never followed); make a real directory writable."""
    if os.path.lexists(top) and (top.is_symlink() or not top.is_dir()):
        os.unlink(top)
    elif os.path.lexists(top):
        make_tree_writable(top)


def _prune_unexpected_entries(top: Path, current: dict[str, tuple[Any, ...]], snap: dict[str, tuple[Any, ...]]) -> None:
    """Remove (deepest first) every entry that is absent from ``snap`` or changed its type or symlink target."""
    for rel in sorted(current, key=lambda r: r.count("/"), reverse=True):
        cur, want = current[rel], snap.get(rel)
        if rel and (want is None or cur[0] != want[0] or (cur[0] == "link" and cur != want)):
            if os.path.lexists(top / rel):
                remove_path(top / rel)


def _restore_dir_modes(top: Path, snap: dict[str, tuple[Any, ...]]) -> None:
    """Restore directory modes last and deepest first, so a read-only directory never blocks its children."""
    for rel, want in sorted(snap.items(), key=lambda kv: kv[0].count("/") + bool(kv[0]), reverse=True):
        if want[0] == "dir":
            fchmod_nofollow(top, rel, want[1], directory=True)


def _git_dir_probe(root: Path, flag: str) -> Optional[Path]:
    proc = facade()._git_ro(root, ["rev-parse", flag])
    raw = proc.stdout.strip() if proc.returncode == 0 else ""
    if not raw:
        return None
    try:
        path = (root / raw).resolve()
        return path if stat.S_ISDIR(os.stat(path).st_mode) else None
    except (OSError, RuntimeError):
        return None


def git_common_dir(root: Path) -> Optional[Path]:
    """The registered checkout's shared git common dir (`git rev-parse --git-common-dir`), or None when git fails or
    it is not a real directory."""
    return _git_dir_probe(root, "--git-common-dir")


def git_dir(root: Path) -> Optional[Path]:
    """The checkout's own git dir (`git rev-parse --git-dir`; a linked worktree's lives below the common dir), or
    None when git fails or it is not a real directory."""
    return _git_dir_probe(root, "--git-dir")


def path_exists(path: Path) -> bool:
    """`os.stat` existence that never raises: an unreadable path or ancestor (``EACCES`` on Python 3.11, where
    `Path.exists` raises) is treated as absent, like Python 3.12+."""
    try:
        os.stat(path)
    except (OSError, ValueError):
        return False
    return True


def path_is_file(path: Path) -> bool:
    """`Path.is_file` that never raises (see `path_exists`)."""
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except (OSError, ValueError):
        return False


_ABSENT_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP})
UNREADABLE_HARNESS_ERROR = (f"{HARNESS_DIR_NAME}/ harness files are unreadable (permission or I/O error, a symlink or a "
                            "non-regular file)")
UNREADABLE_MANIFEST_ERROR = (f"{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME} is unreadable (permission or I/O error, a symlink or a "
                             "non-regular file)")


def _stat_regular(path: Path) -> tuple[bool, bool]:
    """``(is_regular_file, unreadable)`` via `os.lstat` (never following a symlink), identically on Python 3.11-3.14:
    a missing path or ancestor is absent; a symlink, directory or special file, or any other `OSError` (e.g.
    ``EACCES``), is unreadable (fail closed)."""
    try:
        mode = os.lstat(path).st_mode
    except OSError as exc:
        return False, exc.errno not in _ABSENT_ERRNOS
    return (True, False) if stat.S_ISREG(mode) else (False, True)


def _harness_dir_bad(hdir: Path) -> bool:
    """True when ``hdir`` exists but is not a real directory (e.g. a symlink out of the repository) or cannot be
    `lstat`-ed; a missing ``hdir`` is fine (no harness)."""
    try:
        return not stat.S_ISDIR(os.lstat(hdir).st_mode)
    except OSError as exc:
        return exc.errno not in _ABSENT_ERRNOS


def _read_harness_file(root: Path, name: str) -> Optional[str]:
    """Up to `MAX_FILE_BYTES` of the regular file `.factonio/<name>` below ``root`` decoded as UTF-8 (read through
    `read_confined_file`'s pinned ``O_DIRECTORY | O_NOFOLLOW`` descriptor walk, so neither ``.factonio`` nor the leaf
    can be swapped for a symlink between check and read), or None when that read raises `OSError`."""
    try:
        data = read_confined_file(root, f"{HARNESS_DIR_NAME}/{name}", MAX_FILE_BYTES)
    except OSError:
        return None
    return data.decode("utf-8", errors="replace")


def _load_manifest(text: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    try:
        loaded = json.loads(text)
    except (ValueError, RecursionError) as exc:
        return None, f"harness.json is not valid JSON: {exc}"
    if isinstance(loaded, dict):
        return loaded, None
    return None, "harness.json must contain a JSON object"


def _harness_tree_unreadable(hdir: Path) -> bool:
    """True when ``hdir`` (a real `.factonio/` directory) or any real directory below it cannot be listed or searched
    (e.g. ``chmod 000`` / ``chmod 400`` on ``.factonio/formal``, even when empty). Symlinks are never followed; a
    missing ``hdir`` is not unreadable."""
    try:
        if not stat.S_ISDIR(os.lstat(hdir).st_mode):
            return False
    except OSError as exc:
        return exc.errno not in _ABSENT_ERRNOS
    errors: list[OSError] = []
    for dirpath, _, _ in os.walk(hdir, onerror=errors.append, followlinks=False):
        try:
            os.stat(os.path.join(dirpath, "."))
        except OSError as exc:
            errors.append(exc)
    return any(exc.errno not in _ABSENT_ERRNOS for exc in errors)


def _read_harness_files(root: Path, hdir: Path, verify_md: Path, harness_json: Path) -> dict[str, Any]:
    """Permission-safe stat and read of both harness files: ``has_md`` / ``has_json`` / ``md_text`` / ``manifest`` /
    ``manifest_error`` / ``unreadable`` (any stat or read `OSError`, or an unlistable / unsearchable directory under
    ``hdir``, reported with a relative, path-free error)."""
    dir_bad = _harness_dir_bad(hdir)
    has_md, md_bad = (False, True) if dir_bad else _stat_regular(verify_md)
    has_json, json_bad = (False, dir_bad) if dir_bad else _stat_regular(harness_json)
    md_text = _read_harness_file(root, VERIFY_MD_NAME) if has_md else ""
    json_text = _read_harness_file(root, HARNESS_JSON_NAME) if has_json else None
    md_bad = md_bad or md_text is None or _harness_tree_unreadable(hdir)
    json_bad = json_bad or (has_json and json_text is None)
    manifest, manifest_error = _load_manifest(json_text) if json_text is not None else (None, None)
    if md_bad or json_bad:
        manifest = None
        manifest_error = UNREADABLE_MANIFEST_ERROR if not md_bad else UNREADABLE_HARNESS_ERROR
    return {"has_md": has_md, "has_json": has_json, "md_text": md_text or "", "manifest": manifest,
            "manifest_error": manifest_error, "unreadable": md_bad or json_bad}


def discover_harness(repo_path: str | Path) -> dict[str, Any]:
    """Read-only discovery of `<repo>/.factonio/` (full harness or a hand-authored `verify.md` only). Never raises on
    an unreadable `.factonio/` (``unreadable: True`` with a relative, path-free ``manifest_error``)."""
    root = Path(repo_path).expanduser()
    hdir, verify_md, harness_json = harness_paths(root)
    files = _read_harness_files(root, hdir, verify_md, harness_json)
    has_md, has_json, manifest = files["has_md"], files["has_json"], files["manifest"]
    sections_map = split_sections(files["md_text"]) if has_md else {}
    hooks, phases = effective_hooks_and_phases(manifest, sections_map if has_md else None)
    return {
        "present": has_md,
        "schema_error": schema_deprecation_error(manifest, hooks),
        "mode": "full" if (has_md and has_json) else ("verify_md_only" if has_md else ("json_only" if has_json else "absent")),
        "harness_dir": str(hdir),
        "verify_md": str(verify_md) if has_md else None,
        "harness_json": str(harness_json) if has_json else None,
        "sections": list(sections_map),
        "missing_sections": [s for s in REQUIRED_SECTIONS if s not in sections_map] if has_md else list(REQUIRED_SECTIONS),
        "manifest": manifest,
        "verify_md_text": files["md_text"] if has_md else None,
        "manifest_error": files["manifest_error"],
        "unreadable": files["unreadable"],
        "phases": phases,
        "hooks": hooks,
        "sensitivity_probes": discovered_probes(manifest),
    }


def discovered_probes(manifest: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    """The manifest's valid `sensitivity_probes` (``[]`` when absent or invalid: `check` reports the error)."""
    try:
        return validate_sensitivity_probes((manifest or {}).get("sensitivity_probes"))
    except ValueError:
        return []


def summarize_harness_readonly(repo_path: Optional[str | Path]) -> dict[str, Any]:
    """Dashboard-safe `.factonio/` summary from direct file reads only.

    Runs no subprocess, git command, Doctor check or hook. A missing or non-directory path reads as
    absent; malformed `harness.json` (invalid JSON, non-object, a schema_version other than 2, 3 or 4, non-list
    or non-object hooks, an invalid ``setup_command`` / ``setup_timeout`` or schema-v3 field, a v3-only key on v2)
    or a deprecated/unknown hook kind sets ``has_manifest_error`` instead of raising. No setup ever runs here.
    """
    summary: dict[str, Any] = {
        "present": False,
        "mode": "absent",
        "required_hooks": 0,
        "optional_hooks": 0,
        "invariant_hooks": 0,
        "formal_spec_hooks": 0,
        "visual_diff_hooks": 0,
        "frozen_visual_hooks": 0,
        "has_manifest_error": False,
    }
    if not repo_path or not str(repo_path).strip():
        return summary
    try:
        root = Path(repo_path).expanduser()
        if not root.is_dir():
            return summary
        info = discover_harness(root)
    except (OSError, ValueError):
        return {**summary, "has_manifest_error": True}
    manifest = info.get("manifest")
    # An omitted "hooks" key is valid; an explicit null (or any non-list) is a schema error.
    raw_hooks = manifest.get("hooks", []) if isinstance(manifest, dict) else []
    error = bool(info.get("manifest_error")) or (
        isinstance(manifest, dict)
        and (
            type(manifest.get("schema_version")) is not int
            or manifest.get("schema_version") not in SUPPORTED_HARNESS_SCHEMA_VERSIONS
            or not isinstance(raw_hooks, list)
            or not all(isinstance(h, dict) for h in raw_hooks)
        )
    )
    hooks = [h for h in info.get("hooks") or [] if isinstance(h, dict)]
    error = error or any("kind" in h and h["kind"] not in HOOK_KINDS for h in hooks)
    error = error or (isinstance(manifest, dict) and bool(setup_command_errors(manifest) or version_key_errors(manifest)))
    formal = sum(1 for h in hooks if h.get("kind") == "formal_spec")
    visual = [h for h in hooks if h.get("kind") == "visual_diff"]
    summary.update({
        "present": bool(info.get("present")),
        "mode": str(info.get("mode") or "absent"),
        "required_hooks": sum(1 for h in hooks if h.get("optional") is not True),
        "optional_hooks": sum(1 for h in hooks if h.get("optional") is True),
        # `invariant_hooks` is the Desktop UI's field for formal-model hooks: in schema v2 it counts `formal_spec`.
        "invariant_hooks": formal,
        "formal_spec_hooks": formal,
        "visual_diff_hooks": len(visual),
        "frozen_visual_hooks": sum(
            1 for h in visual if is_str_list(h.get("baseline_paths"), non_empty_items=True) and h["baseline_paths"] and h.get("frozen_baseline") is not False
        ),
        "has_manifest_error": bool(error),
    })
    return summary


def show_harness(repo_spec: str) -> dict[str, Any]:
    """Return discovered harness metadata, parsed `harness.json`, and `verify.md` content."""
    target = resolve_repo(repo_spec)
    info = discover_harness(target["path"])
    content = _read_harness_file(Path(target["path"]), VERIFY_MD_NAME) if info["verify_md"] else None
    return {
        "ok": bool(info["present"]),
        "repo": target["repo"],
        "repo_path": str(target["path"]),
        **info,
        "verify_md_content": content,
        **({} if info["present"] else {"error": f"No {HARNESS_DIR_NAME}/{VERIFY_MD_NAME} found; run `hermes factonio harness init`."}),
    }


def run_command_default(command: Any, cwd: Path, timeout: int | float,
                        env: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Run a target-repository ``command`` on the host (`git_cli.run_process_captured`, the ``host`` runner's
    implementation); ``env=None`` means `minimal_subprocess_env()`, never the full parent env."""
    return run_process_captured(command, cwd, timeout, env, max_output_chars=MAX_OUTPUT_CHARS,
                                popen_mod=facade().subprocess)


HOST_RUNTIME: Mapping[str, str] = {"runner": "host"}
CONTAINER_RUNNER = "devcontainer"


def active_runtime(manifest: Any) -> Any:
    """The raw ``runtime`` a schema-v3+ ``manifest`` declares (its owner-approval identity), else ``None``."""
    return manifest.get("runtime") if is_v3_plus_manifest(manifest) else None


def resolve_runtime_config(manifest: Any) -> EnvRunnerConfig:
    """The validated `EnvRunnerConfig` ``manifest`` runs under: ``host`` for a non-v3 manifest or an omitted
    ``runtime``, else `registries.validate_runtime_config` of the declared one (``ValueError`` when invalid)."""
    if not is_v3_plus_manifest(manifest) or "runtime" not in manifest:
        return validate_runtime_config(HOST_RUNTIME)
    return validate_runtime_config(manifest["runtime"])


def runtime_runner(manifest: Any) -> Optional[str]:
    """The runner id `resolve_runtime_config` gives ``manifest``, ``None`` for an invalid runtime (opening it fails
    closed)."""
    try:
        return resolve_runtime_config(manifest).runner
    except ValueError:
        return None


STARTUP_MUTATION_ERROR = (f"the runtime session startup modified tracked files, the git index, HEAD, a git ref or other "
                          f"git metadata, or {HARNESS_DIR_NAME}/ (e.g. a devcontainer lifecycle command), or the checkout "
                          "could not be snapshotted around it")


@contextlib.contextmanager
def open_runner_session(repo_root: Path, manifest: Any = None, *,
                        runtime_config: Optional[EnvRunnerConfig] = None) -> Iterator[EnvSession]:
    """ONE session of the registered `EnvRunner` ``manifest`` (or ``runtime_config``) declares, closed on exit.
    `EnvRunnerError` (fail closed) when the runtime is invalid or the runner cannot start, and for a non-``host``
    runner whose startup changed (or left unreadable) the host-side `setup_state_snapshot` taken just before it
    opened (`STARTUP_MUTATION_ERROR`, raised and the session closed before any caller gets it)."""
    try:
        config = runtime_config if runtime_config is not None else resolve_runtime_config(manifest)
    except ValueError as exc:
        raise EnvRunnerError(f"invalid harness runtime: {exc}") from None
    guarded = config.runner != "host"
    is_git = guarded and is_git_repo_path(repo_root)
    before = setup_state_snapshot(repo_root, is_git) if guarded else None
    if guarded and before is None:  # no baseline: the runner must not even start
        raise EnvRunnerError(STARTUP_MUTATION_ERROR)
    with ENV_RUNNER_REGISTRY.get(config.runner).open_session(repo_root, config) as session:
        if guarded and setup_state_changed(repo_root, is_git, before):
            raise EnvRunnerError(STARTUP_MUTATION_ERROR)
        yield session


SESSION_FAILED_ERROR = "Harness runtime session failed ({}); nothing ran after the failure"


def owned_session_failure(exc: EnvRunnerError, runner_session: Optional[EnvSession]) -> str:
    """The fail-closed `SESSION_FAILED_ERROR` of ``exc`` from a session the callee opened itself
    (`runner_session_scope`); one raised in the caller's ``runner_session`` propagates to that session's opener."""
    if runner_session is not None:
        raise exc
    return SESSION_FAILED_ERROR.format(exc)


def runner_preflight_error(repo_root: Path, manifest: Any, base_ref: Optional[str] = None) -> Optional[str]:
    """Why a non-``host`` session of ``manifest`` must not open in ``repo_root`` (host-side, before any runner
    starts), else None: a corrupt, unreadable or schema-invalid harness (`discover_harness`, `validate_manifest`), or
    a harness gate loosened vs ``base_ref`` (default ``HEAD``: uncommitted edits such as ``optional: true``) or not
    comparable against it. A ``host`` runtime needs no preflight."""
    if runtime_runner(manifest) == "host":
        return None
    info = discover_harness(repo_root)
    problems = [str(e) for e in (info["manifest_error"], info["schema_error"]) if e]
    problems += validate_manifest(manifest) if isinstance(manifest, dict) else ["harness.json is not a JSON object"]
    if problems:
        return f"harness.json is invalid ({'; '.join(problems)})"
    try:
        gate = facade().detect_harness_gate_loosening(repo_root, base_ref)
    except (ValueError, OSError) as exc:
        return f"could not compare the harness gate against {base_ref or 'HEAD'} ({exc})"
    if gate["loosened"]:
        return f"the harness gate is loosened vs {base_ref or 'HEAD'} ({'; '.join(map(str, gate['findings']))})"
    return None


PREFLIGHT_ERROR = "the host-side preflight refused to open it: {}"


@contextlib.contextmanager
def runner_session_scope(repo_root: Path, manifest: Any, session: Optional[EnvSession], *,
                         base_ref: Optional[str] = None, preflighted: bool = False) -> Iterator[EnvSession]:
    """``session`` as is (its opener closes it), else ONE new `open_runner_session` closed on exit, opened only once
    `runner_preflight_error` passed against ``base_ref`` (`EnvRunnerError` `PREFLIGHT_ERROR` before anything opens)
    unless the caller already ran that validation and gate check (``preflighted``)."""
    if session is not None:
        yield session
        return
    why = None if preflighted else runner_preflight_error(repo_root, manifest, base_ref)
    if why is not None:
        raise EnvRunnerError(PREFLIGHT_ERROR.format(why))
    with open_runner_session(repo_root, manifest) as opened:
        yield opened


def session_command(session: Optional[EnvSession], command: Any, cwd: Path, timeout: int | float,
                    env: Optional[dict[str, str]] = None, unset_env: Collection[str] = ()) -> dict[str, Any]:
    """The Harness command-result dict of ``command`` run in ``session`` with every ``unset_env`` name unset.
    ``host`` (and no session) runs through the patchable `_run_command` seam (`run_command_default`: the same
    `git_cli.run_process_captured` the host session uses) with exactly ``env``, which must leave those names out;
    every other runner through its `EnvSession.run`, which also unsets them inside the runtime."""
    if session is None or session.runner_id == "host":
        return facade()._run_command(*((command, cwd, timeout) if env is None else (command, cwd, timeout, env)))
    return session.run(command, cwd=cwd, timeout=timeout, env=env, unset_env=unset_env).to_dict()


def is_container_session(session: Optional[EnvSession]) -> bool:
    return session is not None and session.runner_id == CONTAINER_RUNNER


def container_cache_dir(host_cache_dir: str) -> str:
    """The container-side ``/tmp/factonio-cache-<id>`` standing in for the (unmounted) host ``host_cache_dir``."""
    return CONTAINER_CACHE_PREFIX + hashlib.sha256(os.fsencode(host_cache_dir)).hexdigest()[:16]


CONTAINER_MKDIR_TIMEOUT_S = 60


def session_cache_env(session: Optional[EnvSession], cache_env: Mapping[str, str], cache_dir: str,
                      cwd: Path) -> dict[str, str]:
    """`resolve_cache_env` below the host ``cache_dir`` (creating each directory), or for a container session
    `resolve_container_cache_env` below ``cache_dir`` (already a container path, `container_cache_dir`), each
    directory created inside the container (``mkdir -p`` run in ``session`` from ``cwd``; `EnvRunnerError` when that
    fails)."""
    if session is None or not is_container_session(session):
        return resolve_cache_env(cache_env, cache_dir)
    resolved = resolve_container_cache_env(cache_env, cache_dir)
    dirs = sorted(set(resolved.values()))
    if dirs:
        made = session.run(["mkdir", "-p", "--", *dirs], cwd=cwd, timeout=CONTAINER_MKDIR_TIMEOUT_S)
        if not made.ok:
            raise EnvRunnerError(f"could not create the cache_env directories in the container (exit {made.exit_code})")
    return resolved


HOOK_ENV_VARS: dict[str, tuple[tuple[str, str], ...]] = {
    "formal_spec": (("trace_config", "FACTONIO_FORMAL_TRACE_CONFIG"),),
    "code_health": (("max_crap", "FACTONIO_MAX_CRAP"), ("max_clone_percent", "FACTONIO_MAX_CLONE_PERCENT")),
    "mutation": (("manifest_path", "FACTONIO_MUTATION_MANIFEST"), ("min_kill_rate", "FACTONIO_MIN_KILL_RATE"),
                 ("max_mutants", "FACTONIO_MAX_MUTANTS")),
}


CHANGED_FILES_FILE_ENV = "FACTONIO_CHANGED_FILES_FILE"
CHANGED_FILES_FILE_NAME = "changed_files.txt"


def hook_env(hook: dict[str, Any], base_ref: Optional[str],
             quarantined_tests: Optional[Sequence[str]] = None,
             changed_files_file: Optional[str] = None) -> dict[str, str]:
    """The hook's minimal environment: declared thresholds reach the committed command as `FACTONIO_*` variables,
    the active ``quarantined_tests`` ids of a hook declaring any as the JSON array `QUARANTINED_TESTS_ENV`, and a
    non-empty ``changed_files_file`` as `CHANGED_FILES_FILE_ENV` (never inherited from the caller's environment)."""
    extra: dict[str, str] = {}
    if quarantined_tests is not None:
        extra[QUARANTINED_TESTS_ENV] = json.dumps(list(quarantined_tests))
    if changed_files_file:
        extra[CHANGED_FILES_FILE_ENV] = changed_files_file
    if "max_diff" in hook:
        extra["FACTONIO_MAX_DIFF"] = repr(hook["max_diff"])
    if base_ref is not None:
        extra["FACTONIO_BASE_REF"] = base_ref
    for key, var in HOOK_ENV_VARS.get(hook["kind"], ()):
        if key in hook:
            extra[var] = hook[key] if isinstance(hook[key], str) else repr(hook[key])
    if hook["kind"] in ("code_health", "mutation"):
        extra["FACTONIO_CHANGED_ONLY"] = "1" if hook.get("changed_only", True) else "0"
    return minimal_subprocess_env(extra)


def selected_hooks(root: Path, hooks: Optional[list[dict[str, Any]]],
                    kinds: Optional[list[str]], manifest: Optional[dict[str, Any]] = None) -> list[dict[str, Any]]:
    """Validated hooks to run (the discovered harness's when ``hooks`` is None), filtered to ``kinds``. A hook
    declaring ``report``, ``exclusive`` or ``flake_runs`` is rejected unless the harness (the discovered one, else
    ``manifest``: explicit ``hooks`` run against the caller's discovered manifest) is a schema-v3 harness.json
    (`hook_report_version_errors`)."""
    bad = [k for k in kinds or [] if k not in HOOK_KINDS]
    if bad:
        raise ValueError(f"Unknown hook kind(s): {', '.join(bad)}. Allowed: {', '.join(HOOK_KINDS)}")
    if hooks is None:
        info = discover_harness(root)
        if info["schema_error"]:
            raise ValueError(info["schema_error"])
        hooks, manifest = info["hooks"], info["manifest"]
    version_errors = hook_report_version_errors(manifest, hooks)
    if version_errors:
        raise ValueError(version_errors[0])
    hook_list = validate_hooks(hooks)
    return hook_list if kinds is None else [h for h in hook_list if h["kind"] in kinds]


ProgressCallback = Callable[[dict[str, Any]], None]


def emit_progress(progress_cb: Optional[ProgressCallback], event: dict[str, Any]) -> None:
    """Best-effort progress event: a missing or failing callback never changes a check's outcome."""
    if progress_cb is None:
        return
    try:
        progress_cb(event)
    except Exception:  # progress is advisory display state; the gate result must not depend on it
        logger.debug("factonio harness: progress callback failed", exc_info=True)


def serialized_progress(progress_cb: ProgressCallback) -> ProgressCallback:
    """``progress_cb`` behind a lock, so concurrent hooks never deliver overlapping events to it."""
    lock = threading.Lock()

    def locked(event: dict[str, Any]) -> None:
        with lock:
            progress_cb(event)

    return locked


def _hook_public(hook: dict[str, Any], timeout_s: int) -> dict[str, Any]:
    return {"name": hook["name"], "kind": hook["kind"], "optional": hook["optional"], "timeout_s": timeout_s}


PARALLEL_HOOKS_ENV = "FACTONIO_PARALLEL_HOOKS"
MAX_PARALLEL_HOOKS = 8


def resolve_parallel_hooks(parallel_hooks: bool = False, env_value: Optional[str] = None) -> bool:
    """Whether hooks run concurrently: the explicit flag, or a `FACTONIO_PARALLEL_HOOKS` value of 1/true/yes."""
    return bool(parallel_hooks) or (env_value or "").strip().lower() in ("1", "true", "yes")


def hook_schedule(hooks: Sequence[Mapping[str, Any]], parallel: bool) -> list[tuple[int, ...]]:
    """The batches of ``hooks`` indexes `run_harness_hooks` runs one after another: without ``parallel`` each hook
    alone in manifest order; with it each ``exclusive`` hook alone (manifest order), then one concurrent batch of all
    the others, so no hook overlaps an exclusive one."""
    if not parallel:
        return [(index,) for index in range(len(hooks))]
    solo: list[tuple[int, ...]] = [(index,) for index, hook in enumerate(hooks) if hook.get("exclusive") is True]
    pooled = tuple(index for index, hook in enumerate(hooks) if hook.get("exclusive") is not True)
    return [*solo, pooled] if pooled else solo


def _report_failure_reason(report: Mapping[str, Any]) -> str:
    """A report failure named for humans: its ``error_code`` and first error, or its first threshold violations."""
    if report.get("error_code") is not None:
        errors = report.get("errors") or []
        return f"report {report['error_code']} ({errors[0] if errors else report.get('path')})"
    violations = list(report.get("violations") or [])
    more = f" (+{len(violations) - 3} more)" if len(violations) > 3 else ""
    return "report thresholds not met: " + "; ".join(violations[:3]) + more


def _hook_failure_reason(entry: Mapping[str, Any]) -> str:
    report = entry.get("report")
    command_ok = entry.get("exit_code") == 0 and entry.get("timed_out") is not True
    why = "timed out" if entry["timed_out"] else f"exit {entry['exit_code']}"
    if not isinstance(report, Mapping) or report.get("ok") is True:
        return why
    reason = _report_failure_reason(report)
    return reason if command_ok or report.get("error_code") == "stale" else f"{why}; {reason}"


def summarize_hook_results(entries: list[dict[str, Any]], warnings_first: Sequence[str] = ()) -> dict[str, Any]:
    """The `run_harness_hooks` report of per-hook ``entries``, every list in ``entries`` order. A failed hook report
    is named in ``warnings`` (required hooks too, which also land in ``failed_required``) after ``warnings_first``."""
    warnings: list[str] = list(warnings_first)
    failed_required: list[str] = []
    for entry in entries:
        if entry["ok"]:
            continue
        why = _hook_failure_reason(entry)
        if entry["optional"]:
            warnings.append(f"Optional hook {entry['name']!r} ({entry['kind']}) failed: {why}")
        else:
            failed_required.append(entry["name"])
            if "report" in entry:
                warnings.append(f"Required hook {entry['name']!r} ({entry['kind']}) failed: {why}")
    return {
        "ok": not failed_required,
        "ran": len(entries),
        "passed": sum(1 for e in entries if e["ok"]),
        "failed_required": failed_required,
        "warnings": warnings,
        "results": entries,
    }


HOOK_CACHE_ENV = (("PYTHONPYCACHEPREFIX", "pycache"), ("MYPY_CACHE_DIR", "mypy"), ("RUFF_CACHE_DIR", "ruff"))


def hook_cache_env(env: dict[str, str], cache_dir: str) -> dict[str, str]:
    """``env`` with bytecode and the mypy / Ruff caches redirected below ``cache_dir`` (values already in ``env``
    win), so hooks — concurrent or not — leave none of them in the checkout."""
    redirected = {var: os.path.join(cache_dir, sub) for var, sub in HOOK_CACHE_ENV}
    return {"PYTHONDONTWRITEBYTECODE": "1", **redirected, **env}


def effective_stack_metadata(manifest: Any) -> dict[str, Any]:
    """``{cache_env, slotted_cache_env, regenerable_dirs}`` of a schema-v3+ manifest: the defaults of the Stack Packs
    its ``stack`` tokens match, overridden / extended by its own declarations (`merge_stack_pack_metadata`); empty for
    any other manifest (v2 keeps its exact pre-v3 environment). ``ValueError`` on an invalid declaration (fail
    closed)."""
    if not is_v3_plus_manifest(manifest):
        return {"cache_env": {}, "slotted_cache_env": [], "regenerable_dirs": []}
    return merge_stack_pack_metadata(detect_stack_profiles(str_list(manifest.get("stack")), set()), manifest)


def effective_pack_dep_trees(manifest: Any) -> list[dict[str, Any]]:
    """The default ``dep_cache`` trees of the Stack Packs a schema-v3+ manifest's ``stack`` tokens match (`[]` for any
    other manifest)."""
    if not is_v3_plus_manifest(manifest):
        return []
    return pack_dep_trees(detect_stack_profiles(str_list(manifest.get("stack")), set()))


def effective_cache_env_opt_outs(manifest: Any) -> frozenset[str]:
    """The ``cache_env`` names a schema-v3+ manifest sets to ``null`` (`manifest_cache_env_opt_outs`); empty for any
    other manifest (v2 keeps its exact pre-v3 environment)."""
    return manifest_cache_env_opt_outs(manifest) if is_v3_plus_manifest(manifest) else frozenset()


def snapshot_cache_env(manifest: Any) -> dict[str, Any]:
    """``{cache_env, slotted_cache_env, cache_env_opt_outs}`` of ONE (approved) ``manifest`` snapshot: the keywords
    its caller passes to `run_setup_steps` / `run_harness_hooks` / `run_read_only_probes`, so none is re-read from
    disk."""
    effective = effective_stack_metadata(manifest)
    return {"cache_env": effective["cache_env"], "slotted_cache_env": effective["slotted_cache_env"],
            "cache_env_opt_outs": effective_cache_env_opt_outs(manifest)}


def without_opt_outs(env: Mapping[str, str], opt_outs: Collection[str]) -> dict[str, str]:
    """``env`` without any `effective_cache_env_opt_outs` name. Applied last, after the host allowlist and every default or
    ``cache_env`` cache variable, so neither restores an opted-out name in the subprocess."""
    return {k: v for k, v in env.items() if k not in opt_outs}


_DIR_OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC


def _owned_dir_chain(base: str, rel: str, create: bool) -> None:
    """Walk the ``/`` components of ``rel`` below the directory ``base`` by ``openat`` with ``O_NOFOLLOW`` (never
    through a symlink), creating each missing one (mode ``0700``) when ``create``, else stopping at the first missing
    one; `OSError` when an existing component is a symlink, not a directory or not owned by the current uid, or (not
    ``create``) when the component holding the first missing one is not writable, so the later create would fail."""
    fd = os.open(base, _DIR_OPEN_FLAGS)
    try:
        for part in filter(None, rel.split("/")):
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            try:
                child = os.open(part, _DIR_OPEN_FLAGS | os.O_NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                if create:
                    raise
                if not os.access(".", os.W_OK | os.X_OK, dir_fd=fd):
                    raise OSError(errno.EACCES, "cache_env component is not writable", part) from None
                return
            os.close(fd)
            fd = child
            _require_owned_dir(os.fstat(fd), part)
    finally:
        os.close(fd)


def resolve_cache_env(cache_env: Mapping[str, str], cache_dir: str | Path) -> dict[str, str]:
    """``cache_env`` templates (`validators.validate_cache_env`) resolved below ``os.path.realpath(cache_dir)``,
    creating each directory (`_owned_dir_chain`); ``ValueError`` when any resolved path is not inside that directory,
    raised before anything is created (so a symlink escaping the cache directory never gets a directory made outside
    it), or when an entry cannot be created without writing through a symlinked, non-directory or foreign-owned
    component (e.g. a regular file or an internal symlink in its place)."""
    real = os.path.realpath(cache_dir)
    out: dict[str, str] = {}
    for key, rel in cache_env_subpaths(cache_env).items():
        path = os.path.join(real, *rel.split("/")) if rel else real
        resolved = os.path.realpath(path)
        if resolved != real and not resolved.startswith(real + os.sep):
            raise ValueError(f"cache_env {key} resolves outside the throwaway cache directory")
        try:
            _owned_dir_chain(real, rel, create=True)
        except OSError as exc:
            raise ValueError(f"cache_env {key} could not be created ({exc.strerror or type(exc).__name__})") from exc
        out[key] = resolved
    return out


CACHE_SLOTS = 8


def parallel_unsafe_cache_env_keys() -> frozenset[str]:
    """Every registered Stack Pack's ``slotted_cache_env`` (e.g. npm / npx unpack into
    ``$NPM_CONFIG_CACHE/_npx/<hash>/`` without locking): the slotted names when a caller names no effective set."""
    return frozenset(k for pack in stack_packs() for k in pack.slotted_cache_env)


if TYPE_CHECKING:
    PARALLEL_UNSAFE_CACHE_ENV_KEYS: frozenset[str]
else:
    def __getattr__(name: str) -> Any:
        # Stack Packs register after this module imports, so the legacy constant is derived on access.
        if name == "PARALLEL_UNSAFE_CACHE_ENV_KEYS":
            return parallel_unsafe_cache_env_keys()
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _slotted_keys(slotted: Optional[Collection[str]]) -> Collection[str]:
    return parallel_unsafe_cache_env_keys() if slotted is None else slotted


def _hold_free_slot(cache_root: str, stack: contextlib.ExitStack) -> Optional[int]:
    """The lowest ``n < CACHE_SLOTS`` whose ``slot-<n>.lock`` below ``cache_root`` this call now holds (``flock``
    ``LOCK_EX | LOCK_NB``, released by ``stack``), else ``None`` (every slot busy or unlockable)."""
    for n in range(CACHE_SLOTS):
        try:
            fd = os.open(os.path.join(cache_root, f"slot-{n}.lock"),
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            continue
        stack.callback(os.close, fd)
        return n
    return None


@contextlib.contextmanager
def hook_cache_vars(session: Optional[EnvSession], cache_env: Optional[Mapping[str, str]], cache_root: Optional[str],
                    scratch_dir: str, cwd: Path, slotted: Optional[Collection[str]] = None) -> Iterator[dict[str, str]]:
    """`cache_env_vars` of one hook or setup run: each ``slotted`` entry (default:
    `parallel_unsafe_cache_env_keys`) below its ``slot-<n>`` of the lowest free slot (held until exit, so concurrent
    hooks, setup and overlapping runs never share one while sequential runs reuse ``slot-0``), else below the
    throwaway ``scratch_dir`` when every slot is busy."""
    env = dict(cache_env or {})
    keys = _slotted_keys(slotted)
    unsafe = {k: v for k, v in env.items() if k in keys}
    if not unsafe or cache_root is None:
        yield cache_env_vars(session, env, cache_root, cwd)
        return
    revalidate_cache_root(cache_root)  # before any lock file is opened below it
    with contextlib.ExitStack() as stack:
        slot = _hold_free_slot(cache_root, stack)
        if slot is not None:
            yield cache_env_vars(session, {**env, **{k: f"{v}/slot-{slot}" for k, v in unsafe.items()}}, cache_root,
                                 cwd)
            return
        os.makedirs(scratch_dir, 0o700, exist_ok=True)
        shared = {k: v for k, v in env.items() if k not in unsafe}
        yield {**cache_env_vars(session, shared, cache_root, cwd), **cache_env_vars(session, unsafe, scratch_dir, cwd)}


CACHE_ROOT_WARNING = "cache_env root unusable; using a throwaway cache directory"


def cache_root_path(hermes_root: Path, approval_key: str) -> Path:
    """The persistent per-repository ``{cache_dir}`` root of ``approval_key`` (``repo:<slug>`` / ``path:<path>``),
    outside every checkout."""
    digest = hashlib.sha256(approval_key.encode("utf-8")).hexdigest()[:16]
    return Path(hermes_root) / "plugin-data" / PLUGIN_ID / "caches" / digest


def _check_owned_dir(path: str | Path) -> None:
    """`OSError` unless ``path`` is a real directory (never a symlink) owned by the current uid."""
    _require_owned_dir(os.lstat(path), path)


def _require_owned_dir(st: os.stat_result, path: str | Path) -> None:
    """`OSError` unless the ``lstat`` / ``fstat`` result ``st`` of ``path`` is a directory owned by the current uid."""
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise OSError(errno.EPERM, "not a directory owned by the current user", str(path))


def _owned_private_dir(path: Path) -> None:
    """Create ``path`` (mode ``0700``) unless it exists; `OSError` unless it is then `_check_owned_dir`."""
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700)
    _check_owned_dir(path)


def _cache_env_check_paths(cache_env: Optional[Mapping[str, str]],
                           slotted: Optional[Collection[str]] = None) -> list[str]:
    """The ``{cache_dir}``-relative subpaths ``cache_env`` resolves into, each ``slotted`` entry's (`hook_cache_vars`)
    ``slot-<n>`` directories included."""
    subpaths = cache_env_subpaths(cache_env or {})
    keys = _slotted_keys(slotted)
    slots = [f"{rel}/slot-{n}" for key, rel in subpaths.items() if key in keys for n in range(CACHE_SLOTS)]
    return [*subpaths.values(), *slots]


def persistent_cache_root(approval_key: str, cache_env: Optional[Mapping[str, str]] = None,
                          slotted: Optional[Collection[str]] = None) -> tuple[str, Optional[str]]:
    """``(cache root, None)`` once `cache_root_path` and its ``caches/`` parent are real directories owned by the
    current uid (created ``0700``) and every existing component of each `_cache_env_check_paths` below it is too,
    else ``(fresh throwaway directory, CACHE_ROOT_WARNING)``: nothing is created or written through a symlinked,
    non-directory, foreign or unwritable component. The caller removes a throwaway directory."""
    path = cache_root_path(get_root_hermes_home_path(), approval_key)
    try:
        os.makedirs(path.parent.parent, mode=0o700, exist_ok=True)
        for part in (path.parent, path):
            _owned_private_dir(part)
        for rel in _cache_env_check_paths(cache_env, slotted):
            _owned_dir_chain(str(path), rel, create=False)
        os.rmdir(tempfile.mkdtemp(dir=path))  # usable: an owned 0500 root is not
    except (OSError, ValueError):  # ValueError: an invalid cache_env, refused again when it resolves
        return tempfile.mkdtemp(prefix="factonio-cache-"), CACHE_ROOT_WARNING
    return str(path), None


def cache_approval_key(root: Path, approval_key: Optional[str], approval: Optional[Mapping[str, Any]]) -> str:
    """The approval key keying the cache root: the caller's, else the verdict's, else the checkout's own."""
    held = approval.get("approval_key") if isinstance(approval, Mapping) else None
    return approval_key or (held if isinstance(held, str) and held else resolve_approval_key(root))


INUSE_LOCK = ".inuse.lock"


def hold_inuse_lock(root: str) -> Optional[int]:
    """A descriptor holding a shared ``flock`` on ``root``'s `INUSE_LOCK` (created ``0600``, ``O_NOFOLLOW``, waiting
    while `cache_gc` prunes) once it is still the regular file named there, else ``None``: the root was pruned (renamed
    away) meanwhile or the lock is unusable."""
    lock = os.path.join(root, INUSE_LOCK)
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        held, named = os.fstat(fd), os.lstat(lock)
        if stat.S_ISREG(held.st_mode) and (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino):
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


@contextlib.contextmanager
def cache_root_scope(root: Path, cache_env: Optional[Mapping[str, str]], approval_key: Optional[str] = None,
                     approval: Optional[Mapping[str, Any]] = None, shared: Optional[str] = None, *,
                     slotted: Optional[Collection[str]] = None,
                     dep_store: bool = False) -> Iterator[tuple[Optional[str], list[str]]]:
    """``(cache root, warnings)`` shared by everything one call runs: ``(shared, [])`` when the caller already holds
    its invocation's root (setup, hooks and read-only probes of one check share ONE root, fallback included),
    ``(None, [])`` without ``cache_env`` unless the ``dep_store`` (``dep_cache`` snapshots) lives below it, else
    `persistent_cache_root` of `cache_approval_key` (validated against every ``cache_env`` path and ``slotted`` slot
    before any consumer runs) held in use (`hold_inuse_lock`, so ``cache prune`` keeps it) until the scope exits, or a
    throwaway fallback removed when the scope exits (warned about only with a ``cache_env``)."""
    if shared is not None or not (cache_env or dep_store):
        yield shared, []
        return
    path, warning = persistent_cache_root(cache_approval_key(root, approval_key, approval), cache_env, slotted)
    inuse = None if warning is not None else hold_inuse_lock(path)
    if warning is None and inuse is None:
        path, warning = tempfile.mkdtemp(prefix="factonio-cache-"), CACHE_ROOT_WARNING
    try:
        yield path, [warning] if warning is not None and cache_env else []
    finally:
        if inuse is not None:
            os.close(inuse)
        if warning is not None:
            facade().shutil.rmtree(path, ignore_errors=True)


def revalidate_cache_root(cache_root: str) -> None:
    """``ValueError`` unless ``cache_root`` (and, for a persistent root, its ``caches/`` parent) is still
    `_check_owned_dir`: an earlier command may have replaced it after `cache_root_scope` validated it."""
    parts = [cache_root]
    if Path(cache_root).parent == cache_root_path(get_root_hermes_home_path(), "").parent:
        parts.insert(0, os.path.dirname(cache_root))
    try:
        for part in parts:
            _check_owned_dir(part)
    except OSError as exc:
        raise ValueError("the cache_env root was replaced; nothing was resolved below it") from exc


def cache_env_vars(session: Optional[EnvSession], cache_env: Optional[Mapping[str, str]], cache_root: Optional[str],
                   cwd: Path) -> dict[str, str]:
    """`session_cache_env` of ``cache_env`` below ``cache_root`` (its `container_cache_dir` in a container
    session) once `revalidate_cache_root`; ``{}`` without either."""
    if not cache_env or cache_root is None:
        return {}
    revalidate_cache_root(cache_root)
    cache_dir = container_cache_dir(cache_root) if is_container_session(session) else cache_root
    return session_cache_env(session, cache_env, cache_dir, cwd)


def is_real_dir_under(base: Path, rel: str) -> bool:
    """Whether ``rel`` is ``"."`` or a real (never symlinked) directory chain below ``base``."""
    return rel == "." or is_real_file_under(base, rel, stat.S_ISDIR)


def execution_approval_kwargs(manifest: Any, steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The `require_harness_approved` keywords covering setup and its environment: a v2 ``setup_command`` argv, or
    for schema v3 the ``setup_steps`` plus the ``cache_env`` / ``runtime`` every setup step and hook runs under and
    the `dep_cache_identity` that decides which steps are served from a snapshot."""
    if not is_v3_plus_manifest(manifest):
        return {"setup_command": steps[0]["argv"]} if steps else {}
    return {"setup_steps": [dict(s) for s in steps] or None, "cache_env": manifest.get("cache_env"),
            "runtime": active_runtime(manifest), "dep_cache": dep_cache_identity(manifest)}


def _setup_step(root: Path, idx: int, step: Mapping[str, Any], remaining: float, env: dict[str, str],
                session: Optional[EnvSession], opt_outs: Collection[str]) -> tuple[dict[str, Any], Optional[str]]:
    """``(command result, precondition error)`` of one setup step; nothing runs when the wall budget is spent or
    its ``cwd`` is not a real directory below ``root``."""
    skipped = {"exit_code": None, "ok": False, "timed_out": remaining <= 0, "stdout": "", "stderr": ""}
    if remaining <= 0:
        return skipped, f"setup_steps[{idx}] did not start: the setup_timeout budget is exhausted"
    if not is_real_dir_under(root, step["cwd"]):
        return skipped, f"setup_steps[{idx}].cwd is not a real directory in the checkout (missing or a symlink)"
    return session_command(session, list(step["argv"]), root / step["cwd"], remaining, env, opt_outs), None


def run_setup_steps(root: Path, steps: Sequence[Mapping[str, Any]], timeout: int | float, *,
                    cache_env: Optional[Mapping[str, str]] = None, legacy: bool = False,
                    runner_session: Optional[EnvSession] = None, approval_key: Optional[str] = None,
                    approval: Optional[dict[str, Any]] = None, cache_root: Optional[str] = None,
                    cache_env_opt_outs: Optional[Collection[str]] = None,
                    slotted_cache_env: Optional[Collection[str]] = None) -> dict[str, Any]:
    """Run validated ``steps`` once, in order, with ``shell=False`` under one ``timeout`` wall budget, stopping at the
    first failure, in the caller's ``runner_session`` (whose opener already validated, gate-checked and approved
    them; a held ``approval`` verdict is re-checked against the live manifest's steps, raw ``cache_env`` and
    ``runtime``, else nothing runs). Standalone (no ``runner_session``) runs nothing (`STANDALONE_SETUP_ERROR`) unless ``steps`` and
    ``cache_env`` are the discovered valid manifest's own and the owner approved them with its active ``runtime``
    (``approval_key`` / ``approval`` as in `run_doctor_default`); they then run in ONE session of that runtime
    (`runner_session_scope`) and fail closed when they changed the host-side `setup_state_snapshot`.
    ``cache_env`` resolves below the persistent per-repository `cache_root_scope` root (``warnings`` names a
    throwaway fallback), or below the caller's in-session ``cache_root``. ``label`` names the failed step (``setup_command`` for a ``legacy`` v2 manifest),
    ``error`` a precondition failure (spent budget, a missing or symlinked ``cwd``) where nothing ran, and
    ``stdout`` / ``stderr`` the failed step's output tails. Every ``cache_env_opt_outs`` name (default: the
    discovered manifest's; standalone: always its own) is unset in each step (`without_opt_outs`). Setup holds a
    ``slot-<n>`` of each ``slotted_cache_env`` name exactly as a hook does (`hook_cache_vars`; standalone: always
    the manifest's own slotted names)."""
    if runner_session is None:
        return _run_standalone_setup(Path(root), steps, timeout, (cache_env, legacy), (approval_key, approval))
    manifest = discover_harness(root)["manifest"]
    if approval is not None:
        try:
            enforce_harness_approval(root, approval=approval, **execution_approval_kwargs(manifest, steps))
        except HarnessApprovalError as exc:
            return refused_setup(str(exc), legacy, time.monotonic())
    if cache_env_opt_outs is None:
        cache_env_opt_outs = effective_cache_env_opt_outs(manifest)
    return _run_setup_in_session(root, steps, timeout, cache_env, legacy, runner_session,
                                 (approval_key, approval, cache_root), opt_outs=cache_env_opt_outs,
                                 slotted=slotted_cache_env, manifest=manifest)


STANDALONE_SETUP_ERROR = "setup did not run: {}"


def standalone_setup_refusal(root: Path, manifest: Any, steps: Sequence[Mapping[str, Any]],
                             cache_env: Optional[Mapping[str, str]], approval: tuple[Optional[str], Any]
                             ) -> Optional[str]:
    """Why standalone ``steps`` must not run in ``root`` (host-side, before any session opens), else None: no valid
    manifest, ``steps`` / ``cache_env`` other than the manifest's own setup and effective ``cache_env``, or no owner
    approval of them and the active ``runtime`` (``approval`` is ``(approval_key, verdict)``)."""
    problems = validate_manifest(manifest) if isinstance(manifest, dict) else ["no valid harness.json was found"]
    if problems:
        return f"harness.json is invalid ({'; '.join(problems)})"
    if [{"cwd": s.get("cwd"), "argv": list(s.get("argv") or [])} for s in steps] != normalize_setup_steps(manifest):
        return "the setup steps are not the harness manifest's own"
    if cache_env is not None and dict(cache_env) != effective_stack_metadata(manifest)["cache_env"]:
        return "cache_env is not the harness manifest's effective cache_env"
    try:
        enforce_harness_approval(root, approval=approval[1], approval_key=approval[0],
                                 **execution_approval_kwargs(manifest, steps))
    except HarnessApprovalError as exc:
        return str(exc)
    return None


def _run_standalone_setup(root: Path, steps: Sequence[Mapping[str, Any]], timeout: int | float,
                          env: tuple[Optional[Mapping[str, str]], bool], approval: tuple[Optional[str], Any]
                          ) -> dict[str, Any]:
    started = time.monotonic()
    cache_env, legacy = env
    manifest = discover_harness(root)["manifest"]
    why = standalone_setup_refusal(root, manifest, steps, cache_env, approval)
    res = why if why is not None else _guarded_standalone_setup(root, manifest, steps, timeout, (legacy, approval))
    return res if not isinstance(res, str) else refused_setup(res, legacy, started)


def refused_setup(why: str, legacy: bool, started: float) -> dict[str, Any]:
    """The failed setup result of a refusal (`STANDALONE_SETUP_ERROR` of ``why``) where nothing ran."""
    # ``ran: True`` so `normalize_setup_receipt` reads the refusal as a failure, never as a skipped setup
    return {"ran": True, "ok": False, "status": "fail", "exit_code": None, "timed_out": False,
            "label": "setup_command" if legacy else "setup_steps", "error": STANDALONE_SETUP_ERROR.format(why),
            "stdout": "", "stderr": "", "duration_s": round(time.monotonic() - started, 3)}


def _guarded_standalone_setup(root: Path, manifest: dict[str, Any], steps: Sequence[Mapping[str, Any]],
                              timeout: int | float, opts: tuple[bool, tuple[Optional[str], Any]]
                              ) -> dict[str, Any] | str:
    """The setup result of approved ``steps`` run in ONE `runner_session_scope` session, else why it failed closed:
    an unreadable host-side `setup_state_snapshot`, a session failure, or a setup that changed that snapshot."""
    legacy, approval = opts
    is_git = is_git_repo_path(root)
    before = setup_state_snapshot(root, is_git)
    if before is None:
        return f"the checkout (git metadata, tracked files or {HARNESS_DIR_NAME}/) could not be snapshotted"
    try:
        with runner_session_scope(root, manifest, None) as session:
            effective = effective_stack_metadata(manifest)
            res = _run_setup_in_session(root, steps, timeout, effective["cache_env"], legacy, session, approval,
                                        opt_outs=effective_cache_env_opt_outs(manifest),
                                        slotted=effective["slotted_cache_env"], manifest=manifest)
    except EnvRunnerError as exc:
        return SESSION_FAILED_ERROR.format(exc)
    mutation = setup_mutation(root, is_git, before) if res["ok"] else None
    return mutation or res


def _run_setup_in_session(root: Path, steps: Sequence[Mapping[str, Any]], timeout: int | float,
                          cache_env: Optional[Mapping[str, str]], legacy: bool,
                          runner_session: EnvSession, approval: tuple[Any, ...], *,
                          opt_outs: Collection[str] = (), slotted: Optional[Collection[str]] = None,
                          manifest: Any = None) -> dict[str, Any]:
    """Run ``steps`` in order in ``runner_session`` (`DepCacheRequest`: a step a ``manifest`` ``dep_cache`` tree
    matches may be served from a copy-on-write snapshot instead) and return the raw setup result with its
    ``dep_cache`` receipt field."""
    started = time.monotonic()
    out: dict[str, Any] = {"ran": True, "ok": True, "status": "pass", "exit_code": 0, "timed_out": False,
                           "label": None, "error": None, "stdout": "", "stderr": ""}
    dep_store = is_v3_plus_manifest(manifest) and manifest.get("dep_cache") is not None
    with cache_root_scope(Path(root), cache_env, *approval, slotted=slotted, dep_store=dep_store) as (
            cache_root, warnings), \
            tempfile.TemporaryDirectory(prefix="factonio-setup-caches-", ignore_cleanup_errors=True) as scratch:
        out["warnings"] = warnings
        try:
            with hook_cache_vars(runner_session, cache_env, cache_root, scratch, root, slotted) as cache_vars:
                env = without_opt_outs(minimal_subprocess_env({**SETUP_ENV_DEFAULTS, **cache_vars}), opt_outs)

                def run_step(idx: int) -> tuple[dict[str, Any], Optional[str]]:
                    remaining = timeout - (time.monotonic() - started)
                    return _setup_step(root, idx, steps[idx], remaining, env, runner_session, opt_outs)

                request = dep_cache_request(Path(root), steps, manifest, (runner_session, env, opt_outs),
                                            (cache_root, {k: (cache_env or {}).get(k) for k in cache_vars}),
                                            cache_approval_key(Path(root), approval[0], approval[1]),
                                            (started, timeout))
                failed, out["dep_cache"] = facade().setup_with_dep_cache(request, run_step)
        except EnvRunnerError as exc:  # the session broke once setup started: a failed (never skipped) setup
            failed = (None, {"exit_code": None, "timed_out": False}, f"the runtime session failed: {exc}")
        except ValueError as exc:  # e.g. a persistent cache entry symlinked out of the root: nothing ran
            failed = (None, {"exit_code": None, "timed_out": False}, f"setup did not run: {exc}")
        if failed is not None:
            idx, res, error = failed
            out.update(ok=False, status="fail", exit_code=res["exit_code"], timed_out=res["timed_out"] is True,
                       label="setup_command" if legacy else "setup_steps" if idx is None else f"setup_steps[{idx}]",
                       error=error, stdout=res.get("stdout") or "", stderr=res.get("stderr") or "")
    return {**out, "duration_s": round(time.monotonic() - started, 3)}


class DepCacheRequest(NamedTuple):
    """The facts `dep_snapshot.setup_with_dep_cache` needs for one setup, gathered here so the copy-on-write shell
    never imports this module: the checkout ``root`` and its ``steps``; the raw ``dep_cache``, its Stack Packs'
    default ``pack_trees`` and the effective ``regenerable_dirs`` (``dep_cache`` is ``None`` when off or not schema
    v3); the ``runner`` id and raw ``runtime``; the ``store`` (``{cache_dir}/deps``, ``None`` when this run's cache
    root fell back to a throwaway directory: ``store_unusable``); the ``approval_key``; the step
    ``env`` and the approved ``{cache_dir}`` template of each of its ``cache_env`` names; the ``(started, timeout)``
    wall ``budget``; ``run_command(argv, cwd, timeout)`` for probes in the step's session and environment; whether
    that session is a ``container``; the read-only ``git(root, args, timeout=)`` probe; ``is_real_dir(root, rel)``;
    the symlink-safe ``remove(path)``; and ``state()``, the `setup_state_snapshot` the setup mutation guards
    compare (``None`` when unreadable)."""

    root: Path
    steps: Sequence[Mapping[str, Any]]
    dep_cache: Any
    pack_trees: list[dict[str, Any]]
    regenerable_dirs: list[str]
    runner: str
    runtime: Any
    store: Optional[Path]
    approval_key: str
    env: dict[str, str]
    cache_env: dict[str, Optional[str]]
    budget: tuple[float, int | float]
    run_command: Callable[[list[str], Path, float], dict[str, Any]]
    container: bool
    git: Callable[..., Any]
    is_real_dir: Callable[[Path, str], bool]
    remove: Callable[[Path], bool]
    state: Callable[[], Optional[tuple[Any, ...]]]


def dep_cache_request(root: Path, steps: Sequence[Mapping[str, Any]], manifest: Any,
                      run: tuple[Optional[EnvSession], dict[str, str], Collection[str]],
                      cache: tuple[Optional[str], dict[str, Optional[str]]], approval_key: str,
                      budget: tuple[float, int | float]) -> DepCacheRequest:
    """The `DepCacheRequest` of one setup run in ``run`` (``(session, step env, opt_outs)``) under ``cache``
    (``(the run's `cache_root_scope` root, its cache names' templates)``): no store unless that root is the persistent
    `cache_root_path` of ``approval_key`` (or the run resolves no ``cache_env``)."""
    session, env, opt_outs = run
    cache_root, cache_templates = cache
    persistent = cache_root_path(get_root_hermes_home_path(), approval_key)
    store = persistent / "deps" if cache_root is None or Path(cache_root) == persistent else None
    on = is_v3_plus_manifest(manifest) and manifest.get("dep_cache") is not None
    try:
        regenerable = list(effective_stack_metadata(manifest)["regenerable_dirs"]) if on else []
    except ValueError:  # an invalid manifest never reaches setup; nothing is cached either way
        on, regenerable = False, []
    runner = runtime_runner(manifest) or "invalid"

    def run_command(argv: list[str], cwd: Path, timeout: float) -> dict[str, Any]:
        return session_command(session, argv, cwd, timeout, env, opt_outs)

    return DepCacheRequest(
        root, steps, manifest["dep_cache"] if on else None, effective_pack_dep_trees(manifest) if on else [],
        regenerable, runner, active_runtime(manifest), store, approval_key, env, cache_templates, budget, run_command,
        is_container_session(session) or runner == CONTAINER_RUNNER,
        facade()._git_ro, is_real_dir_under, facade()._remove_temp_dir,
        lambda: setup_state_snapshot(root, is_git_repo_path(root)))


def _owned_worktree(path: str | Path) -> dict[str, Any]:
    """``{entry, root, approval_key, manifest, steps}`` of a registered checkout or one of its listed Worktrees
    (`find_worktree_owner`) once its valid `.factonio/` setup, ``cache_env`` and ``runtime`` match the owner approval
    of ``repo:<slug>`` (never a ``path:`` key); ``ValueError`` (naming `hermes factonio harness approve <slug>` when
    unapproved) otherwise. Read-only: no approval is created, changed or revoked."""
    entry, root = find_worktree_owner(path)
    key = f"repo:{entry['slug']}"
    info = discover_harness(root)
    manifest = info["manifest"]
    problems = [info["manifest_error"]] if info["unreadable"] or info["manifest_error"] else \
        validate_manifest(manifest) if isinstance(manifest, dict) else []
    if problems:
        raise ValueError(f"harness.json is invalid ({'; '.join(map(str, problems))}); nothing was run")
    steps = normalize_setup_steps(manifest) if isinstance(manifest, dict) else []
    verdict = require_harness_approved(root, approval_key=key, snapshot=(manifest, info.get("verify_md_text")),
                                       **execution_approval_kwargs(manifest, steps))
    if verdict["approved"] is not True:
        raise ValueError(verdict["error"])
    return {"entry": entry, "root": root, "approval_key": key, "manifest": manifest, "steps": steps}


def _owned_label(owned: Mapping[str, Any]) -> str:
    return str(owned["entry"].get("repo") or owned["entry"]["slug"])


def harness_env(path: str | Path) -> dict[str, Any]:
    """The owner-approved effective ``cache_env`` of a registered checkout or one of its Worktrees resolved below the
    Repository's persistent ``{cache_dir}`` (`_owned_worktree`): ``{ok, repo, approval_key, cache_root, env, omitted,
    warnings}``. Slotted names and ``null`` opt-outs are only ``omitted`` (``"slotted"`` / ``"opt_out"``); an unusable
    cache root yields no ``env`` and `CACHE_ROOT_WARNING`."""
    owned = _owned_worktree(path)
    manifest = owned["manifest"]
    effective = effective_stack_metadata(manifest)
    slotted = set(effective["slotted_cache_env"])
    omitted = {**dict.fromkeys(effective_cache_env_opt_outs(manifest), "opt_out"), **dict.fromkeys(slotted, "slotted")}
    out: dict[str, Any] = {"ok": True, "repo": _owned_label(owned), "approval_key": owned["approval_key"],
                           "cache_root": None, "env": {}, "omitted": dict(sorted(omitted.items())), "warnings": []}
    if not effective["cache_env"]:
        return out
    cache_root, warning = persistent_cache_root(owned["approval_key"], effective["cache_env"], slotted)
    if warning is not None:
        facade().shutil.rmtree(cache_root, ignore_errors=True)
        return {**out, "warnings": [warning]}
    shared = {k: v for k, v in effective["cache_env"].items() if k not in slotted}
    return {**out, "cache_root": cache_root, "env": dict(sorted(resolve_cache_env(shared, cache_root).items()))}


def harness_setup(path: str | Path, timeout: Optional[int | float] = None) -> dict[str, Any]:
    """Run the `_owned_worktree` setup once under ``repo:<slug>`` (the standalone `run_setup_steps` path: approval
    re-check, one session of the active ``runtime``, persistent caches and slots, `setup_state_snapshot` guard) within
    ``timeout`` (default: the manifest's ``setup_timeout``): ``{ok, repo, approval_key, setup, label, error, warnings,
    stdout, stderr}`` with the fixed-key `normalize_setup_receipt` ``setup``."""
    owned = _owned_worktree(path)
    manifest, steps = owned["manifest"], owned["steps"]
    res: dict[str, Any] = {}
    if steps:
        budget = validate_setup_timeout(timeout if timeout is not None
                                        else manifest.get("setup_timeout", DEFAULT_SETUP_TIMEOUT))
        res = run_setup_steps(owned["root"], steps, budget, cache_env=effective_stack_metadata(manifest)["cache_env"],
                              legacy="setup_steps" not in manifest, approval_key=owned["approval_key"])
    receipt = normalize_setup_receipt(res)
    return {"ok": receipt["ok"], "repo": _owned_label(owned), "approval_key": owned["approval_key"], "setup": receipt,
            "label": res.get("label"), "error": res.get("error"), "warnings": list(res.get("warnings") or []),
            "stdout": tail(res.get("stdout")), "stderr": tail(res.get("stderr"))}


def _hook_command(hook: dict[str, Any], root: Path, hook_timeout: int, base_ref: Optional[str],
                  caches: tuple[str, Optional[str], Optional[Mapping[str, str]], Optional[Collection[str]]],
                  session: Optional[EnvSession], opt_outs: Collection[str] = (),
                  quarantined_tests: Optional[Sequence[str]] = None,
                  changed_files_file: Optional[str] = None) -> dict[str, Any]:
    """The command result of ``hook`` run in ``session`` (`hook_env`, ``quarantined_tests`` and
    ``changed_files_file`` exported) with its own
    throwaway `hook_cache_env` below
    ``scratch_dir`` and `hook_cache_vars` of ``cache_env`` below the shared ``cache_root`` (``caches`` is
    ``(scratch_dir, cache_root, cache_env, slotted)``) and every ``opt_outs`` name unset (`without_opt_outs`); a failed hook
    that never ran when those cannot resolve."""
    scratch_dir, cache_root, cache_env, slotted = caches
    with contextlib.ExitStack() as stack:
        try:
            cache_vars = stack.enter_context(hook_cache_vars(session, cache_env, cache_root, scratch_dir, root, slotted))
        except ValueError as exc:
            return {"command": hook["command"], "exit_code": None, "ok": False, "timed_out": False, "stdout": "",
                    "stderr": f"hook did not run: {exc}"}
        scratch = container_cache_dir(scratch_dir) if is_container_session(session) else scratch_dir
        env = without_opt_outs({**hook_cache_env(hook_env(hook, base_ref, quarantined_tests, changed_files_file), scratch), **cache_vars},
                               opt_outs)
        return session_command(session, hook["command"], root, hook_timeout, env, opt_outs)


def _execute_hook(hook: dict[str, Any], root: Path, hook_timeout: int, base_ref: Optional[str],
                  cache_dirs: tuple[str, Optional[str]], progress_cb: Optional[ProgressCallback],
                  cache_env: Optional[Mapping[str, str]] = None, session: Optional[EnvSession] = None,
                  opt_outs: Collection[str] = (), slotted: Optional[Collection[str]] = None,
                  as_of: Optional[date] = None, changed_files_file: Optional[str] = None) -> dict[str, Any]:
    """One hook's result (``changed_files_file``: `write_changed_files_file`). A hook declaring ``report`` is gated on the host around its command: an entry already at
    the report path fails it without running the command (`check_preexisting_report`); afterwards it passes only when
    the command passed and `gate_report` passed, and its result gains the ``report`` object (absent otherwise). A
    report declaring ``quarantined_tests`` hands the ids active on the host UTC day ``as_of`` to the command
    (`hook_env`) and is gated on that same day; the exit code stays authoritative. A hook declaring ``flake_runs``
    runs `run_flake_attempts` (each attempt with the full ``hook_timeout``, report re-checked and consumed every
    time); it passes only when no attempt diverged and the attempts passed, and its result gains ``flake_runs``."""
    public = _hook_public(hook, hook_timeout)
    emit_progress(progress_cb, {"event": "hook_started", **public})
    config = report_config(hook)
    quarantined = active_quarantined_tests(config, as_of) if config is not None and config.quarantined_tests else None

    def attempt() -> tuple[dict[str, Any], Optional[dict[str, Any]], Optional[str]]:
        blocked = check_preexisting_report(root, config) if config is not None else None
        res = _hook_command(hook, root, hook_timeout, base_ref, (*cache_dirs, cache_env, slotted), session,
                            opt_outs, quarantined, changed_files_file) if blocked is None else {
            "command": hook["command"], "exit_code": None, "ok": False, "timed_out": False, "stdout": "", "stderr": ""}
        meta: dict[str, Any] = {}
        report = blocked if blocked is not None or config is None else gate_report(
            root, config, timed_out=res["timed_out"] is True, base_ref=base_ref, as_of=as_of, outcome_meta=meta)
        return res, report, meta.get("findings_digest")

    started = time.monotonic()
    flake: Optional[dict[str, Any]] = None
    if "flake_runs" in hook:
        res, report, flake = run_flake_attempts(attempt, int(hook["flake_runs"]))
    else:
        res, report, _ = attempt()
    duration = round(time.monotonic() - started, 3)
    entry = {"name": hook["name"], "kind": hook["kind"], "optional": hook["optional"], **res,
             "timeout_s": hook_timeout, "duration_s": duration}
    if report is not None:  # never let a passing report override a failing command
        entry.update(ok=res["ok"] is True and report["ok"] is True, report=report)
    if flake is not None:  # a flaky hook fails even when its last attempt passed
        entry.update(ok=entry["ok"] is True and not flake["flaky"], flake_runs=flake)
    emit_progress(progress_cb, {"event": "hook_finished", **public, "ok": entry["ok"] is True, "duration_s": duration})
    return entry


def attempt_outcome(res: Mapping[str, Any], report: Optional[Mapping[str, Any]],
                    findings_digest: Optional[str] = None) -> tuple[bool, Any, Any, tuple[str, ...]]:
    """The outcome signature ``(ok, failures, errors, failing)`` of one hook attempt: whether the command (and its
    report, when declared) passed, the report's ``failures`` / ``errors`` metrics (``None`` when absent) and
    ``failing``: the report's pre-truncation ``findings_digest`` (`gate_report` ``outcome_meta``) when given, else the
    sorted messages of its capped findings, so two attempts compare by outcome, never by output or timing."""
    ok = res.get("ok") is True and (report is None or report.get("ok") is True)
    raw_metrics, raw_findings = (report.get("metrics"), report.get("findings")) if report is not None else ({}, [])
    metrics: Mapping[str, Any] = raw_metrics if isinstance(raw_metrics, dict) else {}
    findings: list[Any] = raw_findings if isinstance(raw_findings, list) else []
    failing = (f"findings_digest:{findings_digest}",) if findings_digest is not None else tuple(
        sorted(str(f.get("message")) for f in findings if isinstance(f, dict)))
    return ok, metrics.get("failures"), metrics.get("errors"), failing


def run_flake_attempts(attempt: Callable[[], tuple[dict[str, Any], Optional[dict[str, Any]], Optional[str]]],
                       runs: int) -> tuple[dict[str, Any], Optional[dict[str, Any]], dict[str, Any]]:
    """Run ``attempt`` (``(res, report, findings_digest)``) up to ``runs`` times in sequence, stopping at the first
    attempt whose `attempt_outcome` differs from the first one's: ``(res, report, flake)`` of the last attempt run, with ``flake`` =
    ``{requested, executed, flaky, outcomes}`` (one ``{attempt, ok, exit_code, failures, errors}`` per attempt).
    Each attempt gets the hook's full timeout; a report hook re-checks and consumes its report every attempt."""
    outcomes: list[dict[str, Any]] = []
    first: Optional[tuple[bool, Any, Any, tuple[str, ...]]] = None
    flaky = False
    for number in range(1, runs + 1):
        res, report, findings_digest = attempt()
        outcome = attempt_outcome(res, report, findings_digest)
        outcomes.append({"attempt": number, "ok": outcome[0], "exit_code": res.get("exit_code"),
                         "failures": outcome[1], "errors": outcome[2]})
        first = outcome if first is None else first
        if outcome != first:
            flaky = True
            break
    return res, report, {"requested": runs, "executed": len(outcomes), "flaky": flaky, "outcomes": outcomes}


def run_harness_hooks(
    repo_path: str | Path,
    *,
    hooks: Optional[list[dict[str, Any]]] = None,
    kinds: Optional[list[str]] = None,
    timeout: int = DEFAULT_HOOK_TIMEOUT,
    base_ref: Optional[str] = None,
    progress_cb: Optional[ProgressCallback] = None,
    parallel_hooks: bool = False,
    approval_key: Optional[str] = None,
    approval: Optional[dict[str, Any]] = None,
    cache_env: Optional[Mapping[str, str]] = None,
    runner_session: Optional[EnvSession] = None,
    cache_root: Optional[str] = None,
    cache_env_opt_outs: Optional[Collection[str]] = None,
    slotted_cache_env: Optional[Collection[str]] = None,
) -> dict[str, Any]:
    """Run target-repo hooks in ``repo_path``; ``ok`` is False only when a required hook fails or the session this
    call opened failed (its `SESSION_FAILED_ERROR` in ``error``; nothing ran after a failed startup, and after a failed
    hook no queued hook starts while those that already finished stay in the report). Fails closed
    (`HarnessApprovalError`, nothing run) unless the owner approved the live harness digest of ``approval_key``
    (default: the checkout's key), every selected hook command, explicit ``hooks`` included, and the discovered
    manifest's active ``runtime``; ``approval`` is a verdict the caller already holds (`enforce_harness_approval`).
    Hooks run in the caller's ``runner_session``, else in ONE session of that runtime opened after approval
    (`runner_session_scope`). ``base_ref``
    reaches every hook as `FACTONIO_BASE_REF` so changed-file hooks diff against the PR base, and on a non-container
    session as the read-only list `FACTONIO_CHANGED_FILES_FILE` (`write_changed_files_file`). ``parallel_hooks``
    (or `FACTONIO_PARALLEL_HOOKS=1`) runs each ``exclusive`` hook alone, then the others in a bounded thread pool
    (`hook_schedule`); the report keeps manifest order. Each hook
    gets its own throwaway bytecode / mypy / Ruff cache directory (`hook_cache_env`), removed afterwards; the
    schema-v3 ``cache_env`` templates (default: `effective_stack_metadata` of the discovered manifest when ``hooks``
    is None, else none) resolve below the caller's ``cache_root``, else ONE `cache_root_scope` root shared by every
    hook, keyed by ``approval_key`` (else ``approval``'s key, else the checkout's); its fallback warning leads
    ``warnings``. Each hook holds its own persistent slot of each ``slotted_cache_env`` cache (default: the
    discovered manifest's when ``cache_env`` is too, else `parallel_unsafe_cache_env_keys`; `hook_cache_vars`); a
    hook whose ``cache_env`` cannot resolve fails without running, the others still run.
    Every ``cache_env_opt_outs`` name (default: the discovered manifest's) is unset in each hook.

    Each result carries its effective ``timeout_s`` and monotonic wall ``duration_s``. ``progress_cb`` (optional,
    best effort; serialized under parallel runs) receives ``hooks_planned`` once, then ``hook_started`` /
    ``hook_finished`` per hook; events carry only the public ``name`` / ``kind`` / ``optional`` / ``timeout_s``
    (+ ``ok`` / ``duration_s``), never commands or output."""
    root = Path(repo_path).expanduser()
    base_ref = validate_ref(base_ref) if base_ref is not None else None
    as_of = datetime.now(timezone.utc).date()  # the one host UTC day every quarantine of this run is judged on
    manifest = discover_harness(root)["manifest"]
    if cache_env is None and hooks is None:
        effective = effective_stack_metadata(manifest)
        cache_env = effective["cache_env"]
        slotted_cache_env = effective["slotted_cache_env"] if slotted_cache_env is None else slotted_cache_env
    hook_list = selected_hooks(root, hooks, kinds, manifest)
    opt_outs = effective_cache_env_opt_outs(manifest) if cache_env_opt_outs is None else cache_env_opt_outs
    verdict = enforce_harness_approval(root, approval=approval, approval_key=approval_key, hooks=hook_list,
                                       **execution_approval_kwargs(manifest, []))
    planned = [(hook, int(hook.get("timeout") or timeout)) for hook in hook_list]
    emit_progress(progress_cb, {"event": "hooks_planned", "hooks": [_hook_public(h, t) for h, t in planned]})
    parallel = resolve_parallel_hooks(parallel_hooks, os.environ.get(PARALLEL_HOOKS_ENV)) and len(planned) > 1
    if parallel and progress_cb is not None:
        progress_cb = serialized_progress(progress_cb)
    aborted, lock = threading.Event(), threading.Lock()
    completed: dict[int, dict[str, Any]] = {}  # manifest index -> result of each hook that finished
    cache_warnings: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="factonio-hook-caches-", ignore_cleanup_errors=True) as caches, \
                cache_root_scope(root, cache_env, approval_key, verdict, cache_root, slotted=slotted_cache_env) as (
                    shared_root, cache_warnings), \
                runner_session_scope(root, manifest, runner_session, base_ref=base_ref) as session:
            changed_list = write_changed_files_file(root, manifest, base_ref, session, caches)

            def run(indexed: tuple[int, tuple[dict[str, Any], int]]) -> None:
                index, (hook, hook_timeout) = indexed
                if aborted.is_set():  # the session failed: no queued hook starts on it
                    return
                try:
                    entry = _execute_hook(hook, root, hook_timeout, base_ref,
                                          (os.path.join(caches, str(index)), shared_root), progress_cb,
                                          cache_env, session, opt_outs, slotted_cache_env, as_of, changed_list)
                except EnvRunnerError:
                    aborted.set()
                    raise
                with lock:
                    completed[index] = entry

            for batch in hook_schedule(hook_list, parallel):
                if len(batch) == 1:
                    run((batch[0], planned[batch[0]]))
                    continue
                workers = max(1, min(len(batch), os.cpu_count() or 1, MAX_PARALLEL_HOOKS))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    list(pool.map(run, [(index, planned[index]) for index in batch]))
    except EnvRunnerError as exc:
        done = summarize_hook_results([completed[i] for i in sorted(completed)], cache_warnings)
        return {**done, "ok": False, "error": owned_session_failure(exc, runner_session)}
    return summarize_hook_results([completed[i] for i in sorted(completed)], cache_warnings)


def run_doctor_default(root: Path, commands: list[str], timeout: int = DEFAULT_HOOK_TIMEOUT, *,
                       approval_key: Optional[str] = None, approval: Optional[dict[str, Any]] = None,
                       runner_session: Optional[EnvSession] = None) -> dict[str, Any]:
    """Run Doctor ``commands`` in ``root`` after the owner-approval check of `run_harness_hooks` (commands and the
    active ``runtime``), in ``runner_session`` or ONE session of that runtime (``ok`` False, ``error`` set, when that
    own session fails)."""
    manifest = discover_harness(root)["manifest"]
    enforce_harness_approval(root, approval=approval, approval_key=approval_key, doctor_commands=commands,
                             runtime=active_runtime(manifest))
    try:
        with runner_session_scope(root, manifest, runner_session) as session:
            results = [session_command(session, cmd, root, timeout) for cmd in commands]
    except EnvRunnerError as exc:
        return {"ok": False, "ran": 0, "results": [], "error": owned_session_failure(exc, runner_session)}
    return {"ok": all(r["ok"] for r in results), "ran": len(results), "results": results}


def path_fingerprint(path: Path) -> tuple[Any, ...]:
    """`lstat`-based identity of one path (never following a symlink): regular files and directories include their
    permission bits (a `chmod` is a mutation); regular files also include a SHA-256."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return ("missing",)
    except OSError as exc:
        return ("error", exc.errno)
    if stat.S_ISLNK(st.st_mode):
        return ("link", os.readlink(path))
    if stat.S_ISDIR(st.st_mode):
        return ("dir", stat.S_IMODE(st.st_mode))
    if not stat.S_ISREG(st.st_mode):
        return ("other", stat.S_IFMT(st.st_mode))
    digest = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    except OSError as exc:
        return ("error", exc.errno)
    return ("reg", stat.S_IMODE(st.st_mode), st.st_size, st.st_mtime_ns, digest.hexdigest())


def read_confined_file(root: Path, rel: str, limit: Optional[int] = None) -> bytes:
    """Bytes (up to ``limit``) of the regular file at the normalized repo-relative ``rel`` below the real ``root``,
    opened one component at a time with ``O_NOFOLLOW`` relative to its parent's descriptor: every ancestor must be a
    real directory and the leaf a regular file (`os.fstat`), so a symlink anywhere below ``root`` or a swap after a
    check never leads outside it. ``OSError`` otherwise; callers validate ``rel`` (`validate_repo_file_path`)."""
    *parents, leaf = rel.split("/")
    fd = _open_dir_chain(os.path.realpath(root), parents)
    try:
        file_fd = os.open(leaf, os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(file_fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            raise OSError(errno.EINVAL, f"{rel} is not a regular file")
        return fh.read() if limit is None else fh.read(limit)


def is_real_file_under(base: Path, rel: str, leaf: Callable[[int], bool] = stat.S_ISREG) -> bool:
    """Whether every ancestor of ``rel`` below ``base`` is a real directory and the leaf a real regular file (or
    whatever ``leaf`` accepts, e.g. `stat.S_ISLNK`)."""
    cur = base
    parts = rel.split("/")
    try:
        for n, comp in enumerate(parts):
            cur = cur / comp
            mode = os.lstat(cur).st_mode
            if not (leaf(mode) if n == len(parts) - 1 else stat.S_ISDIR(mode)):
                return False
    except OSError:
        return False
    return True


def dead_globs(manifest: Optional[dict[str, Any]], files: list[str]) -> list[dict[str, str]]:
    dead: list[dict[str, str]] = []
    if not manifest or not isinstance(manifest.get("feature_map"), list):
        return dead
    for feat in manifest["feature_map"]:
        if not isinstance(feat, dict):
            continue
        for pattern in str_list(feat.get("paths")):
            if pattern.strip() and not any(glob_matches(pattern, f) for f in files):
                dead.append({"feature": str(feat.get("id")), "glob": pattern})
    return dead


def verify_md_hook_errors(info: dict[str, Any]) -> list[str]:
    """Schema errors of hooks sourced from verify.md (no harness.json, or one without `hooks`), which
    `validate_manifest` never sees."""
    manifest = info.get("manifest")
    if not info.get("present") or not info.get("hooks") or (manifest is not None and manifest.get("hooks") is not None):
        return []
    errors = [f"{VERIFY_MD_NAME} {e}" for e in hook_report_version_errors(manifest, info["hooks"])]
    try:
        validate_hooks(info["hooks"])
    except ValueError as exc:
        return [*errors, f"{VERIFY_MD_NAME} hooks invalid: {exc}"]
    return errors


def audit_base(root: Path, base_ref: Optional[str], manifest: Optional[dict[str, Any]]) -> tuple[Optional[str], str]:
    if base_ref:
        ref = validate_ref(base_ref)
        sha = resolve_commit(root, ref)
        if not sha:
            raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {root}")
        return sha, "base_ref"
    recorded = (manifest or {}).get("base_commit")
    if isinstance(recorded, str) and recorded.strip():
        sha = resolve_commit(root, recorded.strip())
        if sha:
            return sha, "harness.json base_commit"
    proc = facade()._git_ro(root, ["log", "-1", "--format=%H", "--", HARNESS_DIR_NAME])
    sha = proc.stdout.strip()
    if proc.returncode == 0 and sha:
        return sha, f"last commit touching {HARNESS_DIR_NAME}/"
    return None, "none"


def changed_files(
    root: Path, base_sha: Optional[str], *, include_harness_dir: bool = False, trust_filemode: bool = False,
    failed: Optional[list[str]] = None, regenerable_dirs: Sequence[str] = (),
) -> list[str]:
    """Paths changed in ``base_sha..HEAD`` plus the working tree; ``trust_filemode`` forces `core.filemode=true` so
    an exec-bit flip is never hidden by a repository's `core.filemode=false`. Each failing git probe is appended
    to ``failed`` when given. Untracked-only paths under ``regenerable_dirs`` (`pruned_path_filter`: build output)
    are dropped as noise; tracked and committed changes there are always kept."""
    failures = failed if failed is not None else []
    noise = pruned_path_filter((), regenerable_dirs)
    changed: set[str] = set()
    filemode = ["-c", "core.filemode=true"] if trust_filemode else []
    if base_sha:
        proc = facade()._git_ro(root, ["diff", "--name-only", "-z", "--no-renames", base_sha, "HEAD"], timeout=60)
        if proc.returncode == 0:
            changed.update(p for p in proc.stdout.split("\0") if p)
        else:
            failures.append("git diff")
    proc = facade()._git_ro(root, [*filemode, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"],
                   timeout=60)
    if proc.returncode == 0:
        changed.update(rec[3:] for rec in proc.stdout.split("\0")
                       if len(rec) > 3 and not (rec.startswith("??") and noise(rec[3:])))
    else:
        failures.append("git status")
    if include_harness_dir:
        return sorted(changed)
    return sorted(p for p in changed if not (p == HARNESS_DIR_NAME or p.startswith(HARNESS_DIR_NAME + "/")))


def frozen_baseline_base(root: Path, base_ref: Optional[str], base_sha: Optional[str]) -> Optional[str]:
    """Audit baseline for frozen files: ``base_ref`` when given, else the last commit touching `.factonio/`
    (baselines committed together with the harness are the frozen bar), else the audit base."""
    if base_ref:
        return base_sha
    proc = facade()._git_ro(root, ["log", "-1", "--format=%H", "--", HARNESS_DIR_NAME])
    sha = proc.stdout.strip()
    return sha if proc.returncode == 0 and sha else base_sha


def line_safe_path(path: str) -> bool:
    """Whether ``path`` is one strict-UTF-8 line: no ``\\n`` / ``\\r`` / NUL and no lone surrogate."""
    if "\n" in path or "\r" in path or "\x00" in path:
        return False
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def changed_files_payload(root: Path, base_ref: str, manifest: Any) -> Optional[bytes]:
    """The newline-terminated UTF-8 `changed_files` list against ``base_ref`` (`.factonio/` and untracked
    ``regenerable_dirs`` noise excluded), or None (fail safe: the hook runs its full suite) when ``base_ref`` does not
    resolve, the regenerable dirs are invalid, a git probe failed or any path is not `line_safe_path`."""
    base_sha = resolve_commit(root, base_ref)
    if base_sha is None:
        return None
    try:
        regenerable = effective_stack_metadata(manifest)["regenerable_dirs"]
    except ValueError:
        return None
    failures: list[str] = []
    paths = changed_files(root, base_sha, include_harness_dir=False, failed=failures, regenerable_dirs=regenerable)
    if failures or not all(line_safe_path(p) for p in paths):
        return None
    return ("\n".join(paths) + ("\n" if paths else "")).encode("utf-8")


def write_changed_files_file(root: Path, manifest: Any, base_ref: Optional[str], session: Optional[EnvSession],
                             scratch_dir: str) -> Optional[str]:
    """The absolute path of a fresh ``0o400`` `changed_files_payload` file in ``scratch_dir`` (removed with it) that
    every hook of one `run_harness_hooks` run shares as `CHANGED_FILES_FILE_ENV`; None without ``base_ref``, on a
    container session (the host scratch directory is not mounted there) or when the list fails safe."""
    payload = None if base_ref is None or is_container_session(session) else changed_files_payload(
        root, base_ref, manifest)
    if payload is None:
        return None
    path = os.path.join(os.path.realpath(scratch_dir), CHANGED_FILES_FILE_NAME)
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600), "wb") as fh:
            fh.write(payload)
            os.fchmod(fh.fileno(), 0o400)
    except OSError:  # an unwritable list fails safe like an unresolvable base: the hooks run their full suite
        logger.debug("factonio harness: could not write the changed-files list", exc_info=True)
        return None
    return path
