"""Sent head updates shared by rebase provenance and merge-only freshness."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..foundation.validators import full_sha_or_none
from ..ledger.builds import Attempt
from ..ledger.moves import moves
from ..verification.merge_only import Admission
from .rebase_core import HeadUpdate, RebaseRequest, follow_updates


def is_repo(value: Any, entry: Mapping[str, Any]) -> bool:
    return isinstance(value, str) and value.lower() in {str(entry[k]).lower() for k in ("repo", "slug") if entry.get(k)}


def recorded_updates(req: RebaseRequest, entry: Mapping[str, Any]) -> list[HeadUpdate]:
    """Every sent update of the Change recorded for this Build, oldest first."""
    updates = []
    for row in reversed(moves(deciding=req.workstream)):
        ev = row["evidence"]
        if row["result"] not in ("continuous", "reverify_required") or ev.get("pushed") is not True \
                or ev.get("change_id") != req.change_id or not is_repo(ev.get("repo") or row.get("repo_slug"), entry):
            continue
        if row["decision"] == "rebase_change" and (row["card_id"], row["workstream"]) != (req.card_id, req.workstream):
            continue
        updates.append(HeadUpdate(full_sha_or_none(ev.get("old_head_sha")), full_sha_or_none(ev.get("new_head_sha")),
                                  row["result"] == "continuous"))
    return updates


def merged_heads(owed: Admission, entry: Mapping[str, Any], history: Sequence[Attempt]) -> set[str]:
    """Every recorded head since the merge-only admission, including sent updates continuing a Build."""
    start = [a.card_id for a in history].index(owed.source_card_id)
    change_id = int(owed.change["change_id"])
    heads: set[str] = set()
    for attempt in history[start:]:
        card_id = attempt.card_id
        report = attempt.report.data if attempt.report else {}
        if report.get("change_id") not in (None, change_id) or attempt.start.data["repo"].lower() != owed.change["repo"]:
            continue
        head = owed.old_head_sha if card_id == owed.source_card_id else full_sha_or_none(report.get("head"))
        if head is None:
            continue
        req = RebaseRequest(str(entry["repo"]), change_id, owed.workstream, card_id, head)
        chain = follow_updates(head, recorded_updates(req, entry))[1]
        heads.update(chain[:chain.index(owed.old_head_sha)] if owed.old_head_sha in chain else chain)
    return heads
