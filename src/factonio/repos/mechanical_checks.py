"""When passing Mechanical Checks stand in for the Behavior Check of a local round (pure)."""

from __future__ import annotations

from typing import Any, Collection, Iterable, Mapping, Optional

from ..foundation.vocabulary import BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY, canonical_or_legacy
from ..verification.panel import valid_mechanical_checks_receipt
from ..verification.panel_parts.stamps import CODE_TASK_KEYS, evidence_id, mechanical_checks_row_matches


def mechanical_checks_stand_in(rounds: Iterable[Mapping[str, Any]], code_ids: Collection[str], *, branch: str,
                               base_branch: Optional[str], sha: str) -> bool:
    """Whether passing zero-LLM Mechanical Checks stand in for the Behavior Check (``blackbox_mode: mechanical_only``), by
    the rule `local_branch_verification_status` applies: the first of ``rounds`` (``spawn_verify`` rows, newest first) that
    is ``mechanical_only`` and names one of ``code_ids`` names no Behavior Check card, targets exactly (``branch``,
    ``base_branch``, ``sha``) and carries a `valid_mechanical_checks_receipt`. Without such a round: no."""
    for row in rounds:
        evidence = row.get("evidence")
        if not isinstance(evidence, Mapping) or evidence.get("blackbox_mode") not in BEHAVIOR_CHECK_MODES_MECHANICAL_ONLY:
            continue
        if str(evidence_id(evidence, CODE_TASK_KEYS)) in code_ids:
            receipt = canonical_or_legacy(evidence, "mechanical_checks_receipt", "layer_a_receipt")
            return (mechanical_checks_row_matches(evidence, branch=branch, base_branch=base_branch or "", sha=sha)
                    and valid_mechanical_checks_receipt(receipt))
    return False
