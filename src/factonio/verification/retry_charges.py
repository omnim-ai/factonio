"""Immutable Build charges, plus one Retry for each delivered specialist replacement."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.vocabulary import VERIFY_PHASES
from ..ledger import Event
from ..ledger.builds import UnitBuilds, builds, review_inputs
from .review_record import Round, check_inputs, replacements, reviews
from .panel import (BuildCharge, check_unit_retry_budget)
from .rounds import RERUN_CHARGE, ReplacedReviewer

Row = Mapping[str, Any]


class RetryRecords(NamedTuple):
    merge_only: Collection[str] = frozenset()
    reruns: Optional[Sequence[Row]] = ()
    replaced: Sequence[ReplacedReviewer] = ()
    complete: bool = True
    histories: Mapping[str, Mapping[str | None, UnitBuilds]] | None = None

    rounds: Mapping[str, dict[str | None, tuple[Round, ...]]] | None = None

    handoffs: Mapping[str, Sequence[Any]] | None = None
    deciding: str | None = None

    @classmethod
    def from_events(cls, events: Mapping[str, list[Event]], deciding: str | None = None) -> RetryRecords:
        """An unconfirmed start is left out, except for the Workstream that the caller is ``deciding`` about: it stops that decision."""
        histories = {name: builds(rows) for name, rows in events.items()}
        checks = {name: reviews(rows, whole=name == deciding) for name, rows in events.items()}
        merge_only = frozenset(a.card_id for groups in histories.values() for group in groups.values()
                               for a in group.attempts if a.start.data["kind"] == "merge_only")
        reruns = sorted((r for name, rows in events.items() for r in replacements(rows, whole=name == deciding)), key=lambda r: r["seq"])
        return cls(merge_only, reruns=reruns, histories=histories, rounds=checks, handoffs=events, deciding=deciding)

    def inputs(self, stream: str, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        from ..ledger.observations import assessment_inputs
        groups = dict(self.units(stream))
        assigned = assessment_inputs((self.handoffs or {}).get(stream, ()), tasks, whole=stream == self.deciding)
        return check_inputs((self.rounds or {}).get(stream, {}), groups, review_inputs(groups, assigned))

    def units(self, stream: str) -> Mapping[str | None, UnitBuilds]:
        return (self.histories or {}).get(stream, {})


NO_RECORDS = RetryRecords()
UNKNOWN_RETRIES = "the Retries this Unit used cannot be read"
_UNKNOWN: Any = object()


def _unit_of(record: Row) -> Any:
    ev = record.get("evidence")
    round_ = ev.get("round") if isinstance(ev, Mapping) else None
    unit = round_.get("unit", _UNKNOWN) if isinstance(round_, Mapping) else _UNKNOWN
    return unit if unit is None or isinstance(unit, str) else _UNKNOWN


def _charges(record: Row, workstream: str, unit: Optional[str]) -> bool:
    """An unreadable scope never frees capacity."""
    return record.get("workstream") == workstream and _unit_of(record) in (unit, _UNKNOWN)


def unit_reruns(records: RetryRecords, workstream: str, unit: Optional[str]) -> Optional[list[Row]]:
    return None if records.reruns is None else [r for r in records.reruns if _charges(r, workstream, unit)]


def _epoch_of(record: Row) -> Any:
    ev = record.get("evidence")
    epoch = ev.get("budget_epoch", _UNKNOWN) if isinstance(ev, Mapping) else _UNKNOWN
    return epoch if epoch is None or isinstance(epoch, str) else _UNKNOWN


def epoch_charges(records: RetryRecords, workstream: str, unit: Optional[str], decision_id: Optional[str]) -> Optional[int]:
    rows = unit_reruns(records, workstream, unit)
    return None if rows is None else RERUN_CHARGE * sum(_epoch_of(r) in (decision_id, _UNKNOWN) for r in rows)


def admission_charge(cards: Sequence[Row], runs: Mapping[Any, Any], records: RetryRecords,
                     unit: Optional[str], previous: Optional[Row], now: int, selected: bool) -> BuildCharge:
    """The only read of reviews for a new charge. Earlier charges are never recalculated."""
    if previous is None:
        return BuildCharge("first_build")
    if selected:
        return BuildCharge("selected_findings")
    reviewed = [c for c in cards if "check_report" in c and c["unit"] == unit and c["build_card_id"] == previous["id"]]
    builtin = [c for c in reviewed if c["phase"] in VERIFY_PHASES]
    required = [c for c in reviewed if c.get("role") == "required"]
    rejects = tuple(sorted(c["id"] for c in (*builtin, *required) if c["verdict"] == "reject"))
    if rejects:
        return BuildCharge("rejected", rejects)
    latest = [c for c in builtin if c["newest"]]
    unresolved = tuple(sorted(c["id"] for c in required if c["newest"] and c["verdict"] != "pass"))
    if unresolved:
        return BuildCharge("no_pass", unresolved)
    if latest and all(c["passed"] for c in latest):
        return BuildCharge("round_passed", tuple(sorted(c["id"] for c in latest)))
    return BuildCharge("no_pass", tuple(sorted(c["id"] for c in latest if c["verdict"] != "pass")))


def unit_retries(tasks: Sequence[Row], runs: Mapping[Any, Any], records: RetryRecords, *, max_retries: Optional[int] = None,
                 implicit_unit: bool = False, workstream: str | None = None) -> dict[str, Any]:
    """The public budget view. Cards scope a page and supply raw run counts, never charges."""
    streams = {workstream} if workstream else {str(c.get("workstream") or "") for c in tasks}
    by_card = {str(c["id"]): 0 for c in tasks if str(c.get("status")).lower() != "cancelled" or runs.get(c["id"])}
    by_unit: dict[Any, Any] = {}
    limit = max_retries if type(max_retries) is int and max_retries > 0 else None
    streams = {stream for stream in streams if records.units(stream) or any(r.get("workstream") == stream for r in records.reruns or ())}
    for stream in streams:
        groups = records.units(stream)
        units = set(groups) | {_unit_of(r) for r in records.reruns or () if r.get("workstream") == stream} - {_UNKNOWN}
        for unit in sorted(units, key=str):
            if unit is None and implicit_unit is not True:
                continue
            history = groups.get(unit, UnitBuilds())
            ordinary = history.ordinary
            reruns = unit_reruns(records, stream, unit)
            if not ordinary and not reruns:
                continue
            ids = [a.card_id for a in ordinary]
            for a in ordinary:
                by_card[a.card_id] = a.start.data["charge"]
            for r in reruns or ():
                if r.get("card_id"):
                    by_card[str(r["card_id"])] = RERUN_CHARGE
            spent = None if reruns is None else RERUN_CHARGE * len(reruns)
            left = history.left(limit, spent)
            by_unit[unit if len(streams) == 1 else (stream, unit)] = {
                "workstream": stream, "unit": unit, "card_ids": ids, "card_count": len(ids),
                "run_count": sum(len(runs.get(i) or ()) for i in ids), "executions": int(bool(ids)) + history.used,
                "retries": history.used + (spent or 0), "max_retries": limit, "retries_remaining": left,
                "budget_exhausted": None if left is None else left == 0}
    entries = list(by_unit.values())
    return {"by_unit": by_unit, "by_card": by_card, "max_retries": limit, "units_total": len(entries),
            "units_with_retries": sum(e["retries"] > 0 for e in entries), "total_retries": sum(e["retries"] for e in entries),
            "total_executions": sum(e["executions"] for e in entries)}


class ChargeRow(NamedTuple):
    reason: str
    retries: int
    card_id: Optional[str] = None
    decision_id: Any = None
    run_count: Optional[int] = None
    check_ids: tuple[str, ...] = ()


def charge_rows(entries: Mapping[Any, Row], runs: Mapping[Any, Any], records: RetryRecords) -> dict[Any, list[ChargeRow]]:
    out: dict[Any, list[ChargeRow]] = {}
    for unit, entry in entries.items():
        rows = out[unit] = []
        stream = entry["workstream"]
        for a in records.units(stream).get(unit, UnitBuilds()).attempts:
            d = a.start.data
            rows.append(ChargeRow(d["reason"], d["charge"], a.card_id, None, len(runs.get(a.card_id) or ()), tuple(d.get("check_ids", ()))))
        for r in unit_reruns(records, stream, unit) or ():
            reason = "rerun_scope_unknown" if _unit_of(r) is _UNKNOWN else "specialist_rerun"
            rows.append(ChargeRow(reason, RERUN_CHARGE, decision_id=r.get("id")))
    return out


def build_budget(entry: Optional[Row], max_retries: Optional[int]) -> tuple[bool, str]:
    if entry is None or not entry["card_count"]:
        return True, ""
    allowed, reason = check_unit_retry_budget({"executions": entry["retries"] + 1}, max_retries)
    if allowed and entry["retries_remaining"] is None:
        return False, UNKNOWN_RETRIES
    return allowed, reason


def fresh_used(mine: Sequence[Row], reruns: int) -> int:
    """The first Build the owner granted starts the new allowance; later repairs spend it."""
    return reruns + sum(b["charge"] for b in mine[1:])


def fresh_budget(mine: Sequence[Row], runs: Any, max_retries: Optional[int], reruns: int) -> tuple[bool, str]:
    if type(max_retries) is not int or max_retries <= 0:
        return False, f"max_retries {max_retries!r} is not a positive integer"
    return check_unit_retry_budget({"executions": int(bool(mine)) + fresh_used(mine, reruns)}, max_retries)
