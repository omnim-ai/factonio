"""One disposable Hermes process that discovers its plugins and writes what it then holds to a file, for `check_sdk_host`.

It uses Hermes's own discovery, registry and hook dispatch, and calls no plugin code itself. ``python3 -B host_probe.py OUT``
runs with the environment, home and working directory that ``tests/check_sdk_host.py`` prepared. It imports nothing of
Factonio, so what a plugin loads is the plugin's own doing.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

PLUGIN = "factonio"
NETWORK = ("socket.connect", "socket.getaddrinfo")
TURN: dict[str, Any] = {  # a turn start as Hermes sends it, with text history
    "session_id": "sess-synthetic", "task_id": "", "turn_id": "turn-synthetic", "user_message": "synthetic",
    "conversation_history": [{"role": "user", "content": "synthetic"}], "is_first_turn": True, "model": "synthetic-model",
    "platform": "cli", "parent_session_id": "", "sender_id": ""}


def discovered(manager: Any) -> dict[str, Any]:
    """The plugins Hermes did not bring itself, and everything registered under Factonio's name."""
    from tools.registry import registry

    ledger: dict[str, list[str]] = {}
    for item in manager._registration_order:
        if item.plugin_key == PLUGIN and item.active:
            ledger.setdefault(item.kind, []).append(item.key)
    names = {*ledger.get("tool", []), *(name for name in registry.get_all_tool_names() if name.startswith(f"{PLUGIN}_"))}
    entries = {name: entry for name in sorted(names) if (entry := registry.get_entry(name))}
    return {"plugins": {key: {"source": plugin.manifest.source, "enabled": plugin.enabled, "error": plugin.error}
                        for key, plugin in manager._plugins.items() if plugin.manifest.source != "bundled"},
            "ledger": ledger,
            "tools": {name: {"toolset": entry.toolset, **entry.schema} for name, entry in entries.items()}}


def main(out: Path) -> None:
    refused: list[str] = []

    def offline(event: str, _: Any) -> None:
        if event in NETWORK:
            refused.append(event)
            raise OSError("this fixture has no network")

    sys.addaudithook(offline)
    import hermes_cli
    import hermes_sdk
    from hermes_cli import plugins
    from hermes_cli.plugin_isolation import isolation_mode

    plugins.discover_plugins()
    manager = plugins.get_plugin_manager()
    host = manager._running_plugin_host()
    result = {
        "pid": os.getpid(), "plugin_host_pid": host.pid if host else None, "configured": isolation_mode(),
        "origins": {"hermes_cli": hermes_cli.__file__, "hermes_sdk": hermes_sdk.__file__},
        "plugin_imported_here": f"hermes_plugins.{PLUGIN}" in sys.modules,
        **discovered(manager), "directives": manager.invoke_hook("pre_llm_call", **TURN)}
    out.write_text(json.dumps({**result, "network": refused}), encoding="utf-8")
    if host:
        host.shutdown()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
