"""Strict per-repository policy validators: rigor, publish / merge / overlap-rebase / gate-on-CI and rebuild commands."""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from ...foundation.vocabulary import (
    GATE_VERIFY_ON_CI_POLICIES,
    MERGE_METHODS,
    OVERLAP_REBASE_POLICIES,
    PLAN_APPROVAL_POLICIES,
    PUBLISH_POLICIES,
    RIGOR_LEVELS,
)


# --- Opt-in high-rigor multi-vendor verification panel -------------------------------------

_RIGOR_INHERIT_TOKENS = frozenset({"", "inherit", "default"})
VERIFY_PANEL_AUX_KEY = "factonio_verify_panel"


def normalize_rigor(value: Any, *, source: str) -> Optional[str]:
    """Return a canonical rigor level, ``None`` for unset/inherit, or raise ``ValueError``."""
    if value is None:
        return None
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in _RIGOR_INHERIT_TOKENS:
            return None
        if norm in RIGOR_LEVELS:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(RIGOR_LEVELS)}; got {value!r}")


def strict_publish_policy(value: Any, *, source: str) -> str:
    """Return ``"auto"``/``"ask"`` or raise ``ValueError`` (``None`` and ``""`` included)."""
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in PUBLISH_POLICIES:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(PUBLISH_POLICIES)}; got {value!r}")


PLAN_APPROVAL_KEY, PLAN_APPROVAL_PERIOD_KEY = "plan_approval", "plan_approval_period"
PLAN_APPROVAL_INVALID = "invalid"
_PERIOD_RE = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class PlanApproval:
    """A Repository's stored plan approval setting. ``period`` identifies the time since the owner last turned it on,
    so an approval given before that never counts again; ``None`` for a hand-written ``ask`` with no period."""

    policy: str  # one of `PLAN_APPROVAL_POLICIES`, or `PLAN_APPROVAL_INVALID`
    period: Optional[str] = None


def stored_plan_approval(repo: Mapping[str, Any]) -> PlanApproval:
    """``repo``'s own setting (no global default): only an entry without the key is ``auto``; a persisted null,
    unknown value or malformed period is `PLAN_APPROVAL_INVALID`, never ``auto``."""
    policy, period = repo.get(PLAN_APPROVAL_KEY, "auto"), repo.get(PLAN_APPROVAL_PERIOD_KEY)
    if policy not in PLAN_APPROVAL_POLICIES:
        return PlanApproval(PLAN_APPROVAL_INVALID)
    if policy == "auto":
        return PlanApproval("auto")
    valid = period is None or (isinstance(period, str) and _PERIOD_RE.fullmatch(period) is not None)
    return PlanApproval("ask", period) if valid else PlanApproval(PLAN_APPROVAL_INVALID)


def with_plan_approval(repo: Mapping[str, Any], policy: str) -> dict[str, Any]:
    """``repo`` with its setting changed to ``policy``; ``ask`` starts a new enabling period."""
    changed = {k: v for k, v in repo.items() if k != PLAN_APPROVAL_PERIOD_KEY}
    period = {PLAN_APPROVAL_PERIOD_KEY: uuid.uuid4().hex} if policy == "ask" else {}
    return {**changed, PLAN_APPROVAL_KEY: policy, **period}


def merge_policy_or_ask(value: Any) -> str:
    """``"auto"`` only for an explicit ``"auto"``; anything else (``None``, blank, unknown, non-string) is ``"ask"``."""
    return "auto" if isinstance(value, str) and value.strip().lower() == "auto" else "ask"


def strict_gate_verify_on_ci(value: Any, *, source: str) -> str:
    """Return ``"auto"`` / ``"always"`` / ``"never"`` or raise ``ValueError`` (``None``, ``""`` and non-strings included)."""
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in GATE_VERIFY_ON_CI_POLICIES:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(GATE_VERIFY_ON_CI_POLICIES)}; got {value!r}")


def strict_overlap_rebase_policy(value: Any, *, source: str) -> str:
    """Return ``"strict"`` / ``"conflicts_only"`` or raise ``ValueError`` (``None``, ``""`` and non-strings included)."""
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in OVERLAP_REBASE_POLICIES:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(OVERLAP_REBASE_POLICIES)}; got {value!r}")


def strict_merge_method(value: Any, *, source: str) -> str:
    """Return ``"squash"`` / ``"merge"`` / ``"rebase"`` or raise ``ValueError`` (``None``, ``""`` and non-strings included)."""
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in MERGE_METHODS:
            return norm
    raise ValueError(f"{source} must be one of {', '.join(MERGE_METHODS)}; got {value!r}")


def _clean_argv_element(arg: Any) -> bool:
    return (
        isinstance(arg, str) and bool(arg.strip())
        and not any(unicodedata.category(ch) in ("Cc", "Cs") for ch in arg)
    )


def strict_generated_rebuild_command(value: Any, *, source: str) -> list[str]:
    """Return a validated rebuild argv (run without a shell) or raise ``ValueError``.

    Requires a non-empty list of non-blank strings free of control characters (NUL and newlines included) and
    surrogates; ``argv[0]`` must have no leading or trailing whitespace and must not start with ``-``. A bare
    string, ``None``, a bool, an empty list or any invalid element raises. An accepted argv is returned unchanged.
    """
    if not isinstance(value, list) or not value or not all(_clean_argv_element(a) for a in value):
        raise ValueError(
            f"{source} must be a non-empty list of non-blank strings without control characters; got {value!r}"
        )
    program = value[0]
    if program != program.strip():
        raise ValueError(f"{source}[0] must not have leading or trailing whitespace; got {program!r}")
    if program.startswith("-"):
        raise ValueError(f"{source}[0] must be a program, not an option; got {program!r}")
    return list(value)


def safe_resolve_repo_value(resolve: Callable[..., str], entry: Mapping[str, Any]) -> Optional[str]:
    """``resolve(repo=entry)`` of a per-repository resolver, ``None`` when what is stored is not valid."""
    try:
        return str(resolve(repo=entry))
    except ValueError:
        return None


def resolve_generated_rebuild_command(repo: Optional[Mapping[str, Any]]) -> Optional[list[str]]:
    """The operator's per-repo ``generated_rebuild_command`` from trusted local config, or ``None`` when unset.

    Only an entry that omits the key has no command; a persisted ``null`` or invalid value raises ``ValueError``.
    """
    if not isinstance(repo, Mapping) or "generated_rebuild_command" not in repo:
        return None
    field = f"repos.{repo.get('slug') or '?'}.generated_rebuild_command"
    return strict_generated_rebuild_command(repo["generated_rebuild_command"], source=field)
