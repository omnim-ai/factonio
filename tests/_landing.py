"""Seed real landing requests and receipts, including queued and refused attempts."""

from typing import Any


def landing(*, workstream: str = "", repo_slug: str = "", evidence: Any = None, result: str = "merged",
            card_id: str = "", actor: str = "orchestrator", why: str = "", phase: str = "merge") -> dict[str, Any]:
    from factonio import ledger
    from factonio.ledger.landings import landings

    data = dict(kind="land", workstream=workstream, slug=repo_slug, surface=actor, card_id=card_id, initial={})
    writes = [ledger.New("action.requested", "orchestrator", data)]
    facts = {"merged": result == "merged", **(evidence or {})}
    if result in ("queued", "unconfirmed"):
        facts.update(queued=result == "queued")
        writes.append(ledger.New("observation.recorded", "system", dict(kind="waiting", progress=facts), cause=ledger.PREVIOUS))
    else:
        outcome = "done" if result == "merged" else "refused"
        writes.append(ledger.New("action.settled", "system", dict(outcome=outcome, result=facts), cause=ledger.PREVIOUS))
    event = ledger.append(workstream or "factory", lambda _: writes)[-1]
    return next(row for row in landings() if row["id"] == event.id)
