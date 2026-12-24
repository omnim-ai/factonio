"""Stdlib-only verification panel lane evidence, consensus and disagreement helpers."""

from __future__ import annotations

import json
from typing import Any, Optional


def text_or_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def lane_label(lane: dict[str, Any]) -> str:
    phase = str(lane.get("phase") or "lane")
    vendor = lane.get("vendor") or "unknown"
    task_id = lane.get("task_id")
    return f"{phase}/{vendor}" + (f" ({task_id})" if task_id else "")


_EVIDENCE_TEXT_KEYS = ("issue", "title", "message", "summary", "description", "repro")
_EVIDENCE_MAX_ITEMS = 4
_EVIDENCE_MAX_CHARS = 160


def _evidence_text(item: Any) -> Optional[str]:
    """One-line human-readable excerpt of a finding / disclosed limit (dict or string)."""
    if isinstance(item, dict):
        text = next((str(item[k]) for k in _EVIDENCE_TEXT_KEYS if text_or_none(item.get(k))), None)
        if text is None:
            text = json.dumps(item, sort_keys=True, default=str) if item else None
    else:
        text = str(item) if item is not None else None
    text = " ".join((text or "").split())
    if not text:
        return None
    return text if len(text) <= _EVIDENCE_MAX_CHARS else text[: _EVIDENCE_MAX_CHARS - 3].rstrip() + "..."


def _lane_items(lane: dict[str, Any], key: str) -> list[Any]:
    items = lane.get(key)
    if isinstance(items, (list, tuple)):
        return list(items)
    return [items] if items else []


def _dissent_evidence(lanes: list[dict[str, Any]]) -> str:
    """Bounded excerpts of findings / disclosed limits from non-pass (reject, inconclusive) lanes."""
    excerpts: list[str] = []
    for lane in lanes:
        if lane.get("bucket") not in ("reject", "inconclusive"):
            continue
        for key, kind in (("findings", "finding"), ("disclosed_limits", "limit")):
            for item in _lane_items(lane, key):
                text = _evidence_text(item)
                if text:
                    excerpts.append(f"[{lane['label']}] {kind}: {text}")
    shown = excerpts[:_EVIDENCE_MAX_ITEMS]
    extra = len(excerpts) - len(shown)
    return "; ".join(shown) + (f" (+{extra} more)" if extra > 0 else "")


def collect_lane_evidence(
    lane: dict[str, Any], findings: list[dict[str, Any]], limits: list[dict[str, Any]]
) -> None:
    for key, sink in (("findings", findings), ("disclosed_limits", limits)):
        for item in _lane_items(lane, key):
            sink.append({"lane": lane["label"], "vendor": lane.get("vendor"), "phase": lane.get("phase"), "item": item})


def panel_consensus(
    norm_lanes: list[dict[str, Any]], buckets: dict[str, list[str]], vendors: list[str], shortfall: Optional[str]
) -> tuple[str, str]:
    """Precedence mirrors ``panel_consensus.qnt``: reject > inconclusive > pending > pass > degenerate (``shortfall``,
    `panel_shortfall`)."""
    if buckets["reject"]:
        return "reject", f"{len(buckets['reject'])} lane(s) rejected"
    if buckets["inconclusive"]:
        return "inconclusive", f"{len(buckets['inconclusive'])} lane(s) inconclusive"
    if any(not lane["complete"] for lane in norm_lanes):
        return "pending", f"{len(buckets['pending'])} lane(s) still pending"
    if shortfall is None:
        return "pass", f"all {len(norm_lanes)} lanes passed across {len(vendors)} vendor families"
    return "inconclusive", (
        f"degenerate panel: {len(norm_lanes)} lane(s) across {len(vendors)} known vendor famil"
        f"{'y' if len(vendors) == 1 else 'ies'}; {shortfall}"
    )


def panel_disagreement(
    norm_lanes: list[dict[str, Any]], buckets: dict[str, list[str]]
) -> tuple[bool, Optional[str]]:
    decided = [b for b in ("pass", "reject", "inconclusive") if buckets[b]]
    if len(decided) <= 1:
        return False, None
    parts = [f"{b}: {', '.join(buckets[b])}" for b in decided]
    summary = "Panel lanes disagree -- " + "; ".join(parts)
    evidence = _dissent_evidence(norm_lanes)
    if evidence:
        summary += ". Dissenting evidence: " + evidence
    if buckets["pending"]:
        summary += f" ({len(buckets['pending'])} lane(s) still pending)"
    return True, summary + "."


def _apply_panel_refusal(agg: dict[str, Any], note: str) -> None:
    if agg["consensus"] != "reject":
        agg.update(consensus="inconclusive", reason=note)
    agg["merge_allowed"] = False
    prior = agg.get("disagreement_summary")
    agg["disagreement_summary"] = f"{prior} {note}." if prior else f"{note}."


def require_expected_lanes(agg: dict[str, Any], lanes: list[dict[str, Any]], expected: list[str]) -> list[str]:
    """Fail closed when spawned lanes are absent from ``lanes`` (missing card or unparseable stamp)."""
    observed = {str(lane.get("task_id")) for lane in lanes if lane.get("task_id")}
    missing = [tid for tid in dict.fromkeys(str(t) for t in expected if t) if tid not in observed]
    if not missing:
        return missing
    note = (
        f"{len(missing)} of {len(set(expected))} spawned panel lane(s) missing or unparseable: "
        f"{', '.join(missing)}; the panel cannot pass without every lane"
    )
    _apply_panel_refusal(agg, note)
    for tid in missing:
        agg["disclosed_limits"].append(
            {"lane": tid, "vendor": None, "phase": None, "item": f"Expected panel lane {tid} missing or unparseable"}
        )
    return missing


def require_whole_roster(agg: dict[str, Any], problem: str) -> None:
    """Fail closed when the recorded roster cannot prove which lanes were spawned (`PanelRoster.problem`)."""
    note = f"the recorded panel roster is incomplete or malformed: {problem}; the panel cannot pass"
    _apply_panel_refusal(agg, note)
    agg["disclosed_limits"].append({"lane": None, "vendor": None, "phase": None, "item": note})


def lane_matches_filters(lane: dict[str, Any], *, pr_number: Optional[int], branch: Optional[str]) -> bool:
    if pr_number is not None and int((lane.get("pr") or {}).get("number") or -1) != int(pr_number):
        return False
    if branch is None:
        return True
    local = lane.get("local_target") or {}
    return lane.get("pr") is None and local.get("source") == "card" and local.get("branch") == branch


def group_panels(
    matched: list[tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]],
) -> dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]]:
    panels: dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]] = {}
    for task, runs, lane in matched:
        if lane["panel_id"]:
            panels.setdefault(lane["panel_id"], []).append((task, runs))
    return panels
