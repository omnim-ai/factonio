"""Seed real publication events, including incomplete and corrupt receipts for negative controls."""

from typing import Any


def publication(*, workstream: str = "", repo_slug: str = "", evidence: Any, result: str = "published",
                card_id: str = "", actor: str = "orchestrator", why: str = "", phase: str = "publish") -> dict[str, Any]:
    from factonio import ledger

    data = dict(kind="publish", workstream=workstream, slug=repo_slug, surface=actor, card_id=card_id, initial={})
    writes = [ledger.New("action.requested", "orchestrator", data)]
    if result != "pending":
        outcome = {"published": "done", "refused": "refused", "error": "unknown"}[result]
        if result == "refused" and isinstance(evidence, dict):
            evidence = {**evidence, "refused": True}
        writes.append(ledger.New("action.settled", "system", {"outcome": outcome, "result": evidence}, cause=ledger.PREVIOUS))
    event = ledger.append((workstream or "").strip() or "factory", lambda _: writes)[-1]
    return {"workstream": workstream, "id": event.id, "ts": event.at}
