"""The owner's one decision on a Design Card (Pure Core, #635).

A Design decision bound to one Card of one Workstream (`scoped_choice`) is recorded once per Card across both
choices: a repeat of the recorded choice returns the recorded row, the other choice is a `DesignDecisionConflict`
(`settled_id`). A correction (``supersedes_id``) keeps its own semantics. `wake_notice` is the bounded continuation
request the post-commit wake queues in the Workstream's driving session: identity, decision id and fixed choice only.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from ..foundation.vocabulary import DESIGN_DECISION_CHOICES


class DesignDecisionConflict(ValueError):
    """The Design Card already records the other choice (HTTP ``409``); nothing was written."""


def _low(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def scoped_choice(decision: Any, *, phase: Any, workstream: Any, card_id: Any, supersedes_id: Any) -> Optional[str]:
    """The canonical choice (``approve_design`` / ``request_design_revision``) of a Design decision bound to one Card
    of one Workstream, else ``None``: a note, a correction or an unbound row stays a generic Trail write."""
    if supersedes_id or _low(phase) != "design" or not _low(workstream) or not _low(card_id):
        return None
    return DESIGN_DECISION_CHOICES.get(_low(decision))


def settled_id(choice: str, settled: Optional[tuple[str, str]], card_id: str) -> Optional[str]:
    """The recorded row id that a request for ``choice`` repeats, ``None`` while the Card has no effective Design
    decision (``settled``: its ``(id, decision)``); `DesignDecisionConflict` when it records the other choice."""
    if settled is None:
        return None
    if DESIGN_DECISION_CHOICES.get(_low(settled[1])) == choice:
        return settled[0]
    raise DesignDecisionConflict(
        f"Design Card {card_id} already records decision {settled[0]} ({settled[1]}); it is decided once. A different "
        "choice is a correction that supersedes it.")


RESUME: dict[str, str] = {
    "approve_design": "start only the still-waiting, eligible Units of this Design (no second approval row)",
    "request_design_revision": "dispatch the Design revision with the feedback recorded on that decision; no Build",
}


def wake_notice(row: Mapping[str, Any]) -> str:
    """The continuation request of a recorded Design decision ``row`` (``decision_id``, ``choice``, ``card_id``,
    ``workstream``): never the owner's why, evidence or Card prose."""
    return (f"[Factonio] The owner recorded Design decision `{row['decision_id']}` ({row['choice']}) on Design Card "
            f"`{row['card_id']}` of Workstream `{row['workstream']}`. Check that decision, pause and the work already "
            f"started, respect every other gate, then resume only the recorded action: {RESUME[row['choice']]}.")
