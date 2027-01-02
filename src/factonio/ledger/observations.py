"""Worker handoffs that do not start an attempt or a review."""

from __future__ import annotations

from typing import Any, Callable, Sequence

from . import Event, LedgerUnavailable, New, append
from .builds import UnitBuilds, builds
from .plans import governing_plan


_FACTS = {
    "design": {"card_id", "run_id", "seq", "created_at", "repository", "unit", "version", "key", "role", "arena"},
    "assessment": {"card_id", "run_id", "seq", "created_at", "repository", "unit", "builds", "repeated", "open_ids", "result"},
    "report": {"card_id", "root_cause"},
}


def observations(events: Sequence[Event], kind: str, *, whole: bool = True) -> list[Event]:
    """What workers handed over. A page that only shows can leave a damaged one out; a decision cannot (``whole``)."""
    found = [e for e in events if e.type == "observation.recorded" and e.actor == "worker" and e.data["kind"] == kind]
    readable = [e for e in found if e.data.keys() >= _FACTS[kind]]
    if whole and readable != found:
        raise LedgerUnavailable("A worker's handoff in the record is unreadable.")
    return readable


def handoff(events: Sequence[Event], data: dict[str, Any], *, closed: bool = False, original_mark: str | None = None) -> list[New]:
    """The caller sees the original before removing private scenario details. Without it no replay is proven."""
    kind = data["kind"]
    from .events import same_handoff
    for event in observations(events, kind):
        if event.data["card_id"] == data["card_id"]:
            if same_handoff(event.data, data, original_mark):
                return []
            raise ValueError("This handoff was already recorded and cannot be changed. Check the original result on the Card.")
    if closed:
        raise ValueError("This Card already ended.")
    if original_mark:
        data = dict(data, handoff_mark=original_mark)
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


def _assigned(event: Event) -> bool:
    d = event.data
    return (event.actor == "system" and d.keys() >= {"card_id", "repository", "unit", "builds", "repeated", "open_ids"}
            and all(isinstance(d[k], str) and d[k] for k in ("card_id", "repository"))
            and (d["unit"] is None or isinstance(d["unit"], str) and bool(d["unit"]))
            and all(isinstance(d[k], list) and all(isinstance(i, str) and i for i in d[k]) for k in ("builds", "repeated", "open_ids"))
            and bool(d["builds"]))


def assessment_assignments(events: Sequence[Event], *, whole: bool = True) -> dict[str, dict[str, Any]]:
    """What each assessor was asked, whatever became of the text on its Card. ``whole`` as in `observations`."""
    found: dict[str, dict[str, Any]] = {}
    for event in events:
        d = event.data
        if event.type != "observation.recorded" or d.get("kind") != "assessment_assigned":
            continue
        previous = found.get(d["card_id"]) if _assigned(event) else None
        if not _assigned(event) or previous and (
                previous["repeated"] or not d["repeated"] or d != dict(previous, repeated=d["repeated"])):
            if whole:
                raise LedgerUnavailable("Cannot read what the assessor was asked.")
            continue
        found[d["card_id"]] = d
    return found


def design_assignments(events: Sequence[Event]) -> dict[str, dict[str, Any]]:
    """What each designer was asked, whatever became of the text on its Card."""
    found: dict[str, dict[str, Any]] = {}
    for event in events:
        d = event.data
        if event.type != "observation.recorded" or d.get("kind") != "design_assigned":
            continue
        if event.actor != "system" or d.keys() != _DESIGN_FIELDS or d["card_id"] in found:
            raise LedgerUnavailable("Cannot read what the designer was asked.")
        found[d["card_id"]] = d
    return found


_DESIGN_FIELDS = {"kind", "card_id", "repository", "version", "key", "role", "arena"}


def assign_design(stream: str, repository: str, role: str, *, version: str | None, key: str | None,
                  arena: str | None = None, started: dict[str, Any] | None = None) -> Callable[[Any, str], None]:
    """The fence that commits a Design Card together with what it was asked. A replayed Card keeps its assignment."""
    def commit(conn: Any, card_id: str) -> None:
        data = dict(kind="design_assigned", card_id=card_id, repository=repository, version=version, key=key, role=role, arena=arena)
        records = [New("observation.recorded", "system", data)]
        if started is not None:
            records.append(New("observation.recorded", "orchestrator", dict(started, kind="design_started", card_id=card_id)))
        append(stream, lambda events: [] if card_id in design_assignments(events) else records)
    return commit


def assessment_inputs(events: Sequence[Event], tasks: list[dict[str, Any]], *, whole: bool = True) -> list[dict[str, Any]]:
    """Use scheduling state only until the worker reports. An archived assessor can come back, a deleted one cannot: ask another."""
    by_id = {t["id"]: t for t in tasks}
    for cid, assignment in assessment_assignments(events, whole=whole).items():
        if cid in by_id:
            by_id[cid] = dict(by_id[cid], **assignment, phase="assess")
    for event in observations(events, "assessment", whole=whole):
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
