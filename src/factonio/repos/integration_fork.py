"""The owner-configured integration fork: its effective settings, and what its Git remote really reaches (checked at
registration and before use)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

from ..foundation.ports import RepoIdentity
from ..foundation.registries import FORGE_REGISTRY, resolve_repo_forge_id
from ..foundation.vocabulary import BINDING_KEY
from ..verification.delivery_target import DeliveryBinding
from .repo_fields import (
    INTEGRATION_FIELDS, INTEGRATION_NAME_FIELDS, INTEGRATION_POLICY_FIELDS, validate_integration_policy,
    validate_integration_remote, validate_integration_repo,
)
from .repo_origin import is_mirror_remote, remote_repo_path, stored_host


def integration_policy(entry: Mapping[str, Any], field: str) -> str:
    """The effective fork policy of a registry entry: its own override, else ``ask``. It never inherits the upstream or
    global policy, and a stored value that is not valid (``null`` included) raises ``ValueError``."""
    if field not in entry:
        return "ask"
    policy = validate_integration_policy(field, entry[field])
    if policy is None:
        raise ValueError(f"the stored {field} is null; set ask or auto, or clear it")
    return policy


def binding_fields(bind: DeliveryBinding, entry: Optional[Mapping[str, Any]]) -> dict[str, Optional[str]]:
    """The fork settings and binding to show for the Workstream of ``bind``, whose registered Repository is ``entry``.
    ``integration_state`` is ``unknown``, with ``integration_error``, whenever it cannot be established."""
    state, reason = bind.state, bind.reason
    if entry is None or bind.repo_slug not in (None, entry["slug"]):
        state, reason = "unknown", reason or "the Workstream's Repository is not registered"
    view = integration_view(entry) if entry is not None else dict.fromkeys(INTEGRATION_FIELDS)
    return {**view, BINDING_KEY: bind.branch, "binding_revision": bind.revision, "integration_state": state,
            "integration_error": reason if state == "unknown" else None}


def integration_view(entry: Mapping[str, Any]) -> dict[str, Optional[str]]:
    """The four fork settings to show: the names (both null unless both are stored and valid) and the effective policies
    (null when the stored value is invalid)."""
    view: dict[str, Optional[str]] = dict.fromkeys(INTEGRATION_FIELDS)
    try:
        remote = validate_integration_remote(entry.get("integration_remote"))
        repo = validate_integration_repo(entry.get("integration_repo"))
    except ValueError:
        remote = repo = None
    if remote is not None and repo is not None:
        view.update(integration_remote=remote, integration_repo=repo)
    for field in INTEGRATION_POLICY_FIELDS:
        try:
            view[field] = integration_policy(entry, field)
        except ValueError:
            view[field] = None
    return view


def _declared_fork(entry: Mapping[str, Any]) -> tuple[str, str, str]:
    """``(remote, repo, forge)`` when the entry's settings alone can name a fork, before any checkout is read."""
    remote = validate_integration_remote(entry.get("integration_remote"))
    repo = validate_integration_repo(entry.get("integration_repo"))
    if remote is None or repo is None:
        raise ValueError("integration_remote and integration_repo must be configured together")
    forge = resolve_repo_forge_id(entry)
    if forge == "local":
        raise ValueError("a local-only repository has no forge, so it cannot have an integration fork")
    if repo.lower() == _upstream(entry):
        raise ValueError("integration_repo must be a fork, not the registered upstream repository")
    return remote, repo, forge


def _upstream(entry: Mapping[str, Any]) -> str:
    return str(entry.get("repo") or "").strip().lower()


def _registered_checkout(entry: Mapping[str, Any]) -> Path:
    path = entry.get("path")
    checkout = Path(path).expanduser() if isinstance(path, str) and path else None
    if checkout is None or not (checkout / ".git").exists():
        raise ValueError("the integration fork needs the registered checkout, which is missing")
    return checkout.resolve()


def resolve_integration_fork(entry: Mapping[str, Any]) -> RepoIdentity:
    """The fork a registry entry's ``integration_remote`` / ``integration_repo`` pair names, proven against the live
    checkout; call it again before every use, since remotes and URL rewrites can change after registration.

    ``ValueError`` unless both names are configured, ``origin`` still reaches only the registered upstream, and the
    remote's fetch and push URLs all reach that one other repository on the same forge host. Messages never carry a
    remote URL. Offline: it does not ask the forge whether the fork exists or was renamed.
    """
    remote, repo, forge = _declared_fork(entry)
    host, checkout = stored_host(entry), _registered_checkout(entry)
    if remote_repo_path(checkout, "origin", forge=forge, host=host) != _upstream(entry):
        raise ValueError("the checkout's origin remote must fetch from and push to only the registered upstream "
                         "repository before an integration fork can be used")
    if remote_repo_path(checkout, remote, forge=forge, host=host) != repo.lower() or is_mirror_remote(checkout, remote):
        raise ValueError("integration_remote must be an existing non-mirror remote of the registered checkout whose "
                         "fetch and push URLs all reach integration_repo on the registered forge host")
    return FORGE_REGISTRY.get(forge).parse_spec(repo, host=host)


def check_integration_settings(entry: Mapping[str, Any], updates: Mapping[str, Any]) -> None:
    """The part of `check_integration_update` that needs no checkout, so `add_repo` can refuse before it clones."""
    if all(updates.get(f) is None for f in INTEGRATION_FIELDS):
        return
    if resolve_repo_forge_id(entry) == "local":
        raise ValueError("a local-only repository has no forge, so it cannot have integration settings")
    if any(updates.get(f) is not None for f in INTEGRATION_NAME_FIELDS):
        _declared_fork(entry)


def check_integration_update(entry: Mapping[str, Any], updates: Mapping[str, Any]) -> None:
    """Refuse fork ``updates`` that do not hold on ``entry``, the registry entry they were just applied to: any value on
    a local-only repository, or a fork pair `resolve_integration_fork` cannot prove. Clearing always passes."""
    check_integration_settings(entry, updates)
    if any(updates.get(f) is not None for f in INTEGRATION_NAME_FIELDS):
        resolve_integration_fork(entry)
