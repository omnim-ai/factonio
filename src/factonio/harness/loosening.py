"""Gate-loosening detection: stale `formal_spec` hooks, frozen baselines and weakened hooks / probes."""

from __future__ import annotations

import functools
import hashlib
import heapq
import itertools
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Sequence, TypeGuard

from ..foundation.git_cli import run_git_ro
from ..foundation.registries import STACK_PACK_REGISTRY, token_stack_ids
from ..foundation.vocabulary import DEPRECATED_HOOK_KINDS, is_v3_plus_manifest
from .gaps import gap_report, profile_signals
from .markdown import effective_hooks_and_phases, split_sections
from .profiles import storage_advisories
from .reports import report_loosening
from ..foundation.validators import validate_dep_cache
from .runtime import (
    changed_files,
    discover_harness,
    effective_pack_dep_trees,
    effective_stack_metadata,
    facade,
    head_commit,
    is_git_repo_path,
    is_real_file_under,
    list_repo_files,
    location_free_env,
    read_confined_file,
    resolve_commit,
    UNREADABLE_HARNESS_ERROR,
)
from .schema import (
    COVERED_FILE_MODES,
    FORMAL_SPEC_META_KEYS,
    GATE_LIST_KEYS,
    HARNESS_DIR_NAME,
    HARNESS_JSON_NAME,
    SKIP_DIRS,
    V4_SCHEMA_VERSION,
    VERIFY_MD_NAME,
    any_match,
    concrete_prefix_match,
    could_prefix_match,
    covered_content_digest,
    covered_digest_fresh,
    covered_file_mode,
    formal_spec_hooks,
    frozen_baseline_globs,
    gap_waiver_label,
    glob_matches,
    is_str_list,
    normalize_setup_steps,
    positive_int,
    pruned_path_filter,
    safe_ref,
    str_list,
    unchecked_gate,
    unnormalized_repo_glob,
    valid_flake_runs,
    valid_max_diff,
    valid_percent,
    valid_positive_number,
    validate_formal_spec_meta,
    validate_gap_waivers,
    validate_ref,
    validate_runtime,
    watched_file_matches,
)
from .stateful_core import (
    EXCLUDED_DIRS,
    MAX_STATEFUL_READ_BYTES,
    MAX_STATEFUL_SCAN_FILES,
    STATEFUL_GAP,
    stateful_core_report,
    stateful_stack,
)
from .storage import storage_commands, storage_repo_facts, warm_cache_facts


def merge_gate(gate: dict[str, Any], later: dict[str, Any]) -> dict[str, Any]:
    """Union of two gate-loosening results for the same base (e.g. before and after hooks ran)."""
    if not later.get("checked"):
        return gate
    merged = dict(gate) if gate.get("checked") else dict(later)
    for key in (*GATE_LIST_KEYS, "findings"):
        merged[key] = list(dict.fromkeys([*(gate.get(key) or []), *(later.get(key) or [])]))
    merged["watched_file_changes"] = sorted({*(gate.get("watched_file_changes") or []),
                                             *(later.get("watched_file_changes") or [])})
    merged["visual_baseline_changes"] = merge_baseline_changes(
        list(gate.get("visual_baseline_changes") or []), list(later.get("visual_baseline_changes") or [])
    )
    merged["loosened"] = bool(merged["findings"])
    return merged


def audit_formal_invariants(
    root: Path,
    hooks: Iterable[Any],
    *,
    files: list[str],
    harness_base: Optional[str],
    harness_base_source: Optional[str],
    is_git: bool,
) -> dict[str, Any]:
    """Read-only `formal_spec` drift: dead `covers` globs, unresolved `sync_commit`s, and specs whose covered files
    changed since `sync_commit` (or the harness base when omitted). Dead covers, unresolved `sync_commit`s and stale
    required specs are blocking ``errors``; a stale optional spec is a ``warnings`` entry. Every git probe is
    `_git_ro`. ``stale_invariants`` mirrors ``stale_formal_specs`` for wire compatibility."""
    stale: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "checked": False,
        "invariants": [],
        "dead_cover_globs": [],
        "unresolved_sync_commits": [],
        "stale_invariants": stale,
        "stale_formal_specs": stale,
        "errors": [],
        "warnings": [],
        "manifest_errors": [],
    }
    invariants = formal_spec_hooks(hooks)
    if not invariants:
        return result
    result["checked"] = True
    changed_cache: dict[str, list[str]] = {}
    hidden_probe: dict[str, Optional[list[str]]] = {}
    cover_globs = [c.strip() for h in invariants for c in h["covers"]]
    for hook in invariants:
        _audit_one_formal_hook(root, hook, cover_globs, files, harness_base, harness_base_source, is_git,
                               changed_cache, hidden_probe, result)
    return result


def _audit_one_formal_hook(root: Path, hook: dict[str, Any], cover_globs: list[str], files: list[str],
                           harness_base: Optional[str], harness_base_source: Optional[str], is_git: bool,
                           changed_cache: dict[str, list[str]], hidden_probe: dict[str, Optional[list[str]]],
                           result: dict[str, Any]) -> None:
    """Record one `formal_spec` hook's entry, dead `covers` globs and freshness in ``result``. A declared
    `covered_sha256` alone decides freshness (its `sync_commit` is provenance only and never resolved)."""
    name = str(hook.get("name") or "").strip()
    covers = [c.strip() for c in hook["covers"]]
    raw_sync = hook.get("sync_commit")
    declared = raw_sync.strip() if isinstance(raw_sync, str) and raw_sync.strip() else None
    covered = covered_inventory(root, covers, files, is_git, hidden_probe)
    entry: dict[str, Any] = {
        "name": name, "covers": covers, "sync_commit": declared, "sync_source": None, "base_commit": None,
        "changed_files": [], "optional": bool(hook.get("optional", False)), "status": "unchecked",
        "covered_sha256": hook.get("covered_sha256"),
        "live_covered_sha256": None if covered is None else live_covered_digest(root, covered),
    }
    result["invariants"].append(entry)
    for glob in covers:
        if not any(glob_matches(glob, f) for f in files):
            result["dead_cover_globs"].append({"hook": name, "glob": glob})
            result["errors"].append(f"formal_spec {name!r} covers glob `{glob}` matches no files")
    if entry["covered_sha256"] is not None:
        _digest_freshness(result, entry, covered or [])
        return
    sha = _formal_entry_base(root, entry, harness_base, harness_base_source, is_git, result)
    if sha is None:
        return
    if sha not in changed_cache:
        changed_cache[sha] = covered_worktree_changes(root, sha, cover_globs, files, hidden_probe, result)
    hits = [p for p in changed_cache[sha] if any_match(covers, p)]
    entry["changed_files"] = hits
    entry["status"] = "stale" if hits else "in_sync"
    if hits:
        _record_stale(result, entry)


def _digest_freshness(result: dict[str, Any], entry: dict[str, Any], covered: list[str]) -> None:
    fresh = covered_digest_fresh(entry["covered_sha256"], entry["live_covered_sha256"])
    entry.update(sync_source="covered_sha256", status="in_sync" if fresh else "stale",
                 changed_files=[] if fresh else covered)
    if not fresh:
        _record_stale(result, entry)


def covered_inventory(root: Path, covers: list[str], files: list[str], is_git: bool,
                      cache: dict[str, Optional[list[str]]]) -> Optional[list[str]]:
    """The live paths ``covers`` matches (`live_inventory`, listed once per audit in ``cache``)."""
    if "inventory" not in cache:
        cache["inventory"] = live_inventory(root, files, is_git)
    inventory = cache["inventory"]
    return None if inventory is None else [p for p in inventory if any_match(covers, p)]


def _record_stale(result: dict[str, Any], entry: dict[str, Any]) -> None:
    result["stale_formal_specs"].append({k: entry[k] for k in ("name", "sync_commit", "sync_source", "covers",
                                                               "changed_files", "optional")})
    stale_formal_spec_message(result, entry)


def live_inventory(root: Path, files: list[str], is_git: bool) -> Optional[list[str]]:
    """Every tracked + untracked non-ignored path present on disk (`lexists`, so a dangling symlink counts) for
    `covered_sha256`; a non-git tree uses ``files``. None when `git ls-files` fails (digests fail closed)."""
    if not is_git:
        return sorted(files)
    proc = facade()._git_ro(root, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], timeout=60)
    if proc.returncode != 0:
        return None
    return sorted({rel for rel in proc.stdout.split("\0") if rel and os.path.lexists(root / rel)})


def live_covered_digest(root: Path, covered: list[str]) -> Optional[str]:
    """`covered_content_digest` of the live ``covered`` paths; None (fail closed) when any one is reached through a
    symlinked directory, is not a regular file or symlink, or cannot be read."""
    entries: list[tuple[str, str, str]] = []
    for rel in covered:
        entry = live_covered_entry(root, rel)
        if entry is None:
            return None
        entries.append(entry)
    return covered_content_digest(entries)


def live_covered_entry(root: Path, rel: str) -> Optional[tuple[str, str, str]]:
    if not is_real_file_under(root, rel, leaf=lambda mode: covered_file_mode(mode) is not None):
        return None
    path = root / rel
    try:
        if covered_file_mode(os.lstat(path).st_mode) == "120000":
            return rel, "120000", hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
        # O_NOFOLLOW / O_NONBLOCK: a path swapped for a symlink or FIFO after `lstat` never blocks or escapes.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as fh:
            mode = covered_file_mode(os.fstat(fh.fileno()).st_mode)
            return None if mode is None else (rel, mode, hashlib.sha256(fh.read()).hexdigest())
    except OSError:
        return None


def _formal_entry_base(root: Path, entry: dict[str, Any], harness_base: Optional[str],
                       harness_base_source: Optional[str], is_git: bool, result: dict[str, Any]) -> Optional[str]:
    """The commit ``entry`` is compared against: its resolved `sync_commit`, else the harness base; None when it
    cannot be checked (an unresolved `sync_commit` is recorded as a blocking error)."""
    declared = entry["sync_commit"]
    if declared is not None:
        ref = safe_ref(declared)
        sha = resolve_commit(root, ref) if is_git and ref else None
        if not sha:
            entry["status"] = "unresolved"
            result["unresolved_sync_commits"].append({"name": entry["name"], "sync_commit": declared})
            msg = f"formal_spec {entry['name']!r} sync_commit `{declared}` does not resolve to a commit"
            result["errors"].append(msg)
            result["manifest_errors"].append(msg)
            return None
        entry.update(sync_source="sync_commit", base_commit=sha)
        return sha
    if is_git and harness_base:
        entry.update(sync_commit=harness_base, sync_source=harness_base_source, base_commit=harness_base)
        return harness_base
    return None


