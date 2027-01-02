"""Read-only tools declared through the public Hermes Python SDK, for offline comparison with the native ones.

``plugin`` declares `factonio_status` alone, ``reads`` that and `factonio_evaluate_panel` and `factonio_evaluate_arena`.
Unlike native, these two can only read: ``record`` must be false, a judge cannot be requested and no Arena listener is
notified. `trial` puts passive worker observers beside those three tools.

Nothing live loads this module: `register(ctx)` stays the only live registration, and hosts without `hermes_sdk` cannot
import it. ``tests/sdk_status.py``, ``tests/sdk_reads.py`` and ``tests/sdk_contract.py`` run it on the SDK's ``TestHost``.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Callable, Literal, Optional

from hermes_sdk import Plugin, Services, ToolCall, ToolError, ToolParams
from pydantic import AfterValidator, BeforeValidator, Field

from ..foundation.host_bindings import read_host
from ..foundation.vocabulary import PLUGIN_ID
from .agent_tools import register_tools
from .agent_tools_common import json_err, json_ok, ToolSpec
from .agent_tools_sdk_observers import Observer, Report, add_observers
from .agent_tools_workflow import EVALUATE_ARENA_TOOL, EVALUATE_PANEL_TOOL, STATUS_TOOL


def _described(tool: ToolSpec, name: str) -> str:
    """What native tells the model about this argument."""
    return str(tool.parameters["properties"][name]["description"])


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


def _only_false(value: object) -> object:
    if value is not False:  # `Literal[False]` alone also takes 0 and 0.0
        raise ValueError("must be false")
    return value


def _integer(value: object) -> object:
    if type(value) is not int:  # the SDK would turn 12.0 into 12, which native refuses
        raise ValueError("must be an integer")
    return value


Selector = Annotated[str, AfterValidator(_not_blank)]
OnlyFalse = Annotated[Literal[False], BeforeValidator(_only_false)]
ChangeId = Annotated[int, BeforeValidator(_integer)]


def _optional(kind: type[Any], tool: ToolSpec, name: str, **limits: Any) -> Any:
    """A native argument that may be omitted, with no default in the schema."""
    return Field(default_factory=kind, validate_default=False, description=_described(tool, name), **limits)


class StatusParams(ToolParams):
    """The native arguments, strictly typed. An omitted selector has no schema default, and only supplied fields are
    passed on, because native tells an absent key from an explicit one."""

    workstream: Selector = _optional(str, STATUS_TOOL, "workstream")
    repo: Selector = _optional(str, STATUS_TOOL, "repo")
    all: bool = Field(default=False, description=_described(STATUS_TOOL, "all"))
    verify_run_id: Selector = _optional(str, STATUS_TOOL, "verify_run_id")


# Comments, not docstrings, on these two: the SDK would publish a docstring in the schema.
# `record` must be given, because native records when it is omitted.
class PanelParams(ToolParams):
    panel_id: Selector = _optional(str, EVALUATE_PANEL_TOOL, "panel_id")
    workstream: Selector = _optional(str, EVALUATE_PANEL_TOOL, "workstream")
    change_id: ChangeId = _optional(int, EVALUATE_PANEL_TOOL, "change_id", ge=1)
    branch: Selector = _optional(str, EVALUATE_PANEL_TOOL, "branch")
    record: OnlyFalse = Field(description="Must be false: this read records nothing.")


# Without the judge options, which only matter with `spawn_judge`.
class ArenaParams(ToolParams):
    arena_id: Selector = _optional(str, EVALUATE_ARENA_TOOL, "arena_id")
    workstream: Selector = _optional(str, EVALUATE_ARENA_TOOL, "workstream")
    spawn_judge: OnlyFalse = Field(default=False, description="Only false: this read creates no judge Card.")


class _NativeTools:
    """A registration target for `register_tools`, which itself withholds owner tools from workers."""

    def __init__(self, profile_name: str) -> None:
        self.profile_name = profile_name
        self.handlers: dict[str, Callable[..., str]] = {}

    def register_tool(self, *, name: str, handler: Callable[..., str], **_: Any) -> None:
        self.handlers[name] = handler


def _native_handler(services: Services, name: str) -> Optional[Callable[..., str]]:
    """The registered native handler of this tool, or ``None`` where this caller may not have it."""
    native = _NativeTools(services.profile)
    register_tools(native)
    return None if services.process_role == "worker" else native.handlers.get(name)


def _offered(name: str) -> Callable[[Services], bool]:
    """The ``available`` predicate of this tool."""
    def available(services: Services) -> bool:
        return _native_handler(services, name) is not None

    return available


def _withheld(name: str) -> ToolError:
    return ToolError(f"{name} is not available in the factonio worker profile or a Kanban worker run.")


def factonio_status(call: ToolCall, params: StatusParams) -> dict[str, Any] | ToolError:
    handler = _native_handler(call.services, STATUS_TOOL.name)  # again here: a direct call never consults `available`
    if handler is None:
        return _withheld(STATUS_TOOL.name)
    with read_host(call.services.redaction.redact):
        reply: dict[str, Any] = json.loads(handler(params.model_dump(exclude_unset=True), session_id=call.session_id))
    return reply


def factonio_evaluate_panel(call: ToolCall, params: PanelParams) -> dict[str, Any] | ToolError:
    handler = _native_handler(call.services, EVALUATE_PANEL_TOOL.name)
    if handler is None:
        return _withheld(EVALUATE_PANEL_TOOL.name)
    with read_host(call.services.redaction.redact):
        reply: dict[str, Any] = json.loads(handler(params.model_dump(exclude_unset=True)))
    return reply


def _silent_arena(params: ArenaParams) -> str:
    """The registered evaluation without its notification, in the same envelope (`agent_tools_common`)."""
    from ..arena.arena import evaluate_arena

    try:
        args = params.model_dump(exclude_unset=True)
        return json_ok(evaluate_arena(**args, notify=False), workstream=args.get("workstream"))
    except Exception as exc:
        return json_err(exc, workstream=params.model_dump().get("workstream"))


def factonio_evaluate_arena(call: ToolCall, params: ArenaParams) -> dict[str, Any] | ToolError:
    if _native_handler(call.services, EVALUATE_ARENA_TOOL.name) is None:
        return _withheld(EVALUATE_ARENA_TOOL.name)
    with read_host(call.services.redaction.redact):
        reply: dict[str, Any] = json.loads(_silent_arena(params))
    return reply


factonio_status.__doc__ = STATUS_TOOL.description
factonio_evaluate_panel.__doc__ = f"{EVALUATE_PANEL_TOOL.description} Records nothing."
factonio_evaluate_arena.__doc__ = (
    f"{EVALUATE_ARENA_TOOL.description.partition(' spawn_judge=true ')[0]} Creates no judge Card and notifies nobody.")

plugin = Plugin()
plugin.tool(factonio_status, available=_offered(STATUS_TOOL.name), toolset=PLUGIN_ID)

reads = Plugin()
reads.tool(factonio_status, available=_offered(STATUS_TOOL.name), toolset=PLUGIN_ID)
reads.tool(factonio_evaluate_panel, available=_offered(EVALUATE_PANEL_TOOL.name), toolset=PLUGIN_ID)
reads.tool(factonio_evaluate_arena, available=_offered(EVALUATE_ARENA_TOOL.name), toolset=PLUGIN_ID)


def trial(observer: Observer, report: Report) -> Plugin:
    """The three tools beside the passive observers of `agent_tools_sdk_observers`, which use only this ``observer``."""
    declared = Plugin()
    for tool in reads.tools:
        declared.tool(tool.function, available=tool.available, toolset=tool.toolset)
    add_observers(declared, observer, report)
    return declared
