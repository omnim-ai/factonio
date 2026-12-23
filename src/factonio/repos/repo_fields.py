"""Per-Repository editable fields: owner-only/agent-editable sets and fail-closed override validators."""

from __future__ import annotations

import re
from functools import partial
from typing import Any, Callable, Optional

from ..config.config import (
    DESIGN_APPROVAL_POLICIES, DESIGN_PROVIDERS, MERGE_POLICIES, PUBLISH_POLICIES, RIGOR_LEVELS,
    resolve_default_max_retries, strict_gate_verify_on_ci, strict_generated_rebuild_command, strict_merge_method,
    strict_overlap_rebase_policy, strict_publish_policy,
)
from ..foundation.validators import (
    has_local_owner, validate_default_branch, validate_opt_in, validate_repo_path, validate_retry_limit,
)
from ..foundation.vocabulary import REPO_OPT_IN_FIELDS, contains_holdout_reference

# `config.specialists.POLICY_KEY`: written only by `registry.write_specialist_policy`, never by `update_repo`.
SPECIALIST_POLICY_FIELD = "specialist_reviewers"

# The owner-configured fork that collects verified Units before the upstream Change. The two names are one pair.
INTEGRATION_NAME_FIELDS: tuple[str, ...] = ("integration_remote", "integration_repo")
INTEGRATION_POLICY_FIELDS: tuple[str, ...] = ("integration_publish_policy", "integration_merge_policy")
INTEGRATION_FIELDS: tuple[str, ...] = (*INTEGRATION_NAME_FIELDS, *INTEGRATION_POLICY_FIELDS)

EDITABLE_REPO_FIELDS: tuple[str, ...] = (
    "merge_policy",
    "merge_method",
    "publish_policy",
    "max_retries",
    "default_branch",
    "design_provider",
    "design_approval",
    "default_rigor",
    "gate_verify_on_ci",
    "overlap_rebase_policy",
    "generated_rebuild_command",
    *REPO_OPT_IN_FIELDS,
    *INTEGRATION_FIELDS,
    SPECIALIST_POLICY_FIELD,
)

# Safety/policy fields only the owner may set (owner CLI and Dashboard `PATCH /repos/{slug}`); agent tools and
# worker-profile CLI runs refuse them. Every other EDITABLE_REPO_FIELDS entry stays agent-editable.
OWNER_ONLY_REPO_FIELDS: frozenset[str] = frozenset({
    "merge_policy", "publish_policy", "generated_rebuild_command", "gate_verify_on_ci", "overlap_rebase_policy",
    "default_rigor", "design_approval", *REPO_OPT_IN_FIELDS, *INTEGRATION_FIELDS, SPECIALIST_POLICY_FIELD,
})
AGENT_EDITABLE_REPO_FIELDS: tuple[str, ...] = (
    "merge_method", "max_retries", "default_branch", "design_provider",
)


def owner_only_fields_error(fields: Any) -> Optional[str]:
    """Actionable refusal naming the owner-only fields present in ``fields`` (``None`` when there are none)."""
    found = sorted(OWNER_ONLY_REPO_FIELDS.intersection(fields))
    if not found:
        return None
    return (
        f"Owner-only field(s) {', '.join(found)} cannot be set by an agent or from the factonio worker profile: "
        "the owner sets them with `hermes factonio add|update <repo>` (specialist reviewers: `hermes factonio "
        "specialists set|remove`) outside the worker profile, or the Dashboard Repository settings "
        "(PATCH /repos/{slug}). Agent-editable fields: "
        f"{', '.join(AGENT_EDITABLE_REPO_FIELDS)}."
    )


# Fields whose `None` (inherit) value removes the per-repo override instead of storing null.
CLEARABLE_REPO_FIELDS = frozenset(
    {
        "design_provider", "design_approval", "default_rigor", "gate_verify_on_ci", "overlap_rebase_policy",
        "generated_rebuild_command", "merge_method", *INTEGRATION_FIELDS,
    }
)

