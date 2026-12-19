"""Plan review inputs owned by config (#472): the strict ``plan_approval`` resolution and the confined whole-file read of
a Workstream's canonical `spec.md`, shared by the plan gate (`orchestrator.plan_gate`) and the `/v2` projections."""

from __future__ import annotations

import hashlib
from typing import Any, Mapping, Optional

from ...foundation.confined_fs import read_confined
from ...foundation.store_kanban import get_root_hermes_home_path
from ...foundation.validators import safe_workstream_dirname
from ...foundation.vocabulary import PLAN_APPROVAL_POLICIES, PLAN_MAX_BYTES, PLUGIN_ID as PLUGIN_ID
from .settings import read_plugin_settings_strict

PLAN_APPROVAL_FIELD = "plan_approval"
PLAN_APPROVAL_DEFAULT = "auto"
PLAN_APPROVAL_SOURCES: tuple[str, ...] = ("repo", "global", "default", "invalid")


class PlanPolicyUnavailable(RuntimeError):
    """The root `config.yaml` cannot be read, so ``plan_approval`` is unknown: nothing may start on it."""


def _level(level: Mapping[str, Any]) -> tuple[str, Optional[str]]:
    """``(state, value)`` of one level: ``set`` / ``invalid`` / ``inherit`` (absent). Only ``ask`` / ``auto`` are
    values; a stored ``null``, ``""``, ``inherit`` or anything else is invalid (the CLI and Dashboard remove the key
    to inherit, so a stored inherit token is never written)."""
    if PLAN_APPROVAL_FIELD not in level:
        return "inherit", None
    raw = level[PLAN_APPROVAL_FIELD]
    return ("set", raw) if isinstance(raw, str) and raw in PLAN_APPROVAL_POLICIES else ("invalid", None)


def plan_approval_policy(entry: Optional[Mapping[str, Any]], settings: Mapping[str, Any]) -> tuple[str, str]:
    """``(effective, source)`` of ``plan_approval`` (pure): the Repository entry over the global ``settings`` over
    the built-in ``auto``; an invalid value at the deciding level resolves to ``ask`` with source ``invalid``."""
    for level, source in ((entry or {}, "repo"), (settings, "global")):
        state, value = _level(level)
        if state == "set" and value is not None:
            return value, source
        if state == "invalid":
            return "ask", "invalid"
    return PLAN_APPROVAL_DEFAULT, "default"


def resolve_plan_approval(entry: Optional[Mapping[str, Any]]) -> tuple[str, str]:
    """`plan_approval_policy` over the root `config.yaml` read strictly; `PlanPolicyUnavailable` when that file is
    unreadable or malformed (never a silent ``auto``)."""
    settings = read_plugin_settings_strict()
    if settings is None:
        raise PlanPolicyUnavailable("config.yaml is unreadable, so the plan approval policy cannot be resolved")
    return plan_approval_policy(entry, settings)


SPEC_MAX_BYTES = PLAN_MAX_BYTES


def spec_input(name: str) -> tuple[Optional[str], str]:
    """``(text, token)`` of the workstream's own `runs/<workstream>/spec.md`: one regular file reached from the root
    Hermes home without following any symlinked component (`plugin-data`, `runs` and the run directory included) and
    read whole; ``text`` is ``None`` (no plan input) when it is missing, not regular, over `SPEC_MAX_BYTES`, not
    UTF-8 or holds a NUL. ``token`` (the bytes' SHA-256, else ``absent``) identifies the exact bytes read."""
    try:
        if safe_workstream_dirname(name) != name:
            return None, "absent"
        raw = read_confined(get_root_hermes_home_path(), f"plugin-data/{PLUGIN_ID}/runs/{name}/spec.md",
                            SPEC_MAX_BYTES + 1)
    except (OSError, ValueError):
        return None, "absent"
    try:
        text: Optional[str] = raw.decode("utf-8") if len(raw) <= SPEC_MAX_BYTES and b"\0" not in raw else None
    except UnicodeDecodeError:
        text = None
    return text, hashlib.sha256(raw).hexdigest()
