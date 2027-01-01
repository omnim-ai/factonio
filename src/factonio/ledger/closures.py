"""Owner-driven effects. Reuse an interrupted request, then settle from the destination's readback."""

from __future__ import annotations

from typing import Any, Iterable

from .. import ledger

Row = dict[str, Any]


def request(stream: str, kind: str, actor: str, *, cause: str | None = None, **facts: Any) -> ledger.Event:
    data = dict(kind=kind, **facts)
    pending = []

    def reserve(events: list[ledger.Event]) -> list[ledger.New]:
        for prior, end in ledger.attempts(events, kind):
            if not end and prior.data == data and prior.cause == cause:
                pending.append(prior)
                return []
        return [ledger.New("action.requested", actor, data, cause=cause)]

    return (ledger.append(stream, reserve) or pending)[0]


def settle(action: ledger.Event, result: Row, outcome: str = "done") -> None:
    def confirm(events: list[ledger.Event]) -> list[ledger.New]:
        if any(e.type == "action.settled" and e.cause == action.id for e in events):
            return []
        return [ledger.New("action.settled", "system", dict(outcome=outcome, result=result), cause=action.id)]
    ledger.append(action.stream, confirm)


def _readable(end: ledger.Event) -> bool:
    result = end.data.get("result")
    return isinstance(result, dict) and result.keys() >= {"result", "evidence", "repo_slug"} and isinstance(result["evidence"], dict)


def closure_rows(streams: Iterable[list[ledger.Event]]) -> list[Row]:
    """What was closed or put away, newest first. A damaged receipt proves nothing, here and for everyone else."""
    rows = []
    for events in streams:
        for kind in ("close_change", "archive_workstream"):
            for action, end in ledger.attempts(events, kind):
                if end and _readable(end):
                    rows.append(dict(end.data["result"], id=end.id, seq=end.seq, ts=end.at, actor=action.actor,
                                     decision=kind, evidence_readable=True))
    return sorted(rows, key=lambda row: row["seq"], reverse=True)


def targets(events: list[ledger.Event]) -> list[Row]:
    """Card identities for a close, including lost Cards and branch-only Builds subsequently published."""
    from .builds import builds
    from .publications import publication_rows

    published = publication_rows([events], complete=True)
    rows = []
    for attempt in (a for g in builds(events).values() for a in g.attempts):
        if not attempt.report:
            continue
        data, repo = attempt.report.data, attempt.start.data["repo"]
        number = data.get("change_id") or next((p["evidence"].get("change_id") for p in published
            if p["evidence"].get("branch") == data["branch"] and p["evidence"].get("head_sha") == data["head"]
            and str(p["evidence"].get("repo")).lower() == repo.lower()), None)
        rows.append(dict(id=attempt.card_id, workstream=attempt.start.stream, repo=repo, number=number, build=True, seq=attempt.start.seq))
    rounds = {e.id: e.data for e in events if e.type == "round.opened"}
    for e in events:
        if e.type == "action.requested" and e.data["kind"] in ("review_cards", "specialist_card"):
            review = rounds.get(e.cause or "", e.data.get("attempt", {}))
            for card in e.data["cards"]:
                rows.append(dict(id=card, workstream=e.stream, repo=review.get("repo"), number=review.get("pr_number"), build=False, seq=e.seq))
    return rows


def receipts() -> list[Row]:
    return closure_rows(ledger.histories("action.requested").values())


def archived(events: list[ledger.Event]) -> bool:
    """Was it put away? That holds while the board shows no Card of it: one that is dragged back to Ready brings it back."""
    return any(row["result"] == "archived" or (row["evidence"].get("archive_workstream") and row["evidence"]["gate"]["check"] == "closed")
               for row in closure_rows([events]))
