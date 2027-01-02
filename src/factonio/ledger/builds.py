"""Build history of one Workstream. Runs and Card contents are not evidence of an attempt."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from . import PREVIOUS, Event, LedgerUnavailable, New
from .plans import governing_plan


@dataclass(frozen=True)
class Attempt:
    start: Event
    delivery: Event
    report: Event | None

    @property
    def card_id(self) -> str:
        return str(self.delivery.data["result"]["build_card_id"])

    @property
    def decision(self) -> str | None:
        return self.start.data.get("decision_id")


@dataclass(frozen=True)
class UnitBuilds:
    attempts: tuple[Attempt, ...] = ()

    @property
    def used(self) -> int:
        return sum(a.start.data["charge"] for a in self.attempts)

    def left(self, limit: int | None, reruns: int) -> int | None:
        return None if limit is None else max(0, limit - self.used - reruns)

    @property
    def ordinary(self) -> tuple[Attempt, ...]:
        return tuple(a for a in self.attempts if a.start.data["kind"] == "build")


def builds(events: Sequence[Event]) -> dict[str | None, UnitBuilds]:
    """In admission order, not handoff order. A refused delivery costs nothing. An outstanding
    delivery blocks another admission but does not yet spend the reserved charge."""
    actions = {e.id: e.cause for e in events if e.type == "action.requested" and e.data["kind"] == "build_card"}
    ends = {actions[e.cause]: e for e in events if e.type == "action.settled" and e.cause and e.cause in actions}
    reports = {e.cause: e for e in events if e.type == "attempt.reported" and e.actor == "worker"}
    grouped: dict[str | None, list[Attempt]] = {}
    for start in events:
        if start.type != "attempt.started":
            continue
        end = ends.get(start.id)
        if not end or end.data["outcome"] == "refused":
            continue
        if end.data["outcome"] != "done":
            raise LedgerUnavailable("Cannot tell whether the Build started.")
        unit = start.data["unit"]
        report = reports.get(start.id)
        if report and report.data["unit"] != unit:
            raise LedgerUnavailable("The Build and its handoff disagree about the Unit.")
        grouped.setdefault(unit, []).append(Attempt(start, end, report))
    return {unit: UnitBuilds(tuple(group)) for unit, group in grouped.items()}


def review_inputs(groups: dict[str | None, UnitBuilds], tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join attempts to the reviews that still live on the board. A delivery retains its
    position even after its Card is deleted. Only a live Card supplies scheduling state."""
    board = {t["id"]: t for t in tasks}
    for group in groups.values():
        for a in group.attempts:
            d = a.start.data
            receipt = a.delivery.data["result"]
            task = board.get(a.card_id, {})
            board[a.card_id] = dict(task, id=a.card_id, seq=receipt["seq"], created_at=receipt["created_at"],
                                    title=d.get("title", "Build"), body=task.get("body", ""), phase="build",
                                    workstream=a.start.stream, unit=d["unit"], decision_id=a.decision, charge=d["charge"],
                                    status="done" if a.report and task.get("status") in (None, "archived", "cancelled") else task.get("status", "archived"),
                                    repo=d["repo"],
                                    admission=d, handoff=a.report.data if a.report and a.report.data["head"] else None,
                                    duplicate_of=a.report.data.get("duplicate_of") if a.report else None,
                                    report_id=a.report.id if a.report else None)
    return sorted(board.values(), key=lambda c: (c.get("created_at") or 0, c.get("seq") or 0))


def admit(events: list[Event], *, unit: str | None, board: str, facts: dict[str, Any], automatic: bool) -> list[New]:
    settled = {e.cause for e in events if e.type == "action.settled"}
    # Two first starts can pass their gates on different boards. Only the board that
    # wins the Trail claim can commit a Card. A reservation is not that claim.
    if any(e.type == "action.requested" and e.data["kind"] == "build_card" and e.id not in settled
           and not (facts.get("direct") and e.data.get("direct") and e.data["board"] != board) for e in events):
        raise ValueError("An earlier Build still awaits confirmation. Wait for the dispatcher to check its Card.")
    prior = builds(events).get(unit, UnitBuilds())
    plan = governing_plan(events)
    data: dict[str, Any] = dict(facts, unit=unit, number=len(prior.attempts) + 1,
                version=plan.submission.data["version"] if plan.submission else None)
    if data["reason"] == "first_build" and prior.ordinary:
        raise ValueError("A Build has already started for this Unit. Request a repair instead.")
    if data["charge"] not in (0, 1) or (not prior.ordinary or data["kind"] == "merge_only") and data["charge"]:
        raise ValueError("The Build charge does not match the Unit's history.")
    direct = bool(facts.get("direct"))
    action = {"kind": "build_card", "board": board, "unit": unit, **({"direct": True} if direct else {})}
    return [New("attempt.started", "system" if automatic else "orchestrator", data,
                cause=data["decision_id"] if automatic else PREVIOUS if direct else None),
            New("action.requested", "system", action, cause=PREVIOUS)]


def report(events: list[Event], card_id: str, data: dict[str, Any], *, closed: bool, original_mark: str | None = None) -> list[New]:
    from . import same_handoff

    for unit, history in builds(events).items():
        for attempt in history.attempts:
            if attempt.card_id != card_id:
                continue
            handoff = dict(data, unit=unit)
            if attempt.report and same_handoff(attempt.report.data, handoff, original_mark):
                return []
            if closed:
                raise ValueError("This Build already ended. Its handoff cannot be changed. Check the recorded commit on the Build Card.")
            if original_mark:
                handoff["handoff_mark"] = original_mark
            return [New("attempt.reported", "worker", handoff, cause=attempt.start.id)]
    raise ValueError("No recorded Build delivered this Card.")
