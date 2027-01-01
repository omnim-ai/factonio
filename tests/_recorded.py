"""What the ledger says, under the names the older tests ask for. For tests only.

Each row is one fact, newest first: ``id, ts, seq, actor, workstream, decision, card_id, repo_slug, why, result, evidence``. The
evidence is the event's own data, so a test reads what is really recorded and not what a page makes of it.
"""

from __future__ import annotations

from typing import Any, Callable, Iterator

Row = dict[str, Any]


def _row(name: str, event: Any, evidence: Row, **fields: Any) -> Row:
    return dict(dict(id=event.id, ts=event.at, seq=event.seq, actor=event.actor, workstream=event.stream, decision=name,
                     card_id=evidence.get("card_id") or "", repo_slug=evidence.get("slug") or evidence.get("repo"),
                     why=evidence.get("why") or evidence.get("note") or evidence.get("text") or "", result=evidence.get("result"),
                     evidence=evidence), **fields)


def _starts(events: list[Any]) -> Iterator[Row]:
    for e in events:
        if e.type == "request.accepted":
            yield _row("start_workstream", e, e.data, why=e.data["title"], result="spawned")


def _builds(events: list[Any]) -> Iterator[Row]:
    asked = {e.id: e.cause for e in events if e.type == "action.requested" and e.data.get("kind") == "build_card"}
    cards = {asked[e.cause]: e.data["result"]["build_card_id"] for e in events
             if e.type == "action.settled" and e.cause in asked and e.data["outcome"] == "done"}
    for e in events:
        if e.type == "attempt.started" and e.id in cards:
            d = e.data
            yield _row("spawn_build", e, dict(d, card_id=cards[e.id], base_branch=d["base"]), repo_slug=d["slug"], why=d["title"],
                       result="spawned")


def spawned_builds(workstream: str) -> list[Row]:
    """Newly spawned Cards, excluding the prior deliveries supplied by seed_build."""
    from factonio import ledger
    events = ledger.read(workstream)
    seeded = {e.cause for e in events if e.type == "action.requested" and e.data.get("board") == "fixture"}
    return list(_builds([e for e in events if e.id not in seeded]))[::-1]


def _reviews(events: list[Any]) -> Iterator[Row]:
    for e in events:
        if e.type == "round.opened":
            yield _row("spawn_verify", e, dict(e.data, round_id=e.id), card_id=e.data.get("parent") or "", result="spawned")


def _asked(kind: str) -> Callable[[list[Any]], Iterator[Row]]:
    def rows(events: list[Any]) -> Iterator[Row]:
        ends = {e.cause: e for e in events if e.type == "action.settled"}
        for e in events:
            if e.type == "action.requested" and e.data["kind"] == kind and e.id in ends:
                end = ends[e.id].data
                yield _row(kind, e, {**e.data, **(end.get("result") or {})}, result=end["outcome"])
    return rows


def _observed(*kinds: str) -> Callable[[list[Any]], Iterator[Row]]:
    return lambda events: (_row(e.data["kind"], e, e.data) for e in events
                           if e.type == "observation.recorded" and e.data.get("kind") in kinds)


def _said(name: str) -> Callable[[list[Any]], Iterator[Row]]:
    """A note, an owner's command or anything else that carries its own name."""
    return lambda events: (_row(name, e, e.data.get("evidence", e.data) if "code" in e.data else e.data,
                                card_id=e.data.get("card_id") or "", why=e.data.get("text") or e.data.get("note") or e.data.get("why") or "",
                                result=e.data.get("result"))
                           for e in events if name in (e.data.get("code"), e.data.get("kind")))


def _pauses(name: str) -> Callable[[list[Any]], Iterator[Row]]:
    def rows(events: list[Any]) -> Iterator[Row]:
        from factonio.orchestrator.pause_history import pauses
        seqs = {e.id: e for e in events}
        for row in reversed(pauses(events)):
            if row["decision"] == name:
                yield dict(row, seq=seqs[row["id"]].seq, actor=seqs[row["id"]].actor)
    return rows


def _closures(name: str) -> Callable[[list[Any]], Iterator[Row]]:
    def rows(events: list[Any]) -> Iterator[Row]:
        from factonio.ledger.closures import closure_rows
        yield from (r for r in reversed(closure_rows([events])) if r["decision"] == name)
    return rows


_READERS: dict[str, Callable[[list[Any]], Iterator[Row]]] = {
    "start_workstream": _starts, "spawn_build": _builds, "spawn_implement": _builds, "spawn_verify": _reviews,
    "spawn_assessment": _observed("assessment_assigned"), "spawn_amendment": _asked("amendment"), "spawn_design": _observed("design_started"),
    "spawn_arena": _observed("arena_started"), "spawn_arena_judge": _observed("arena_judge_started"),
    "pause_workstream": _pauses("pause_workstream"), "resume_workstream": _pauses("resume_workstream"),
    "close_change": _closures("close_change"), "archive_workstream": _closures("archive_workstream"),
}


def recorded(name: str, workstream: str | None = None) -> list[Row]:
    """The facts an older test asks for by ``name``, newest first, of one Workstream or of all."""
    from factonio import ledger

    def newest(rows: list[Row]) -> list[Row]:
        return [r for r in rows if r["decision"] == name and workstream in (None, r["workstream"])]

    if name in ("restack_change", "rebase_change"):
        from factonio.ledger.moves import moves
        return newest(moves())
    if name == "land_change":
        from factonio.ledger.landings import landings
        return [r for r in landings() if workstream in (None, r["workstream"])]
    if name == "publish_change":
        from factonio.ledger.publications import publications
        return [r for r in publications() if workstream in (None, r["workstream"])]
    if name == "mechanical_verify":
        from factonio.ledger import checks
        return [checks.summary(e) for e in reversed(checks.all_runs()) if workstream in (None, e.stream)]
    histories = {workstream: ledger.read(workstream)} if workstream else ledger.histories(tuple(ledger.TYPES))
    read = _READERS.get(name) or _said(name)
    return sorted((row for events in histories.values() for row in read(events)), key=lambda row: -row["seq"])
