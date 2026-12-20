"""The Verify barrier on public Change readiness (`change_gate`, stack gate): a successfully inspected Change whose
Verify state refuses at its live head is not ready, with that refusal among its blockers. The forge facts (head, CI,
reviews, the Merge Gate snapshot) stay as inspected; inspection grants no approval and records no acceptance."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

from ..foundation.validators import is_full_sha
from ..verification.land_gate import VerifyOutcome, held_refusal
from ..verification.verify_rounds import failing_set_label
from .forge import entry_checkout
from .publish_verify import branch_countersign_gate, journey_receipt_refusal, verify_gate


def local_gate(full_repo: str, branch: str, sha: str, base: Optional[str], workstream: Optional[str],
               cwd: Optional[Path]) -> tuple[Optional[str], VerifyOutcome]:
    """``(countersign id, outcome)`` of a local branch's verification at exactly ``sha`` against ``base``, refused
    first (no countersign covers it) by a stale journey receipt at ``sha`` (`journey_receipt_refusal`)."""
    journey = journey_receipt_refusal(full_repo, branch, [sha], base, cwd)
    if journey is not None:
        return None, VerifyOutcome(journey)
    return branch_countersign_gate(full_repo, "local", branch, sha, base, workstream, host=None)


def change_verify_outcome(
    entry: Optional[Mapping[str, Any]], gate: Mapping[str, Any], sha: str, workstream: Optional[str], *,
    allow_patch_continuity: bool = False,
) -> tuple[Optional[str], VerifyOutcome]:
    """``(countersign id, outcome)`` of the Verify state at exactly ``sha``: a local branch's local verification
    against its base; a numbered Change's Verify / Panel state (`verify_gate`)."""
    full_repo, base = str(gate["repo"]), gate.get("base_branch")
    cwd = entry_checkout(dict(entry)) if entry else None
    if gate.get("forge") == "local":
        return local_gate(full_repo, str(gate["change_id"]), sha, base, workstream, cwd)
    return verify_gate(full_repo, int(gate["change_id"]), live_head=sha, allow_patch_continuity=allow_patch_continuity,
                       cwd=cwd, base_branch=base)


def verify_blocker(outcome: VerifyOutcome) -> str:
    """The blocker line of a Verify refusal, naming its countersignable failing set when it has one."""
    named = failing_set_label(outcome)
    return f"Verify blocks ({named}): {held_refusal(outcome)}" if named else f"Verify blocks: {held_refusal(outcome)}"


def with_verify_barrier(gate: dict[str, Any], entry: Optional[Mapping[str, Any]], *,
                        allow_patch_continuity: bool = False) -> dict[str, Any]:
    """``gate`` (an open, successfully inspected Change) not ``ready_to_merge`` and carrying the Verify refusal among
    its ``blockers`` when the Verify state at its live head refuses and no owner countersign covers its exact failing
    set; any other gate unchanged."""
    if gate.get("ok") is not True or str(gate.get("state") or "").upper() != "OPEN" \
            or not is_full_sha(gate.get("head_sha")):
        return gate
    accepted, outcome = change_verify_outcome(entry, gate, str(gate["head_sha"]), None,
                                              allow_patch_continuity=allow_patch_continuity)
    if accepted is not None or outcome.refusal is None:
        return gate
    return {**gate, "ready_to_merge": False, "blockers": [*(gate.get("blockers") or []), verify_blocker(outcome)]}
