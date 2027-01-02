"""Passive worker observers and reasoning discovery through the public Hermes Python SDK, for offline comparison only.

`add_observers` declares three hooks that change nothing; `agent_tools_sdk.trial` puts them beside its tools. An event
counts only while the SDK session and the native worker environment name the same Card; its allowlisted scalars then go
through the native callbacks (`metrics.worker_observation`), so binding, lineage, timing and usage are decided in one
place (`metrics.observation`). The caller supplies the `Observer`, hence the store: nothing here reaches the live one.

Nothing live loads this module: `register(ctx)` stays the only live registration, and hosts without `hermes_sdk` cannot
import it. ``tests/sdk_observers.py`` and ``tests/sdk_contract.py`` run it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, Optional

from hermes_sdk import HookContext, Plugin, Services
from hermes_sdk.hooks import ApiReceived, Compacted, TurnInput, model, session, turn

from ..foundation.host_bindings import read_host
from ..foundation.store_kanban import resolve_env_workstream
from ..foundation.vocabulary import REASONING_EFFORT_LEVELS, WORKER_PROFILE
from ..metrics.observation import KANBAN_SOURCE, WorkerBinding, worker_binding
from ..metrics.worker_observation import ObservationHooks, Observer

# What became of one delivered event. No event at all is no report: Hermes had no callback or could not build the event.
OFFERED = "offered"  # to the observer, which still has to prove board, run, admission, session and turn
DELEGATED, FORKED = "delegated child", "fork"
NO_SDK_WORKER, NO_NATIVE_WORKER = "no SDK worker evidence", "no native worker evidence"
CONFLICT = "SDK and native evidence differ"
UNAVAILABLE = "SDK evidence unavailable"
UNUSABLE = "no usable identity in the event"
OBSERVER_FAILED = "observer failed"

Report = Callable[[str, str], None]


def _refusal(ctx: HookContext, native: Optional[WorkerBinding], session_id: Optional[str]) -> Optional[str]:
    """Why this event is not proven to be the worker's own, or ``None``. Read again for every event."""
    ours = ctx.session
    if ours.in_delegated_child(include_subprocesses=True):
        return DELEGATED
    if ours.fork_origin:
        return FORKED
    if not ours.kanban_task_id or not ours.source:
        return NO_SDK_WORKER
    if native is None:
        return NO_NATIVE_WORKER
    seen = (ours.kanban_task_id, ours.source, ours.session_id, ctx.services.profile, ctx.services.process_role)
    return None if seen == (native.task_id, KANBAN_SOURCE, session_id or "", WORKER_PROFILE, "worker") else CONFLICT


class _Relay:
    """Tells an event the native callback had no use for from one that its observer took or failed on."""

    def __init__(self, observer: Observer) -> None:
        self.observer, self.outcome = observer, UNUSABLE

    def offer(self, item: Any) -> None:
        self.outcome = OBSERVER_FAILED  # stays if the next line raises, which the native callback hides
        self.observer.offer(item)
        self.outcome = OFFERED


def _outcome(ctx: HookContext, observer: Observer, hook: str, facts: dict[str, Any]) -> str:
    try:
        refusal = _refusal(ctx, worker_binding(os.environ, None, resolve_env_workstream()), facts["session_id"])
    except Exception:
        return UNAVAILABLE
    if refusal is not None:
        return refusal
    relay: Any = _Relay(observer)
    native = ObservationHooks(SimpleNamespace(profile_name=WORKER_PROFILE), relay)
    native.activate()
    native.callback(hook)(**facts)
    return str(relay.outcome)


def add_observers(plugin: Plugin, observer: Observer, report: Report) -> None:
    """``report`` gets the hook and one of the fixed outcomes above, never event data."""
    def observe(ctx: HookContext, hook: str, **facts: Any) -> None:
        try:
            # An unbound callback must still report unavailable evidence before it needs any service.
            with read_host(lambda text: ctx.services.redaction.redact(text)):
                report(hook, _outcome(ctx, observer, hook, facts))
        except Exception:  # never fail, delay or redirect the turn
            pass

    @plugin.on(turn.before_start)
    def turn_started(ctx: HookContext, event: TurnInput) -> None:
        observe(ctx, turn.before_start.name, session_id=event.session_id, turn_id=event.turn_id,
                parent_session_id=event.parent_session_id)

    @plugin.on(session.compacted)
    def session_compacted(ctx: HookContext, event: Compacted) -> None:
        observe(ctx, session.compacted.name, session_id=event.session_id, old_session_id=event.old_session_id)

    @plugin.on(model.request.finished)
    def request_finished(ctx: HookContext, event: ApiReceived) -> None:
        usage = None if event.usage is None else {"output_tokens": event.usage.get("output_tokens")}
        observe(ctx, model.request.finished.name, session_id=event.session_id, turn_id=event.turn_id,
                api_request_id=event.api_request_id, provider=event.provider, model=event.model,
                started_at=event.started_at, ended_at=event.ended_at, api_duration=event.api_duration, usage=usage)


# --- reasoning discovery ----------------------------------------------------------------------------------------------

LISTED, EMPTY, UNRECOGNIZED, MALFORMED = "listed", "empty", "unrecognized", "malformed"
GLOBAL_LIST = "global list"
NO_ANSWER = "unavailable"
UNSET, NOT_LISTED, UNPROVED = "unset", "not listed", "unproved"
# What Hermes 1.1.0 also answers for a route it knows nothing about, so it says nothing about the route.
_GLOBAL = frozenset(REASONING_EFFORT_LEVELS) - {"none", "persistent"}


@dataclass(frozen=True)
class ReasoningAnswer:
    """What Hermes says about one exact route. Information only: native level and host checks still decide a dispatch."""

    state: str
    levels: tuple[str, ...] = ()  # only when `LISTED`

    def about(self, level: Optional[str]) -> str:
        """``None`` is an unset level; ``"none"`` is a real one. Hermes 1.1.0 always leaves ``"none"`` out of its answer,
        so its absence proves nothing."""
        if level is None:
            return UNSET
        if level in self.levels:
            return LISTED
        return UNPROVED if self.state != LISTED or level == "none" else NOT_LISTED


def reasoning_answer(services: Services, provider: str, model_name: str) -> ReasoningAnswer:
    """Ask once for exactly this route; an answer that cannot be trusted whole gives no level. Unknown text in it is
    never repeated."""
    try:
        answer: object = services.models.efforts(provider, model_name)
    except Exception:
        return ReasoningAnswer(NO_ANSWER)
    if type(answer) is not tuple or not all(type(level) is str for level in answer):
        return ReasoningAnswer(MALFORMED)
    if not answer:
        return ReasoningAnswer(EMPTY)
    if not set(answer) <= set(REASONING_EFFORT_LEVELS):
        return ReasoningAnswer(UNRECOGNIZED)
    return ReasoningAnswer(GLOBAL_LIST) if _GLOBAL <= set(answer) else ReasoningAnswer(LISTED, answer)
