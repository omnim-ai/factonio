"""Pure Core: the publish / land-gate authorization decisions (zero I/O, stdlib only).

`repos.publish_merge` gathers the live Merge Gate, Verify state and countersigns and asks this module whether a
Change may land: `merge_refusal` (GitHub PRs) and `gate_refusal` / `base_refusal` (Forge Adapter Changes) decide
from the inspected gate, `VerifyOutcome` carries the Verify / Panel decision with its countersignable failing set.

`land_authorization` / `publish_authorization` are the complete fail-closed decision tables over the facts every
shell resolves first (Merge Gate / CI, conflicts, exact head, Verify verdicts, Panel consensus, merge / publish
policy and the human approval's head); `.factonio/formal/publish_merge.qnt` models them and
`tools/formal_trace_check.py --spec publish-merge` replays their real transitions against the model. Any value
outside the documented vocabulary refuses (an unknown policy or rigor is treated as the strictest one).
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any, Mapping, Optional

CI_STATUSES = ("green", "pending", "failing", "error")
HEAD_STATUSES = ("exact", "stale")
VERIFY_STATES = ("pass", "countersigned", "missing", "pending", "reject", "inconclusive", "stale_head")
# `countersigned`: a reject / inconclusive failing set covered by an owner countersign pinned to the exact head.
LANDABLE_VERIFY_STATES = frozenset({"pass", "countersigned"})
PANEL_CONSENSUS = ("pass", "reject", "inconclusive", "pending", "none")
APPROVALS = ("none", "exact_head", "stale_head")
# Decision codes in evaluation order; ``ok`` is the only allowing one.
LAND_CHECKS = ("merge_gate", "conflict", "head_mismatch", "verify_state", "panel_consensus", "merge_policy", "ok")
PUBLISH_CHECKS = ("head_drift", "local_verification", "publish_policy", "ok")


@dataclass(frozen=True)
class GateDecision:
    """``allowed`` only with ``check == "ok"``; otherwise ``check`` is the first refusing rule (`LAND_CHECKS` /
    `PUBLISH_CHECKS`) and ``reason`` says why without echoing out-of-vocabulary input."""

    allowed: bool
    check: str
    reason: str


def _label(value: Any, vocabulary: tuple[str, ...]) -> str:
    return value if isinstance(value, str) and value in vocabulary else "unknown"


def _refuse(check: str, reason: str) -> GateDecision:
    return GateDecision(False, check, reason)


def _approval_refusal(policy: Any, approval: Any, what: str) -> Optional[str]:
    """Why ``policy`` forbids ``what`` without a human approval of the exact head (``auto`` needs none; ``ask`` and
    any unknown policy need one)."""
    if policy == "auto" or approval == "exact_head":
        return None
    if approval == "stale_head":
        return f"the human approval to {what} names another head; approve the exact head again"
    return f"{_label(policy, ('ask',))} policy requires an explicit human approval to {what} at the exact head"


def land_authorization(
    *, ci_status: Any, conflict: Any, head_status: Any, verify_state: Any, rigor: Any, panel_consensus: Any,
    merge_policy: Any, approval: Any,
) -> GateDecision:
    """Whether a Change may land: a green Merge Gate (``ci_status``) without conflicts or rebase-required drift, the
    live head equal to the verified one, a passing (or exact-head countersigned) Verify verdict, ``pass`` Panel
    consensus for any rigor but ``standard``, and under any ``merge_policy`` but ``auto`` an exact-head human
    approval. The first failing rule (`LAND_CHECKS` order) refuses."""
    if ci_status != "green":
        return _refuse("merge_gate", f"the Merge Gate is {_label(ci_status, CI_STATUSES)}, not green")
    if conflict is not False:
        return _refuse("conflict", "the Change conflicts with (or must be rebased onto) its base")
    if head_status != "exact":
        return _refuse("head_mismatch", "the live head differs from the verified head")
    if verify_state not in LANDABLE_VERIFY_STATES:
        return _refuse("verify_state", f"the Verify verdict is {_label(verify_state, VERIFY_STATES)}")
    if rigor != "standard" and panel_consensus != "pass":
        return _refuse("panel_consensus", "a high-rigor Change needs pass Verification Panel consensus; it is "
                                          f"{_label(panel_consensus, PANEL_CONSENSUS)}")
    why = _approval_refusal(merge_policy, approval, "land")
    if why is not None:
        return _refuse("merge_policy", why)
    return GateDecision(True, "ok", "every land-gate rule passes")


def publish_authorization(*, head_status: Any, local_verified: Any, publish_policy: Any,
                          approval: Any) -> GateDecision:
    """Whether a verified local branch may be pushed and its Change opened: the branch still at the verified head,
    passing local verification of that exact head, and under any ``publish_policy`` but ``auto`` an exact-head human
    publish approval. The first failing rule (`PUBLISH_CHECKS` order) refuses."""
    if head_status != "exact":
        return _refuse("head_drift", "the local branch moved off the verified head")
    if local_verified is not True:
        return _refuse("local_verification", "the exact head is not locally verified")
    why = _approval_refusal(publish_policy, approval, "publish")
    if why is not None:
        return _refuse("publish_policy", why)
    return GateDecision(True, "ok", "every publish-gate rule passes")


# --- Merge Gate refusals of the live shells ------------------------------------------------------------------------


def merge_refusal(
    gate: Mapping[str, Any], pr_number: int, *, expected_head_sha: Optional[str], allow_patch_continuity: bool,
    allow_stacked_merge: bool,
) -> Optional[dict[str, Any]]:
    """The refusal result of a GitHub PR whose inspected ``gate`` forbids merging (``None`` when it allows it): a
    stacked PR without ``allow_stacked_merge``, a live head other than ``expected_head_sha`` unless
    ``allow_patch_continuity`` and a proven ``patch_continuity``, or a gate that is not ``ready_to_merge``."""
    refused: dict[str, Any] = {"ok": False, "merged": False, "queued": False, "refused": True}
    if gate.get("is_stacked") and not allow_stacked_merge:
        return {**refused, "error": (
            f"PR #{int(pr_number)} is stacked on {gate.get('base_branch')!r} "
            f"(default branch {gate.get('default_branch')!r}); merge the stack bottom-up and restack, "
            "or pass allow_stacked_merge=True to merge into the parent branch deliberately"), "gate": gate}
    continuity = gate.get("patch_continuity")
    if expected_head_sha and gate.get("head_sha") != expected_head_sha:
        if not (allow_patch_continuity and isinstance(continuity, dict) and continuity.get("continuous")):
            detail = ""
            if allow_patch_continuity and isinstance(continuity, dict):
                detail = f" (patch continuity not proven: {continuity.get('reason') or continuity.get('error')})"
            return {**refused, "error": f"HEAD mismatch: expected {expected_head_sha}, live PR is at "
                                        f"{gate.get('head_sha')}{detail}", "gate": gate, "patch_continuity": continuity}
    if not gate.get("ready_to_merge"):
        return {**refused, "error": "PR failed merge gate: " + "; ".join(gate.get("blockers") or []), "gate": gate}
    return None


def base_refusal(gate: Mapping[str, Any], expected_base_branch: Optional[str]) -> Optional[str]:
    """Why a landing approved onto ``expected_base_branch`` may not land onto the gate's base (``None``: it may)."""
    if expected_base_branch is None or gate.get("base_branch") == expected_base_branch:
        return None
    return (f"Destination mismatch: landing was approved onto {expected_base_branch!r}, but the change now lands onto "
            f"{gate.get('base_branch')!r}; request a new approval")


