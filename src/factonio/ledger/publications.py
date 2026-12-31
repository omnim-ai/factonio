"""One projection of publication requests and receipts. Neither a push nor a question proves publication."""

from __future__ import annotations

from typing import Any, Iterable

from ..foundation.vocabulary import StateUnknown
from . import Event, histories


def attempts(events: list[Event]) -> list[tuple[Event, Event | None]]:
    ends = {e.cause: e for e in events if e.type == "action.settled"}
    return [(e, ends.get(e.id)) for e in reversed(events)
            if e.type == "action.requested" and e.data["kind"] == "publish"]


def _project(request: Event, event: Event) -> dict[str, Any]:
    spec = request.data
    if not {"slug", "surface", "workstream", "card_id", "initial"} <= spec.keys():
        raise StateUnknown("A publication record is incomplete.")
    outcome = event.data.get("outcome")
    evidence = event.data.get("result", event.data.get("progress", spec.get("initial")))
    readable = isinstance(evidence, dict)
    if not isinstance(evidence, dict):
        evidence = {"value": evidence}
    elif "gate" not in evidence and "published" in evidence:
        gate = {k: bool(evidence.get(k)) for k in ("pushed", "created", "published")}
        evidence = {**evidence, "gate": {**gate, "check": evidence.get("check", "published")}}
    # Keep the stage failure visible even when the action is still owed.
    failed = evidence.get("check") in ("create_failed", "base_check_failed", "push_failed")
    status = ("pending" if not outcome and not failed else "published" if outcome == "done" else
              "refused" if evidence.get("refused") else "error")
    why = (f"Published #{evidence.get('change_id')} at {evidence.get('url')}" if status == "published" else
           evidence.get("error") or "Waiting for publication.")
    return {"decision": "publish_change", "id": event.id, "ts": event.at, "seq": event.seq,
            "actor": spec["surface"], "repo_slug": spec["slug"], "workstream": spec["workstream"],
            "phase": "publish", "card_id": spec["card_id"] or None, "result": status, "why": why, "pending": not outcome,
            "is_superseded": False, "evidence_readable": readable, "supersedes_id": None, "evidence": evidence}


def publications(repos: Iterable[str] | None = None, *, complete: bool = False) -> list[dict[str, Any]]:
    """Newest first. Never expose the description or internal destination pins."""
    rows = []
    for events in histories("action.requested").values():
        progress = {e.cause: e for e in events if e.type == "observation.recorded"}
        resolved = {e.data.get("resolution_of") for e in events if e.type == "action.requested"}
        for request, end in attempts(events):
            if request.id in resolved or repos is not None and request.data["slug"] not in repos:
                continue
            if complete and (not end or end.data["outcome"] != "done"):
                continue
            rows.append(_project(request, end or progress.get(request.id, request)))
    return sorted(rows, key=lambda r: r["seq"], reverse=True)