_INHERIT_TOKENS = frozenset({"", "inherit", "default"})


def validate_merge_policy(value: Any) -> str:
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in MERGE_POLICIES:
            return norm
    raise ValueError(f"merge_policy must be one of {', '.join(MERGE_POLICIES)}; got {value!r}")


def validate_publish_policy(value: Any) -> str:
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in PUBLISH_POLICIES:
            return norm
    raise ValueError(f"publish_policy must be one of {', '.join(PUBLISH_POLICIES)}; got {value!r}")


def existing_max_retries(existing: dict[str, Any]) -> Any:
    """The entry's own Retry limit: a present ``max_retries`` wins and must be valid (fail closed), else the
    historical persisted ``max_fix_rounds`` (``None`` when the entry has neither)."""
    if "max_retries" in existing:
        return validate_retry_limit(existing["max_retries"])
    return existing.get("max_fix_rounds")


def default_max_retries() -> int:
    """Global Retry limit (``default_max_retries`` > historical ``default_max_fix_rounds`` > 3) read strictly from the
    root config.yaml; an explicit invalid value (including ``null``) or an unreadable file fails closed."""
    limit = resolve_default_max_retries()
    if limit is None:
        raise ValueError("default_max_retries must be an integer >= 1 in a readable config.yaml; "
                         "pass max_retries explicitly")
    return limit


def validate_design_override(field: str, value: Any, allowed: tuple[str, ...]) -> Optional[str]:
    """Validate a per-repo design override; returns None when the override should be cleared."""
    if value is None:
        return None
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in _INHERIT_TOKENS:
            return None
        if norm in allowed:
            return norm
    raise ValueError(
        f"{field} must be one of {', '.join(allowed)} (or 'inherit'/null to use the global default); got {value!r}"
    )


def _validate_rigor_override(value: Any) -> Optional[str]:
    """Validate a per-repo ``default_rigor``; returns None when the override should be cleared."""
    return validate_design_override("default_rigor", value, RIGOR_LEVELS)


def validate_gate_verify_on_ci_override(value: Any) -> Optional[str]:
    """Validate a per-repo ``gate_verify_on_ci``; ``None`` (or ``"inherit"``) clears the override.

    Unlike the design overrides, ``""`` is not an inherit token: it, non-strings and unknown policies raise
    ``ValueError`` so a blank form field can never silently drop the CI pre-gate override.
    """
    if value is None or (isinstance(value, str) and value.strip().lower() == "inherit"):
        return None
    return strict_gate_verify_on_ci(value, source="gate_verify_on_ci")


def validate_overlap_rebase_policy_override(value: Any) -> Optional[str]:
    """Validate a per-repo ``overlap_rebase_policy``; ``None`` (or ``"inherit"``) clears the override.

    ``""``, ``"default"``, non-strings and unknown policies raise ``ValueError`` so a blank form field can never
    silently change how the Merge Gate treats trunk overlap.
    """
    if value is None or (isinstance(value, str) and value.strip().lower() == "inherit"):
        return None
    return strict_overlap_rebase_policy(value, source="overlap_rebase_policy")


def validate_merge_method_override(value: Any) -> Optional[str]:
    """Validate a per-repo ``merge_method``; ``None`` (or ``"inherit"``) clears the override.

    ``""``, ``"default"``, non-strings and unknown methods raise ``ValueError`` so a blank form field can never
    silently change how the Merge Gate merges.
    """
    if value is None or (isinstance(value, str) and value.strip().lower() == "inherit"):
        return None
    return strict_merge_method(value, source="merge_method")


def validate_generated_rebuild_command_override(value: Any) -> Optional[list[str]]:
    """Validate a per-repo ``generated_rebuild_command`` argv; only ``None`` clears it.

    ``""``, ``[]``, a bare string, ``"inherit"`` and any invalid element raise ``ValueError``.
    """
    if value is None:
        return None
    return strict_generated_rebuild_command(value, source="generated_rebuild_command")


