"""Closure marks from the same ledger snapshot as delivery; no clock comparisons."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .audit import wanted_workstreams

from ..ledger import Event
from ..ledger.plans import governing_plan
from ..foundation.vocabulary import parse_iso


def workstream_closure_marks(names: Iterable[str], histories: Mapping[str, list[Event]]) -> dict[str, dict[str, Any]]:
    return {name: _marks(histories.get(name, [])) for name in wanted_workstreams(names)}


def _marks(events: list[Event]) -> dict[str, Any]:
    origin = governing_plan(events).origin
    marks = {"quick": bool(origin.data.get("skip_define"))} if origin else {}
    for event in reversed(events):
        if event.type in ("attempt.started", "request.accepted", "plan.submitted", "attempt.reported"):
            break
        if (event.cause is None and event.data.get("kind") == "done" and "card_ids" in event.data and  # else it proves nothing
                (event.type == "decision.made" or event.type == "observation.recorded" and event.actor != "worker")):
            return {**marks, "marked_done_at": parse_iso(event.at).timestamp(), "marked_done_id": event.id,
                    "card_ids": event.data["card_ids"]}
    return marks
