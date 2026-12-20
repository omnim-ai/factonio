"""One rule for same-head Verification rounds: which rounds decide (Pure Core, zero I/O, no dependencies).

At one target and head the newest ``spawn_verify`` round of each rigor tier decides that tier: a complete standard
rerun replaces an earlier standard round as evidence, a standard round never replaces a Verification Panel (nor a
panel a standard round), and both tiers must be clear. Recency is round creation (the caller's newest-first row
order), never when individual lanes finish. Only an exact owner countersign of the combined failing set waives it.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

TIERS = ("high", "standard")


def round_tier(evidence: Mapping[str, Any]) -> str:
    """``high`` for a round naming a Verification Panel, ``standard`` for an unpaneled round recording no high-rigor
    marker, else ``malformed``: high-rigor evidence without a valid panel id never downgrades to standard."""
    panel_id = evidence.get("panel_id")
    if isinstance(panel_id, str) and panel_id.strip():
        return "high"
    if panel_id is not None or evidence.get("rigor") == "high" or evidence.get("panel_lanes"):
        return "malformed"
    return "standard"


def round_head(evidence: Mapping[str, Any]) -> Optional[str]:
    value = evidence.get("head_sha")
    return value.strip().lower() if isinstance(value, str) and value.strip() else None


def deciding_rounds(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The newest round of each tier (high first) among ``rows`` (newest first) recorded at the newest recorded head
    or recording none: rounds at another head are history, a headless (legacy) round never hides one at that head,
    and a malformed high-rigor round decides the high tier."""
    head = next((h for h in (round_head(row["evidence"]) for row in rows) if h is not None), None)
    newest: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if round_head(row["evidence"]) in (None, head):
            newest.setdefault("standard" if round_tier(row["evidence"]) == "standard" else "high", row)
    return [newest[tier] for tier in TIERS if tier in newest]


def superseded_round_card_ids(rows: Sequence[Mapping[str, Any]], card_ids: Any) -> frozenset[str]:
    """Card ids of every standard round in ``rows`` (newest first, one target and head) older than the newest one,
    minus the newest round's own Cards (``card_ids(evidence)``): history that no longer decides the tier."""
    standard = [row for row in rows if round_tier(row["evidence"]) == "standard"]
    if len(standard) < 2:
        return frozenset()
    keep = set(card_ids(standard[0]["evidence"]))
    return frozenset(card for row in standard[1:] for card in card_ids(row["evidence"]) if card not in keep)
