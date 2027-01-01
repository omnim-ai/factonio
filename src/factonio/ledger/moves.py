"""A proposed commit is not evidence that the branch moved. Only the receipt can carry a review."""

from __future__ import annotations

from typing import Any, Iterable

from . import Event, LedgerUnavailable, histories

KINDS = ("restack", "rebase")
_ASKED = {"old_head", "branch", "remote", "push", "retarget", "proposal", "slug", "workstream", "card_id", "surface"}


def readable(event: Event) -> bool:
    return event.data.keys() >= _ASKED and isinstance(event.data["proposal"], dict)


def moves(streams: Iterable[list[Event]] | None = None, *, deciding: str | None = None) -> list[dict[str, Any]]:
    """Newest first. Include unsuccessful inspections for changes of base, never as proof of a push. A damaged record stops the
    Workstream that is ``deciding``. Elsewhere it proves nothing and stops no one."""
    if streams is None:
        streams = histories(("action.requested", "observation.recorded")).values()
    rows = []
    for events in streams:
        progress = {e.cause: e.data["progress"] for e in events if e.type == "observation.recorded"
                    and e.data["kind"] == "move_progress"}
        ends = {e.cause: e for e in events if e.type == "action.settled"}
        for request in events:
            spec = request.data
            if request.type not in ("action.requested", "observation.recorded") or spec.get("kind") not in KINDS:
                continue
            if not readable(request):
                if request.stream == deciding:
                    raise LedgerUnavailable("A record of a branch move is unreadable.")
                continue
            end = ends.get(request.id)
            event = end or request
            result = event.data.get("result", progress.get(request.id, spec["proposal"]))
            if end and end.data["outcome"] == "done":
                carries = result["verdict_continuous"] is True  # only ever said of the same patch
                state = "continuous" if carries else "reverify_required"
            elif request.type == "action.requested" and not end:
                state = "pending"
            else:
                state = "refused" if result.get("refused") else "conflict" if result.get("conflict") else "error"
            rows.append({"decision": spec["kind"] + "_change", "seq": event.seq, "id": event.id, "ts": event.at,
                         "workstream": spec["workstream"], "repo_slug": spec["slug"], "phase": "gate",
                         "card_id": spec["card_id"], "actor": spec["surface"], "result": state, "evidence": result,
                         "why": result.get("error") or state, "pending": state == "pending"})
    return sorted(rows, key=lambda row: row["seq"], reverse=True)
