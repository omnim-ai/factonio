"""The decision of a target's deciding Verification rounds (`verify_rounds`), one `VerifyOutcome` (Pure Core)."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .land_gate import VerifyOutcome
from .verify_rounds import round_head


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
