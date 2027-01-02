"""Hermes's own secret filter for a tool or a test that runs Factonio without Hermes around it."""

from __future__ import annotations

from typing import Any


def bind_filter(host: Any = None) -> None:
    """Use the real method of a plugin's context, without starting Hermes or loading plugins. ``host`` is a stand-in that gets it."""
    from hermes_cli.plugins_context import PluginContext

    from factonio.foundation.host_bindings import set_plugin_host

    real = object.__new__(PluginContext)
    if host is None:
        set_plugin_host(real)
    else:
        host.redact_text = real.redact_text
