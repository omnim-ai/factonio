"""Somebody can merge, close or reopen a Change on the forge without telling Factonio. Look, and write down what changed."""

from __future__ import annotations

from typing import Callable

from .. import ledger
from ..ledger.changes import CHANGE_EVENTS, SEEN, deliveries
from .common import facade


def look(workstream: str, at: Callable[[str], bool] = lambda state: True) -> str:
    """Look once at every Change that has not landed through Factonio and whose known state is one to look ``at``. What could not be
    read, as a sentence for the refusal."""
    from ..repos.forge import FORGE_ERRORS, inspect_forge_change_identity

    unread, looks = [], []
    for change in deliveries(ledger.histories(CHANGE_EVENTS), [workstream])[workstream].changes:
        repo = change["key"].removeprefix("pr:").rpartition("#")[0]
        if (change.get("receipt") is not False or not at(change["state"]) or type(change["change_id"]) is not int
                or not (entry := facade().get_repo(repo))):
            continue
        try:
            live = inspect_forge_change_identity(entry, change["change_id"], timeout=20)
        except FORGE_ERRORS:
            unread.append(f"#{change['change_id']}")
            continue
        state = live.state.lower()
        if state != change["state"] and state in ("open", "merged", "closed"):
            looks.append(ledger.New("observation.recorded", "system", dict(
                kind=SEEN, repo=repo, change_id=change["change_id"], state=state, head=live.head_sha)))
    if looks:
        ledger.append(workstream, lambda _: looks)
    return f" The forge could not be read for {', '.join(unread)}. Try again." if unread else ""
