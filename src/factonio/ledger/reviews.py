"""Owner answers about rejected rounds. No Trail row, note or display state grants clearance."""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

from . import Event, histories
from .questions import questions

KIND = "review_rejected"


def accepted(events: list[Event]) -> dict[str, dict[str, Any]]:
    """The last owner answer for each exact review. Taking it back never erases the first answer."""
    active: dict[str, dict[str, Any]] = {}
    for q in questions(events).values():
        data, answer = q.asked.data, q.end
        if data["kind"] != KIND or not answer or answer.type != "decision.made":
            continue
        facts = data["facts"]
        evidence = facts["review"]
        key = facts["scope"] + evidence["round_id"]
        active.pop(key, None)
        if (answer.actor == "owner" and answer.data["kind"] == KIND and answer.data["option"] == "accept_review"
                and answer.data["digest"] == data["digest"] and answer.data["note"].strip()):
            active[key] = {"id": answer.id, "ts": answer.at, "workstream": answer.stream, "repo_slug": data["repo"],
                           "change_id": facts["change_id"], "card_id": facts["card_id"], "phase": "verify", "decision": KIND, "actor": "owner",
                           "why": answer.data["note"], "result": "accepted", "is_superseded": False, "evidence": evidence}
    return active


def review_acceptance_id(rows: Iterable[Mapping[str, Any]], expected: Mapping[str, Any]) -> str | None:
    # JSON terms are typed: a Boolean or a floating-point number cannot stand for attempt 1.
    terms = json.dumps(expected, sort_keys=True)
    return next((str(r["id"]) for r in rows if json.dumps(r["evidence"], sort_keys=True) == terms), None)


def review_rows(*, specialists: bool, streams: Iterable[str] | None = None,
                receipts: Iterable[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """Show a built-in review on its published Change. Specialist acceptances never cross that boundary."""
    links = {(r["workstream"], r["repo_slug"], ev["branch"], ev["head_sha"], ev["base_branch"]): ev["change_id"]
             for r in reversed(list(receipts)) if r["result"] == "published" for ev in [r["evidence"]]
             if all(ev.get(k) for k in ("branch", "head_sha", "base_branch", "change_id"))}
    rows = [row for stream, events in histories("decision.made").items() if streams is None or stream in streams
            for row in accepted(events).values() if ("reviewers" in row["evidence"]) == specialists]
    if not specialists:
        for row in rows:
            ev = row["evidence"]
            target = row["workstream"], row["repo_slug"], row["change_id"], ev["head_sha"], ev["base_branch"]
            row["evidence"] = dict(ev, change_id=links.get(target, row["change_id"]))
    return rows
