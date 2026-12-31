"""Pure Core: the one Workstream closure rule (served status, spawn guard) and manual Done over it."""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Optional, Sequence

from ..foundation.vocabulary import INACTIVE_CARD_STATUSES
from ..verification.panel import classify_phase_from_card, evaluate_workstream_closure, extract_pr_ref, parse_json_dict, parse_unit_slug
from ..verification.pause import PAUSE_BLOCK_PREFIX
from ..verification.retry_assessment import stamped_delivery_work

BETWEEN_UNITS = "between_units"
# Change states that settle a started unit for manual Done (`ports.CHANGE_STATES` minus ``open``).
SETTLED_CHANGE_STATES: tuple[str, ...] = ("merged", "closed")

# The completion fields that together record a Build an earlier Change already covered (`_records_duplicate`).
_DUPLICATE_KEYS = frozenset({"duplicate_of", "fix_commit", "verified_at", "changed_files", "pr_opened"})
# Completion fields naming a Change or branch of the Card's own: any of them, whatever its value, contradicts that.
_OWN_TARGET_KEYS = frozenset({"pr", "pr_number", "pr_url", "published_pr", "pr_title", "pr_body", "mr_number", "mr_url",
                              "change_id", "branch", "base_branch", "head_sha"})
_HANDOFF_OUTCOMES = frozenset({"completed", "review_requested"})
_REVISION = r"(?:[0-9a-fA-F]{7,40}|[0-9a-fA-F]{64})"  # recorded revisions may be abbreviated
_REVISION_RE = re.compile(_REVISION)
_VERIFIED_AT_RE = re.compile(rf"[!-~]+ {_REVISION}")  # `<ref> <revision>`


def planned_unit_count(planned_units: Any, quick: Any) -> Optional[int]:
    """The known planned unit count: ``1`` for a quick (Define-less) workstream, else a positive int, else ``None``."""
    if quick is True:
        return 1
    return planned_units if type(planned_units) is int and planned_units > 0 else None


def _finite(value: Any) -> Optional[float]:
    return float(value) if type(value) in (int, float) and math.isfinite(value) else None


def _reopened(cards: Sequence[Mapping[str, Any]], marks: Mapping[str, Any], done_at: float) -> bool:
    """Does a card the Done row did not observe exist? With the row's recorded ``card_ids`` (every card id seen when
    Done was accepted): any card outside that set. A legacy row without them: a card created strictly after
    ``done_at``. A malformed record or a card with no readable id / creation time reopens (fail closed)."""
    seen = marks.get("card_ids")
    if seen is not None:
        if not isinstance(seen, (list, tuple)) or not all(isinstance(i, str) for i in seen):
            return True
        known = set(seen)
        return any(not isinstance(c.get("id"), str) or c["id"] not in known for c in cards)
    return any((created := _finite(c.get("created_at"))) is None or created > done_at for c in cards)


def done_row_current(cards: Sequence[Mapping[str, Any]], marks: Mapping[str, Any]) -> bool:
    """Is the newest Done event of ``marks`` still in force for ``cards`` (none new since, `_reopened`)?"""
    done_at = _finite(marks.get("marked_done_at"))
    return done_at is not None and not _reopened(cards, marks, done_at)


def done_in_force(inputs: Mapping[str, Any]) -> Optional[str]:
    """The id of the Done event in force (`done_row_current`) for the `workstream_closure` ``inputs``."""
    marks = inputs.get("marks") or {}
    return marks.get("marked_done_id") if done_row_current(_rows(inputs.get("cards")), marks) else None


def _rows(cards: Any) -> list[Mapping[str, Any]]:
    return [c for c in cards or () if isinstance(c, Mapping)]