_REMOTE_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
_REMOTE_RESERVED = frozenset({"origin", "head"})


def validate_integration_remote(value: Any) -> Optional[str]:
    """A plain Git remote name other than ``origin`` (any case), exactly as given; ``None`` clears the fork pair.

    Rejected values are never echoed: a pasted remote URL may carry a credential.
    """
    if value is None:
        return None
    if (not isinstance(value, str) or not _REMOTE_NAME_RE.fullmatch(value) or value.lower() in _REMOTE_RESERVED
            or ".." in value or value.lower().endswith((".", ".lock")) or contains_holdout_reference(value)):
        raise ValueError("integration_remote must be the plain name of an existing Git remote other than origin "
                         "(letters, digits, '_', '.', '-'; not a URL, path or ref), or null to clear the fork")
    return value


def validate_integration_repo(value: Any) -> Optional[str]:
    """A forge repository path (``owner/repo`` or a nested GitLab path), exactly as given; ``None`` clears the fork
    pair. Rejected values are never echoed."""
    if value is None:
        return None
    try:
        path = validate_repo_path(value, field="integration_repo")
    except ValueError:
        path = ""
    if not path or has_local_owner(path):
        raise ValueError("integration_repo must be the fork's 'owner/repo' or 'group/.../repo' path (not a URL), "
                         "or null to clear the fork")
    return path


def validate_integration_policy(field: str, value: Any) -> Optional[str]:
    """``ask`` / ``auto`` (trimmed, any case); only ``None`` clears the override back to ``ask``."""
    if value is None:
        return None
    try:
        return strict_publish_policy(value, source=field)
    except ValueError:  # its message echoes the value
        raise ValueError(f"{field} must be one of {', '.join(PUBLISH_POLICIES)}, or null to use ask") from None


def _clear_integration_pair(validated: dict[str, Any]) -> None:
    """``None`` for either fork name clears both; a value for the other name in the same edit contradicts it."""
    names = [validated[f] for f in INTEGRATION_NAME_FIELDS if f in validated]
    if None in names:
        if any(name is not None for name in names):
            raise ValueError("integration_remote and integration_repo are cleared together: "
                             "null for one cannot be combined with a value for the other")
        validated.update(dict.fromkeys(INTEGRATION_NAME_FIELDS))


_FIELD_VALIDATORS: dict[str, Callable[[Any], Any]] = {
    "merge_policy": validate_merge_policy,
    "merge_method": validate_merge_method_override,
    "publish_policy": validate_publish_policy,
    "max_retries": validate_retry_limit,
    "default_branch": validate_default_branch,
    "design_provider": lambda v: validate_design_override("design_provider", v, DESIGN_PROVIDERS),
    "design_approval": lambda v: validate_design_override("design_approval", v, DESIGN_APPROVAL_POLICIES),
    "default_rigor": _validate_rigor_override,
    "gate_verify_on_ci": validate_gate_verify_on_ci_override,
    "overlap_rebase_policy": validate_overlap_rebase_policy_override,
    "generated_rebuild_command": validate_generated_rebuild_command_override,
    **{field: partial(validate_opt_in, source=field) for field in REPO_OPT_IN_FIELDS},
    "integration_remote": validate_integration_remote,
    "integration_repo": validate_integration_repo,
    **{field: partial(validate_integration_policy, field) for field in INTEGRATION_POLICY_FIELDS},
}


def validate_editable_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Validate supplied editable fields; returns normalized values (None = clear override)."""
    validated: dict[str, Any] = {}
    for field, value in fields.items():
        validator = _FIELD_VALIDATORS.get(field)
        if validator is None:
            raise ValueError(f"Unknown editable repository field {field!r}")
        validated[field] = validator(value)
    _clear_integration_pair(validated)
    return validated
