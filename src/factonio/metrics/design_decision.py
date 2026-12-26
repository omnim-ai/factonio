"""The owner's one decision on a Design Card (Pure Core, #635).

A Design decision bound to one Card of one Workstream (`scoped_choice`) on an actual Factonio Design Card of that
Workstream (`design_target_choice`, from the board's Card facts) is recorded once per Card across both choices: a repeat of the recorded choice returns the recorded row, the other choice is a `DesignDecisionConflict`
(`settled_id`). A correction (``supersedes_id``) keeps its own semantics. `wake_notice` is the bounded continuation
request the post-commit wake queues in the Workstream's driving session: identity, decision id and fixed choice only.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from ..foundation.vocabulary import DESIGN_DECISION_CHOICES, stored_text


class DesignDecisionConflict(ValueError):
    """The Design Card already records the other choice (HTTP ``409``); nothing was written."""


class DesignCardFactsUnavailable(RuntimeError):
    """The board could not be read, so a Design-shaped decision is neither settled nor filed as generic (HTTP
    ``503``); nothing was written."""


def _low(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def scoped_choice(decision: Any, *, phase: Any, workstream: Any, card_id: Any, supersedes_id: Any) -> Optional[str]:
    """The canonical choice (``approve_design`` / ``request_design_revision``) of a Design decision bound to one Card
    of one Workstream, else ``None``: a note, a correction or an unbound row stays a generic Trail write."""
    if supersedes_id or _low(phase) != "design" or not _low(workstream) or not _low(card_id):
        return None
    return DESIGN_DECISION_CHOICES.get(_low(decision))


def design_target_choice(choice: Optional[str], board: str, phases: Mapping[str, str], card_id: Any) -> Optional[str]:
    """``choice`` only when the board's Card facts show ``card_id`` (compared as stored) is a Factonio Design Card of
    the request's Workstream (``phases``: classified phase by Card id of that Workstream's Cards, read with status
    ``board``), else ``None``: a Define, unknown or other-Workstream Card keeps the generic Trail write. A ``missing``
    board holds no Card; any other unread board raises `DesignCardFactsUnavailable`."""
    if choice is None:
        return None
    if board not in ("ok", "missing"):
        raise DesignCardFactsUnavailable(
            "kanban.db unavailable: the Design Card could not be checked, so the decision was not recorded.")
    return choice if phases.get(stored_text(card_id)) == "design" else None


def effective_rows(rows: Iterable[Mapping[str, Any]]) -> dict[str, tuple[str, Mapping[str, Any]]]:
    """``(canonical choice, its newest row that counts)`` of each Design Card named by one Workstream's enriched
    governing ``rows``, in append order. An approval counts only in phase ``design`` on exactly that Card; an
    unsuperseded revision request on the Card (a legacy one without a phase included) always wins over it. A row that
    names no Card decides none."""
    found: dict[str, tuple[str, Mapping[str, Any]]] = {}
    for row in rows:
        choice, card_id = DESIGN_DECISION_CHOICES.get(_low(row.get("decision"))), stored_text(row.get("card_id"))
        if choice is None or not card_id or row.get("is_superseded"):
            continue
        if choice == "request_design_revision":
            counts = _low(row.get("phase")) in ("design", "")
        else:
            counts = _low(row.get("phase")) == "design" and found.get(card_id, (choice,))[0] == choice
        if counts:
            found[card_id] = (choice, row)
    return found


def effective_choices(rows: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """The effective canonical choice of each Design Card (`effective_rows`)."""
    return {card_id: choice for card_id, (choice, _) in effective_rows(rows).items()}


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
