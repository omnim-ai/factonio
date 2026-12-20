"""The owner's shared resource settings in the root ``config.yaml``: ``settings.resources`` (host slot capacity) and
``settings.resources_tab`` (whether the Desktop shows the Resources tab). Only the host owner sets them: a Repository,
branch, profile override or worker can never raise capacity."""

from __future__ import annotations

from typing import Any, Mapping

from ...foundation.validators import compact_host_resources, validate_host_resources
from .settings import read_plugin_settings_strict


def resolve_host_resources() -> dict[str, tuple[str, ...]]:
    """Owner-set ``settings.resources`` from the root config.yaml (read-only): ``{name: slot labels}``, ``{}`` when
    absent. A corrupt or unreadable config or an invalid value raises ``ValueError``."""
    raw = read_plugin_settings_strict()
    if raw is None:
        raise ValueError("settings.resources: root config.yaml is unreadable or malformed")
    return validate_host_resources(raw.get("resources"))


def resource_settings_write(updates: Mapping[str, Any]) -> dict[str, Any]:
    """The settings write of an owner's ``{resources?, tab?}`` edit, validated whole (`validate_host_resources`,
    stored compactly; ``tab`` a real bool): ``ValueError`` on anything invalid, so nothing is written."""
    write: dict[str, Any] = {}
    if "resources" in updates:
        write["resources"] = compact_host_resources(validate_host_resources(updates["resources"]))
    if "tab" in updates:
        if not isinstance(updates["tab"], bool):
            raise ValueError("settings.resources_tab must be true or false")
        write["resources_tab"] = updates["tab"]
    return write