def gate_refusal(gate: Mapping[str, Any], sha: str, allow_stacked_merge: bool) -> Optional[str]:
    """Why a Forge Adapter Change's inspected ``gate`` forbids landing it at exactly ``sha`` (``None``: it allows)."""
    if not gate.get("ok"):
        return str(gate.get("error") or "Merge Gate inspection failed")
    if gate.get("head_sha") != sha:
        return f"HEAD mismatch: expected {sha}, live change is at {gate.get('head_sha')}"
    if gate.get("is_stacked") and not allow_stacked_merge:
        return (f"Change {gate['change_id']} is stacked on {gate.get('base_branch')!r} (default branch "
                f"{gate.get('default_branch')!r}); land the stack bottom-up, or pass allow_stacked_merge=True")
    if not gate.get("ready_to_merge"):
        return "Change failed the Merge Gate: " + "; ".join(gate.get("blockers") or [])
    return None


# --- Verify / Panel outcome ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifyOutcome:
    """The Verify / Panel decision for one Change: ``refusal`` (``None`` when it passes or there is no state) and,
    only when that refusal is solely a rejected / inconclusive verdict or panel consensus, its countersignable failing
    set: failing Code / Behavior Check ``verdicts`` (card id -> ``reject`` / ``inconclusive``) or the failing
    ``panel_id`` with its ``panel_consensus``, the round's recorded head and the failing cards' Workstreams. ``hold``
    names a Mechanical Verification failure that no countersign covers (the outcome then carries no failing set)."""

    refusal: Optional[str]
    hold: Optional[str] = None
    verdicts: Mapping[str, str] = dataclass_field(default_factory=dict)
    panel_id: Optional[str] = None
    panel_consensus: Optional[str] = None
    round_head_sha: Optional[str] = None
    workstreams: tuple[str, ...] = ()

    @property
    def failing_card_ids(self) -> list[str]:
        return sorted(self.verdicts)

    @property
    def countersignable(self) -> bool:
        return self.refusal is not None and (bool(self.verdicts) or self.panel_id is not None)


def held_refusal(outcome: VerifyOutcome) -> Optional[str]:
    """``outcome``'s refusal, followed by its Mechanical Verification ``hold`` when it has one."""
    return f"{outcome.refusal}; {outcome.hold}" if outcome.hold else outcome.refusal
