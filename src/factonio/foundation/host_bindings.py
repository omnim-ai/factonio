"""What the package binds at registration for modules loaded only at first use: the host's LLM and plugin context, the
Arena listeners, the plan gate of new Design Cards, the board gate of Workstream Archive and what a Retry-limit
decision starts. A leaf, so binding loads no consumer."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable, ContextManager, Mapping, NamedTuple, Optional

Listener = Callable[[dict[str, Any]], None]
ARENA_SPAWN_LISTENERS: list[Listener] = []
ARENA_EVALUATE_LISTENERS: list[Listener] = []


def add_listener(listeners: list[Listener], listener: Listener) -> None:
    """Append ``listener`` once."""
    if listener not in listeners:
        listeners.append(listener)


class AdmittedDesign(NamedTuple):
    """The approved plan new Design Cards are bound to: its version, the read-only Specification copy they read, their
    header line and Trail evidence, and the directory of the one Card that delivers the Design (its creator makes it)."""

    version: str
    spec_path: Path
    card_line: str
    evidence: dict[str, str]
    design_dir: Path


# ``(repository entry, workstream) -> AdmittedDesign``, or ``None`` when plan approval is ``auto``; it raises while the
# plan waits. Bound by the package: the Arena cannot import the orchestrator that owns the rule.
DesignGate = Callable[[Mapping[str, Any], str], Optional[AdmittedDesign]]
_DESIGN_GATE: list[DesignGate] = []


def register_design_gate(gate: DesignGate) -> None:
    _DESIGN_GATE[:] = [gate]


def admit_design_cards(repo: Mapping[str, Any], workstream: str) -> Optional[AdmittedDesign]:
    """The registered gate's answer, under `kanban_spawn_lock` and `plan_approval_lock`; ``ValueError`` without one."""
    if not _DESIGN_GATE:
        raise ValueError("no plan approval gate is registered, so no Design was created")
    return _DESIGN_GATE[0](repo, workstream)


# Entered around the creation of a decision's first Card, it holds what that Card is allowed on until the Card is committed;
# what it yields is `store_kanban.create_workstream_task`'s ``fence``.
CardFence = Callable[[], ContextManager[Callable[[Any, str], None]]]


class AdmittedAmendment(NamedTuple):
    """The amendment of an owner decision: the ``existing`` Card it already started, else what a new one carries: the header
    line and ``change`` of the reviewed delivery, the ``fence`` it commits under and the ``source_card`` whose proven driver
    hears of it when nobody else asked. All empty for a decision recorded without a schedule."""

    existing: Optional[str] = None
    continues: str = ""
    fence: Optional[CardFence] = None
    change: Optional[str] = None
    source_card: Optional[str] = None


class RetryFollowUp(NamedTuple):
    """`orchestrator.retry_pins`, bound by the package: the recorder and the amendment spawn it checks are what it is built
    on, so they cannot import it. ``pin(repo, workstream, unit, choice, board=)`` reads the evidence a decision is about to be
    recorded on; ``admit_amendment(repo, decision_id, board=, start=)`` admits the amendment one starts."""

    pin: Callable[..., Callable[..., Any]]
    admit_amendment: Callable[..., AdmittedAmendment]


_RETRY_FOLLOW_UP: list[RetryFollowUp] = []


def register_retry_follow_up(follow_up: RetryFollowUp) -> None:
    _RETRY_FOLLOW_UP[:] = [follow_up]


def retry_follow_up() -> RetryFollowUp:
    """The registered `RetryFollowUp`; ``ValueError`` without one."""
    if not _RETRY_FOLLOW_UP:
        raise ValueError("no Retry follow-up is registered, so nothing was recorded or created")
    return _RETRY_FOLLOW_UP[0]


# ``(workstream, real path of the board to write)``: raises unless the Workstream lives there or the Trail names no
# board for it. Bound by the package: Repos cannot import the orchestrator that owns the rule.
ArchiveGate = Callable[[str, str], None]
_ARCHIVE_GATE: list[ArchiveGate] = []


def register_archive_gate(gate: ArchiveGate) -> None:
    _ARCHIVE_GATE[:] = [gate]


def require_archive_board(workstream: str, here: str) -> None:
    """The registered gate's check, before Archive or Close with Archive changes anything;
    ``RuntimeError`` without one."""
    if not _ARCHIVE_GATE:
        raise RuntimeError("no board gate is registered, so the board cannot be checked and nothing was archived")
    _ARCHIVE_GATE[0](workstream, here)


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


def honors_session_key(host: Any) -> bool:
    """Does ``host`` route an injection by the session key it names? A classic CLI host queues every one into its own REPL
    whatever the key, and reports ``session_surface()`` ``cli`` (``""`` outside a turn is no CLI); a host that cannot say is
    treated the same."""
    surface = getattr(host, "session_surface", None)
    named = surface() if callable(surface) else None
    return isinstance(named, str) and named != "cli"
