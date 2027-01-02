"""An action stays owed until settlement, whether or not a runner has managed to observe it."""

import time
from typing import Any

from ..foundation.vocabulary import parse_iso
from .store import DELAY_SECONDS, Event, histories


def outstanding(events: list[Event]) -> list[Event]:
    settled = {e.cause for e in events if e.type == "action.settled"}
    return [e for e in events if e.type == "action.requested" and e.id not in settled]


_ACTIONS = {
    "publish": ("Publishing the change", "the destination has not confirmed publication"),
    "land": ("Landing the change", "the target has not confirmed the merge"),
    "finish_land": ("Checking stacked changes and branches", "cleanup has not finished"),
    "tell_session": ("Notifying the asking session", "delivery has not been confirmed"),
    "plan": ("Starting the revised plan", "the new Define Card has not been confirmed"),
    "design": ("Starting the design revision", "the new Design Card has not been confirmed"),
    "retry_limit": ("Starting the repair", "the next Card has not been confirmed"),
    "promise_change": ("Continuing the amendment", "the Card has not been released"),
    "worker_question": ("Letting the worker continue with your answer", "the Card has not been released"),
    "retry_specialist": ("Starting the new specialist attempt", "it could not be started"),
}


def _running_since(events: list[Event]) -> str | None:
    """When the owner last let this work go on; ``""`` when nobody ever stopped it, None while it is paused."""
    held = next((e for e in reversed(events) if e.cause is None and e.data.get("kind") in ("pause", "resume")), None)
    if held is None:
        return ""
    releases = {e.id for e in events if e.type == "action.requested" and e.cause == held.id and e.data["kind"] == "release_hold"}
    return next((e.at for e in events if e.type == "action.settled" and e.cause in releases and e.data["outcome"] == "done"), None)


def delayed() -> list[dict[str, Any]]:
    """Only report what was observed. No forge or board polling, no new question or permission. Paused work is not stuck."""
    cutoff = time.time() - DELAY_SECONDS
    items = []
    for stream, events in histories("action.requested", unanswered_by="action.settled").items():
        known, running = {e.id: e for e in events}, _running_since(events)
        for request in outstanding(events) if running is not None else ():
            since = parse_iso(request.at)
            if parse_iso(max(request.at, running or "")).timestamp() > cutoff:
                continue
            data = request.data
            title, why = _ACTIONS.get(data["kind"], ("Finishing the action", "the result is not confirmed"))
            progress: dict[str, Any] = next((e.data["progress"] for e in reversed(events) if e.cause == request.id
                             and e.type == "observation.recorded" and e.data["kind"] == "waiting"), {})
            if progress.get("check") == "base_check_failed":
                why = "Factonio cannot check the target branch"
            more = f" {progress['error']}" if data["kind"] in ("worker_question", "plan", "design", "retry_limit") and progress.get("error") else ""
            decision = known.get(request.cause or "")
            question = known.get(decision.cause or "") if decision else None
            asked = question.data if question else {}
            facts = asked.get("facts", data)
            items.append({"id": request.id, "workstream": stream, "at": request.at, "title": title,
                          "sentence": f"{title} has been waiting since {since:%Y-%m-%d %H:%M} UTC because {why}.{more}",
                          "repo": data.get("slug") or asked.get("repo"), "card_id": facts.get("card_id"),
                          "unit": facts.get("unit"), "branch": data.get("branch")})
    return items
