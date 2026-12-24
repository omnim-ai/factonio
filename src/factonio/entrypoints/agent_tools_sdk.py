"""`factonio_status` declared through the public Hermes Python SDK, for offline comparison with the native tool.

Nothing loads this module: `register(ctx)` stays the only live registration, and hosts without `hermes_sdk` cannot
import it. ``tests/sdk_status.py`` runs it on the SDK's ``TestHost``.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Callable, Optional

from hermes_sdk import Plugin, Services, ToolCall, ToolError, ToolParams
from pydantic import AfterValidator, Field

from ..foundation.vocabulary import PLUGIN_ID
from .agent_tools import register_tools
from .agent_tools_workflow import STATUS_TOOL


def _described(name: str) -> str:
    return str(STATUS_TOOL.parameters["properties"][name]["description"])


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


Selector = Annotated[str, AfterValidator(_not_blank)]


class StatusParams(ToolParams):
    """The native arguments, strictly typed. An omitted selector has no schema default, and only supplied fields are
    passed on, because native tells an absent key from an explicit one."""

    workstream: Selector = Field(default_factory=str, validate_default=False, description=_described("workstream"))
    repo: Selector = Field(default_factory=str, validate_default=False, description=_described("repo"))
    all: bool = Field(default=False, description=_described("all"))
    verify_run_id: Selector = Field(default_factory=str, validate_default=False,
                                    description=_described("verify_run_id"))


class _NativeTools:
    """A registration target for `register_tools`, which itself withholds owner tools from workers."""

    def __init__(self, profile_name: str) -> None:
        self.profile_name = profile_name
        self.handlers: dict[str, Callable[..., str]] = {}

    def register_tool(self, *, name: str, handler: Callable[..., str], **_: Any) -> None:
        self.handlers[name] = handler


def _native_status(services: Services) -> Optional[Callable[..., str]]:
    """The native `factonio_status` handler, or ``None`` where this caller may not have it."""
    native = _NativeTools(services.profile)
    register_tools(native)
    return None if services.process_role == "worker" else native.handlers.get(STATUS_TOOL.name)


def _available(services: Services) -> bool:
    return _native_status(services) is not None


def factonio_status(call: ToolCall, params: StatusParams) -> dict[str, Any] | ToolError:
    handler = _native_status(call.services)  # again here: a direct call never consults `available`
    if handler is None:
        return ToolError("factonio_status is not available in the factonio worker profile or a Kanban worker run.")
    reply: dict[str, Any] = json.loads(handler(params.model_dump(exclude_unset=True), session_id=call.session_id))
    return reply


factonio_status.__doc__ = STATUS_TOOL.description

plugin = Plugin()
plugin.tool(factonio_status, available=_available, toolset=PLUGIN_ID)
