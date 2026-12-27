"""`host_probe` for the ``observers`` suite: its steps are events, sent through Hermes's own hook dispatch.

A step says what Hermes itself would know while it sends the event: a launch policy, a delegated child, a detached fork.
Those are Hermes's own context managers, entered here without a gateway, a turn or a child. That is the context of a
launch and no proof that a dispatcher admitted one.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

if __name__ == "__main__":  # beside the other files of the exported ``tests/``, which is no package there
    import host_probe
else:
    from tests import host_probe

NOTES = "trial-notes.jsonl"
BYTES = "<bytes>"  # stands for bytes, which the JSON of a step cannot hold


class Refusals(logging.Handler):
    """The events that Hermes says it could not build for an SDK callback. It logs a repeated one at DEBUG only."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.found: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.found += [str(item) for item in record.args or () if type(item).__name__ == "UninspectableEvent"]


@contextlib.contextmanager
def _scrubbed() -> Any:
    """The environment that Hermes gives a process which a delegated child starts."""
    from agent.delegation_context import delegated_child_context, scrub_kanban_env

    before = dict(os.environ)
    with delegated_child_context("sess-child-9"):
        env = scrub_kanban_env(before)
    os.environ.clear()
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


def _within(name: str) -> Any:
    from agent.delegation_context import delegated_child_context
    from agent.turn_facade import bind_detached_fork_origin
    from gateway.session_policy import LocalSessionPolicy, policy_scope

    kind, _, value = name.partition(":")
    if kind == "launch":
        return policy_scope(LocalSessionPolicy(source=value, platform="cli", cwd=os.getcwd(), model="synthetic-model", toolsets=(),
                                               config_json="{}", request_json="{}", terminal_json="{}"))
    return {"child": lambda: delegated_child_context(value), "fork": lambda: bind_detached_fork_origin(value),
            "child process": _scrubbed}[kind]()


class Events(host_probe.Calls):
    def __init__(self, home: Path, host: Any) -> None:
        super().__init__(home, host)
        from hermes_cli.plugins import get_plugin_manager

        self.manager, self.refusals = get_plugin_manager(), Refusals()
        log = logging.getLogger("hermes_cli.plugins")
        log.addHandler(self.refusals)
        log.setLevel(logging.DEBUG)

    def notes(self) -> list[dict[str, Any]]:
        path = Path(os.environ["HERMES_HOME"]) / NOTES
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def event(self, hook: str, payload: dict[str, Any], within: list[str]) -> dict[str, Any]:
        from hermes_cli.lifecycle import invoke_hook  # what a turn calls

        for message in payload.get("conversation_history", ()):
            if message["content"] == BYTES:
                message["content"] = BYTES.encode()
        before = len(self.notes())
        self.refusals.found = []
        with contextlib.ExitStack() as stack:
            for name in within:
                stack.enter_context(_within(name))
            directives = invoke_hook(hook, **payload)
        owners = [self.manager._tracked_hook_owner(hook, callback) for callback in self.manager._hooks.get(hook, ())]
        return {"subscribed": owners, "notes": self.notes()[before:], "rejected": self.refusals.found, "directives": directives}

    def ask(self, tool: str, args: dict[str, Any]) -> Any:
        return json.loads(self.registry.dispatch(tool, args, session_id="sess-synthetic"))

    def board(self, statement: str, *values: Any) -> int:
        with contextlib.closing(sqlite3.connect(self.home / "kanban.db")) as conn, conn:
            return conn.execute(statement, values).rowcount

    def store(self, usable: bool) -> None:
        """Put a directory where the observations are kept, or the observations back."""
        path = self.home / "plugin-data" / "factonio" / "observations.db"
        if usable:
            path.rmdir()
            path.with_suffix(".kept").rename(path)
        else:
            path.rename(path.with_suffix(".kept"))
            path.mkdir()

    def stored(self) -> dict[str, str]:
        return host_probe.stored(self.home)

    def holding(self, *texts: str) -> list[str]:
        """The files of Factonio and of this check, by name, that hold any of these texts."""
        files = [Path(os.environ["HERMES_HOME"]) / NOTES, *(self.home / "plugin-data").rglob("*")]
        return sorted({path.name for path in files if path.is_file() and any(text.encode() in path.read_bytes() for text in texts)})


if __name__ == "__main__":
    host_probe.main(*map(Path, sys.argv[1:]), kind=Events)
