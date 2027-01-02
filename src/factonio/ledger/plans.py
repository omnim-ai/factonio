"""One Workstream's plan. Only a request can replace a request; a Card is a delivery receipt."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Sequence

from . import PREVIOUS, Event, New, attempts
from .questions import questions


def pending_start(events: Sequence[Event]) -> Event | None:
    """The board is reserved before commit. Only the exact Card can confirm that start."""
    for event in reversed(events):
        if event.type == "observation.recorded" and event.data["kind"] == "define_start":
            if any(e.cause == event.id and (e.type == "request.accepted" or
                   e.type == "observation.recorded" and e.data["kind"] == "start_cancelled") for e in events):
                return None
            return event
    return None


def origin_of(events: list[Event]) -> Event | None:
    """A pending delivery already reserved its board. A refused delivery did not."""
    if pending := pending_start(events):
        return pending
    refused = {action.cause for action, end in attempts(events, "build_card")
               if action.data.get("direct") and end and end.data["outcome"] == "refused"}
    requests = {e.cause for e in events if e.id in refused}
    return next((e for e in reversed(events) if e.type == "request.accepted" and e.id not in requests), None)


@dataclass(frozen=True)
class PlanRecord:
    origin: Event | None
    request: Event | None
    card_id: str | None
    submission: Event | None
    adoption: Event | None
    returned: Event | None  # what the owner sent back, until a Define Card has the request; never buildable
    decisions: tuple[tuple[Event, Event], ...]
    lost_revision: str | None

    @property
    def unit_ids(self) -> tuple[str, ...]:
        return tuple(u["id"] for u in self.submission.data["units"]) if self.submission else ()

    @property
    def direct(self) -> bool:
        return bool(self.request and self.request.data.get("skip_define"))


def same_promise(one: Event | None, other: Event | None, unit: str) -> bool:
    """Whether two plans promise a Unit the same. The text on record is redacted, so this compares the private digest of each
    original (`plan_submission`). Without one nobody knows."""
    marks = [next((u.get("promise") for u in plan.data["units"] if u["id"] == unit), None) if plan else None for plan in (one, other)]
    return marks[0] is not None and marks[0] == marks[1]


def _adopts(event: Event, submission: Event, by_id: dict[str, Event]) -> bool:
    if event.data["version"] != submission.data["version"]:
        return False
    cause = by_id.get(event.cause or "")
    if event.actor == "system":
        return cause == submission
    if event.actor != "owner":
        return False
    if not cause or cause.type != "decision.made" or cause.actor != "owner" or cause.data["option"] != "approve_plan":
        return False
    asked = by_id.get(cause.cause or "")
    return bool(asked and asked.type == "decision.asked" and asked.data["kind"] == "plan" and
                asked.data["facts"]["version"] == event.data["version"] and asked.seq > submission.seq)


def _direct_request(event: Event, by_id: dict[str, Event]) -> Event | None:
    """Only a delivered direct start governs. Refused board claims change no plan."""
    if event.type != "action.settled" or event.data["outcome"] != "done":
        return None
    action = by_id.get(event.cause or "")
    if not action or action.type != "action.requested" or not action.data.get("direct"):
        return None
    attempt = by_id[action.cause or ""]
    return by_id[attempt.cause or ""]


def amendment_request(events: Sequence[Event], card_id: str) -> Event | None:
    """The request whose successful delivery created exactly this amendment."""
    requests = {e.id: e for e in events if e.type == "action.requested"
                and (e.data["kind"] == "amendment" or e.data.get("requests_plan"))}
    matches = [requests[e.cause] for e in events if e.type == "action.settled" and e.cause and e.cause in requests
               and e.data.get("result", {}).get("card_id") == card_id]
    if len(matches) > 1 or any(not e.data.get("reason") or "unit" not in e.data for e in matches):
        from . import LedgerUnavailable
        raise LedgerUnavailable("Cannot identify one amendment request for this Card.")
    return matches[0] if matches else None


START_LOST = "start_lost"  # the Card an answer of the owner started was deleted before it handed anything over


def governing_plan(events: Sequence[Event]) -> PlanRecord:
    origin = request = submission = adoption = returned = None
    card_id = lost_revision = None
    earlier: tuple[Event | None, Any, Event | None, Event | None, Event | None] = (None, None, None, None, None)
    by_id = {}
    for event in events:
        by_id[event.id] = event
        data = event.data
        direct = _direct_request(event, by_id)
        if direct or (event.type == "request.accepted" and "identity" not in data and not data.get("first_card")):
            origin = request = direct or event
            card_id = data["result"]["build_card_id"] if direct else data.get("card_id")
            submission = adoption = returned = lost_revision = None
        elif event.type == "action.requested" and (data["kind"] in ("plan", "amendment") or data.get("requests_plan")):
            # Retry reopens its question on loss. Other revisions keep only the draft, never permission to build.
            earlier = ((request, card_id, submission, adoption, returned) if data.get("requests_plan") else
                       (event, None, None, None, submission or returned))
            returned = (submission or returned) if data["kind"] == "plan" else None
            request = event
            card_id = submission = adoption = lost_revision = None
        elif request and event.cause == request.id:
            if event.type == "action.settled" and data["outcome"] == "done":
                card_id = data["result"]["card_id"]
                returned = None
            elif (event.type == "observation.recorded" and event.actor == "system" and data["kind"] == START_LOST
                  and not submission and card_id and data["card_id"] == card_id and request.type == "action.requested"):
                lost_revision = None if request.data.get("requests_plan") else card_id
                request, card_id, submission, adoption, returned = earlier
            elif event.type == "observation.recorded" and data["kind"] == "arena_judge":
                card_id = data["card_id"]
            elif event.type == "plan.submitted" and event.actor == "worker" and card_id and data["card_id"] == card_id:
                submission, adoption = event, None
        elif submission and event.type == "plan.adopted" and _adopts(event, submission, by_id):
            adoption = event
    subject = submission or returned
    # The terms of a direct owner command live on the decision itself, not on a question.
    history = questions(list(events))
    decisions = tuple((terms, end) for end in events
                      if subject and end.type == "decision.made" and end.actor == "owner" and end.data["kind"] == "plan"
                      and (terms := history[end.cause].asked if end.cause else end).seq > subject.seq)
    return PlanRecord(origin, request, card_id, submission, adoption, returned, decisions, lost_revision)


def plan_in_force(events: Sequence[Event]) -> PlanRecord:
    """The plan that holds now. One that was asked for, or waits for the owner, does not replace it before it is adopted."""
    plan = governing_plan(events)
    if plan.adoption or plan.direct:
        return plan
    by_id = {e.id: e for e in events}
    for i in reversed(range(len(events))):
        if events[i].type == "plan.adopted" or _direct_request(events[i], by_id):
            older = governing_plan(events[:i + 1])
            if older.adoption or older.direct:
                return older
    return plan


def adopt_waiting(submission_id: str) -> Callable[[list[Event]], list[New]]:
    """Under today's automatic policy, release only the submission we saw, once."""
    def build(events: list[Event]) -> list[New]:
        plan = governing_plan(events)
        if plan.adoption or not plan.submission or plan.submission.id != submission_id:
            return []
        return [New("plan.adopted", "system", {"version": plan.submission.data["version"]}, cause=submission_id)]
    return build