def workstream_closure(
    mode: Optional[str],
    cards: Any,
    merged_prs: Any,
    *,
    planned_units: Any = None,
    required_units: tuple[str, ...] = (),
    marks: Optional[Mapping[str, Any]] = None,
    report_exists: bool = False,
) -> dict[str, Any]:
    """``{closed, reason, waiting_reason, units_total, merged_units, active_cards}``: the single closure decision.

    ``marks`` are the trail facts of `trail.workstream_closure_marks_from_trail` (``quick``: the start row skipped
    Define; ``marked_done_at``: the newest Done event, epoch seconds; ``card_ids``: the card ids it
    observed, ``None`` on a legacy row). ``investigate`` is unchanged
    (`evaluate_workstream_closure`). Delivery closes with ``planned_units_merged`` when the planned count is known (a
    quick workstream, mode ``quick`` or ``marks.quick``, counts 1), all required Units exist, every unit is
    merged and no card is active; else with ``marked_done`` when a Done row exists, no card is active and none is new
    since (`_reopened`). Not closed with every unit merged and no active card: ``waiting_reason`` ``between_units``.
    Malformed input stays open."""
    base = evaluate_workstream_closure(mode, cards, merged_prs, report_exists=report_exists)
    out = {**base, "waiting_reason": None}
    if mode == "investigate":
        return out
    marks = marks if isinstance(marks, Mapping) else {}
    all_merged = base["closed"] is True
    planned = planned_unit_count(planned_units, mode == "quick" or marks.get("quick") is True)
    rows = [c for c in (cards if isinstance(cards, (list, tuple)) else []) if isinstance(c, Mapping)]
    if all_merged and planned is not None and base["units_total"] >= planned:
        # Every started Unit landed. Extra Changes cannot stand in for an unstarted Unit.
        missing = set(required_units)
        for card in rows:
            if not missing:
                break
            if card.get("status") == "done" and classify_phase_from_card(card) == "build":
                unit = card["unit"] if "unit" in card else parse_unit_slug(card.get("body"))
                if isinstance(unit, str):
                    missing.discard(unit)
        if not missing:
            return {**out, "closed": True, "reason": "planned_units_merged"}
    if base["active_cards"] == 0 and done_row_current(rows, marks):
        return {**out, "closed": True, "reason": "marked_done"}
    return {**out, "closed": False, "reason": None, "waiting_reason": BETWEEN_UNITS if all_merged else None}


def _records_duplicate(meta: Mapping[str, Any]) -> bool:
    """Does one run's ``meta`` hold the complete, well-typed duplicate record and no target of its own?"""
    prior, fix, verified = (meta.get(k) for k in ("duplicate_of", "fix_commit", "verified_at"))
    return (meta.get("pr_opened") is False and meta.get("changed_files") == [] and not _OWN_TARGET_KEYS & meta.keys()
            and isinstance(prior, str) and extract_pr_ref({}, [{"metadata": {"published_pr": prior}}]) is not None
            and isinstance(fix, str) and _REVISION_RE.fullmatch(fix) is not None
            and isinstance(verified, str) and _VERIFIED_AT_RE.fullmatch(verified) is not None)


def _is_duplicate_side_card(row: Mapping[str, Any]) -> bool:
    """A done, unstamped Card whose last run completed with `_records_duplicate`, every run ended and no
    earlier run handed off (a pause block included) or recorded anything about a Change."""
    runs = row.get("runs") or ()
    if row.get("status") != "done" or not runs:
        return False
    if stamped_delivery_work(row.get("body")) or any(r.get("ended_at") is None for r in runs):
        return False
    *earlier, last = runs
    if any(r.get("outcome") in _HANDOFF_OUTCOMES or str(r.get("summary") or "").strip().startswith(PAUSE_BLOCK_PREFIX)
           or (_DUPLICATE_KEYS | _OWN_TARGET_KEYS) & parse_json_dict(r.get("metadata")).keys() for r in earlier):
        return False
    return last.get("outcome") == "completed" and _records_duplicate(parse_json_dict(last.get("metadata")))


