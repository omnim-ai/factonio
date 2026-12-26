"""The Verify result of one committed round, rendered from its recorded ``spawn_verify`` evidence, so the caller that
created the round and one that got it back read the same Cards."""

from __future__ import annotations

import sqlite3
from typing import Any, Mapping, Optional

from .. import trail
from ..foundation.vocabulary import ROUND_REUSE_DECISION
from .common import facade, mapping_or_empty, unit_field
from .verify_cards import acceptance_result, mode_result

LANE_ID_KEYS = ("verify_code_task_id", "verify_behavior_task_id")
LANE_MODEL_KEYS = ("code_model", "behavior_model")
# `verification.delivery_target.VerifyRound.provenance`, shown for a Workstream with an integration branch only
_PROVENANCE_KEYS = ("stage", "scope", "base_sha", "binding_revision", "round_id")
_BLACKBOX_KEYS = ("blackbox_card_id", "blackbox_mode", "mechanical_checks_receipt")


def base_result(ctx: Mapping[str, Any], rigor: str) -> dict[str, Any]:
    return {
        "ok": True,
        "workstream": ctx["workstream"],
        "repo": ctx["full_repo"],
        "pr_number": ctx["pr"],
        **ctx["target_info"],
        "harness_present": ctx["harness_present"],
        "harness_path": ctx["harness_path"],
        "rigor": rigor,
        **acceptance_result(ctx["acceptance_path"]),
        **unit_field(ctx.get("unit")),
    }


def roster_result(roster: Mapping[str, Any]) -> dict[str, Any]:
    """The Verify result's ``specialists`` and ``specialist_cards`` of a round's recorded ``roster``."""
    rows = roster["reviewers"]
    return {"specialists": {"policy_revision": roster["policy_revision"], "reviewers": [
        {"id": r["id"], "role": r["role"], "card_id": r["card_id"],
         "status": "pending" if r["card_id"] else "not_started", "model": r["model"],
         **({"start_error": r["start_error"]} if r["start_error"] else {})} for r in rows]},
            "specialist_cards": [r["card_id"] for r in rows if r["card_id"]]}


def _subscribe(ctx: Mapping[str, Any], conn: Any, card_id: str) -> bool:
    """Completion-wake subscription for an existing Card; any failure is ``False``, never a lost Card id."""
    try:
        return bool(facade().auto_subscribe_task(conn, card_id, session_id=ctx["session_id"]))
    except Exception:  # advisory notification only: the Card exists and stays pending
        return False


def _panel_result(evidence: Mapping[str, Any], panel: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The result's ``panel`` (``None`` at standard Rigor); only ``advisories`` come from this call's ``panel``."""
    if panel is None:
        return None
    lanes = []
    for lane in evidence["panel_lanes"]:
        resolved = lane["code_model"] if lane.get("code_model") is not None else lane["behavior_model"]
        lanes.append({
            "vendor": lane["vendor"], "provider": resolved.get("provider") or None,
            "model": resolved.get("model") or None, "label": lane["label"],
            **{k: lane[k] for k in (*LANE_ID_KEYS, *LANE_MODEL_KEYS)},
            "model_resolved": resolved,
        })
    return {"panel_id": evidence["panel_id"], "vendors": list(evidence["vendors"]), "source": evidence["panel_source"],
            "advisories": list(panel.get("advisories") or []), "lanes": lanes}


def round_result(ctx: Mapping[str, Any], conn: Any, evidence: Mapping[str, Any], *, mode: Optional[dict[str, Any]],
                 panel: Optional[Mapping[str, Any]], reused: bool) -> dict[str, Any]:
    """The result of the committed round ``evidence`` records, with this caller's session subscribed to each of its
    Cards (each one, even after one failed). ``round_reused`` is present only on reuse, and the Mechanical Verification
    fields then name the receipt that round was created on, not one this call ran."""
    lanes = [evidence] if panel is None else evidence["panel_lanes"]
    cards = [lane[k] for lane in lanes for k in LANE_ID_KEYS if lane.get(k)]
    subscribed = all([facade().auto_subscribe_task(conn, card, session_id=ctx["session_id"]) for card in cards])
    specialists = roster_result(evidence["specialists"]) if evidence.get("specialists") else {}
    subscribed = all([_subscribe(ctx, conn, card) for card in specialists.get("specialist_cards", [])]) and subscribed
    receipt = mapping_or_empty(evidence.get("mechanical_verify")) or {**ctx["mv_summary"], "decision_id": None}
    return {
        **base_result(ctx, evidence["rigor"]),
        **{k: evidence[k] for k in (*LANE_ID_KEYS, *LANE_MODEL_KEYS)},
        "panel": _panel_result(evidence, panel),
        **{k: evidence[k] for k in _BLACKBOX_KEYS if k in evidence},
        **({k: evidence[k] for k in _PROVENANCE_KEYS} if evidence.get("stage") in ("unit", "combined") else {}),
        **mode_result(mode),
        **specialists,
        "subscribed": subscribed,
        "mechanical_verify_status": receipt["status"],
        "mechanical_verify_decision_id": receipt["decision_id"],
        "mechanical_verify": receipt,
        **({"warnings": list(receipt["warnings"])} if receipt.get("warnings") else {}),
        "spawned_cards": cards,
        **({"round_reused": True} if reused else {}),
    }


def reuse_round(ctx: Mapping[str, Any], conn: Any, active: Mapping[str, Any], mode: Optional[dict[str, Any]],
                panel: Optional[dict[str, Any]]) -> dict[str, Any]:
    """The result of the ``active`` round handed back to this call. When another Mechanical Verification receipt than the
    round's own led here, one `ROUND_REUSE_DECISION` row per pair says so. Display only: a Trail that refuses it never
    fails the round."""
    receipt, round_id = ctx.get("mv_evidence", {}).get("mechanical_verify_decision_id"), active.get("round_id")
    if receipt and round_id and receipt != active.get("mechanical_verify_decision_id"):
        try:
            trail.log_decision_idempotent(
                ROUND_REUSE_DECISION, workstream=ctx["workstream"], repo_slug=ctx["slug"], phase="verify",
                card_id=ctx["impl_card_id"] or "", why=f"Verify round {round_id} is still active for this commit",
                result="recorded", idempotency_key=f"{ROUND_REUSE_DECISION}:{round_id}:{receipt}",
                evidence={"round_id": round_id, "mechanical_verify_decision_id": receipt, "pr_number": ctx["pr"],
                          **ctx["target_info"], **unit_field(ctx.get("unit"))})
        except (sqlite3.Error, OSError, ValueError) as exc:
            facade().logger.warning("Verify round %s was reused but the Decision Trail did not record it (%s)", round_id, type(exc).__name__)
    return round_result(ctx, conn, active, mode=mode, panel=panel, reused=True)
