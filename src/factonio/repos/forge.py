"""Forge routing for registered repositories: resolve each entry's `ports.ForgeAdapter` through
`registries.FORGE_REGISTRY` (never a concrete ``adapters.*`` import) and describe it as a `ports.RepoIdentity`.

GitHub keeps Factonio's full ``gh`` GraphQL Merge Gate in `repos.pr_gate`; GitLab and local Changes are inspected,
landed, closed and retargeted through their adapter here. `forge_display_name` / `format_change_ref` (``GitHub`` /
``GitLab``, ``#N`` / ``!N``) are the single-source forge display helpers."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any, Mapping, Optional

from ..foundation.ports import ChangeBase, ChangeId, ChangeMerge, ChangeState, ForgeAdapter, ForgeError, RepoIdentity
from ..foundation.registries import FORGE_REGISTRY, resolve_repo_forge_id
from ..trail import capture_gate_snapshot
from ..foundation.validators import is_local_only_entry, validate_change_id
from ..foundation.vocabulary import forge_display_name as forge_display_name, format_change_ref as format_change_ref
from .git_ops import fetch_refspec, is_local_only_repo, repo_host

logger = logging.getLogger(__name__)

# Everything an adapter call may raise for a reachable-but-failing forge (never a programming error).
FORGE_ERRORS: tuple[type[BaseException], ...] = (ForgeError, ValueError, OSError, subprocess.SubprocessError)


def repo_forge_id(entry: Optional[Mapping[str, Any]]) -> str:
    """The entry's forge id (``github`` for an unregistered ``None``); an invalid stored ``forge`` raises."""
    return resolve_repo_forge_id(entry or {})


def is_github(entry: Optional[Mapping[str, Any]]) -> bool:
    """Whether ``entry`` (or an unregistered ``None``) is served by the GitHub ``gh`` code paths."""
    return repo_forge_id(entry) == "github"


def repo_forge(entry: Optional[Mapping[str, Any]]) -> ForgeAdapter:
    return FORGE_REGISTRY.get(repo_forge_id(entry))


def repo_identity(entry: Mapping[str, Any]) -> RepoIdentity:
    """The registered entry as the `RepoIdentity` its Forge Adapter expects (``host`` validated, fail closed)."""
    forge = repo_forge_id(entry)
    return RepoIdentity(
        forge=forge, host=None if forge == "local" else repo_host(entry), path=str(entry.get("repo") or ""),
        slug=str(entry.get("slug") or ""), local_only=is_local_only_entry(entry),
    )


def entry_checkout(entry: Optional[Mapping[str, Any]]) -> Optional[Path]:
    """The entry's registered Git checkout, or ``None`` when unregistered or missing."""
    raw = entry.get("path") if entry else None
    path = Path(str(raw)).expanduser() if isinstance(raw, str) and raw.strip() else None
    return path if path is not None and (path / ".git").exists() else None


def change_url(entry: Optional[Mapping[str, Any]], change_id: ChangeId) -> Optional[str]:
    """The forge's web URL of ``change_id`` (``None`` for the local forge or an unusable entry / id)."""
    if not entry or not entry.get("repo"):
        return None
    try:
        return repo_forge(entry).change_url(repo_identity(entry), change_id)
    except (KeyError, ValueError):
        return None


def change_head_refspec(entry: Optional[Mapping[str, Any]], change_id: ChangeId) -> Optional[str]:
    """The entry's forge refspec fetching ``change_id``'s head into ``refs/factonio/change/<id>/head`` (GitHub
    ``refs/pull/<n>/head``, GitLab ``refs/merge-requests/<iid>/head``; ``None`` on the local forge)."""
    return repo_forge(entry).fetch_change_refspec(repo_identity(entry or {}), change_id)


def fetch_change_head(cwd: Path, remote: str, entry: Optional[Mapping[str, Any]], change_id: ChangeId) -> bool:
    """Fetch ``change_id``'s head from ``remote`` through its forge's refspec (``False`` when there is none)."""
    refspec = change_head_refspec(entry, change_id)
    return refspec is not None and fetch_refspec(cwd, remote, refspec)


def inspect_forge_change(entry: Mapping[str, Any], change_id: Any) -> ChangeState:
    """Live `ChangeState` of ``change_id`` on the entry's forge; a local Change is diffed against the registered
    ``default_branch``. Raises one of `FORGE_ERRORS` (``ValueError`` for an invalid id)."""
    ident = repo_identity(entry)
    cid = validate_change_id(change_id, forge=ident.forge)
    base = str(entry.get("default_branch") or "main") if ident.forge == "local" else None
    return repo_forge(entry).inspect_change(ident, cid, checkout=entry_checkout(entry), base_branch=base)


def inspect_forge_change_base(entry: Mapping[str, Any], change_id: Any) -> ChangeBase:
    """Live `ChangeBase` of ``change_id`` on the entry's forge. Raises one of `FORGE_ERRORS`."""
    ident = repo_identity(entry)
    return repo_forge(entry).inspect_change_base(ident, validate_change_id(change_id, forge=ident.forge))


def inspect_forge_change_identity(entry: Mapping[str, Any], change_id: Any, *, timeout: float) -> ChangeMerge:
    """Live state, head and base of ``change_id``, in one forge command of at most ``timeout`` seconds: no checks, reviews,
    threads or pages. Raises one of `FORGE_ERRORS`, also when the forge names no full head or no base."""
    ident = repo_identity(entry)
    live = repo_forge(entry).inspect_merge(ident, validate_change_id(change_id, forge=ident.forge), timeout=timeout)
    if not live.head_sha or not live.base_branch:
        raise ForgeError("the forge did not name the Change's head and base")
    return live


def capture_gate_result(entry: Optional[Mapping[str, Any]], full_repo: str, change_id: Any, gate: Mapping[str, Any], *,
                        source: str, **saving: Any) -> Optional[dict[str, Any]]:
    """Best-effort `trail.capture_gate_snapshot` (``saving``: its ``keep`` and ``strict``) of a numbered remote Change's gate
    result (healthy or failed), keyed by the registered slug (else ``full_repo``, also the fallback ``repo`` of a gate without one) with the forge's
    validated Change URL; skipped for the local forge and
    local-only repositories, and never raises or alters ``gate``. Returns the persisted snapshot (``None``: not
    persisted)."""
    identity: Mapping[str, Any] = entry or {"repo": full_repo}
    try:
        forge = repo_forge_id(identity)
        if forge == "local" or gate.get("local_only") or is_local_only_repo(identity):
            return None
        cid = int(change_id)
        return capture_gate_snapshot(
            {**gate, "repo": gate.get("repo") or full_repo}, repo_slug=str(identity.get("slug") or full_repo), forge=forge, change_id=cid,
            url=change_url(identity, cid) or gate.get("url"),
            entry_has_required_checks=identity.get("has_required_checks"), source=source, **saving,
        )
    except (KeyError, TypeError, ValueError, OSError) as exc:
        logger.debug("factonio gate snapshot: capture skipped: %s", exc)
        return None
