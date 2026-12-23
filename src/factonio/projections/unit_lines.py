"""The served phase sentence of a `/v2` Unit (`status_line`) and its ``need`` link. Pure: no I/O."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from . import retry_limit, taxonomy
from .served import served_text
from .workstream_units import PUBLISH_HOLD_LINES, UNIT_STAGES

STATUS_LINE_MAX = 80
_KIND_LABELS: dict[str, str] = dict(taxonomy.INBOX_KINDS)
_STAGE_LABELS: dict[str, str] = dict(UNIT_STAGES)
_AI_TALLIES: tuple[tuple[str, str], ...] = (("verify-code", "Code"), ("verify-behavior", "Behavior"))


def _tally(states: Sequence[Any], done: str) -> Optional[str]:
    """``n/m``: ``n`` of the ``m`` served rows in state ``done``; ``None`` without rows."""
    return f"{sum(1 for s in states if s == done)}/{len(states)}" if states else None


def _last_round(unit: Mapping[str, Any], phase: str) -> list[Mapping[str, Any]]:
    """The served cards of one phase in the unit's latest round."""
    rounds = unit["rounds"]
    return [c for c in rounds[-1]["cards"] if c["phase"] == phase] if rounds else []


def _stage_tally(unit: Mapping[str, Any]) -> list[str]:
    """The tally parts of the featured stage: the Build card's ``model_short``, ``Harness n/m`` (passed harness
    checks), ``Code n/m · Behavior n/m`` (finished lanes of the latest round) or ``CI n/m`` (passed CI checks)."""
    stage = unit["featured_stage"]
    if stage == "build":
        builds = _last_round(unit, "build")
        return [builds[-1]["model_short"]] if builds and builds[-1]["model_short"] else []
    if stage == "ai_verification":
        return [f"{word} {t}" for phase, word in _AI_TALLIES
                if (t := _tally([c["status"] for c in _last_round(unit, phase)], "done"))]
    group, word = ("harness", "Harness") if stage == "mechanical_verification" else ("ci", "CI")
    tally = _tally([c["state"] for c in unit["checks"] if c["group"] == group], "pass")
    return [f"{word} {tally}"] if tally else []


def _need_label(unit: Mapping[str, Any], item: Mapping[str, Any]) -> str:
    """The inbox-kind label of a needs-you item; a land item names its Change number (``Land #352``) and a publish item
    says why it asks (its ``reason``)."""
    change, kind = unit["change"], item["kind"]
    if kind == "publish_change" and item.get("reason"):
        return str(item["reason"])
    if kind == "land_change" and change is not None and type(change["change_id"]) is int:
        return f"Land #{change['change_id']}"
    return _KIND_LABELS.get(kind, unit["badge"])


def status_line(unit: Mapping[str, Any], item: Optional[Mapping[str, Any]] = None) -> str:
    """The served phase sentence of a unit detail (non-blank, at most `STATUS_LINE_MAX` chars), first match: its
    needs-you inbox ``item`` -> the kind label; any other ``item`` -> its ``lane_reason``, else ``context``;
    ``gate_wait`` -> ``Waiting on CI · CI n/m``; ``running`` -> ``<featured stage label> · <tally>`` (`_stage_tally`);
    ``queued`` / ``merged``; a Publish on hold -> its line; else the unit ``badge``."""
    state = unit["state"]
    if item is not None:
        line = _need_label(unit, item) if item["needs_you"] else \
            item.get("lane_reason") or item["context"] or _KIND_LABELS[item["kind"]]
    elif state == "gate_wait":
        line = " · ".join(["Waiting on CI", *_stage_tally({**unit, "featured_stage": "merge_gate"})])
    elif state == "running":
        line = retry_limit.LIVE_LINES.get(unit["badge"]) or " · ".join([_STAGE_LABELS[unit["featured_stage"]],
                                                                        *_stage_tally(unit)])
    else:
        line = {"queued": "Queued", "merged": "Merged", "human": PUBLISH_HOLD_LINES.get((unit["badge"], unit.get("tone")))}.get(state) or unit["badge"]
    return served_text(line, STATUS_LINE_MAX) or served_text(unit["badge"], STATUS_LINE_MAX) or state


def unit_need(item: Optional[Mapping[str, Any]]) -> Optional[dict[str, str]]:
    """``{item_id, kind}`` of a needs-you inbox item, else ``None``."""
    return {"item_id": item["id"], "kind": item["kind"]} if item is not None and item["needs_you"] else None
