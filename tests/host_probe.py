"""One disposable Hermes process that discovers its plugins and writes what it then holds to a file, for `check_sdk_host`.

It uses Hermes's own discovery, registry and hook dispatch, and calls no plugin code itself. ``python3 -B host_probe.py OUT``
runs with the environment, home and working directory that ``tests/check_sdk_host.py`` prepared. It imports nothing of
Factonio, so what a plugin loads is the plugin's own doing. With a second argument, a JSON list of steps, it then takes
each of them with `Calls`, beside the plugin in ``tests/host_witness.py``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import signal
import sqlite3
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

if __package__:
    from tests import host_rows
else:  # beside the other files of the exported ``tests/``, which is no package there
    import host_rows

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


# --- shared with the native pins, which keep their own root, exclusions and rows --------------------------------------


def files(root: Path, transient: tuple[str, ...]) -> Iterator[tuple[str, Path]]:
    """Every file under ``root`` by its relative name, in order, but those with a ``transient`` ending."""
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.name.endswith(transient):
            yield path.relative_to(root).as_posix(), path


def tables(path: Path, row: Any = None) -> dict[str, list[Any]]:
    """The rows of each table, made with this row factory. Raises what SQLite says of a file that is no database."""
    with host_rows.reading(path, row) as conn:
        return host_rows.rows(conn, [found[0] for found in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")])


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def renamed(value: Any, names: Iterable[tuple[str, str]], back: bool = False) -> Any:
    """Put what each name stands for in for ``<name>``, one after the other, or the names in for it."""
    text = json.dumps(value)
    for name, held in names:
        text = text.replace(held, f"<{name}>") if back else text.replace(f"<{name}>", held)
    return json.loads(text)


def _contents(name: str, path: Path) -> dict[str, str]:
    """The rows of each table, or a digest of the bytes of anything that is not a readable database."""
    with contextlib.suppress(sqlite3.DatabaseError):
        if path.suffix == ".db":
            return {f"{name}:{table}": repr(rows) for table, rows in tables(path).items()}
    return {name: digest(path)}


def stored(home: Path) -> dict[str, str]:
    """Every table and every other file in the home, but the plugins and SQLite's transient sidecars."""
    found: dict[str, str] = {}
    for name, path in files(home, ("-wal", "-shm", "-journal")):
        if not name.startswith("plugins/"):
            found.update(_contents(name, path))
    return found


class Calls:
    """Steps on the loaded plugins: what Hermes offers, or what one dispatched call answered and did."""

    def __init__(self, home: Path, host: Any) -> None:
        from tools.calls import handle_function_call  # now: Hermes starts work of its own when it first loads this
        from tools.registry import registry

        self.home, self.host, self.registry, self.model_call = home, host, registry, handle_function_call
        self.run = ""

    def witness(self, do: str) -> dict[str, Any]:
        """The witness's answer. One that is no record is an empty one, so that what needs it is missing and the rest goes on."""
        try:
            reply = json.loads(self.registry.dispatch("witness", {"do": do}))
        except ValueError:
            reply = None
        if not isinstance(reply, dict):
            return {}
        self.run = reply.get("run", self.run)
        return reply

    def watch(self, call: Callable[[], str]) -> dict[str, Any]:
        """What one call answered, and what one witness saw between its start and its end. A call that raises or answers with
        no JSON has no reply, and all else about it is still told."""
        started = self.witness("start")
        try:
            reply = json.loads(call())
        except Exception:  # whatever it was, the witness must stop and the stores be read
            reply = None
        stopped = self.witness("stop")
        journal = {"journal": stopped["journal"]} if "journal" in stopped else {}
        return {"reply": reply, "pid": stopped.get("pid"), "watched": type(stopped.get("pid")) is int and started.get("pid") == stopped["pid"],
                "seen": stopped.get("seen"), "approvals": stopped.get("approvals"), **journal}

    def call(self, tool: str, args: Any, session: str = "sess_a", via: str = "registry") -> dict[str, Any]:
        if isinstance(args, dict) and args.get("verify_run_id") == "<run>":  # it has no name before this process starts it
            args = {**args, "verify_run_id": self.run}
        context = {"session_id": session, "task_id": "task-synthetic"}
        # A model's own call has argument coercion and tool hooks before the registry.
        dispatch = self.model_call if via == "model call" else self.registry.dispatch
        before = stored(self.home)
        found = self.watch(lambda: dispatch(tool, args, **context))
        after = stored(self.home)
        return {**found, "changed": sorted(name for name in {*before, *after} if before.get(name) != after.get(name))}

    def offered(self, *tools: str) -> list[str]:
        """The tools among these that Hermes would now show to a model."""
        return [item["function"]["name"] for item in self.registry.get_definitions(set(tools), quiet=True)]

    def environment(self, name: str, value: str | None) -> None:
        """Change Hermes's own process, and no other."""
        os.environ.pop(name, None)
        if value is not None:
            os.environ[name] = value

    def forget(self) -> None:
        """Hermes keeps the result of an availability check for a while; this is its own way to drop it."""
        from tools.registry import invalidate_check_fn_cache

        invalidate_check_fn_cache()

    def stop_host(self) -> None:
        os.kill(self.host.pid, signal.SIGKILL)
        self.host._proc.wait(30)

    def await_host(self) -> dict[str, Any]:
        """Hermes brings a stopped plugin host back by itself, or does not within a minute."""
        deadline = time.monotonic() + 60
        while "pid" not in (reply := self.witness("prepare")) and time.monotonic() < deadline:
            time.sleep(0.2)
        return reply


def main(out: Path, steps: Path | None = None, kind: type[Calls] = Calls) -> None:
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
    if steps:
        calls = kind(Path(os.environ["HERMES_KANBAN_DB"]).parent, host)
        result["checked"] = [name for name in result["tools"] if calls.registry.get_entry(name).check_fn]
        result["steps"] = [getattr(calls, name)(*args) for name, *args in json.loads(steps.read_text(encoding="utf-8"))]
    out.write_text(json.dumps({**result, "network": refused}), encoding="utf-8")
    if host:
        host.shutdown()


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
