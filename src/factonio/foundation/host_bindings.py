"""What the package binds at registration for modules loaded only at first use: the host's LLM and plugin context, the
Arena listeners, the plan gate of new Design Cards, the board gate of Workstream Archive and what a Retry-limit
decision starts. A leaf, so binding loads no consumer."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace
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


# The Arena cannot import the orchestrator that owns the rule. Use the board the Arena writes.
DesignGate = Callable[[Mapping[str, Any], str, Optional[str]], Optional[AdmittedDesign]]
_DESIGN_GATE: list[DesignGate] = []


def register_design_gate(gate: DesignGate) -> None:
    _DESIGN_GATE[:] = [gate]


def admit_design_cards(repo: Mapping[str, Any], workstream: str, board: Optional[str]) -> Optional[AdmittedDesign]:
    """The registered gate's answer, under `kanban_spawn_lock` and `plan_approval_lock`; ``ValueError`` without one."""
    if not _DESIGN_GATE:
        raise ValueError("no plan approval gate is registered, so no Design was created")
    return _DESIGN_GATE[0](repo, workstream, board)


# Entered around the creation of a decision's first Card, it holds what that Card is allowed on until the Card is committed;
# what it yields is `store_kanban.create_workstream_task`'s ``fence``.
CardFence = Callable[[], ContextManager[Callable[[Any, str], None]]]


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


# Repositories expose publish_pr; only the orchestrator can admit and run an action.
submit_delivery: Callable[..., dict[str, Any]]
# Registry and board writers call decide while holding their respective locks.
record_command: Callable[..., dict[str, Any]]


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


_READ_HOST: ContextVar[Any] = ContextVar("factonio_read_host", default=None)


@contextmanager
def read_host(redact: Callable[[str], str]) -> Iterator[None]:
    """Only this invocation's filter, never the registered host or another concurrent call's services."""
    token = _READ_HOST.set(SimpleNamespace(redact_text=lambda text, *, force: redact(text)))
    try:
        yield
    finally:
        _READ_HOST.reset(token)


def get_plugin_host() -> Any:
    """The invocation's host when scoped, otherwise the registered plugin context or ``None``."""
    if (host := _READ_HOST.get()) is not None:
        return host
    with _PLUGIN_LLM_LOCK:
        return _PLUGIN_LLM.get("host")