def covered_worktree_changes(
    root: Path, sha: str, covers: list[str], files: list[str], probe: dict[str, Optional[list[str]]],
    result: dict[str, Any],
) -> list[str]:
    """Files changed since ``sha`` plus covered hidden-flag paths whose working tree differs. Exec-bit edits count
    even under `core.filemode=false`. When the `diff`, `status` or `ls-files -v` probe fails, every inventoried
    file counts as changed so required specs fail closed."""
    failed: list[str] = []
    changed = changed_files(root, sha, include_harness_dir=True, trust_filemode=True, failed=failed)
    if failed:
        result["warnings"].append(f"{' and '.join(failed)} failed; every covered file is treated as changed")
        changed = [*changed, *files]
    if "hidden" not in probe:
        probe["hidden"] = hidden_worktree_paths(root)
        if probe["hidden"] is None:
            result["warnings"].append("git ls-files -v failed; every covered file is treated as changed "
                                      "(assume-unchanged / skip-worktree edits are unverifiable)")
    hidden = probe["hidden"]
    extra = files if hidden is None else hidden_changes(root, sha, hidden, covers)
    return sorted({*changed, *extra})


def hidden_worktree_paths(root: Path) -> Optional[list[str]]:
    """Tracked paths whose working-tree edits `git status` hides: any `ls-files -v` tag other than `H` (lowercase
    = `assume-unchanged`, `S` = `skip-worktree`); None when the probe fails."""
    proc = facade()._git_ro(root, ["ls-files", "-v", "-z"], timeout=60)
    if proc.returncode != 0:
        return None
    return [rec[2:] for rec in proc.stdout.split("\0") if len(rec) > 2 and rec[0] != "H"]


def worktree_differs(root: Path, sha: str, rel: str) -> bool:
    """True unless ``rel``'s working-tree state (missing / symlink / bytes / exec bit) provably equals its blob at ``sha``;
    any unreadable path or symlinked ancestor fails closed as changed."""
    path = root / rel
    proc = facade()._git_ro(root, ["ls-tree", "-z", sha, "--", rel])
    if proc.returncode != 0:
        return True
    entry = next((r for r in proc.stdout.split("\0") if r.partition("\t")[2] == rel), None)
    if entry is None:
        return os.path.lexists(path)
    mode, _, oid = entry.partition("\t")[0].split(" ")
    blob = run_git_ro(["cat-file", "blob", oid], cwd=root, text=False, timeout=60, capture_errors=True)
    if blob.returncode != 0:
        return True
    try:
        if mode == "120000":
            return not is_real_file_under(root, rel, leaf=stat.S_ISLNK) \
                or os.fsencode(os.readlink(path)) != blob.stdout
        if mode in ("100644", "100755"):
            return not is_real_file_under(root, rel) or path.read_bytes() != blob.stdout \
                or bool(os.lstat(path).st_mode & stat.S_IXUSR) != (mode == "100755")
    except OSError:
        return True
    return True


def hidden_changes(root: Path, sha: str, hidden: list[str], covers: list[str]) -> list[str]:
    """Covered `assume-unchanged` / `skip-worktree` paths whose working tree differs from ``sha`` (fail closed)."""
    return [rel for rel in hidden if any_match(covers, rel) and worktree_differs(root, sha, rel)]


def stale_formal_spec_message(result: dict[str, Any], entry: dict[str, Any]) -> None:
    files = ", ".join(entry["changed_files"][:5])
    if entry["sync_source"] == "covered_sha256":
        live = entry["live_covered_sha256"]
        msg = (f"Stale {'optional' if entry['optional'] else 'required'} formal_spec {entry['name']!r}: covered "
               f"file(s) no longer match covered_sha256 {str(entry['covered_sha256'])[:12]}: {files}; "
               + (f"re-prove it and set covered_sha256 to {live}" if live else
                  "a covered path is unlistable, unreadable or not a regular file or symlink"))
        result["warnings" if entry["optional"] else "errors"].append(msg)
        return
    since = str(entry["sync_commit"] or "")[:12]
    if entry["optional"]:
        result["warnings"].append(
            f"Stale optional formal_spec {entry['name']!r}: covered file(s) changed since sync_commit {since}: {files}"
        )
    else:
        result["errors"].append(
            f"Stale required formal_spec {entry['name']!r}: covered file(s) changed since sync_commit {since}: "
            f"{files}; re-prove it and bump sync_commit"
        )


def changed_status(root: Path, base_sha: Optional[str]) -> dict[str, str]:
    """path -> `A`/`M`/`D`/`T` for commits ``base_sha..HEAD`` plus the working tree (read-only probes)."""
    committed = _committed_status(root, base_sha)
    return _merge_status(committed, _worktree_status(root))


def _committed_status(root: Path, base_sha: Optional[str]) -> dict[str, str]:
    """path -> status letter for commits ``base_sha..HEAD`` (empty without a base or when the diff fails)."""
    out: dict[str, str] = {}
    if not base_sha:
        return out
    proc = facade()._git_ro(root, ["diff", "--name-status", "-z", "--no-renames", base_sha, "HEAD"], timeout=60)
    if proc.returncode == 0:
        parts = proc.stdout.split("\0")
        for status, path in zip(parts[0::2], parts[1::2], strict=False):
            if path:
                out[path] = status[:1]
    return out


