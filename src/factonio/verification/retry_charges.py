"""Immutable Build charges, plus one Retry for each specialist rerun (still a Trail fact)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.vocabulary import SPECIALIST_PHASE
from ..ledger.builds import UnitBuilds, review_inputs
from .review_record import Round, check_inputs
from .panel import (BuildCharge, specialist_rejection, check_unit_retry_budget, classify_phase_from_card,
                    parse_json_dict, parse_unit_slug)
from .panel_parts.stamps import REPO_LINE_RE, card_header_block
from .rounds import RERUN_CHARGE, ReplacedReviewer, card_age_key

Row = Mapping[str, Any]


class RetryRecords(NamedTuple):
    merge_only: Collection[str] = frozenset()
    reruns: Optional[Sequence[Row]] = ()
    replaced: Sequence[ReplacedReviewer] = ()
    complete: bool = True
    histories: Mapping[str, Mapping[str | None, UnitBuilds]] | None = None

    rounds: Mapping[str, dict[str | None, tuple[Round, ...]]] | None = None

    def inputs(self, stream: str, tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        groups = dict(self.units(stream))
        return check_inputs((self.rounds or {}).get(stream, {}), groups, review_inputs(groups, tasks))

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


def _had_passed(reviewer: ReplacedReviewer, card: Row, runs: Mapping[Any, Any], cutoff: int) -> bool:
    begun = [r for r in runs.get(card["id"]) or () if not (type(r.get("started_at")) in (int, float) and r["started_at"] > cutoff)]
    if not begun or begun[-1].get("outcome") != "completed" or type(begun[-1].get("ended_at")) not in (int, float) \
            or begun[-1]["ended_at"] > cutoff:
        return False
    meta = parse_json_dict(begun[-1].get("metadata"))
    reason, findings = meta.get("reason"), meta.get("findings")
    return meta.get("verdict") == "pass" and meta.get("reviewer_id") == reviewer.reviewer_id \
        and str(meta.get("head_sha")).lower() == reviewer.head_sha \
        and isinstance(reason, str) and bool(reason.strip()) \
        and isinstance(findings, list) and all(isinstance(f, str) for f in findings)


def admission_charge(cards: Sequence[Row], runs: Mapping[Any, Any], records: RetryRecords,
                     unit: Optional[str], previous: Optional[Row], now: int, selected: bool) -> BuildCharge:
    """The only read of reviews for a new charge. Earlier charges are never recalculated."""
    if previous is None:
        return BuildCharge("first_build")
    if selected:
        return BuildCharge("selected_findings")
    specialist = _specialist_charge(cards, runs, records, unit, previous, now)
    if specialist is not None:
        return specialist
    builtin = [c for c in cards if "check_report" in c and c["unit"] == unit and c["build_card_id"] == previous["id"]]
    rejects = tuple(sorted(c["id"] for c in builtin if c["verdict"] == "reject"))
    if rejects:
        return BuildCharge("rejected", rejects)
    latest = [c for c in builtin if c["newest"]]
    if latest and all(c["passed"] for c in latest):
        return BuildCharge("round_passed", tuple(sorted(c["id"] for c in latest)))
    return BuildCharge("no_pass", tuple(sorted(c["id"] for c in latest if c["verdict"] != "pass")))


def _specialist_charge(cards: Sequence[Row], runs: Mapping[Any, Any], records: RetryRecords,
                       unit: Optional[str], previous: Row, now: int) -> BuildCharge | None:
    checks = [c for c in cards if card_age_key(c) > card_age_key(previous)
              and classify_phase_from_card(c) == SPECIALIST_PHASE
              and (c["unit"] if "unit" in c else parse_unit_slug(c.get("body"))) == unit
              and not (c.get("status") == "cancelled" and not runs.get(c["id"]))]
    seen = {str(c["id"]): c for c in checks if classify_phase_from_card(c) == SPECIALIST_PHASE}
    answered: set[str] = set()
    for reviewer in records.replaced:
        last = seen.get(reviewer.card_ids[-1])
        if not last or not _had_passed(reviewer, last, runs, now):
            continue
        named = REPO_LINE_RE.findall(card_header_block(last.get("body")))
        if len(named) == 1 and named[0].lower() == reviewer.repo:
            answered.update(reviewer.card_ids[:-1])
    return specialist_rejection([c for c in seen.values() if c["id"] not in answered], runs)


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
