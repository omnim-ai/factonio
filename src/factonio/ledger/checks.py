"""Project checks. The ledger sequence, not a timestamp or a Card, orders runs."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from .. import ledger
from ..foundation.vocabulary import MECHANICAL_VERIFY_DECISION, barrier_text, scrub_public


Row = dict[str, Any]


def record(stream: str, receipt: Row, *, slug: str, card: str, why: str) -> ledger.Event:
    def diagnostic(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: diagnostic(v) for k, v in value.items()}
        if isinstance(value, list):
            return [diagnostic(v) for v in value]
        return barrier_text(value) if isinstance(value, str) else value

    receipt = scrub_public(receipt)
    if "public_errors" in receipt:
        receipt["public_errors"] = diagnostic(receipt["public_errors"])
    data = {"kind": "checks", "unit": receipt.get("unit"), "head": receipt.get("head_sha"),
            "result": receipt["status"], "receipt": receipt, "slug": slug, "card": card, "why": why}
    return ledger.append(stream, lambda _: [ledger.New("observation.recorded", "system", data)])[0]


def runs(events: Iterable[ledger.Event]) -> list[ledger.Event]:
    found = []
    for event in events:
        data = event.data
        if event.type != "observation.recorded" or data.get("kind") != "checks":
            continue
        receipt = data.get("receipt")
        if (event.actor != "system" or not isinstance(receipt, dict) or not data.keys() >= {"head", "unit", "result"}
                or (data["unit"] is not None and not isinstance(data["unit"], str))
                or data["head"] != receipt.get("head_sha") or data["unit"] != receipt.get("unit")
                or data["result"] not in ("pass", "fail", "pending") or data["result"] != receipt.get("status")):
            raise ledger.LedgerUnavailable("A record of the project's checks is unreadable.")
        found.append(event)
    return found


def checked_streams() -> set[str]:
    """Who ever had a run. This asks nothing about its content, so a damaged run elsewhere stops no one."""
    return {name for name, events in ledger.histories("observation.recorded").items()
            if any(e.type == "observation.recorded" and e.data.get("kind") == "checks" for e in events)}


def names_change(events: Iterable[ledger.Event], repo: str, changes: Iterable[int | str], heads: Iterable[str]) -> bool:
    """Whether this Workstream built, reviewed or checked one of ``changes`` of ``repo``, or any commit of ``heads``."""
    wanted, commits, repos = list(changes), {h.lower() for h in heads}, dict[str | None, Any]()
    for event in events:
        data = event.data
        said = data["receipt"] if isinstance(data.get("receipt"), dict) else data
        where = repos[event.id] = said.get("repo") or repos.get(event.cause)
        if commits & {str(d.get(k)).lower() for d in (data, said) for k in ("head", "head_sha")}:
            return True
        if (not where or str(where).lower() == repo.lower()) and any(
                type(said.get(k)) is type(c) and said[k] == c for k in ("pr_number", "change_id", "branch") for c in wanted):
            return True
    return False


def all_runs(needed: Callable[[list[ledger.Event]], bool] = lambda _: True) -> list[ledger.Event]:
    """The runs of every Workstream. One that is damaged is left out when its Workstream is not ``needed``: damage stops only
    who depends on it."""
    found = []
    for events in ledger.histories("observation.recorded").values():
        try:
            found += runs(events)
        except ledger.LedgerUnavailable:
            if needed(events):
                raise
    return sorted(found, key=lambda e: e.seq)


def latest(events: Iterable[ledger.Event], repo: str, change: int | str, head: str, *, base: str | None = None,
           only: Callable[[Mapping[str, Any]], bool] | None = None) -> dict[tuple[str, str | None], ledger.Event]:
    """Newest run per Workstream and Unit. A journey query filters before selection."""
    result: dict[tuple[str, str | None], ledger.Event] = {}
    field = "branch" if isinstance(change, str) else "pr_number"
    for event in runs(events):
        receipt = event.data["receipt"]
        if (str(receipt.get("repo")).lower() != repo.lower() or str(event.data["head"]).lower() != head.lower()
                or type(receipt.get(field)) is not type(change) or receipt[field] != change
                or base is not None and receipt.get("base_branch") != base or only and not only(receipt)):
            continue
        key = event.stream, event.data["unit"]
        if key not in result or result[key].seq < event.seq:
            result[key] = event
    return result


def summary(event: ledger.Event) -> Row:
    """Public evidence for findings, audit, exports and screens. Never stored in the Trail."""
    data = event.data
    return {"id": event.id, "seq": event.seq, "ts": event.at, "workstream": event.stream, "phase": "verify", "actor": event.actor,
            "decision": MECHANICAL_VERIFY_DECISION, "repo_slug": data["slug"], "card_id": data["card"], "why": data["why"],
            "evidence": data["receipt"], "result": data["result"], "supersedes_id": None, "is_superseded": False,
            "superseded_by": []}


def summaries(events: Iterable[ledger.Event]) -> list[Row]:
    return [summary(e) for e in runs(events)]