def _worktree_status(root: Path) -> dict[str, str]:
    """path -> `A`/`D`/`M` for staged, unstaged and untracked working-tree changes."""
    proc = facade()._git_ro(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"], timeout=60)
    worktree: dict[str, str] = {}
    if proc.returncode != 0:
        return worktree
    for rec in proc.stdout.split("\0"):
        if len(rec) <= 3:
            continue
        xy, path = rec[:2], rec[3:]
        status = "A" if xy == "??" or "A" in xy else ("D" if "D" in xy else "M")
        prior = worktree.get(path)
        # A staged deletion plus an untracked/re-added file at the same path replaces an existing file.
        worktree[path] = status if prior is None or prior == status else "M"
    return worktree


def _merge_status(committed: dict[str, str], worktree: dict[str, str]) -> dict[str, str]:
    """Fold working-tree statuses into the committed ones (``committed`` is updated in place and returned)."""
    out = committed
    for path, status in worktree.items():
        prior = out.get(path)
        if prior == "A" and status == "D":
            out.pop(path)  # added after the base and deleted again: no net change to a frozen baseline
        elif prior == "A" or prior is None:
            out[path] = prior or status
        else:
            out[path] = "M" if status == "A" else status
    return out


def existed_at(root: Path, ref: str, path: str) -> bool:
    return facade()._git_ro(root, ["cat-file", "-e", f"{ref}:{path}"]).returncode == 0


def git_blob_oid(data: bytes, oid_len: int) -> str:
    algo = hashlib.sha256 if oid_len == 64 else hashlib.sha1
    return algo(b"blob %d\0" % len(data) + data).hexdigest()


def committed_tree(root: Path, ref: str) -> Optional[dict[str, tuple[str, str]]]:
    """Every committed blob at ``ref`` (path -> ``(mode, oid)``), or None when the tree cannot be read."""
    proc = facade()._git_ro(root, ["ls-tree", "-r", "-z", "--full-tree", ref], timeout=60)
    if proc.returncode != 0:
        return None
    tree: dict[str, tuple[str, str]] = {}
    for rec in proc.stdout.split("\0"):
        meta, sep, rel = rec.partition("\t")
        fields = meta.split(" ")
        if sep and len(fields) == 3 and fields[1] == "blob":
            tree[rel] = (fields[0], fields[2])
    return tree


def committed_covered_digest(root: Path, ref: str, covers: list[str]) -> tuple[Optional[str], list[str]]:
    """``(covered_content_digest, covered paths)`` of the committed tree at ``ref`` (`ls-tree` + one
    `cat-file --batch`, read-only); the digest is None (fail closed) when the tree or a blob cannot be read or a
    covered entry is not a regular-file or symlink blob (e.g. a submodule)."""
    proc = facade()._git_ro(root, ["ls-tree", "-r", "-z", "--full-tree", ref], timeout=60)
    if proc.returncode != 0:
        return None, []
    rows: list[tuple[str, str, str, str]] = []
    for rec in proc.stdout.split("\0"):
        meta, sep, rel = rec.partition("\t")
        fields = meta.split(" ")
        if sep and len(fields) == 3 and any_match(covers, rel):
            rows.append((rel, fields[0], fields[1], fields[2]))
    covered = sorted(rel for rel, *_ in rows)
    if any(kind != "blob" or mode not in COVERED_FILE_MODES for _, mode, kind, _ in rows):
        return None, covered
    blobs = cat_file_blobs(root, [oid for *_, oid in rows])
    if blobs is None:
        return None, covered
    return covered_content_digest((rel, mode, hashlib.sha256(blobs[oid]).hexdigest())
                                  for rel, mode, _, oid in rows), covered


def cat_file_blobs(root: Path, oids: list[str]) -> Optional[dict[str, bytes]]:
    """oid -> content of every blob in ``oids`` via one `git cat-file --batch`; None when any is missing, not a
    blob, or the output does not parse exactly."""
    unique = list(dict.fromkeys(oids))
    if not unique:
        return {}
    proc = facade().run_git(["--no-optional-locks", "cat-file", "--batch"], cwd=root, text=False, timeout=60,
                            input_text="".join(f"{oid}\n" for oid in unique).encode(), capture_errors=True,
                            env=location_free_env())
    if proc.returncode != 0:
        return None
    data: bytes = proc.stdout
    out: dict[str, bytes] = {}
    pos = 0
    for oid in unique:
        nl = data.find(b"\n", pos)
        header = data[pos:nl].split(b" ") if nl >= 0 else []
        if len(header) != 3 or header[0] != oid.encode() or header[1] != b"blob" or not header[2].isdigit():
            return None
        end = nl + 1 + int(header[2])
        if data[end:end + 1] != b"\n":
            return None
        out[oid] = data[nl + 1:end]
        pos = end + 1
    return out if pos == len(data) else None


def live_regular_oid(root: Path, rel: str, oid_len: int) -> Optional[str]:
    """Git blob hash of the live file at ``rel`` when every ancestor is a real directory and the leaf a real
    regular file (`lstat`, never following a symlink); None otherwise."""
    cur = root
    parts = rel.split("/")
    try:
        for n, comp in enumerate(parts):
            cur = cur / comp
            mode = os.lstat(cur).st_mode
            if not (stat.S_ISREG(mode) if n == len(parts) - 1 else stat.S_ISDIR(mode)):
                return None
        return git_blob_oid(cur.read_bytes(), oid_len)
    except OSError:
        return None


def live_walk_exposes(base: Path, vprefix: str, globs: list[str]) -> bool:
    """Whether the live tree below the directory ``base`` (read by a checker as ``vprefix``) exposes a path
    matching ``globs``: a file (or file symlink) matching them, or a nested symlink that matches or could lead
    to a match below it. Ordinary directories are only descended into, never matched themselves (an empty
    `cache.png/` is no baseline). Fails closed past `_MAX_LIVE_SCAN` entries."""
    seen = 0
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        sub = os.path.relpath(dirpath, base).replace(os.sep, "/")
        prefix = vprefix if sub == "." else f"{vprefix}/{sub}"
        seen += len(dirnames) + len(filenames)
        if seen > facade()._MAX_LIVE_SCAN:
            return True
        for name in dirnames:
            rel = f"{prefix}/{name}"
            if os.path.islink(os.path.join(dirpath, name)) and (any_match(globs, rel)
                                                                 or could_prefix_match(globs, rel)):
                return True
        for name in filenames:
            rel = f"{prefix}/{name}"
            full = os.path.join(dirpath, name)
            # a file link to a regular file exposes nothing below it (directory links are in ``dirnames``)
            if any_match(globs, rel) or (os.path.islink(full) and not os.path.isfile(full)
                                          and could_prefix_match(globs, rel)):
                return True
    return False


def symlink_breaks_contract(root: Path, real_root: str, rel: str, globs: list[str]) -> bool:
    """Whether the symlink at ``rel`` puts a frozen baseline behind a link: it matches ``globs``, sits at a
    concrete glob directory prefix, or (under a `**` prefix) is a live directory link escaping the repository
    or exposing a path matching ``globs``. Unrelated links stay clean."""
    if any_match(globs, rel) or concrete_prefix_match(globs, rel):
        return True
    if not (could_prefix_match(globs, rel) and os.path.isdir(root / rel)):
        return False
    target = os.path.realpath(root / rel)
    return os.path.commonpath([real_root, target]) != real_root or live_walk_exposes(root / rel, rel, globs)


def live_symlinks(root: Path, globs: list[str]) -> Optional[set[str]]:
    """Every live symlink where a baseline could sit or be reached: one `os.walk` that never follows links,
    skips `.git` and prunes real directories no glob reaches below. None past `_MAX_LIVE_SCAN` (fail closed)."""
    found: set[str] = set()
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        sub = os.path.relpath(dirpath, root).replace(os.sep, "/")
        prefix = "" if sub == "." else f"{sub}/"
        seen += len(dirnames) + len(filenames)
        if seen > facade()._MAX_LIVE_SCAN:
            return None
        keep = []
        for name in dirnames:
            rel = prefix + name
            if os.path.islink(os.path.join(dirpath, name)):
                found.add(rel)
            elif name != ".git" and could_prefix_match(globs, rel):
                keep.append(name)
        dirnames[:] = keep
        found.update(prefix + n for n in filenames if os.path.islink(os.path.join(dirpath, n)))
    return found


def committed_blob_mismatches(root: Path, ref: str, globs: list[str]) -> set[str]:
    """Frozen baselines at ``ref`` that are no longer exactly the committed regular files. Frozen baselines
    must be regular tracked files, never symlinks or reached through one, so this is a fail-closed contract:
    - a glob that is not a normalized repo-relative path (`unnormalized_repo_glob`) is reported itself;
    - every committed regular file (`100644`/`100755`) matching ``globs`` must keep its mode and oid in the
      live index (`ls-files --stage`, read-only; unmerged fails closed) and, when ``HEAD`` moved past ``ref``,
      in the ``HEAD`` tree, and must be a real regular file under real directories on disk whose bytes hash
      to the committed blob (immune to `assume-unchanged`/`skip-worktree`; Git-filtered content fails closed);
    - every symlink at ``ref``, at ``HEAD``, in the live index or on disk (`live_symlinks`) is checked by the
      same rule (`symlink_breaks_contract`), so a link added by the PR, staged, or created by a hook counts
      exactly like a committed one, including for a frozen hook new since ``ref``."""
    bad: set[str] = {g for g in globs if unnormalized_repo_glob(g)}
    globs = [g for g in globs if g not in bad]
    tree = committed_tree(root, ref) if globs else None
    if tree is None:
        return bad
    index = index_entries(root)
    head_sha = facade()._git_ro(root, ["rev-parse", "--verify", "-q", "HEAD^{commit}"]).stdout.strip()
    ref_sha = facade()._git_ro(root, ["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"]).stdout.strip()
    check_head = bool(head_sha) and head_sha != ref_sha
    head = committed_tree(root, "HEAD") if check_head else None
    links = {rel for entries in (tree, head or {}, index or {}) for rel, e in entries.items() if e[0] == "120000"}
    live = live_symlinks(root, globs)
    if live is None:
        bad.add(f"(more than {facade()._MAX_LIVE_SCAN} live entries to scan for symlinks)")
    real_root = os.path.realpath(root)
    bad.update(rel for rel in links | (live or set()) if symlink_breaks_contract(root, real_root, rel, globs))
    baselines = {rel: e for rel, e in tree.items() if e[0] in ("100644", "100755") and any_match(globs, rel)}
    for rel, entry in baselines.items():
        pinned = index is not None and index.get(rel) == entry \
            and (not check_head or (head is not None and head.get(rel) == entry))
        if not pinned or live_regular_oid(root, rel, len(entry[1])) != entry[1]:
            bad.add(rel)
    return bad


def index_entries(root: Path) -> Optional[dict[str, tuple[str, str]]]:
    """Live index entries (path -> ``(mode, oid)``) read with `ls-files --stage` (no refresh, no lock); a path
    with unmerged stages maps to `("unmerged", "")`; None when the index cannot be read."""
    proc = facade()._git_ro(root, ["ls-files", "--stage", "-z"], timeout=60)
    if proc.returncode != 0:
        return None
    out: dict[str, tuple[str, str]] = {}
    for rec in proc.stdout.split("\0"):
        meta, sep, rel = rec.partition("\t")
        fields = meta.split(" ")
        if not sep or len(fields) != 3:
            continue
        out[rel] = (fields[0], fields[1]) if fields[2] == "0" and rel not in out else ("unmerged", "")
    return out


def frozen_baseline_changes(root: Path, frozen: dict[str, list[str]], base_sha: Optional[str]) -> list[dict[str, Any]]:
    """Existing frozen baseline files modified or deleted since ``base_sha`` (committed or in the working tree).
    Baseline files absent from ``base_sha`` (``HEAD`` when no base) are new surfaces, not tampering."""
    if not frozen:
        return []
    status = changed_status(root, base_sha)
    ref = base_sha or "HEAD"
    out: list[dict[str, Any]] = []
    for name, globs in frozen.items():
        hits = sorted({
            *(p for p, st in status.items()
              if any_match(globs, p) and (st != "A" or existed_at(root, ref, p))),
            *committed_blob_mismatches(root, ref, globs),
        })
        if hits:
            out.append({"name": name, "baseline_paths": globs, "changed_files": hits})
    return out


def merge_baseline_changes(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for group in groups:
        for item in group:
            cur = merged.setdefault(item["name"], {**item, "changed_files": []})
            cur["changed_files"] = sorted({*cur["changed_files"], *item["changed_files"]})
    return list(merged.values())


# A committed `visual_diff` command must stay byte-identical: proving that an edited shell command keeps its
# threshold is undecidable, so every edit is gate loosening. Threshold tightening is declared instead through
# the hook's numeric `max_diff` field, which may only stay equal or go down.


def _max_diff_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any], live_visual: bool) -> Optional[str]:
    """The way ``live_hook``'s `max_diff` weakens the committed ``base_hook`` one (None when it does not)."""
    base_max, live_max = base_hook.get("max_diff"), live_hook.get("max_diff") if live_visual else None
    has_base, has_live = "max_diff" in base_hook, live_visual and "max_diff" in live_hook
    if has_live and not valid_max_diff(live_max):
        return f"sets `max_diff` to {live_max!r} (must be a finite non-negative number)"
    if has_base and not has_live:
        return f"removes its committed `max_diff` ({base_max!r})"
    if has_live and not has_base:
        # The value reaches the committed command as FACTONIO_MAX_DIFF and may override a stricter default.
        return (f"adds `max_diff` ({live_max!r}) to a committed hook that had none "
                "(cannot prove it tightens the committed bar)")
    if not has_base:
        return None
    if not valid_max_diff(base_max):
        return f"replaces a committed non-numeric `max_diff` ({base_max!r}) with {live_max!r}"
    if valid_max_diff(live_max) and live_max > base_max:
        return f"raises `max_diff` from {base_max!r} to {live_max!r}"
    return None


def _frozen_baseline_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any], live_visual: bool) -> Optional[str]:
    """The way ``live_hook`` unfreezes the committed ``base_hook`` baseline globs (None when it does not)."""
    base_frozen = frozen_baseline_globs(base_hook)
    if not base_frozen:
        return None
    live_frozen = frozen_baseline_globs(live_hook) if live_visual else []
    if not live_frozen:
        return "no longer freezes its baseline (`frozen_baseline`/`baseline_paths` removed)"
    dropped = [g for g in base_frozen if g not in live_frozen]
    return "drops frozen baseline glob(s) " + ", ".join(f"`{g}`" for g in dropped) if dropped else None


