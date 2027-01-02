"""Hermes's own secret filter for a program that runs Factonio's code without Hermes around it: a tool or a test.

It needs a Python that can import Hermes. Workers and Cards get that one. Any other leaves the filter unbound, and then
`foundation/private_text.py` withholds every text and refuses every record.
"""

from __future__ import annotations

import importlib
from typing import Any


def bind_filter(host: Any = None, *, package: str = "factonio") -> bool:
    """Use the real method of a plugin's context, without starting Hermes or loading plugins; whether that was possible.
    ``host`` is a stand-in that gets it, ``package`` the name under which a standalone tool loads Factonio's modules."""
    try:
        from hermes_cli.plugins_context import PluginContext
    except ImportError:
        return False
    real = object.__new__(PluginContext)
    if host is not None:
        host.redact_text = real.redact_text
    elif package == "factonio":
        importlib.import_module("factonio.foundation.host_bindings").set_plugin_host(real)
    else:
        vars(importlib.import_module(f"{package}.foundation.private_text"))["plugin_host"] = lambda: real
    return True
