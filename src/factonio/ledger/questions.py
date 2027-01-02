"""The same question history for writers, Inbox, terminal and Trail."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import Event, LedgerUnavailable, histories

FIELDS = ("question", "why", "options", "recommended", "blocks")


def delivery_terms(data: dict[str, Any]) -> dict[str, Any]:
    if data["kind"] == "publish":
        return {k: data[k] for k in ("slug", "repo", "branch", "head", "base", "remote", "target", "title", "body", "draft")}
    fields = ("target", "change_id", "source", "branch", "head", "base", "base_sha", "method",
              "delete_branch", "allow_patch_continuity", "allow_stacked_merge", "fetch", "card_id")
    return {**{k: data[k] for k in fields}, "authorization": data["initial"]["authorization"]}


def same_delivery(saved: dict[str, Any], live: dict[str, Any]) -> bool:
    from . import same_mark, valid_mark
    mark = live.get("delivery_mark")
    if "delivery_mark" in saved:
        return same_mark(saved["delivery_mark"], mark)
    try:
        return valid_mark(mark) and delivery_terms(saved) == delivery_terms(live)
    except (KeyError, TypeError):
        return False


def bound_terms(data: dict[str, Any]) -> dict[str, Any]:
    """The approval pins include the exact check and revision even when the display hides details."""
    more = ("check", "target", "live") if "check" in data else ("facts",) if data["kind"] in ("plan", "design", "worker_question", "merge_only", "review_rejected") else ()
    if data["kind"] == "land":
        more = ("landing",)
    if data["kind"] == "publish" and "delivery_mark" in data.get("publication", {}):
        more = ("publication",)
    return {k: data[k] for k in (*FIELDS, *more, *(k for k in ("original",) if k in data))}


class Conflict(ValueError):
    """The question cannot be answered on these terms."""


class NoteNeeded(ValueError):
    """The chosen option asks the owner for a reason and none was given. Nothing was recorded."""


@dataclass(frozen=True)
class Question:
    asked: Event
    end: Event | None = None
    waiting: tuple[dict[str, Any], ...] = ()

    def option(self, identity: str) -> dict[str, str]:
        for option in self.asked.data["options"]:
            if option["id"] == identity:
                return dict(option)
        raise Conflict("Choose an option offered on this question.")

    def checked_option(self, identity: str, note: str) -> dict[str, str]:
        chosen = self.option(identity)
        if chosen.get("needs_note") and not note.strip():
            raise NoteNeeded(f"\"{chosen['label']}\" needs a note. A reason why is required. Nothing was recorded.")
        return chosen

    def terms(self) -> dict[str, Any]:
        return {k: self.asked.data[k] for k in FIELDS}

    def view(self) -> dict[str, Any]:
        view = {"question_id": self.asked.id, "workstream": self.asked.stream, **self.terms(), "state": "open"}
        if self.asked.data["kind"] == "land":
            view["expected_head_sha"] = self.asked.data["landing"]["head"]
        if self.end is None:
            return view
        if self.end.type == "decision.withdrawn":
            return {**view, "state": "withdrawn", "reason": self.end.data["reason"]}
        answer = self.end.data
        return {**view, "state": "answered", "decision_id": self.end.id, "option": answer["option"],
                "label": self.option(answer["option"])["label"], "note": answer["note"]}


def questions(events: list[Event]) -> dict[str, Question]:
    found: dict[str, Question] = {}
    for event in events:
        if event.type == "decision.asked":
            if not event.data.keys() >= {*FIELDS, "kind", "digest", "repo", "session"}:
                raise LedgerUnavailable("A question is missing its terms or origin.")
            found[event.id] = Question(event)
        elif event.type in ("decision.made", "decision.withdrawn") and event.cause:
            prior = found.get(event.cause)
            if prior is None or prior.end is not None:
                raise LedgerUnavailable("A question's history is inconsistent.")
            found[event.cause] = Question(prior.asked, event, prior.waiting)
        elif event.type == "observation.recorded" and event.data.get("kind") == "check_wait" and event.cause:
            prior = found.get(event.cause)
            if not prior or prior.end or not isinstance(event.data.get("target"), dict):
                raise LedgerUnavailable("Cannot identify the review waiting for this decision.")
            found[event.cause] = Question(prior.asked, prior.end, (*prior.waiting, event.data["target"]))
    return found


def all_questions() -> list[Question]:
    return [q for history in histories("decision.asked").values() for q in questions(history).values()]
