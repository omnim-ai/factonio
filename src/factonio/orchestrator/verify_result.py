"""The Verify result of one committed round, rendered from its recorded ``spawn_verify`` evidence, so the caller that
created the round and one that got it back read the same Cards."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

from ..config.config import contract_version_path, get_root_hermes_home_path
from ..foundation.run_files import intact_version
from ..verification.use_cases import ACCEPTANCE_DOCUMENT, assignment_history
from .common import facade, mapping_or_empty, unit_field
from .verify_cards import mode_result

LANE_ID_KEYS = ("verify_code_task_id", "verify_behavior_task_id")
LANE_MODEL_KEYS = ("code_model", "behavior_model")
# `verification.delivery_target.VerifyRound.provenance`, shown for a Workstream with an integration branch only
_PROVENANCE_KEYS = ("stage", "scope", "base_sha", "binding_revision", "round_id")
_BLACKBOX_KEYS = ("blackbox_card_id", "blackbox_mode", "mechanical_checks_receipt")


def acceptance_result(workstream: str, evidence: Mapping[str, Any]) -> dict[str, Any]:
    """The additive ``acceptance_path``: the round's assigned `acceptance.md` version while it is intact. ``{}`` for one
    taken from the Specification and for a round that proves none."""
    def path(sha256: str) -> Path:
        return contract_version_path(workstream, sha256)

    found = assignment_history(evidence, lambda sha256: intact_version(get_root_hermes_home_path(), path(sha256))) or {}
    dedicated = found.get("state") == "assigned" and found["source"] == ACCEPTANCE_DOCUMENT
    return {"acceptance_path": str(path(found["sha256"]))} if dedicated else {}


def base_result(ctx: Mapping[str, Any], evidence: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "workstream": ctx["workstream"],
        "repo": ctx["full_repo"],
        "pr_number": ctx["pr"],
        **ctx["target_info"],
        "harness_present": ctx["harness_present"],
        "harness_path": ctx["harness_path"],
        "rigor": evidence["rigor"],
        **acceptance_result(ctx["workstream"], evidence),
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
        **base_result(ctx, evidence),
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
