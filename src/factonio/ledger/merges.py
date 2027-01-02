"""Merge-only Builds and their cap questions, in the same order as the reviews they invalidate."""

from __future__ import annotations

from typing import Any, Iterable

from ..config.config.settings import digest_matches
from ..foundation.vocabulary import MERGE_ONLY_REQUEST
from . import Event, histories


def merge_history(streams: Iterable[list[Event]] | None = None, *, repo: str | None = None,
                  change_id: int | None = None, key: str | None = None) -> list[dict[str, Any]]:
    """Include a reservation for the same Change or delivery key until its Card is confirmed or refused."""
    if streams is None:
        streams = histories(("attempt.started", "decision.asked")).values()
    rows = []
    for events in streams:
        actions = {e.cause: e.id for e in events if e.type == "action.requested" and e.data.get("kind") == "build_card"}
        ends = {e.cause: e for e in events if e.type == "action.settled"}
        reported = {e.cause for e in events if e.type == "attempt.reported" and e.actor == "worker"}
        for start in events:
            if start.type not in ("attempt.started", "decision.asked") or start.data.get("kind") != "merge_only":
                continue
            question = start.type == "decision.asked"
            facts = start.data["facts"] if question else start.data
            change = facts.get("terms", facts).get("change", {})
            same_key = key is not None and digest_matches(facts.get("key_digest"), key)
            if not same_key and (repo is not None or key is not None) and (
                    repo is None or change.get("repo") != repo.lower() or change.get("change_id") != change_id):
                continue
            end = ends.get(actions.get(start.id))
            if not question and end and end.data["outcome"] == "refused":
                continue
            card = facts.get("card_id") if question else (
                end.data["result"]["build_card_id"] if end and end.data["outcome"] == "done" else None)
            rows.append(dict(id=start.id, seq=start.seq, workstream=start.stream, card_id=card,
                             decision=MERGE_ONLY_REQUEST if question else "spawn_build", reported=start.id in reported,
                             evidence=facts, repo_slug=facts["slug"]))
    return sorted(rows, key=lambda row: row["seq"])
