"""An answer at the Retry limit whose Card somebody deleted before it handed anything over."""

from __future__ import annotations

from typing import Any, Sequence

from ..ledger.builds import builds
from ..ledger.plans import START_LOST, governing_plan
from ..verification.retry_assessment import answered


def unreported_starts(events: Sequence[Any]) -> dict[str, str]:
    """Watch repair starts and only the current revision, never a finished or superseded plan."""
    over = {a.card_id for g in builds(list(events)).values() for a in g.attempts if a.report}
    over |= {e.data["card_id"] for e in events if e.type == "plan.submitted" or _lost(e)}
    waiting = {d["started"]: d["action"] for d in answered(events, "retry_limit") if d["started"] and d["started"] not in over}
    plan = governing_plan(events)
    if (plan.card_id and not plan.submission and plan.request and plan.request.type == "action.requested"
            and plan.request.data["kind"] in ("plan", "amendment")):
        waiting[plan.card_id] = plan.request.id
    if any(not isinstance(card, str) or not card.strip() for card in waiting):
        raise ValueError("Cannot identify the Card that started.")
    return waiting


def _lost(event: Any) -> bool:
    return bool(event.type == "observation.recorded" and event.data["kind"] == START_LOST)


def lost_starts(events: Sequence[Any], card_id: str) -> list[str]:
    """The Cards that the owner's answers about this assessment started and somebody deleted before they handed anything over, if the
    last one is among them. Nobody works on that answer any more, so the owner is asked again. Archived is not deleted: who puts a
    Card away wants no question."""
    started = [str(d["started"]) for d in answered(events, "retry_limit") if d["card_id"] == card_id and d["started"]]
    gone = {e.data["card_id"] for e in events if _lost(e)}
    return [s for s in started if s in gone] if started and started[-1] in gone else []