def visual_hook_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any]) -> list[str]:
    """Ways ``live_hook`` weakens the committed `visual_diff` ``base_hook`` (empty when it does not)."""
    reasons: list[str] = []
    if base_hook.get("command") != live_hook.get("command"):
        reasons.append("edits its committed command (the command and any threshold inside it must stay "
                       "byte-identical; tighten through the numeric `max_diff` field instead)")
    live_visual = live_hook.get("kind") == "visual_diff"
    for reason in (_max_diff_loosening(base_hook, live_hook, live_visual),
                   _frozen_baseline_loosening(base_hook, live_hook, live_visual)):
        if reason:
            reasons.append(reason)
    return reasons


def committed_text(root: Path, sha: str, rel: str, *, strict: bool = False) -> Optional[str]:
    """``rel`` as committed at ``sha``, or None when it is not there. ``strict`` returns None only when
    ``git ls-tree`` proves the path absent: a listed path (or an unreadable tree) whose ``git show`` fails (missing
    promisor object, corrupt pack, I/O error) raises `OSError` instead of reading as absent."""
    proc = facade()._git_ro(root, ["show", f"{sha}:{rel}"])
    if proc.returncode == 0:
        return str(proc.stdout)
    if not strict:
        return None
    listed = facade()._git_ro(root, ["ls-tree", "-z", sha, "--", rel])
    if listed.returncode == 0 and not listed.stdout:
        return None
    raise OSError(f"cannot read {rel} at {sha[:12]}: git show failed for a path the commit lists")


def baseline_gates(root: Path, sha: str, *, strict: bool = False) -> Optional[dict[str, Any]]:
    """The effective hooks + Doctor commands committed at ``sha``, or None when no harness is committed there.

    Uses discovery's per-field fallback, so a committed harness.json without `hooks` (or `phases`) still
    inherits the required gates declared in the committed verify.md. The committed manifest is read raw (never
    schema-validated), so a v1 base (`schema_version: 1`, `invariant` hooks) is compared like any other.
    ``strict`` raises `OSError` for a committed harness file that cannot be read (`committed_text`)."""
    json_text = committed_text(root, sha, f"{HARNESS_DIR_NAME}/{HARNESS_JSON_NAME}", strict=strict)
    manifest: Optional[dict[str, Any]] = None
    if json_text is not None:
        try:
            loaded = json.loads(json_text)
        except (ValueError, RecursionError):
            loaded = None
        if isinstance(loaded, dict):
            manifest = loaded
    md_text = committed_text(root, sha, f"{HARNESS_DIR_NAME}/{VERIFY_MD_NAME}", strict=strict)
    md_sections = split_sections(md_text) if md_text is not None else None
    if manifest is None and md_sections is None:
        return None
    hooks, phases = effective_hooks_and_phases(manifest, md_sections)
    return {
        "source": HARNESS_JSON_NAME if manifest is not None else VERIFY_MD_NAME,
        "hooks": hooks,
        "doctor": list(phases.get("doctor") or []),
        "sensitivity_probes": (manifest or {}).get("sensitivity_probes"),
        "setup_steps": canonical_setup(manifest),
        "setup_key": "setup_steps" if "setup_steps" in (manifest or {}) else "setup_command",
        "watched_files": str_list((manifest or {}).get("watched_files")),
        "runtime": canonical_runtime(manifest),
        "dep_cache": canonical_dep_cache(manifest),
        "gap_waivers": canonical_gap_waivers(manifest),
    }


def canonical_dep_cache(manifest: Any) -> Any:
    """A schema-v3+ manifest's effective ``dep_cache`` trees (declared, else its Stack Packs' defaults), ``None`` when
    disabled (absent, ``null`` or not schema v3+), and its raw value when invalid (still compared)."""
    if not isinstance(manifest, dict) or not is_v3_plus_manifest(manifest) or manifest.get("dep_cache") is None:
        return None
    raw = manifest["dep_cache"]
    try:
        dep = validate_dep_cache(raw) or {}
        return dep["trees"] if "trees" in dep else effective_pack_dep_trees(manifest)
    except ValueError:
        return ("invalid", json.dumps(raw, sort_keys=True, default=repr))


def _starts_with(argv: list[str], prefix: list[str]) -> bool:
    return argv[:len(prefix)] == prefix


def dep_tree_loosening(base: list[dict[str, Any]], tree: dict[str, Any]) -> list[str]:
    """How the live ``tree`` weakens the committed ``base`` trees of its ``dir``: a new tree (no committed tree whose
    installer it equals, extends or shortens), a shortened installer prefix, or a removed lockfile or probe."""
    where = f"`dep_cache` tree `{tree['dir']}`"
    peers = [b for b in base if b["dir"] == tree["dir"] and (_starts_with(tree["installer"], b["installer"])
                                                            or _starts_with(b["installer"], tree["installer"]))]
    if not peers:
        return [f"adds {where}"]
    out = [f"shortens the installer of {where}"] if any(len(tree["installer"]) < len(p["installer"])
                                                         for p in peers) else []
    for peer in peers:
        out += [f"removes lockfile `{f}` from {where}" for f in peer["lockfiles"] if f not in tree["lockfiles"]]
        if any(q not in tree["probes"] for q in peer["probes"]):
            out.append(f"removes a probe from {where}")
    return list(dict.fromkeys(out))


def gate_dep_cache_findings(result: dict[str, Any], baseline: dict[str, Any], live_manifest: Any, short: str) -> None:
    """A snapshot replaces a setup step's run, so newly enabling ``dep_cache``, adding a tree, removing a lockfile or
    probe, or shortening an ``installer`` prefix is flagged; disabling it or tightening a tree is not."""
    base, live = baseline.get("dep_cache"), canonical_dep_cache(live_manifest)
    if live is None or base == live:
        return
    if isinstance(base, tuple) or isinstance(live, tuple):
        reasons = ["edits the committed `dep_cache`"]
    elif base is None:
        reasons = ["enables `dep_cache`"]
    else:
        reasons = [r for tree in live for r in dep_tree_loosening(base, tree)]
    if reasons:
        result["changed_dep_cache"].append("dep_cache")
        result["findings"].extend(f"Gate loosening: harness.json {why} (vs {short})" for why in reasons)


def canonical_gap_waivers(manifest: Any) -> Any:
    """A manifest's ``gap_waivers`` as ``{gap, stack?, paths?}`` entries sorted by (``gap``, ``stack``) identity
    (``reason`` dropped: owner approval covers it), ``[]`` when absent, and ``("invalid", json)`` when the value is not
    a valid waiver list for the manifest's effective Stack Packs or a present ``stack`` (``null`` included) is malformed
    (read from any schema version), so an unknown ``stack`` is never echoed as a waiver label."""
    if not isinstance(manifest, dict) or "gap_waivers" not in manifest:
        return []
    raw = manifest["gap_waivers"]
    stack = manifest.get("stack")
    try:
        if "stack" in manifest and not is_str_list(stack):
            raise ValueError("stack is malformed")
        waivers = validate_gap_waivers(raw, token_stack_ids(str_list(stack)))
    except ValueError:
        return ("invalid", json.dumps(raw, sort_keys=True, default=repr))
    entries = [{k: w[k] for k in ("gap", "stack", "paths") if k in w} for w in waivers]
    return sorted(entries, key=lambda w: (w["gap"], w.get("stack") or ""))


def gap_waiver_loosening(base: Any, live: Any) -> list[tuple[str, str]]:
    """``(label, reason)`` for every way the canonical ``live`` waivers (`canonical_gap_waivers`) loosen the committed
    ``base`` ones. Each live waiver is compared with its covering base waiver (same (``gap``, ``stack``), else the
    all-stacks one of its ``gap``): none is an add; dropped or extra ``paths`` globs vs a covering ``paths`` is a widen
    (a base waiver without ``paths`` covers every path). Removing waivers or globs, narrowing to a stack and ``reason``
    edits are free; an invalid list on either side is an edit unless ``live`` waives nothing. Never echoes ``reason``
    or ``paths``."""
    if base == live or live == []:
        return []
    if isinstance(base, tuple) or isinstance(live, tuple):
        return [("gap_waivers", "edits the committed gap_waivers")]
    committed = {(w["gap"], w.get("stack")): w for w in base}
    out: list[tuple[str, str]] = []
    for waiver in live:
        label = gap_waiver_label(waiver)
        cover = committed.get((waiver["gap"], waiver.get("stack"))) or committed.get((waiver["gap"], None))
        if cover is None:
            out.append((label, f"adds gap waiver '{label}'"))
        elif "paths" in cover and ("paths" not in waiver or not set(waiver["paths"]) <= set(cover["paths"])):
            out.append((label, f"widens the paths of gap waiver '{label}'"))
    return out


def gate_gap_waiver_findings(result: dict[str, Any], baseline: dict[str, Any], live_manifest: Any, short: str) -> None:
    """A gap waiver exempts a gate, so adding one or widening its ``paths`` is flagged (`gap_waiver_loosening`)."""
    for label, why in gap_waiver_loosening(baseline.get("gap_waivers", []), canonical_gap_waivers(live_manifest)):
        if label not in result["loosened_gap_waivers"]:
            result["loosened_gap_waivers"].append(label)
        result["findings"].append(f"Gate loosening: harness.json {why} (vs {short})")


def _is_formal_label(label: str) -> bool:
    return label == STATEFUL_GAP or label.startswith(f"{STATEFUL_GAP}@")


def _attributable_gap_waivers(manifest: Any) -> Optional[list[dict[str, Any]]]:
    """The `canonical_gap_waivers` of ``manifest`` (``[]`` when absent), or ``None`` for an invalid list or a
    non-empty one outside schema v4."""
    canon = canonical_gap_waivers(manifest)
    if isinstance(canon, tuple) or (canon and manifest.get("schema_version") != V4_SCHEMA_VERSION):
        return None
    return canon