def before_marks(submission: Event) -> bool:
    """The original sealed definition predates both kinds of marks."""
    return "promise_mark" not in submission.data and all("outcome_mark" not in c for c in submission.data["criteria"])


def _same_request(saved: Event, incoming: Event) -> bool:
    from . import same_mark, valid_mark
    mark = incoming.data.get("request_mark")
    if "request_mark" not in saved.data:
        return valid_mark(mark) and saved.data["request"] == incoming.data["request"]
    return same_mark(saved.data["request_mark"], mark)


def _comes_back(events: Sequence[Event], request: Event, data: dict[str, Any]) -> bool:
    """The drafts of the replaced plan are still there. It may stay as it is only for a fix of the hidden scenarios, for the
    same request made again, or once the owner said to keep what was promised."""
    before = [e for e in events if e.seq < request.seq]
    if request.type == "request.accepted":
        if any(e.type == "request.accepted" and _same_request(e, request) for e in before):
            return False
    elif request.data.get("reason") == "scenario_fix" or any(
            e.seq > request.seq and e.type == "decision.made" and e.data["option"] == "keep_promise" for e in events):
        return False
    older = next((e.data for e in reversed(before) if e.type == "plan.submitted"), None)
    return older is not None and all(older["documents"][name] == data["documents"][name]
                                     for name in ("spec.md", "acceptance.md"))


def submit(events: Sequence[Event], data: dict[str, Any]) -> list[New]:
    plan = governing_plan(events)
    if not plan.request or plan.direct or plan.card_id != data["card_id"]:
        raise ValueError("This Card does not answer the latest plan request.")
    if plan.submission and plan.submission.data["version"] == data["version"]:
        return []
    if _comes_back(events, plan.request, data):
        raise ValueError("This is the same plan as the one that was replaced. Update `definition.json` for this Card. If the plan should stay as it is, block this Card and say why.")
    writes = [New("plan.submitted", "worker", data, cause=plan.request.id)]
    if not data["waits"]:
        writes.append(New("plan.adopted", "system", {"version": data["version"]}, cause=PREVIOUS))
    return writes
