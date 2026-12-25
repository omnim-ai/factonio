"""The one wait a Desktop promise approval is bound to (Pure Core, zero I/O). The amendment rules are
`retry_assessment`'s; these pins add the exact question the amendment Card is blocked on, so an approval given for one
wait never reaches the next.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Optional

from .panel import parse_unit_slug
from .retry_assessment import AmendmentStamps, amendment_stamps, promise_approval_failures


def awaits_reply(card: Mapping[str, Any]) -> bool:
    """Whether ``card`` waits for the owner's reply: ``blocked`` or ``triage`` with a needs-input block."""
    return card.get("status") in ("blocked", "triage") and card.get("block_kind") == "needs_input"


def wait_digest(board: str, workstream: str, unit: Optional[str], card_id: str, stamps: AmendmentStamps,
                run_id: Optional[int], event: Mapping[str, Any]) -> str:
    """The opaque identity of one wait: the board, Card, newest run, blocking episode with its question, and the
    amendment."""
    raw = ["factonio-promise-wait", 1, board, workstream, unit, card_id, list(stamps), run_id, event.get("id"),
           event.get("run_id"), event.get("kind"), event.get("payload")]
    return hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()


def promise_pins(card: Optional[Mapping[str, Any]], *, repo: Mapping[str, Any], workstream: str, board: str,
                 run_id: Optional[int], event: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The pins of the promise approval ``card`` can take now, ``None`` when it can take none: it must await the owner's
    reply in a known block and carry one valid original promise stamp for ``repo`` and ``workstream``."""
    if card is None or event is None or not awaits_reply(card):
        return None
    unit, stamps = parse_unit_slug(card.get("body")), amendment_stamps(card.get("body"))[1]
    if stamps is None or stamps.digest is None or promise_approval_failures(
            card, repo_full=str(repo["repo"]), workstream=workstream, unit=unit):
        return None
    card_id = str(card["id"])
    return {"repo": str(repo["slug"]), "workstream": workstream, "unit": unit, "amendment_card_id": card_id,
            "reason": stamps.reason, "promise_digest": stamps.digest,
            "wait_digest": wait_digest(board, workstream, unit, card_id, stamps, run_id, event)}