def honored_gap_waivers(manifest: Any, gate: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """``(honored, unhonored)``: the live gap waivers honored (a valid schema-v4 list, label not in ``gate``
    ``loosened_gap_waivers``) as their validated ``{gap, reason, stack?, paths?}`` objects in canonical order, and
    the sorted unhonored labels (``gap_waivers`` for an invalid or unattributable list)."""
    canon = _attributable_gap_waivers(manifest)
    if canon is None:
        return [], ["gap_waivers"]
    loosened = str_list(gate.get("loosened_gap_waivers"))
    if "gap_waivers" in loosened:
        return [], ["gap_waivers"] if canon else []
    if not canon:
        return [], []
    live = {gap_waiver_label(w): w for w in validate_gap_waivers(manifest["gap_waivers"],
                                                                 token_stack_ids(str_list(manifest.get("stack"))))}
    honored = [live[gap_waiver_label(w)] for w in canon if gap_waiver_label(w) not in loosened]
    return honored, sorted(set(loosened))


def honored_formal_waivers(manifest: Any, gate: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """The ``formal_spec`` subset of `honored_gap_waivers`, without ``reason``; a whole-list ``gap_waivers``
    verdict counts only when the list is invalid or waives ``formal_spec``."""
    honored, unhonored = honored_gap_waivers(manifest, gate)
    if unhonored == ["gap_waivers"]:
        canon = _attributable_gap_waivers(manifest)
        formal = canon is None or any(w["gap"] == STATEFUL_GAP for w in canon)
        return [], unhonored if formal else []
    return ([{k: v for k, v in w.items() if k != "reason"} for w in honored if w["gap"] == STATEFUL_GAP],
            [label for label in unhonored if _is_formal_label(label)])


def _walk_stateful_eligible(root: Path, skip_dirs: frozenset[str], regenerable: Sequence[str]) -> Iterator[str]:
    """Every eligible (`stateful_stack`) regular, non-symlink file under the real directory ``root``, never following
    a symlink and pruning dot / excluded / ``skip_dirs`` / ``regenerable`` directories before descending."""
    pruned = pruned_path_filter(skip_dirs, regenerable)
    for dirpath, dirs, files in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        prefix = "" if rel_dir == "." else f"{rel_dir}/"
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in EXCLUDED_DIRS
                         and not pruned(f"{prefix}{d}/"))
        files.sort()
        yield from (f"{prefix}{name}" for name in files
                    if stateful_stack(f"{prefix}{name}", regenerable_dirs=regenerable)
                    and is_real_file_under(root, f"{prefix}{name}"))


def walk_stateful_files(
    root: Path, skip_dirs: frozenset[str] = SKIP_DIRS, *, regenerable_dirs: Sequence[str] = (),
) -> tuple[list[str], bool]:
    """Non-Git fallback inventory of `audit_stateful_core`: the first `MAX_STATEFUL_SCAN_FILES` eligible regular files
    by sorted path (filtered before the cap, so ineligible entries never consume it) and whether more exist."""
    first = heapq.nsmallest(MAX_STATEFUL_SCAN_FILES + 1,
                            _walk_stateful_eligible(Path(os.path.realpath(root)), skip_dirs, regenerable_dirs))
    return first[:MAX_STATEFUL_SCAN_FILES], len(first) > MAX_STATEFUL_SCAN_FILES


def audit_stateful_core(root: Path, hooks: Sequence[Any], manifest: Any, gate: Mapping[str, Any]) -> dict[str, Any]:
    """Read-only `stateful_core` block of ``root``: list tracked + untracked non-ignored files (non-Git:
    `walk_stateful_files`), keep the first
    `MAX_STATEFUL_SCAN_FILES` eligible regular, non-symlink ones (sorted; symlinks, symlinked parents and
    non-regular entries never count toward the cap), read at most `MAX_STATEFUL_READ_BYTES` of each (never following
    a symlink; a per-file ``OSError`` skips it) and classify them."""
    try:
        regenerable = list(effective_stack_metadata(manifest)["regenerable_dirs"])
    except ValueError:  # an invalid declaration is a manifest error the audit already reports
        regenerable = []
    files, listing_truncated = list_repo_files(root, SKIP_DIRS, regenerable_dirs=regenerable,
                                               walk=walk_stateful_files)
    real_root = Path(os.path.realpath(root))
    regular = (p for p in sorted(files) if stateful_stack(p, regenerable_dirs=regenerable)
               and is_real_file_under(real_root, p))
    texts: dict[str, str] = {}
    for rel in itertools.islice(regular, MAX_STATEFUL_SCAN_FILES):
        try:
            texts[rel] = read_confined_file(root, rel, MAX_STATEFUL_READ_BYTES).decode("utf-8", errors="replace")
        except OSError:
            continue
    honored, unhonored = honored_formal_waivers(manifest, gate)
    formal = [(str(h.get("name") or "").strip(), [c.strip() for c in h["covers"]]) for h in formal_spec_hooks(hooks)]
    return stateful_core_report(
        texts, formal_hooks=formal, waivers=honored, unhonored=unhonored, scanned=len(texts),
        truncated=listing_truncated or next(regular, None) is not None, regenerable_dirs=regenerable,
    )


def audit_gap_report(root: Path, info: Mapping[str, Any], gate: Mapping[str, Any], profile: Mapping[str, Any],
                     audit: Mapping[str, Any], *, opt_ins: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The advisory `gaps.gap_report` of an ``audit`` result, gathered read-only from its discovered harness
    ``info``, ``gate``, `detect_repo_profile` ``profile``, ``stateful_core`` block and the Repository's
    `effective_opt_ins` ``opt_ins``; it never feeds ``severity``,
    ``drifted``, ``warnings``, ``manifest_errors`` or ``recommendations``."""
    manifest = info["manifest"] if not info["manifest_error"] else None
    honored, unhonored = honored_gap_waivers(manifest, gate)
    stack = manifest.get("stack") if isinstance(manifest, dict) else None
    stacks = token_stack_ids(str_list(stack)) if is_str_list(stack) else list(profile["stack_profiles"])
    version = manifest.get("schema_version") if isinstance(manifest, dict) else None
    return gap_report(
        hooks=info["hooks"], stacks=stacks,
        toolkits={s: STACK_PACK_REGISTRY.get(s).toolkit for s in stacks if STACK_PACK_REGISTRY.has(s)},
        capabilities=profile["capabilities"], waivers=honored, unhonored=unhonored,
        stateful_core=audit["stateful_core"],
        storage_advisories=audit_storage_advisories(root, manifest, bool(audit["manifest_errors"])),
        harness_present=bool(audit["present"]), manifest_schema_version=version if type(version) is int else None,
        signals=profile_signals(profile), opt_ins=opt_ins,
    )


def audit_storage_advisories(root: Path, manifest: Any, schema_invalid: bool) -> list[str]:
    """The `profiles.storage_advisories` decidable from Repository files and ``manifest`` alone (no copy-on-write or
    filesystem probe); an invalid effective Stack Pack metadata (or ``schema_invalid``) leaves the warm-cache facts
    unknown."""
    try:
        effective: Optional[dict[str, Any]] = effective_stack_metadata(manifest)
    except ValueError:
        effective = None
    try:
        warm = None if schema_invalid or effective is None else {**effective,
                                                                 "pack_trees": effective_pack_dep_trees(manifest)}
    except ValueError:
        warm = None
    cache_env = effective["cache_env"] if effective is not None else {}
    return storage_advisories({**storage_repo_facts(root, storage_commands(manifest), cache_env),
                               **warm_cache_facts(root, manifest, warm)})


def canonical_runtime(manifest: Any) -> Any:
    """A manifest's ``runtime`` as its canonical object (`validate_runtime`): the implicit ``{"runner": "host"}``
    when it declares none (a v2 manifest included, so migrating to an explicit host runtime is no loosening), and
    its raw value when invalid (still compared, never treated as host)."""
    if not isinstance(manifest, dict) or "runtime" not in manifest:
        return {"runner": "host"}
    raw = manifest["runtime"]
    try:
        return validate_runtime(raw)
    except ValueError:
        return ("invalid", json.dumps(raw, sort_keys=True, default=repr))


def canonical_setup(manifest: Any) -> Any:
    """A manifest's setup as canonical ``[{cwd, argv}]`` steps (`normalize_setup_steps`: a v2 ``setup_command``
    equals the same argv as one root v3 step, so migrating is no loosening), `_ABSENT` when it declares none or an
    empty ``setup_steps: []`` (no setup runs either way), and its raw values when they are invalid (still compared,
    never treated as absent)."""
    data = manifest if isinstance(manifest, dict) else {}
    if "setup_steps" not in data and "setup_command" not in data:
        return _ABSENT
    try:
        return normalize_setup_steps(data) or _ABSENT
    except ValueError:
        return ("invalid", json.dumps([data.get("setup_command"), data.get("setup_steps")], sort_keys=True,
                                      default=repr))


def gate_required_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                                 live_by_name: dict[str, Any], short: str) -> None:
    seen: set[str] = set()
    for hook in baseline_hooks:
        name = str(hook.get("name") or "").strip()
        if not name or name in seen or hook.get("optional", False) is not False:
            continue
        seen.add(name)
        current = live_by_name.get(name)
        if current is None:
            result["removed_required_hooks"].append(name)
            result["findings"].append(f"Gate loosening: required hook {name!r} (required at {short}) was removed")
        elif current.get("optional", False) is not False:
            result["downgraded_hooks"].append(name)
            result["findings"].append(
                f"Gate loosening: required hook {name!r} was downgraded to optional (required at {short})"
            )


def gate_doctor_findings(result: dict[str, Any], baseline_doctor: list[str], live_doctor: list[str],
                          short: str) -> None:
    live_doctor_set = {c.strip() for c in live_doctor}
    for cmd in baseline_doctor:
        if cmd.strip() not in live_doctor_set and cmd not in result["removed_doctor_commands"]:
            result["removed_doctor_commands"].append(cmd)
            result["findings"].append(f"Gate loosening: Doctor command `{cmd}` (present at {short}) was removed")


def gate_visual_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                               live_by_name: dict[str, Any], short: str) -> None:
    for hook in baseline_hooks:
        name = str(hook.get("name") or "").strip()
        if not name or hook.get("kind") != "visual_diff":
            continue
        current = live_by_name.get(name)
        reasons = visual_hook_loosening(hook, current) if current is not None else []
        if reasons and name not in result["loosened_visual_hooks"]:
            result["loosened_visual_hooks"].append(name)
            result["findings"].extend(
                f"Gate loosening: visual_diff hook {name!r} {why} (vs {short})" for why in reasons
            )


_DIFF_STATUS_RE = re.compile(r"[RC][0-9]{1,3}|[ADMTUXB]")


def parse_committed_renames(stdout: str) -> dict[str, str]:
    """old -> new for every `R<score>` record of a `git diff --name-status -z` stream; ``{}`` when the stream is
    malformed or truncated (fail closed). Other records (one path, two for `C<score>`) are skipped."""
    *tokens, tail = stdout.split("\0")
    if tail:
        return {}
    renames: dict[str, str] = {}
    records = iter(tokens)
    for status in records:
        paths = _diff_record_paths(status, records)
        if paths is None or (status[0] == "R" and paths[0] in renames):
            return {}
        if status[0] == "R":
            renames[paths[0]] = paths[1]
    return renames


def _diff_record_paths(status: str, records: Iterator[str]) -> Optional[list[str]]:
    """The non-empty path(s) following a valid ``status`` token (consumed from ``records``), else None."""
    if not _DIFF_STATUS_RE.fullmatch(status):
        return None
    width = 2 if status[0] in "RC" else 1
    paths = list(itertools.islice(records, width))
    return paths if len(paths) == width and all(paths) else None


def committed_renames(root: Path, base_sha: str) -> dict[str, str]:
    """old -> new for files renamed in commits ``base_sha..HEAD`` (read-only; ``{}`` when the diff fails)."""
    proc = facade()._git_ro(root, ["diff", "-M", "--diff-filter=R", "--name-status", "-z", "--no-relative",
                                   base_sha, "HEAD"], timeout=60)
    return parse_committed_renames(proc.stdout) if proc.returncode == 0 else {}


def _renamed_cover(glob: str, live_covers: set[str], renames: Optional[Mapping[str, str]],
                   old_present: Optional[Callable[[str], bool]]) -> bool:
    """Whether the literal `covers` path ``glob`` was renamed in a commit to a path the live covers match, and is
    gone from the working tree. Glob patterns, missing rename data and a recreated old path never qualify."""
    if renames is None or old_present is None or any(ch in glob for ch in "*?[]"):
        return False
    new = renames.get(glob)
    return new is not None and not old_present(glob) and any_match(live_covers, new)


def formal_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any], *,
                     renames: Optional[Mapping[str, str]] = None,
                     old_present: Optional[Callable[[str], bool]] = None) -> list[str]:
    """Ways ``live_hook`` weakens the committed `formal_spec` ``base_hook``: a kind change, a dropped `covers`
    glob, or a committed `trace_config` that is changed or removed. A literal `covers` path counts as kept when
    `_renamed_cover` proves a committed rename (``renames`` / ``old_present`` default to no renames)."""
    if live_hook.get("kind") != "formal_spec":
        return [f"changes its kind from `formal_spec` to {live_hook.get('kind')!r}"]
    live_covers = {c.strip() for c in str_list(live_hook.get("covers"))}
    dropped = [g for g in str_list(base_hook.get("covers"))
               if g.strip() not in live_covers and not _renamed_cover(g.strip(), live_covers, renames, old_present)]
    reasons = ["drops covers glob(s) " + ", ".join(f"`{g}`" for g in dropped)] if dropped else []
    for key in ("trace_config", "bounds"):
        if key in base_hook and live_hook.get(key) != base_hook[key]:
            how = "removes" if key not in live_hook else "changes"
            reasons.append(f"{how} its committed `{key}` ({base_hook[key]!r} -> {live_hook.get(key)!r})")
    return reasons + mutation_proof_loosening(base_hook.get("mutation_proof"), live_hook.get("mutation_proof"))


def mutation_proof_loosening(base: Any, live: Any) -> list[str]:
    """Ways a live `mutation_proof` weakens the committed one: removed, its `command` or `exit_code` changed or
    removed, or its `verified_commit` receipt removed (re-proving at a new commit and `verified_at` are free)."""
    if not isinstance(base, dict):
        return []
    if not isinstance(live, dict):
        return ["removes its committed `mutation_proof`"]
    reasons = [f"changes its committed `mutation_proof.{key}` ({base[key]!r} -> {live.get(key)!r})"
               for key in ("command", "exit_code") if key in base and live.get(key) != base[key]]
    if "verified_commit" in base and "verified_commit" not in live:
        reasons.append("removes its committed `mutation_proof.verified_commit` receipt")
    return reasons


def gate_formal_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                               live_by_name: dict[str, Any], short: str, *,
                               renames: Optional[Mapping[str, str]] = None,
                               old_present: Optional[Callable[[str], bool]] = None) -> None:
    """A committed `formal_spec` hook may not change kind, drop a `covers` glob (a committed rename aside, see
    `formal_loosening`) or change / remove its `trace_config` (removal is a required-hook finding). Base hooks of
    other kinds, including v1 `invariant` hooks migrating to v2, are not compared."""
    loosening = functools.partial(formal_loosening, renames=renames, old_present=old_present)
    gate_kind_hook_findings(result, baseline_hooks, live_by_name, short, "formal_spec", loosening,
                             key="loosened_formal_hooks")


def code_health_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any]) -> list[str]:
    """Ways ``live_hook`` weakens the committed `code_health` ``base_hook``: a kind change, or a committed
    `max_crap` / `max_clone_percent` that is removed, invalidated or raised (equal or lower is tightening)."""
    if live_hook.get("kind") != "code_health":
        return [f"changes its kind from `code_health` to {live_hook.get('kind')!r}"]
    reasons = [*new_threshold_overrides(base_hook, live_hook, ("max_crap", "max_clone_percent")),
               *changed_only_narrowing(base_hook, live_hook)]
    for key, valid in (("max_crap", valid_positive_number), ("max_clone_percent", valid_percent)):
        base_v, live_v = base_hook.get(key), live_hook.get(key)
        if key not in base_hook:
            continue
        if key not in live_hook:
            reasons.append(f"removes its committed `{key}` ({base_v!r})")
        elif not valid(live_v) or (valid(base_v) and live_v > base_v):
            reasons.append(f"raises `{key}` from {base_v!r} to {live_v!r}")
    return reasons


def new_threshold_overrides(base_hook: dict[str, Any], live_hook: dict[str, Any], keys: Iterable[str]) -> list[str]:
    """Threshold ``keys`` the live hook adds to a committed hook that had none: the value reaches the committed
    command (``FACTONIO_*``) and may override a stricter built-in default, so it cannot be proven to tighten."""
    return [f"adds `{key}` ({live_hook[key]!r}) to a committed hook that had none (cannot prove it tightens the "
            "committed bar)" for key in keys if key in live_hook and key not in base_hook]


def changed_only_narrowing(base_hook: dict[str, Any], live_hook: dict[str, Any]) -> list[str]:
    """A committed whole-repository scope (`changed_only: false`) narrowed to changed files (`true` or omitted)."""
    if base_hook.get("changed_only") is False and live_hook.get("changed_only") is not False:
        return ["narrows `changed_only` from false to changed files only"]
    return []


def gate_kind_hook_findings(result: dict[str, Any], baseline_hooks: list[Any], live_by_name: dict[str, Any],
                             short: str, kind: str, loosening: Callable[[dict[str, Any], dict[str, Any]], list[str]],
                             key: Optional[str] = None) -> None:
    """Record every committed ``kind`` hook that its live counterpart weakens (``loosening`` reasons)."""
    key = key or f"loosened_{kind}_hooks"
    for hook in baseline_hooks:
        name = str(hook.get("name") or "").strip()
        current = live_by_name.get(name)
        if not name or hook.get("kind") != kind or current is None:
            continue
        reasons = loosening(hook, current)
        if reasons and name not in result[key]:
            result[key].append(name)
            result["findings"].extend(f"Gate loosening: {kind} hook {name!r} {why} (vs {short})" for why in reasons)


def gate_code_health_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                                    live_by_name: dict[str, Any], short: str) -> None:
    gate_kind_hook_findings(result, baseline_hooks, live_by_name, short, "code_health", code_health_loosening)


def threshold_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any], key: str,
                         valid: Callable[[Any], TypeGuard[int | float]]) -> list[str]:
    """A committed floor ``key`` that the live hook removes, invalidates or lowers (equal or higher is tightening)."""
    if key not in base_hook:
        return []
    base_v, live_v = base_hook.get(key), live_hook.get(key)
    if key not in live_hook:
        return [f"removes its committed `{key}` ({base_v!r})"]
    if not valid(live_v) or (valid(base_v) and live_v < base_v):
        return [f"lowers `{key}` from {base_v!r} to {live_v!r}"]
    return []


def mutation_loosening(base_hook: dict[str, Any], live_hook: dict[str, Any]) -> list[str]:
    """Ways ``live_hook`` weakens the committed `mutation` ``base_hook``: a kind change, a lowered / removed /
    invalidated `min_kill_rate` or `max_mutants`, a changed or removed `manifest_path`, or a committed
    `changed_only: false` narrowed to `true` / omitted (the default scope is changed-only)."""
    if live_hook.get("kind") != "mutation":
        return [f"changes its kind from `mutation` to {live_hook.get('kind')!r}"]
    reasons = threshold_loosening(base_hook, live_hook, "min_kill_rate", valid_percent)
    reasons += threshold_loosening(base_hook, live_hook, "max_mutants", positive_int)
    reasons += new_threshold_overrides(base_hook, live_hook, ("min_kill_rate", "max_mutants"))
    if "manifest_path" in base_hook and live_hook.get("manifest_path") != base_hook["manifest_path"]:
        reasons.append(f"changes its committed `manifest_path` from {base_hook['manifest_path']!r} to "
                       f"{live_hook.get('manifest_path')!r}")
    return reasons + changed_only_narrowing(base_hook, live_hook)


def gate_mutation_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                                 live_by_name: dict[str, Any], short: str) -> None:
    gate_kind_hook_findings(result, baseline_hooks, live_by_name, short, "mutation", mutation_loosening)


def gate_report_hook_findings(result: dict[str, Any], baseline_hooks: list[Any],
                               live_by_name: dict[str, Any], short: str) -> None:
    """A committed hook ``report`` may not be removed, have its ``parser`` / ``path`` changed, be invalidated or have
    an effective threshold weakened (`reports.report_loosening`); adding one or tightening it is free."""
    for finding in report_loosening(baseline_hooks, live_by_name.values()):
        name = finding["name"]
        if name not in result["loosened_report_hooks"]:
            result["loosened_report_hooks"].append(name)
        result["findings"].append(f"Gate loosening: hook {name!r} {finding['reason']} (vs {short})")


def gate_flake_runs_findings(result: dict[str, Any], baseline_hooks: list[Any],
                             live_by_name: dict[str, Any], short: str) -> None:
    """A committed hook ``flake_runs`` may not be removed, invalidated or lowered (`threshold_loosening`); adding or
    raising it is free. The hook lands in ``loosened_hook_commands``: it weakens how the committed command runs."""
    for hook in baseline_hooks:
        name = str(hook.get("name") or "").strip() if isinstance(hook, dict) else ""
        current = live_by_name.get(name)
        if not name or current is None:
            continue
        reasons = threshold_loosening(hook, current, "flake_runs", valid_flake_runs)
        if reasons and name not in result["loosened_hook_commands"]:
            result["loosened_hook_commands"].append(name)
        result["findings"].extend(f"Gate loosening: hook {name!r} {why} (vs {short})" for why in reasons)


def probe_names(probes: Any) -> list[str]:
    items = probes if isinstance(probes, list) else []
    names = (str(p.get("name") or "").strip() for p in items if isinstance(p, dict))
    return list(dict.fromkeys(n for n in names if n))


def probes_by_name(probes: Any) -> dict[str, dict[str, Any]]:
    items = probes if isinstance(probes, list) else []
    out: dict[str, dict[str, Any]] = {}
    for probe in items:
        name = str(probe.get("name") or "").strip() if isinstance(probe, dict) else ""
        if name:
            out.setdefault(name, probe)
    return out


def gate_sensitivity_probe_findings(result: dict[str, Any], baseline_probes: Any, live_probes: Any,
                                     short: str) -> None:
    """A committed sensitivity probe may not be removed, nor its `command` / `negative_command` edited (an edited
    negative control can be made to fail for an unrelated reason, proving nothing)."""
    live = probes_by_name(live_probes)
    for name, probe in probes_by_name(baseline_probes).items():
        current = live.get(name)
        if current is None:
            result["removed_sensitivity_probes"].append(name)
            result["findings"].append(f"Gate loosening: sensitivity probe {name!r} (committed at {short}) was removed")
            continue
        edited = [key for key in ("command", "negative_command") if _norm_cmd(current.get(key)) != _norm_cmd(probe.get(key))]
        if edited:
            result["loosened_sensitivity_probes"].append(name)
            result["findings"].extend(f"Gate loosening: sensitivity probe {name!r} edits its committed `{key}` "
                                      f"(vs {short})" for key in edited)


def _norm_cmd(command: Any) -> Any:
    """A hook / probe command compared modulo surrounding whitespace of a shell string (schema normalization)."""
    return command.strip() if isinstance(command, str) else command


def gate_hook_command_findings(result: dict[str, Any], baseline_hooks: list[Any], live_by_name: dict[str, Any],
                                short: str) -> None:
    """Every committed hook command must stay byte-identical (whatever the kind): proving that an edited command
    keeps its bar is undecidable. `visual_diff` hooks report it through `visual_hook_loosening`."""
    for hook in baseline_hooks:
        name = str(hook.get("name") or "").strip() if isinstance(hook, dict) else ""
        current = live_by_name.get(name)
        if not name or current is None or hook.get("kind") == "visual_diff" or name in result["loosened_hook_commands"]:
            continue
        if _norm_cmd(current.get("command")) != _norm_cmd(hook.get("command")):
            result["loosened_hook_commands"].append(name)
            result["findings"].append(f"Gate loosening: hook {name!r} edits its committed command (vs {short}); a "
                                      "committed hook command must stay byte-identical")


_ABSENT: Any = object()


def gate_setup_command_findings(result: dict[str, Any], baseline: dict[str, Any], live_manifest: Any,
                                 short: str) -> None:
    """The opt-in Mechanical Verification setup runs before every gate, so adding, editing or removing it is flagged;
    a v2 ``setup_command`` and the v3 ``setup_steps`` it migrates to compare canonically (`canonical_setup`)."""
    base_cmd = baseline.get("setup_steps", _ABSENT)
    live_cmd = canonical_setup(live_manifest)
    if base_cmd == live_cmd or (base_cmd is _ABSENT and live_cmd is _ABSENT):
        return
    how = "adds" if base_cmd is _ABSENT else ("removes" if live_cmd is _ABSENT else "edits")
    live_v3 = isinstance(live_manifest, dict) and "setup_steps" in live_manifest
    key = "setup_steps" if live_v3 or baseline.get("setup_key") == "setup_steps" else "setup_command"
    result["changed_setup_command"].append(key)
    result["findings"].append(f"Gate loosening: harness.json {how} the committed `{key}` (vs {short})")


def gate_runtime_findings(result: dict[str, Any], baseline: dict[str, Any], live_manifest: Any, short: str) -> None:
    """Every deterministic gate runs inside the committed ``runtime``, so changing its runner or options, removing
    it or invalidating it is flagged; an absent ``runtime`` equals ``{"runner": "host"}`` (`canonical_runtime`)."""
    if baseline["runtime"] == canonical_runtime(live_manifest):
        return
    how = "edits" if isinstance(live_manifest, dict) and "runtime" in live_manifest else "removes"
    result["changed_runtime"].append("runtime")
    result["findings"].append(f"Gate loosening: harness.json {how} the committed `runtime` (vs {short})")


def gate_watched_files_findings(result: dict[str, Any], baseline: dict[str, Any], live_manifest: Any,
                                short: str) -> None:
    """Removing a committed ``watched_files`` pattern stops surfacing edits to the files it watches."""
    live = {g.strip() for g in str_list(live_manifest.get("watched_files") if isinstance(live_manifest, dict) else None)}
    removed = [g for g in dict.fromkeys(baseline.get("watched_files") or []) if g.strip() not in live]
    if removed:
        result["loosened_watched_files"].extend(removed)
        result["findings"].append("Gate loosening: harness.json removes committed `watched_files` pattern(s) "
                                  + ", ".join(f"`{g}`" for g in removed) + f" (vs {short})")


def watched_file_changes(root: Path, sha: str, baseline: dict[str, Any], live_manifest: Any) -> list[str]:
    """Non-blocking: files changed since ``sha`` (committed or in the working tree) that a committed or live
    ``watched_files`` pattern matches (they may loosen a gate indirectly, so a reviewer looks at them)."""
    live = live_manifest.get("watched_files") if isinstance(live_manifest, dict) else None
    patterns = [*(baseline.get("watched_files") or []), *str_list(live)]
    if not patterns:
        return []
    return watched_file_matches(patterns, changed_files(root, sha))


def detect_harness_gate_loosening(repo_path: str | Path, base_ref: Optional[str] = None) -> dict[str, Any]:
    """Strictly read-only: flag required hooks removed or downgraded to optional, dropped Doctor commands,
    committed `visual_diff` hooks whose command is edited, `max_diff` raised/removed/invalidated, or baseline
    unfrozen, committed `formal_spec` hooks whose kind changes or `covers` shrink, committed `code_health` hooks whose
    kind changes or whose `max_crap` / `max_clone_percent` is raised or removed, committed `mutation` hooks whose
    kind, `manifest_path` or `changed_only: false` scope changes or whose `min_kill_rate` / `max_mutants` is lowered
    or removed, newly added `code_health` / `mutation` threshold overrides, committed `formal_spec` `bounds` /
    `mutation_proof` edits (a literal `covers` path renamed in ``base_ref..HEAD`` is kept, only when ``base_ref``
    is given), any edited committed hook command, a committed hook `report` removed, re-pointed or with a
    weakened effective threshold, a committed hook `flake_runs` removed or lowered, an added / edited / removed
    `setup_command`, an added or widened gap waiver, removed
    or edited committed `sensitivity_probes`, an unreadable or corrupt live harness, and frozen
    baseline files modified since ``base_ref`` (default ``HEAD``: working-tree edits only), comparing the live
    `.factonio/` with the harness committed at ``base_ref``. A committed schema v1 base (`invariant` hooks) is
    read as-is, so migrating it to v2 kinds is no loosening while dropped or downgraded gates still are."""
    root = Path(repo_path).expanduser()
    result = unchecked_gate(base_ref)
    ref = validate_ref(base_ref) if base_ref is not None else None
    if not is_git_repo_path(root):
        if ref is not None:
            raise ValueError(f"base_ref {ref!r} given but {root} is not a git repository")
        result["reason"] = "not a git repository"
        return result
    sha = resolve_commit(root, ref) if ref is not None else head_commit(root)
    if ref is not None and not sha:
        raise ValueError(f"base_ref {ref!r} does not resolve to a commit in {root}")
    if not sha:
        result["reason"] = "no HEAD commit"
        return result
    result["base_commit"] = sha
    baseline = baseline_gates(root, sha)
    live = discover_harness(root)
    live_hooks = live["hooks"]
    broken = bool(live.get("unreadable") or live.get("manifest_error"))
    if baseline is None:
        result["reason"] = f"no {HARNESS_DIR_NAME}/ harness committed at {sha[:12]}"
        # A first, not-yet-committed harness has no committed gates to compare, but its frozen baselines that
        # already exist at ``sha`` are still protected (`baseline_source: live`), and an unreadable or corrupt one
        # fails closed.
        if not broken and not any(frozen_baseline_globs(h) for h in live_hooks
                                  if isinstance(h, dict) and str(h.get("name") or "").strip()):
            result["watched_file_changes"] = watched_file_changes(root, sha, {}, live["manifest"])
            return result
        baseline = {"source": "live", "hooks": [], "doctor": [], "sensitivity_probes": None}
    result["checked"] = True
    result["baseline_source"] = baseline["source"]
    if broken:
        result["findings"].append(f"Gate loosening: {live.get('manifest_error') or UNREADABLE_HARNESS_ERROR}")
    committed_gate_findings(result, baseline, live, sha[:12],
                            renames=committed_renames(root, sha) if ref is not None else None,
                            old_present=lambda p: (root / p).exists() or (root / p).is_symlink())
    result["watched_file_changes"] = watched_file_changes(root, sha, baseline, live["manifest"])
    # A live hook may freeze more files than the committed one (or be new): its existing baselines count too.
    frozen = collect_frozen_globs(baseline["hooks"], live_hooks)
    result["visual_baseline_changes"] = frozen_baseline_changes(root, frozen, sha)
    for change in result["visual_baseline_changes"]:
        files = ", ".join(change["changed_files"][:5])
        result["findings"].append(
            f"Gate loosening: frozen baseline of visual_diff hook {change['name']!r} was modified since {sha[:12]}: "
            f"{files}"
        )
    result["loosened"] = bool(result["findings"])
    return result


def committed_gate_findings(result: dict[str, Any], baseline: dict[str, Any], live: dict[str, Any],
                             short: str, *, renames: Optional[Mapping[str, str]] = None,
                             old_present: Optional[Callable[[str], bool]] = None) -> None:
    """Every way the live harness weakens the ``baseline`` gates committed at ``short`` (recorded in ``result``);
    ``renames`` / ``old_present`` feed `formal_loosening`'s committed-rename rule."""
    live_by_name = {str(h.get("name") or "").strip(): h for h in live["hooks"]}
    hooks = baseline["hooks"]
    gate_required_hook_findings(result, hooks, live_by_name, short)
    gate_doctor_findings(result, baseline["doctor"], list(live["phases"].get("doctor") or []), short)
    gate_hook_command_findings(result, hooks, live_by_name, short)
    gate_visual_hook_findings(result, hooks, live_by_name, short)
    gate_formal_hook_findings(result, hooks, live_by_name, short, renames=renames, old_present=old_present)
    gate_code_health_hook_findings(result, hooks, live_by_name, short)
    gate_mutation_hook_findings(result, hooks, live_by_name, short)
    gate_report_hook_findings(result, hooks, live_by_name, short)
    gate_flake_runs_findings(result, hooks, live_by_name, short)
    gate_sensitivity_probe_findings(result, baseline["sensitivity_probes"],
                                     (live["manifest"] or {}).get("sensitivity_probes"), short)
    if baseline["source"] != "live":
        gate_setup_command_findings(result, baseline, live["manifest"], short)
        gate_watched_files_findings(result, baseline, live["manifest"], short)
        gate_runtime_findings(result, baseline, live["manifest"], short)
        gate_dep_cache_findings(result, baseline, live["manifest"], short)
        gate_gap_waiver_findings(result, baseline, live["manifest"], short)


def collect_frozen_globs(committed_hooks: Iterable[Any], live_hooks: Iterable[Any]) -> dict[str, list[str]]:
    """hook name -> frozen `baseline_paths` of the committed hooks unioned with the live ones."""
    frozen: dict[str, list[str]] = {}
    for hook in [*committed_hooks, *live_hooks]:
        name = str(hook.get("name") or "").strip() if isinstance(hook, dict) else ""
        globs = frozen_baseline_globs(hook) if name else []
        if globs:
            frozen[name] = list(dict.fromkeys([*frozen.get(name, []), *globs]))
    return frozen


def pre_execution_frozen_contract(root: Path, gate: dict[str, Any],
                                   live_hooks: list[Any]) -> tuple[Optional[str], dict[str, list[str]]]:
    """The base commit and effective frozen globs (committed union live) fixed before Doctor/hooks run."""
    sha = gate.get("base_commit")
    if not sha:
        return None, {}
    committed = baseline_gates(root, sha)
    return sha, collect_frozen_globs((committed or {}).get("hooks") or [], live_hooks)


def frozen_contract_gate(root: Path, sha: str, frozen: dict[str, list[str]],
                          base_ref: Optional[str]) -> dict[str, Any]:
    """Re-check the pre-execution frozen contract after Doctor/hooks ran, whatever they did to `.factonio/`: a
    frozen hook removed or unfrozen meanwhile is flagged, and its baselines are still compared with ``sha``."""
    result = {**unchecked_gate(base_ref), "checked": True, "base_commit": sha, "baseline_source": "pre-execution"}
    now = collect_frozen_globs([], discover_harness(root)["hooks"])
    for name, globs in frozen.items():
        dropped = [g for g in globs if g not in now.get(name, [])]
        if dropped:
            result["loosened_visual_hooks"].append(name)
            result["findings"].append(
                f"Gate loosening: frozen visual_diff hook {name!r} was removed or unfrozen while Doctor/hooks ran "
                f"(baseline glob(s) {', '.join(f'`{g}`' for g in dropped)} no longer frozen)"
            )
    result["visual_baseline_changes"] = frozen_baseline_changes(root, frozen, sha)
    for change in result["visual_baseline_changes"]:
        files = ", ".join(change["changed_files"][:5])
        result["findings"].append(
            f"Gate loosening: frozen baseline of visual_diff hook {change['name']!r} was modified since "
            f"{sha[:12]}: {files}"
        )
    result["loosened"] = bool(result["findings"])
    return result


def formal_spec_findings_at(root: Path, head: str, hook: dict[str, Any],
                             tree: Optional[dict[str, tuple[str, str]]], out: dict[str, Any]) -> None:
    name = str(hook.get("name") or "").strip()
    label = f"formal_spec {name!r}"
    present = {k: hook[k] for k in (*FORMAL_SPEC_META_KEYS, "covered_sha256") if hook.get(k) is not None}
    try:
        meta = validate_formal_spec_meta(present, label)
    except ValueError as exc:
        out["findings"].append(f"{label} at {head[:12]} has invalid metadata: {exc}")
        return
    covers, sync = meta["covers"], meta["sync_commit"]
    if tree is None:
        out["findings"].append(f"{label}: cannot read the tree at {head[:12]}")
        return
    for glob in covers:
        if not any(glob_matches(glob, rel) for rel in tree):
            out["dead_cover_globs"].append({"hook": name, "glob": glob})
            out["findings"].append(f"{label} covers glob `{glob}` matches no file at {head[:12]}")
    if "covered_sha256" in meta:
        digest_findings_at(root, head, name, meta, out)
        return
    sync_sha = resolve_commit(root, sync)
    if not sync_sha:
        out["unresolved_sync_commits"].append({"name": name, "sync_commit": sync})
        out["findings"].append(f"{label} sync_commit `{sync}` does not resolve to a commit")
        return
    proc = facade()._git_ro(root, ["diff", "--name-only", "-z", "--no-renames", sync_sha, head], timeout=60)
    if proc.returncode != 0:
        out["findings"].append(f"{label}: cannot diff {sync_sha[:12]}..{head[:12]}")
        return
    hits = sorted(p for p in proc.stdout.split("\0") if p and any_match(covers, p))
    if hits:
        out["stale_formal_specs"].append({"name": name, "sync_commit": sync_sha, "covers": covers,
                                          "changed_files": hits})
        out["findings"].append(f"Stale required {label}: covered file(s) changed since sync_commit "
                               f"{sync_sha[:12]}: {', '.join(hits[:5])}")


def digest_findings_at(root: Path, head: str, name: str, meta: dict[str, Any], out: dict[str, Any]) -> None:
    """A `covered_sha256` spec at ``head``: stale unless the committed covered tree hashes to it (`sync_commit` is
    provenance only and never resolved)."""
    declared, covers = meta["covered_sha256"], meta["covers"]
    live, covered = committed_covered_digest(root, head, covers)
    if covered_digest_fresh(declared, live):
        return
    out["stale_formal_specs"].append({"name": name, "sync_commit": meta["sync_commit"], "covers": covers,
                                      "changed_files": covered, "covered_sha256": declared,
                                      "live_covered_sha256": live})
    out["findings"].append(
        f"Stale required formal_spec {name!r}: covered file(s) at {head[:12]} no longer match covered_sha256 "
        f"{declared[:12]}: {', '.join(covered[:5])}; "
        + (f"re-prove it and set covered_sha256 to {live}" if live else
           "a covered path is unreadable or not a regular file or symlink"))


def noncanonical_kind_findings(hooks: list[Any], head: str) -> list[str]:
    """Committed hooks whose `kind` is padded (e.g. ``" formal_spec "``): the exact-match gate selectors would
    silently skip them, so they block instead. Padded deprecated kinds are left to the schema deprecation path."""
    out: list[str] = []
    for hook in hooks:
        kind = hook.get("kind") if isinstance(hook, dict) else None
        if isinstance(kind, str) and kind != kind.strip() and kind.strip() not in DEPRECATED_HOOK_KINDS:
            out.append(f"hook {str(hook.get('name') or '')!r} at {head[:12]} has non-canonical kind {kind!r}")
    return out


def check_formal_specs_at_commit(repo_path: str | Path, commit_ref: str) -> dict[str, Any]:
    """Strictly read-only: whether the required `formal_spec` hooks committed at ``commit_ref`` are in sync with
    that commit (live `covers`, resolvable `sync_commit`, no covered file changed in `sync_commit..commit`).
    Reads only git objects (`_git_ro`), never the working tree or index; ``ValueError`` when the commit is unknown,
    `OSError` when a committed `.factonio/` file cannot be read (never mistaken for an absent harness)."""
    root = Path(repo_path).expanduser()
    ref = validate_ref(commit_ref)
    if not is_git_repo_path(root):
        raise ValueError(f"{root} is not a git repository")
    head = resolve_commit(root, ref)
    if not head:
        raise ValueError(f"commit {ref!r} does not resolve to a commit in {root}")
    out: dict[str, Any] = {"checked": True, "ok": True, "blocking": False, "head_sha": head, "formal_specs": [],
                           "stale_formal_specs": [], "dead_cover_globs": [], "unresolved_sync_commits": [],
                           "findings": []}
    committed = baseline_gates(root, head, strict=True) or {"hooks": []}
    out["findings"].extend(noncanonical_kind_findings(committed["hooks"], head))
    required = [h for h in committed["hooks"]
                if isinstance(h, dict) and h.get("kind") == "formal_spec" and h.get("optional") is not True]
    out["formal_specs"] = [str(h.get("name") or "") for h in required]
    tree = committed_tree(root, head) if required else None
    for hook in required:
        formal_spec_findings_at(root, head, hook, tree, out)
    out["blocking"] = bool(out["findings"])
    out["ok"] = not out["blocking"]
    return out
