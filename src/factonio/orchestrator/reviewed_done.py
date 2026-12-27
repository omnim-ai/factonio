"""The owner's one confirmation of a reviewed list: each Workstream marked Done, or not, on its own.

`mark_reviewed_done` runs `workstream_done.mark_workstream_done` once per entry, each in its own write transaction with the
reviewed state checked again inside it. A target that fails, is refused or changed says so and leaves its peers alone.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from .workstream_done import mark_workstream_done

CONFIRMED: tuple[str, ...] = ("done", "already_done")
UNCONFIRMED = "Factonio's stores could not be read or written, so it is not confirmed as Done. Check the Decision Trail."
REOPENED = "It was marked Done from this review and reopened since. It was not closed again."
GONE = "There is no such Workstream any more."


class Checks(NamedTuple):
    """What the caller knows of one target. ``differs`` answers `workstream_done.Reviewed` for its entry; it and ``is_closed`` read
    the target again when asked."""

    differs: Callable[[Mapping[str, Any], sqlite3.Connection, Sequence[Mapping[str, Any]]], Optional[tuple[str, str]]]
    is_closed: Callable[[str], bool]
    key: Callable[[str], str]  # its idempotency key under this review


def _refusal(res: Mapping[str, Any]) -> str:
    """The closure rule's refusal in the owner's words, else its own."""
    live, units = len(res["live_card_ids"]), len(res["open_unit_keys"])
    said = [f"{live} {'Card is' if live == 1 else 'Cards are'} not finished"] if live else []
    if units:
        said.append(f"{units} {'Unit has a Change that is' if units == 1 else 'Units have Changes that are'} neither merged nor closed")
    return f"{'; '.join(said)}." if said else str(res["error"])


def _outcome(entry: Mapping[str, Any], checks: Checks) -> tuple[str, Optional[str], Optional[str]]:
    """``(outcome, reason, decision id)`` of one target."""
    name = entry["workstream"]
    res = mark_workstream_done(name, actor="human", idempotency_key=checks.key(name),
                               reviewed=lambda tconn, cards: checks.differs(entry, tconn, cards))
    if "outcome" in res:
        return res["outcome"], res["error"], None
    if res["not_found"]:
        return "not_found", GONE, None
    if res["done"]:
        replayed = res.get("replayed") is True
        if replayed and not checks.is_closed(name):
            return "changed", REOPENED, None
        return "already_done" if replayed or res["already_done"] else "done", None, res["decision_id"]
    return ("refused", _refusal(res), None) if res["refused"] else ("unreadable", UNCONFIRMED, None)


def mark_reviewed_done(entries: Sequence[Mapping[str, Any]], checks: Checks) -> dict[str, Any]:
    """``{complete, results}``: one result per entry, in their order; ``complete`` when every one is confirmed Done."""
    results = []
    for entry in entries:
        try:
            outcome, reason, decision_id = _outcome(entry, checks)
        except Exception:  # one target's failure is its own; its commit may have happened, so nothing is claimed
            outcome, reason, decision_id = "unreadable", UNCONFIRMED, None
        results.append({"workstream": entry["workstream"], "title": entry["title"], "outcome": outcome, "reason": reason,
                        "decision_id": decision_id})
    return {"complete": all(r["outcome"] in CONFIRMED for r in results), "results": results}
