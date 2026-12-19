"""The plan gate seam (#472) for Card producers below the Orchestrator (stdlib only).

The Arena (Pure Core) spawns Design Cards but cannot import `orchestrator.plan_gate`; the package installs that gate
here once (`register_plan_admission`), beside the Card creation gate, and producers ask it before any side effect.
With no gate installed every request is refused (fail closed), never admitted.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

# ``(repo entry, workstream, work, board) -> "- Plan approval: ..." stamp line ("" under plan auto)``; it raises
# ``ValueError`` (`orchestrator.plan_gate.PlanApprovalRequired`) when the work must wait for the owner's approval.
PlanAdmission = Callable[[Mapping[str, Any], str, str, Optional[str]], str]
_PLAN_ADMISSION: list[PlanAdmission] = []


def register_plan_admission(gate: PlanAdmission) -> None:
    """Install the plan gate (a re-registration replaces it)."""
    _PLAN_ADMISSION[:] = [gate]


def plan_admission_line(repo: Mapping[str, Any], workstream: str, work: str, board: Optional[str] = None) -> str:
    """The stamp line ``work`` (``Design`` / ``Build``) carries, from the installed gate; ``ValueError`` when it is
    refused or no gate is installed."""
    if not _PLAN_ADMISSION:
        raise ValueError("no plan gate is registered, so plan approval cannot be checked; nothing was created")
    return _PLAN_ADMISSION[0](repo, workstream, work, board)
