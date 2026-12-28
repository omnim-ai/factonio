"""A disposable plugin for the ``writes`` suite of `check_sdk_host`. It has only what the public Python SDK gives any plugin.

It is no part of the shipped trial. ``board_facts`` says what Hermes binds to a running call, ``board_call`` passes one call on
to another tool through ``services.tools``, and the subscriptions note each Kanban event that arrives. It opens no board.
"""

from __future__ import annotations

import json
import os
import platform
import sqlite3
from pathlib import Path
from typing import Any

import hermes_sdk
from hermes_sdk import HookContext, Plugin, ToolCall, ToolParams, kanban
from hermes_sdk.jobs import TaskBlocked, TaskClaimed, TaskCompleted, TaskUpdated

plugin = Plugin()
NOTES = "trial-notes.jsonl"


class Call(ToolParams):
    tool: str
    args: dict[str, Any]


def _public(value: object) -> list[str]:
    return sorted(name for name in dir(type(value)) if not name.startswith("_"))


@plugin.tool
def board_facts(call: ToolCall) -> dict[str, Any]:
    """Synthetic."""
    listed = [tool.name for tool in call.services.inventory().tools if tool.toolset == "kanban"]
    return {"pid": os.getpid(), "parent_pid": os.getppid(), "origin": hermes_sdk.__file__, "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version, "services": _public(call.services),
            "session": _public(call.session), "tools": _public(call.services.tools), "card": call.session.kanban_task_id,
            "role": call.services.process_role, "listed": sorted(listed)}


@plugin.tool
def board_call(call: ToolCall, params: Call) -> dict[str, Any]:
    """Synthetic."""
    return {"pid": os.getpid(), "answer": call.services.tools.call(params.tool, params.args)}


def _note(hook: str, event: TaskBlocked | TaskClaimed | TaskCompleted | TaskUpdated) -> None:
    fields = event.changed_fields if isinstance(event, TaskUpdated) else []
    with open(Path(os.environ["HERMES_HOME"]) / NOTES, "a", encoding="utf-8") as notes:
        notes.write(json.dumps({"event": "kanban", "pid": os.getpid(), "parent_pid": os.getppid(), "hook": hook, "card": event.task_id,
                                "run": event.run_id, "fields": sorted(fields)}) + "\n")


@plugin.on(kanban.task.claimed)
def claimed(ctx: HookContext, event: TaskClaimed) -> None:
    _note("claimed", event)


@plugin.on(kanban.task.blocked)
def blocked(ctx: HookContext, event: TaskBlocked) -> None:
    _note("blocked", event)


@plugin.on(kanban.task.completed)
def completed(ctx: HookContext, event: TaskCompleted) -> None:
    _note("completed", event)


@plugin.on(kanban.task.updated)
def updated(ctx: HookContext, event: TaskUpdated) -> None:
    _note("updated", event)
