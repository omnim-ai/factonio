"""One rule for same-head Verification rounds (Pure Core, zero I/O).

At one target and head the newest ``spawn_verify`` round of each rigor tier decides that tier: a complete standard
rerun replaces an earlier standard round as evidence, a standard round never replaces a Verification Panel (nor a
panel a standard round), and both tiers must be clear. Recency is round creation (the caller's newest-first row
order), never when individual lanes finish. Only an exact owner countersign of the combined failing set waives it.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from .land_gate import VerifyOutcome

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


def malformed_round_outcome(row: Mapping[str, Any]) -> VerifyOutcome:
    return VerifyOutcome(f"Verification round {row.get('id')} records high rigor without a valid panel id; "
                         "consensus cannot be proven", round_head_sha=round_head(row["evidence"]))


def combine_tier_outcomes(outcomes: Sequence[VerifyOutcome]) -> VerifyOutcome:
    """Both tiers' decision: clear only when every deciding round is clear; otherwise every refusal joined, carrying
    the union failing set (the failing panel id, failing standard Card ids) only when each refusing round is
    countersignable. ``panel_round`` is the high tier's consensus whenever a panel decides."""
    panel_round = next((o.panel_round for o in outcomes if o.panel_round is not None), None)
    refusing = [o for o in outcomes if o.refusal is not None]
    if not refusing:
        return VerifyOutcome(None, panel_round=panel_round)
    refusal = "; ".join(str(o.refusal) for o in refusing)
    head = next((o.round_head_sha for o in refusing if o.round_head_sha is not None), None)
    if not all(o.countersignable and o.hold is None for o in refusing):
        return VerifyOutcome(refusal, round_head_sha=head, panel_round=panel_round)
    panel = next((o for o in refusing if o.panel_id is not None), None)
    verdicts = {card: bucket for o in refusing for card, bucket in o.verdicts.items()}
    workstreams = tuple(sorted({ws for o in refusing for ws in o.workstreams}))
    return VerifyOutcome(refusal, verdicts=verdicts, panel_id=None if panel is None else panel.panel_id,
                         panel_consensus=None if panel is None else panel.panel_consensus, round_head_sha=head,
                         workstreams=workstreams, panel_round=panel_round)


def failing_set_label(outcome: VerifyOutcome) -> str:
    """The failing set an owner countersign must name exactly (``""`` when it carries none)."""
    parts = ([f"panel {outcome.panel_id}"] if outcome.panel_id else []) + \
        ([f"Card(s) {', '.join(outcome.failing_card_ids)}"] if outcome.failing_card_ids else [])
    return "; ".join(parts)
