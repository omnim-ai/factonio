"""Worker handoffs that do not start an attempt or a review."""

from __future__ import annotations

from typing import Any, Sequence

from . import Event, LedgerUnavailable, New
from .builds import UnitBuilds, builds
from .plans import governing_plan


_FACTS = {
    "design": {"card_id", "run_id", "seq", "created_at", "repository", "unit", "version", "key", "role", "arena"},
    "assessment": {"card_id", "run_id", "seq", "created_at", "repository", "unit", "builds", "repeated", "open_ids", "result"},
    "report": {"card_id", "root_cause"},
}


def observations(events: Sequence[Event], kind: str) -> list[Event]:
    found = [e for e in events if e.type == "observation.recorded" and e.actor == "worker" and e.data["kind"] == kind]
    if not all(e.data.keys() >= _FACTS[kind] for e in found):
        raise LedgerUnavailable("A worker's handoff in the record is unreadable.")
    return found


def handoff(events: Sequence[Event], data: dict[str, Any], *, closed: bool = False) -> list[New]:
    """One immutable result per assignment. Replaying a lost reply writes nothing."""
    kind = data["kind"]
    for event in observations(events, kind):
        if event.data["card_id"] == data["card_id"]:
            if event.data == data:
                return []
            raise ValueError("This handoff was already recorded and cannot be changed.")
    if closed:
        raise ValueError("This Card already ended.")
    return [New("observation.recorded", "worker", data, cause=_assignment(events, data))]


def _assignment(events: Sequence[Event], data: dict[str, Any]) -> str | None:
    kind = data["kind"]
    cause: str | None
    if kind == "assessment":
        attempts = builds(events).get(data["unit"], UnitBuilds()).ordinary
        if (not attempts or not attempts[-1].report or attempts[-1].start.data["repo"] != data["repository"]
                or data["builds"] != [a.card_id for a in attempts]):
            raise ValueError("The assessment must cover this Unit’s Builds through its latest completed Build.")
        cause = attempts[-1].report.id
    else:
        plan = governing_plan(events)
        if kind == "report":
            if not plan.origin or plan.origin.data["mode"] != "investigate" or plan.card_id != data["card_id"]:
                raise ValueError("This Card was not assigned this investigation.")
            cause = plan.origin.id
        elif kind == "design":
            # It may answer a plan that was replaced while it was drawn. Then it is recorded, and no Build uses it.
            submission = next((e for e in reversed(events) if e.type == "plan.submitted" and e.data["version"] == data["version"]), None)
            if submission:
                if not plan.origin or plan.origin.data["repository"] != data["repository"]:
                    raise ValueError("The Design must be for this Workstream's Repository.")
            elif data["version"] or plan.request and not plan.direct:
                raise ValueError("Cannot identify the plan for this Design.")
            cause = submission.id if submission else None
        else:
            raise ValueError("Unknown worker handoff.")
    return cause


def assessment_inputs(events: Sequence[Event], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Use scheduling state only until the worker reports."""
    by_id = {t["id"]: t for t in tasks}
    for event in observations(events, "assessment"):
        d = event.data
        by_id[d["card_id"]] = dict(d, id=d["card_id"], workstream=event.stream, phase="assess", status="done",
                                   title="Retry assessment", body="", report_id=event.id)
    return list(by_id.values())


def report_inputs(report: Event, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    card = report.data["card_id"]
    return [t for t in tasks if t["id"] != card] + [dict(id=card, phase="define", workstream=report.stream,
                                                        status="done", title="Investigation", body="")]


def investigation(events: Sequence[Event]) -> Event | None:
    origin = governing_plan(events).origin
    if not origin or origin.data["mode"] != "investigate":
        return None
    return next((e for e in observations(events, "report") if e.cause == origin.id), None)
