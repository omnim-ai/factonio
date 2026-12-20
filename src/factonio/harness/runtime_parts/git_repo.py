"""Read-only git probes of the harness runtime: repository resolution, commits, changed files, git directories
and glob verification (every probe uses `--no-optional-locks` through the patchable `facade()` seams).
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any, Optional, Sequence

from ...foundation.git_cli import GIT_LOCATION_ENV_VARS, clean_git_env, run_git_ro
from ...config.config import registered_repo_for_path
from ...foundation.validators import effective_opt_ins
from ..schema import (
    HARNESS_DIR_NAME, SKIP_DIRS, VERIFY_MD_NAME, glob_matches, hook_report_version_errors, pruned_path_filter,
    str_list, validate_hooks, validate_ref,
)
from .fs_primitives import facade, path_exists


GITHUB_REMOTE_RE = re.compile(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?\Z")


def location_free_env() -> Optional[dict[str, str]]:
    """`git_cli.clean_git_env()` when any inherited `GIT_LOCATION_ENV_VARS` entry could redirect a git command away
    from its ``cwd``, else ``None`` (inherit unchanged)."""
    return clean_git_env() if GIT_LOCATION_ENV_VARS.intersection(os.environ) else None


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
        from ...config.config import get_repo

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


STRICT_STAT_CONFIG = ("-c", "core.checkStat=default", "-c", "core.trustctime=true", "-c", "core.fsmonitor=false",
                      *(("-c", "core.filemode=true") if os.name == "posix" else ()))


def strict_git_probe(work: Path, args: list[str]) -> Optional[str]:
    """Read-only git stdout in ``work`` with stat checks pinned strict (setup may rewrite the shared git config to
    hide content changes behind a lax stat), or ``None`` when git fails."""
    proc = facade()._git_ro(work, [*STRICT_STAT_CONFIG, *args], timeout=120)
    return proc.stdout if proc.returncode == 0 else None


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
    `validate_manifest` never sees, plus every verify.md hook line declaring ``batch`` or ``resources`` (`md_v5_key_errors`)
    whichever file the hooks come from: both live only in harness.json hooks."""
    manifest = info.get("manifest")
    batches = [f"{VERIFY_MD_NAME} {e}" for e in info.get("md_v5_key_errors") or []]
    if not info.get("present") or not info.get("hooks") or (manifest is not None and manifest.get("hooks") is not None):
        return batches
    errors = [*batches, *(f"{VERIFY_MD_NAME} {e}" for e in hook_report_version_errors(manifest, info["hooks"]))]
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