def duplicate_side_units(units: Sequence[Mapping[str, Any]], rows: Sequence[Mapping[str, Any]]) -> set[str]:
    """Keys of the `workstream_projection` ``units`` that owe manual Done no Change: a lone Card's ``card:<id>``
    fallback Unit (so a Card with no target) whose snapshot row (with its ``runs``, oldest first) is a recorded
    duplicate. The record names prior work only: it settles no other Unit and is never a merge."""
    proven = {f"card:{r.get('id')}" for r in rows if _is_duplicate_side_card(r)}
    return {u["key"] for u in units if len(u["cards"]) == 1 and u["key"] in proven
            and u["key"] == f"card:{u['cards'][0].get('id')}"}


def manual_done_refusal(cards: Sequence[Mapping[str, Any]], units: Sequence[Mapping[str, Any]]
                        ) -> Optional[dict[str, Any]]:
    """``None`` when manual Done is allowed, else ``{error, live_card_ids, open_unit_keys}``.

    ``cards``: every workstream card (``id``, ``status``); live = not ``done`` / ``archived`` / ``cancelled``.
    ``units``: the started units (``key``, Change ``state``); open = a state outside `SETTLED_CHANGE_STATES`
    (open, unknown or never published)."""
    live = sorted(str(c.get("id")) for c in cards if c.get("status") not in INACTIVE_CARD_STATUSES)
    open_keys = [str(u.get("key")) for u in units if u.get("state") not in SETTLED_CHANGE_STATES]
    if not live and not open_keys:
        return None
    parts = ([f"live card(s) {', '.join(live)}"] if live else []) + (
        [f"unit(s) {', '.join(open_keys)} with a Change neither merged nor closed"] if open_keys else [])
    return {"error": f"Refusing to mark the workstream Done: {'; '.join(parts)}",
            "live_card_ids": live, "open_unit_keys": open_keys}


# Why the closure rule keeps an eligible workstream open even with a Done row, by mode (``None``: any other mode).
NOT_CLOSABLE: dict[Optional[str], str] = {
    "investigate": "an investigation closes only when its Define card is done and its report exists, not by Done",
    None: "the closure rule keeps it open even with a Done row",
}


def manual_done_decision(inputs: Mapping[str, Any], units: Sequence[Mapping[str, Any]], now: float
                         ) -> dict[str, Any]:
    """Manual Done over ONE snapshot: ``{action, decision_id, card_ids, error, live_card_ids, open_unit_keys}``.

    ``inputs``: the exact `workstream_closure` keyword inputs the served status was decided on; ``units``: its started
    units (`manual_done_refusal`). ``refuse`` a live card or open unit, else ``already_done`` when the rule already
    closes (``decision_id``: the Done row in force, else ``None``), else ``write`` when the same rule closes with a
    Done row observing ``card_ids`` (every snapshot card) at ``now``, else ``refuse`` with the rule's reason."""
    out: dict[str, Any] = {"action": "refuse", "decision_id": None, "card_ids": [], "error": None,
                           "live_card_ids": [], "open_unit_keys": []}
    cards = _rows(inputs.get("cards"))
    refusal = manual_done_refusal(cards, units)
    if refusal is not None:
        return {**out, **refusal}
    marks = inputs.get("marks") or {}
    if workstream_closure(**inputs)["closed"] is True:
        return {**out, "action": "already_done", "decision_id": done_in_force(inputs)}
    card_ids = sorted(c["id"] for c in cards if isinstance(c.get("id"), str))
    candidate = {**marks, "marked_done_at": now, "marked_done_id": None, "card_ids": card_ids}
    if workstream_closure(**{**inputs, "marks": candidate})["closed"] is True:
        return {**out, "action": "write", "card_ids": card_ids}
    reason = NOT_CLOSABLE.get(inputs.get("mode")) or NOT_CLOSABLE[None]
    return {**out, "error": f"Refusing to mark the workstream Done: {reason}"}
