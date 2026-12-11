"""Strict per-repository policy validators: rigor, publish / merge / overlap-rebase / gate-on-CI and rebuild commands."""

from __future__ import annotations

import unicodedata
from typing import Any, Mapping, Optional

from ...foundation.vocabulary import (
    GATE_VERIFY_ON_CI_POLICIES,
    MERGE_METHODS,
    OVERLAP_REBASE_POLICIES,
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


def resolve_generated_rebuild_command(repo: Optional[Mapping[str, Any]]) -> Optional[list[str]]:
    """The operator's per-repo ``generated_rebuild_command`` from trusted local config, or ``None`` when unset.

    Only an entry that omits the key has no command; a persisted ``null`` or invalid value raises ``ValueError``.
    """
    if not isinstance(repo, Mapping) or "generated_rebuild_command" not in repo:
        return None
    field = f"repos.{repo.get('slug') or '?'}.generated_rebuild_command"
    return strict_generated_rebuild_command(repo["generated_rebuild_command"], source=field)
