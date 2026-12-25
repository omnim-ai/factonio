"""The Unit Retries that Builds and specialist reruns spend from one limit (Pure Core, zero I/O).

`panel.summarize_unit_retries` counts the Builds. Every admitted ``rerun_specialist`` row is one more Retry of its Unit,
whatever became of its Card; it is never a Build, an execution or a round.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from .merge_only import repair_cards
from .panel import check_unit_retry_budget, summarize_unit_retries
from .panel_parts.refs import retry_entry
from .rounds import RERUN_CHARGE

Row = Mapping[str, Any]


class RetryRecords(NamedTuple):
    """What the Decision Trail says about the Retries of the Units a caller counts: the Cards of ``merge_only`` Builds
    (no Retry) and every ``rerun_specialist`` row (one each; ``None``: unreadable, so what is left is unknown)."""

    merge_only: Collection[str] = frozenset()
    reruns: Optional[Sequence[Row]] = ()


NO_RECORDS = RetryRecords()
UNKNOWN_RETRIES = "the Retries this Unit used cannot be read"
_UNKNOWN: Any = object()


def _round_of(record: Row) -> Mapping[str, Any]:
    ev = record.get("evidence")
    round_ = ev.get("round") if isinstance(ev, Mapping) else None
    return round_ if isinstance(round_, Mapping) else {}


def _unit_of(record: Row) -> Any:
    unit = _round_of(record).get("unit", _UNKNOWN)
    return unit if unit is None or isinstance(unit, str) else _UNKNOWN


def _charges(record: Row, workstream: str, unit: Optional[str]) -> bool:
    """A row that names no readable Unit counts against every Unit of its Workstream: it never frees capacity."""
    return str(record.get("workstream") or "") == workstream and _unit_of(record) in (unit, _UNKNOWN)


def epoch_charges(records: RetryRecords, workstream: str, unit: Optional[str],
                  decision_id: Optional[str]) -> Optional[int]:
    """The Retries reruns of the Unit spent from the fresh limit of the owner decision ``decision_id`` (``None``: from the
    first limit); ``None`` when the reruns are unreadable, which is never zero."""
    if records.reruns is None:
        return None
    return RERUN_CHARGE * sum(1 for r in records.reruns if _charges(r, workstream, unit)
                              and (not isinstance(r.get("evidence"), Mapping) or r["evidence"].get("budget_epoch") == decision_id))


def _recounted(entry: Row, retries: int, known: bool) -> dict[str, Any]:
    limit = entry["max_retries"] if known else None
    return {**entry, "retries": retries, "retries_remaining": None if limit is None else max(0, limit - retries),
            "budget_exhausted": None if limit is None else retries >= limit}


def unit_retries(tasks: Sequence[Row], runs: Any, records: RetryRecords, *, max_retries: Optional[int] = None,
                 implicit_unit: bool = False) -> dict[str, Any]:
    """`panel.summarize_unit_retries` without the merge-only Builds, plus one Retry per admitted specialist rerun on its
    Unit's entry and (when it is among ``tasks``) its Card. ``executions``, ``card_ids`` and ``run_count`` stay the
    Builds' own. A Unit with reruns and no Build gets an entry when ``tasks`` are one Workstream's."""
    cards = repair_cards(tasks, records.merge_only)
    out = summarize_unit_retries(cards, runs, max_retries=max_retries, implicit_unit=implicit_unit)
    names = {str(t.get("workstream") or "") for t in cards}
    mine = [r for r in records.reruns or () if str(r.get("workstream") or "") in names]
    if records.reruns is not None and not mine:
        return out
    by_unit, by_card = dict(out["by_unit"]), dict(out["by_card"])
    if len(names) == 1:
        workstream = next(iter(names))
        for unit in {_unit_of(r) for r in mine} - {_UNKNOWN} - {e["unit"] for e in by_unit.values()}:
            if unit is not None or implicit_unit:
                by_unit[unit] = {**retry_entry(workstream, unit, [], {}, out["max_retries"], 0), "executions": 0}
    for key, entry in by_unit.items():
        spent = RERUN_CHARGE * sum(1 for r in mine if _charges(r, entry["workstream"], entry["unit"]))
        by_unit[key] = _recounted(entry, entry["retries"] + spent, records.reruns is not None)
    by_card.update({str(r["card_id"]): RERUN_CHARGE for r in mine if str(r.get("card_id")) in by_card})
    entries = list(by_unit.values())
    return {**out, "by_unit": by_unit, "by_card": by_card, "units_total": len(entries),
            "units_with_retries": sum(1 for e in entries if e["retries"] > 0),
            "total_retries": sum(e["retries"] for e in entries)}


def build_budget(entry: Optional[Row], max_retries: Optional[int]) -> tuple[bool, str]:
    """`panel.check_unit_retry_budget` of an `unit_retries` ``entry``: the Unit's first Build is free, and every Retry
    already used, whatever spent it, counts against the next one."""
    if entry is None or not entry["card_count"]:
        return True, ""
    allowed, reason = check_unit_retry_budget({**entry, "executions": entry["retries"] + 1}, max_retries)
    if allowed and entry["retries_remaining"] is None:
        return False, UNKNOWN_RETRIES
    return allowed, reason


def fresh_budget(stamped: Sequence[Row], runs: Any, max_retries: Optional[int], reruns: int) -> tuple[bool, str]:
    """`panel.check_unit_retry_budget` over only the Builds ``stamped`` with one owner decision, plus the ``reruns``
    charged to it (`epoch_charges`): dispatcher re-runs spend it, proven interruptions do not."""
    if type(max_retries) is not int or max_retries <= 0:
        return False, f"max_retries {max_retries!r} is not a positive integer"
    entries = summarize_unit_retries(stamped, runs, max_retries=max_retries, implicit_unit=True)["by_unit"]
    entry = next(iter(entries.values()), None)
    return check_unit_retry_budget(entry and {**entry, "executions": entry["executions"] + reruns}, max_retries)
