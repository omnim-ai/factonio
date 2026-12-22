#!/usr/bin/env python3
"""One measured process of `tools/bench_discovery.py`: real Hermes discovery, or the instrumented first CLI command.

Runs in a disposable home against an installed plugin copy. The host's own load path and default deadline are kept; the
wrappers only read clocks and ``sys.modules`` around it. The record is written to argv[2] even when the run fails.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

PLUGIN = "factonio"


def plugin_modules() -> set[str]:
    """Names of the loaded modules of any Factonio package, relative to it."""
    return {name.partition(".src.factonio.")[2] for name in list(sys.modules) if ".src.factonio." in name}


class Phases:
    """Wall, process CPU and newly imported Factonio modules of each named step, in order."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def run(self, name: str, step: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        before, wall, cpu = plugin_modules(), time.perf_counter(), time.process_time()
        error = None
        try:
            return step(*args, **kwargs)
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            self.rows.append({"phase": name, "wall_s": time.perf_counter() - wall, "cpu_s": time.process_time() - cpu,
                              "error": error, "modules": sorted(plugin_modules() - before)})


def time_plugin_load(phases: Phases) -> None:
    """Time the host's own deadline-bounded import plus ``register()`` of the plugin."""
    from hermes_cli import plugins_loader

    original = plugins_loader.run_with_load_deadline

    def timed(key: str, ctx: Any, fn: Callable[[], Any]) -> Any:
        if key != PLUGIN:
            return original(key, ctx, fn)
        return phases.run("registration", original, key, ctx, fn)

    plugins_loader.run_with_load_deadline = timed


def inventory(manager: Any) -> list[str]:
    """Every live registration of the plugin, duplicates included, as ``kind:key`` in registration order."""
    return [f"{r.kind}:{r.key}" for r in list(manager._registration_order) if r.plugin_key == PLUGIN]


def tool_schemas(manager: Any) -> dict[str, Any]:
    from tools.registry import registry

    names = [key.partition(":")[2] for key in inventory(manager) if key.startswith("tool:")]
    return {name: registry.get_schema(name) for name in names}


def load_state(manager: Any) -> dict[str, Any]:
    from hermes_cli.plugins_loader import _resolve_plugin_load_timeout

    loaded = manager._plugins.get(PLUGIN)
    return {"enabled": bool(loaded and loaded.enabled), "error": loaded.error if loaded else "not discovered",
            "failed_loads": [p.manifest.name for p in manager.failed_loads()],
            "origin": getattr(getattr(loaded, "module", None), "__file__", None),
            "deadline_s": _resolve_plugin_load_timeout()}


def first_use(phases: Phases, manager: Any) -> dict[str, Any]:
    """First calls through the published callbacks: an ungated tool, a refused owner tool, a domain-backed tool."""
    from tools.registry import registry

    def hook(tool: str, args: dict[str, Any]) -> list[Any]:
        return manager.invoke_hook("pre_tool_call", tool_name=tool, args=args)

    return {
        "ungated": phases.run("use:ungated", hook, "terminal", {"command": "true"}),
        "refusal": phases.run("use:refusal", hook, "factonio_land_change", {"repo": "acme/missing"}),
        "tool": json.loads(phases.run("use:tool", registry.dispatch, "factonio_change_gate",
                                      {"repo": "acme/missing", "change_id": 1})),
    }


def discovery(record: dict[str, Any], phases: Phases) -> None:
    time_plugin_load(phases)
    from hermes_cli import plugins, plugins_loader

    phases.run("discovery", plugins.discover_plugins)
    manager = plugins.get_plugin_manager()
    record.update(load_state(manager), inventory=inventory(manager), schemas=tool_schemas(manager))
    if record["enabled"]:
        record["first_use"] = first_use(phases, manager)
    record["inventory_after_use"] = inventory(manager)
    record["loader_threads"] = sum(t.name.startswith(plugins_loader._LOADER_THREAD_PREFIX)
                                   for t in threading.enumerate())


def cli(record: dict[str, Any], phases: Phases) -> None:
    """The real first command with its parser construction and dispatch timed separately."""
    time_plugin_load(phases)
    from hermes_cli import main as hermes, plugins

    attach = hermes._attach_plugin_cli_command

    def timed(subparsers: Any, info: dict[str, Any]) -> None:
        if info["name"] == PLUGIN:
            handler = info["handler_fn"]
            info = {**info, "handler_fn": lambda args: phases.run("dispatch", handler, args)}
            phases.run("parser", attach, subparsers, info)
        else:
            attach(subparsers, info)

    hermes._attach_plugin_cli_command = timed
    sys.argv = ["hermes", PLUGIN, "list", "--json"]
    try:
        hermes.main()
    finally:
        record.update(load_state(plugins.get_plugin_manager()))


MODES: dict[str, Callable[[dict[str, Any], Phases], None]] = {"discovery": discovery, "cli-phases": cli}


def main(argv: list[str]) -> int:
    mode, out = argv
    tools = os.path.realpath(os.path.dirname(__file__))
    sys.path[:] = [p for p in sys.path if os.path.realpath(p or ".") != tools]  # never shadow Hermes's `tools`
    phases = Phases()
    record: dict[str, Any] = {"mode": mode, "affinity": len(os.sched_getaffinity(0))}
    try:
        MODES[mode](record, phases)
    finally:
        record["phases"] = phases.rows
        Path(out).write_text(json.dumps(record), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
