"""An answer at the Retry limit whose Card somebody deleted before it handed anything over."""

from __future__ import annotations

from typing import Any, Sequence

from ..ledger.builds import builds
from ..ledger.plans import START_LOST
from ..verification.retry_assessment import answered


def unreported_starts(events: Sequence[Any]) -> dict[str, str]:
    """``{Card: action}`` of every Card an owner's answer at the limit started that has not handed anything over."""
    over = {a.card_id for g in builds(list(events)).values() for a in g.attempts if a.report}
    over |= {e.data["card_id"] for e in events if e.type == "plan.submitted" or _lost(e)}
    return {str(d["started"]): d["action"] for d in answered(events, "retry_limit") if d["started"] and d["started"] not in over}


def _lost(event: Any) -> bool:
    return bool(event.type == "observation.recorded" and event.data["kind"] == START_LOST)


def lost_starts(events: Sequence[Any], card_id: str) -> list[str]:
    """The Cards that the owner's answers about this assessment started and somebody deleted before they handed anything over, if the
    last one is among them. Nobody works on that answer any more, so the owner is asked again. Archived is not deleted: who puts a
    Card away wants no question."""
    started = [str(d["started"]) for d in answered(events, "retry_limit") if d["card_id"] == card_id and d["started"]]
    gone = {e.data["card_id"] for e in events if _lost(e)}
    return [s for s in started if s in gone] if started and started[-1] in gone else []
