"""Factonio Hermes plugin entry point: a thin shim over the `src/factonio/` package."""

from __future__ import annotations

from .src.factonio import (
    HARNESS_AUDIT_BLUEPRINT_PROMPT,
    ISSUE_INTAKE_BLUEPRINT_PROMPT,
    ORCHESTRATOR_PROMPT_SECTION,
    PLUGIN_DIR,
    RETRO_BLUEPRINT_PROMPT,
    SKILL_NAMES,
    register,
)

__all__ = [
    "HARNESS_AUDIT_BLUEPRINT_PROMPT",
    "ISSUE_INTAKE_BLUEPRINT_PROMPT",
    "ORCHESTRATOR_PROMPT_SECTION",
    "PLUGIN_DIR",
    "RETRO_BLUEPRINT_PROMPT",
    "SKILL_NAMES",
    "register",
]
