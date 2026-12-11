"""Collision-safe local checkout paths for registered Repositories."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Optional

from .repo_origin import assert_origin_consistent, assert_origin_on_host, git_origin_owner_repo, same_repo

# Patch seams (`factonio.repos._run_gh`, ...) resolve through the package facade at call time.
_facade = sys.modules[__package__]


def canonical_path(path: Any) -> Path:
    """Absolute path with every symlinked component resolved; never raises on loops or missing targets."""
    return Path(os.path.realpath(Path(path).expanduser()))


def _claimed(path: Path, other_registered_paths: Any) -> bool:
    """Whether ``path`` *or any symlink alias of it* is the canonical checkout of another Repository."""
    return canonical_path(path) in other_registered_paths


def _split_checkout_name(full_repo: str) -> tuple[str, str]:
    owner, _, name = full_repo.partition("/")
    for part in (owner, name):
        if part in ("", ".", "..") or "/" in part or "\\" in part:
            raise ValueError(f"Invalid repository {full_repo!r} for a checkout path (path traversal)")
    return owner, name


def saved_checkout(existing_entry: Any, other_registered_paths: Any) -> Optional[Path]:
    saved = existing_entry.get("path") if isinstance(existing_entry, dict) else None
    if not isinstance(saved, str) or not saved.strip():
        return None
    resolved = canonical_path(saved)
    return None if _claimed(resolved, other_registered_paths) else resolved


def choose_default_checkout_path(
    full_repo: str,
    repos_root: Path,
    *,
    explicit_local_path: Optional[str] = None,
    existing_entry: Optional[dict[str, Any]] = None,
    other_registered_paths: Any = frozenset(),
    legacy_exists: bool = False,
    legacy_origin: Optional[str] = None,
    qualified_exists: bool = False,
    qualified_origin: Optional[str] = None,
) -> Path:
    """Decide the local checkout for ``full_repo``; raise ``ValueError`` instead of colliding.

    Order: explicit ``local_path`` > the entry's saved ``path`` > an existing ``<repos_root>/<name>`` whose
    ``origin`` is this repository > ``<repos_root>/<owner>/<name>``. A path whose canonical (symlink-resolved)
    form is claimed by another registered Repository is never returned, and the qualified default fails closed
    when occupied by an unrelated checkout, directory, file or dangling symlink.
    """
    owner, name = _split_checkout_name(full_repo)
    if explicit_local_path:
        target = canonical_path(explicit_local_path)
        if _claimed(target, other_registered_paths):
            raise ValueError(f"Checkout path {target} is already registered to another Repository")
        return target
    saved = saved_checkout(existing_entry, other_registered_paths)
    if saved is not None:
        return saved
    legacy = repos_root / name
    if legacy_exists and same_repo(legacy_origin, full_repo) and not _claimed(legacy, other_registered_paths):
        return legacy
    qualified = repos_root / owner / name
    if _claimed(qualified, other_registered_paths):
        raise ValueError(f"Checkout path {qualified} is already registered to another Repository")
    if qualified_exists and not same_repo(qualified_origin, full_repo):
        raise ValueError(f"Checkout path {qualified} is occupied by an unrelated checkout, directory or file")
    return qualified


def other_checkout_paths(repos: dict[str, Any], slug: str) -> frozenset[Path]:
    paths: set[Path] = set()
    for other_slug, entry in repos.items():
        raw = entry.get("path") if isinstance(entry, dict) else None
        if other_slug != slug and isinstance(raw, str) and raw.strip():
            paths.add(canonical_path(raw))
    return frozenset(paths)


def _probe_checkout(path: Path, host: Optional[str] = None) -> tuple[bool, Optional[str]]:
    exists = path.exists() or path.is_symlink()
    return exists, (git_origin_owner_repo(path, host) if exists else None)


def resolve_checkout(
    full_repo: str, local_path: Optional[str], settings: dict[str, Any], repos: dict[str, Any], slug: str,
    host: Optional[str] = None,
) -> Path:
    """Probe the filesystem/``origin`` remotes and delegate to :func:`choose_default_checkout_path`."""
    repos_root = canonical_path(str(settings.get("repos_root") or "~/dev"))
    owner, name = _split_checkout_name(full_repo)
    probes: dict[str, Any] = {}
    if not local_path:
        legacy_exists, legacy_origin = _probe_checkout(repos_root / name, host)
        qualified_exists, qualified_origin = _probe_checkout(repos_root / owner / name, host)
        probes = {
            "legacy_exists": legacy_exists, "legacy_origin": legacy_origin,
            "qualified_exists": qualified_exists, "qualified_origin": qualified_origin,
        }
    existing = repos.get(slug)
    checkout = choose_default_checkout_path(
        full_repo,
        repos_root,
        explicit_local_path=local_path,
        existing_entry=existing if isinstance(existing, dict) else None,
        other_registered_paths=other_checkout_paths(repos, slug),
        **probes,
    )
    assert_origin_on_host(checkout, host)
    assert_origin_consistent(checkout, git_origin_owner_repo(checkout, host), full_repo)
    return checkout


def assert_checkout_unclaimed(checkout: Path, repos: dict[str, Any], slug: str) -> None:
    """Re-check under ``repos_store_lock()`` that no other Repository claimed ``checkout`` meanwhile."""
    if _claimed(checkout, other_checkout_paths(repos, slug)):
        raise ValueError(f"Checkout path {checkout} is already registered to another Repository")


def _is_git_checkout(path: Path) -> bool:
    if not path.is_dir() or not (path / ".git").exists():
        return False
    proc = _facade._run_git_ro(["rev-parse", "--is-inside-work-tree"], cwd=path)
    return proc.returncode == 0 and (proc.stdout or "").strip() == "true"


def local_checkout(local_path: Optional[str], repos: dict[str, Any], slug: str) -> Path:
    checkout = canonical_path(local_path)
    if _claimed(checkout, other_checkout_paths(repos, slug)):
        raise ValueError(f"Checkout path {checkout} is already registered to another Repository")
    if not _is_git_checkout(checkout):
        raise ValueError(f"local_path {checkout} is not an existing Git repository")
    return checkout
