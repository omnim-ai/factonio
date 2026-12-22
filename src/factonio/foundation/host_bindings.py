"""What the package binds at registration for modules loaded only at first use: the host's LLM and plugin context, and
the Arena listeners. A leaf, so binding loads no consumer."""

from __future__ import annotations

import threading
from typing import Any, Callable

Listener = Callable[[dict[str, Any]], None]
ARENA_SPAWN_LISTENERS: list[Listener] = []
ARENA_EVALUATE_LISTENERS: list[Listener] = []


def add_listener(listeners: list[Listener], listener: Listener) -> None:
    """Append ``listener`` once."""
    if listener not in listeners:
        listeners.append(listener)


_PLUGIN_LLM_LOCK = threading.Lock()
_PLUGIN_LLM: dict[str, Any] = {"llm": None}


def set_plugin_llm(llm: Any) -> None:
    """Bind the host-owned ``ctx.llm`` facade (``None`` unbinds); called from ``register(ctx)``."""
    with _PLUGIN_LLM_LOCK:
        _PLUGIN_LLM["llm"] = llm


def get_plugin_llm() -> Any:
    """The bound ``ctx.llm`` facade, else ``None``."""
    with _PLUGIN_LLM_LOCK:
        return _PLUGIN_LLM["llm"]


def set_plugin_host(ctx: Any) -> None:
    """Bind the host plugin context (``None`` unbinds) whose public ``dispatch_tool`` / ``redact_text`` an evidence
    draft uses; called from ``register(ctx)``."""
    with _PLUGIN_LLM_LOCK:
        _PLUGIN_LLM["host"] = ctx


def get_plugin_host() -> Any:
    """The bound host plugin context, else ``None``."""
    with _PLUGIN_LLM_LOCK:
        return _PLUGIN_LLM.get("host")
