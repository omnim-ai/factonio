"""The Unit Retries that Builds and specialist reruns spend from one limit (Pure Core, zero I/O).

`panel.summarize_unit_retries` counts the Builds. Every admitted ``rerun_specialist`` row is one more Retry of its Unit,
whatever became of its Card; it is never a Build, an execution or a round. The Builds are counted on each reviewer's
controlling attempt (`_answered`): a rejection whose replacement had passed when the next Build was created earns no charge.
The Build Card records that decision when it is created (`answered_stamp_line`), so nothing later changes its charge.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Literal, NamedTuple, Optional

from ..foundation.vocabulary import SPECIALIST_PHASE
from .merge_only import repair_cards
from .panel import (
    BuildCharge, check_unit_retry_budget, classify_phase_from_card, parse_json_dict, parse_unit_slug, summarize_unit_retries,
)
from .panel_parts.refs import counted_cards, retry_entry, task_run_count
from .panel_parts.stamps import REPO_LINE_RE, card_header_block
from .rounds import RERUN_CHARGE, ReplacedReviewer

Row = Mapping[str, Any]


class RetryRecords(NamedTuple):
    """What the Decision Trail says about the Retries of the Units a caller counts: the Cards of ``merge_only`` Builds
    (no Retry), every ``rerun_specialist`` row (one each; ``None``: unreadable, so what is left is unknown) and the
    reviewers those rows ``replaced`` (`rounds.replaced_reviewers`). Not ``complete``: a store read failed, so a later read
    of the same rows may free a Build these charge."""

    merge_only: Collection[str] = frozenset()
    reruns: Optional[Sequence[Row]] = ()
    replaced: Sequence[ReplacedReviewer] = ()
    complete: bool = True


NO_RECORDS = RetryRecords()
UNKNOWN_RETRIES = "the Retries this Unit used cannot be read"
_UNKNOWN: Any = object()
_ANSWERED_LABEL = "- Answered rejections:"
_ANSWERED_RE = re.compile(rf"{_ANSWERED_LABEL} (?:none|(`[A-Za-z0-9_]+`(?: `[A-Za-z0-9_]+`)*))")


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


def unit_reruns(records: RetryRecords, workstream: str, unit: Optional[str]) -> Optional[list[Row]]:
    """The ``rerun_specialist`` rows charged to ``unit``, one Retry each, in append order; ``None``: unreadable."""
    return None if records.reruns is None else [r for r in records.reruns if _charges(r, workstream, unit)]


def _epoch_of(record: Row) -> Any:
    ev = record.get("evidence")
    epoch = ev.get("budget_epoch", _UNKNOWN) if isinstance(ev, Mapping) else _UNKNOWN
    return epoch if epoch is None or isinstance(epoch, str) else _UNKNOWN


def epoch_charges(records: RetryRecords, workstream: str, unit: Optional[str],
                  decision_id: Optional[str]) -> Optional[int]:
    """The Retries reruns of the Unit spent from the fresh limit of the owner decision ``decision_id`` (``None``: from the
    first limit); ``None`` when the reruns are unreadable, which is never zero. A row that names no readable epoch counts
    in every one."""
    if records.reruns is None:
        return None
    return RERUN_CHARGE * sum(1 for r in records.reruns if _charges(r, workstream, unit)
                              and _epoch_of(r) in (decision_id, _UNKNOWN))


def _recounted(entry: Row, retries: int, known: bool) -> dict[str, Any]:
    limit = entry["max_retries"] if known else None
    return {**entry, "retries": retries, "retries_remaining": None if limit is None else max(0, limit - retries),
            "budget_exhausted": None if limit is None else retries >= limit}


def _is_time(value: Any) -> bool:
    return type(value) in (int, float)


def _had_passed(reviewer: ReplacedReviewer, card: Row, runs: Mapping[Any, Any], cutoff: Any) -> bool:
    """Whether ``card``, an attempt of ``reviewer``, was its valid pass when a Build was created at ``cutoff``. The newest
    run begun by then decides (a complete result, as `land_gate` reads one), so nothing the Card does later changes a charge."""
    begun = [r for r in runs.get(card["id"]) or () if not (_is_time(r.get("started_at")) and r["started_at"] > cutoff)]
    if not begun or begun[-1].get("outcome") != "completed" or not _is_time(begun[-1].get("ended_at")) \
            or begun[-1]["ended_at"] > cutoff:
        return False
    meta = parse_json_dict(begun[-1].get("metadata"))
    reason, findings = meta.get("reason"), meta.get("findings")
    return meta.get("verdict") == "pass" and meta.get("reviewer_id") == reviewer.reviewer_id \
        and str(meta.get("head_sha")).lower() == reviewer.head_sha \
        and isinstance(reason, str) and bool(reason.strip()) \
        and isinstance(findings, list) and all(isinstance(f, str) for f in findings)


def _controlled(reviewer: ReplacedReviewer, seen: Mapping[str, Row], board: Collection[str], runs: Mapping[Any, Any],
                cutoff: Any) -> Collection[str]:
    """The attempts of ``reviewer`` its valid pass had answered when a Build was created at ``cutoff``, from the Cards."""
    # An attempt made after this Build is not its concern. One whose Card is gone never passed, and it controlled
    # unless its row proves a later second (`orchestrator.specialist_rerun` never admits one in the Build's own).
    ids = [i for i, at in zip(reviewer.card_ids, reviewer.admitted_at, strict=True)
           if i in seen or i not in board and (at is None or at <= cutoff)]
    last = seen.get(ids[-1]) if ids else None
    passed = last is not None and _header_repo(last) == reviewer.repo and _had_passed(reviewer, last, runs, cutoff)
    return ids[:-1] if passed else ()


def _card_unit(card: Row) -> Optional[str]:
    unit: Optional[str] = card["unit"] if "unit" in card else parse_unit_slug(card.get("body"))
    return unit


def _answered(cards: Sequence[Row], runs: Mapping[Any, Any], replaced: Sequence[ReplacedReviewer]) -> dict[str, set[str]]:
    """Per Build that follows a ``replaced`` attempt, the specialist Cards whose rejection does not charge it: a rerun
    replaced each before that Build, and the attempt that controlled the review when it was created had passed. What the
    Build recorded then (`answered_stamp_line`) decides, whatever became of those Cards since; the Cards decide for one
    that recorded nothing. A replacement that is missing, late or anything but a pass answers nothing."""
    out: dict[str, set[str]] = {}
    board = {str(c["id"]) for c in cards}
    earlier = {i for reviewer in replaced for i in reviewer.card_ids[:-1]}
    since: dict[tuple[str, Any], dict[str, Row]] = {}  # per Unit: its specialist Cards since its newest Build
    for card in counted_cards(cards, runs) if replaced else ():
        phase, key = classify_phase_from_card(card), (str(card.get("workstream") or ""), _card_unit(card))
        if phase == SPECIALIST_PHASE:
            since.setdefault(key, {})[str(card["id"])] = card
        elif phase == "build":
            seen, cutoff = since.pop(key, {}), card.get("created_at")
            if not earlier & seen.keys():
                continue
            found = _recorded_answers(card.get("body"))
            if found is None:
                found = {i for r in replaced for i in _controlled(r, seen, board, runs, cutoff)} if _is_time(cutoff) else set()
            out[str(card["id"])] = found & earlier & seen.keys()
    return out


def _recorded_answers(body: Any) -> Optional[set[str]]:
    """The Cards of a Build Card's ``- Answered rejections:`` header stamp; ``None`` without one. A repeated or malformed
    stamp answers nothing."""
    lines = [line for line in card_header_block(body).splitlines() if line.startswith(_ANSWERED_LABEL)]
    if not lines:
        return None
    ids = _ANSWERED_RE.fullmatch(lines[0]) if len(lines) == 1 else None
    return set(ids[1].replace("`", "").split()) if ids and ids[1] else set()


def answered_stamp_line(cards: Sequence[Row], runs: Mapping[Any, Any], records: RetryRecords, workstream: str,
                        unit: Optional[str], now: int) -> str:
    """The header line that binds to a new Build of ``unit``, created with its Card, which rejections it answers for good
    (``none``: it is charged for them); ``""`` when no rerun replaced an attempt since the Unit's newest Build."""
    build = {"id": "", "phase": "build", "workstream": workstream, "unit": unit, "created_at": now}
    answered = _answered([*cards, build], runs, records.replaced).get("")
    return "" if answered is None else f"{_ANSWERED_LABEL} {' '.join(f'`{i}`' for i in sorted(answered)) or 'none'}\n"


def _header_repo(card: Row) -> Optional[str]:
    named = REPO_LINE_RE.findall(card_header_block(card.get("body")))
    return named[0].lower() if len(named) == 1 else None


class RetryFold(NamedTuple):
    """The one fold of a Unit's Builds and reruns: the `unit_retries` ``totals``, the decision behind each counted Build
    (by Card id) and the rerun rows charged to each Unit (by its ``by_unit`` key)."""

    totals: dict[str, Any]
    builds: Mapping[str, BuildCharge]
    reruns: Mapping[Any, Sequence[Row]]


def fold_retries(tasks: Sequence[Row], runs: Any, records: RetryRecords, *, max_retries: Optional[int] = None,
                 implicit_unit: bool = False) -> RetryFold:
    """`panel.summarize_unit_retries` without the merge-only Builds, plus one Retry per admitted specialist rerun on its
    Unit's entry and (when it is among ``tasks``) its Card. ``executions``, ``card_ids`` and ``run_count`` stay the
    Builds' own. A Unit with reruns and no Build gets an entry when ``tasks`` are one Workstream's."""
    cards = repair_cards(tasks, records.merge_only)
    if isinstance(runs, Mapping):  # an answered rejection reads as a run without a Verdict; the Card and its charge stay
        answered = _answered(cards, runs, records.replaced).values()
        runs = {**runs, **{cid: [{}] for ids in answered for cid in ids}}
    builds: dict[str, BuildCharge] = {}
    out = summarize_unit_retries(cards, runs, max_retries=max_retries, implicit_unit=implicit_unit, charges=builds)
    names = {str(t.get("workstream") or "") for t in cards}
    mine = [r for r in records.reruns or () if str(r.get("workstream") or "") in names]
    if records.reruns is not None and not mine:
        return RetryFold(out, builds, {})
    by_unit, by_card = dict(out["by_unit"]), dict(out["by_card"])
    if len(names) == 1:
        workstream = next(iter(names))
        for unit in sorted({_unit_of(r) for r in mine} - {_UNKNOWN} - {e["unit"] for e in by_unit.values()}, key=str):
            if unit is not None or implicit_unit:
                by_unit[unit] = {**retry_entry(workstream, unit, [], {}, out["max_retries"], 0), "executions": 0}
    reruns = {key: [r for r in mine if _charges(r, e["workstream"], e["unit"])] for key, e in by_unit.items()}
    for key, entry in by_unit.items():
        by_unit[key] = _recounted(entry, entry["retries"] + RERUN_CHARGE * len(reruns[key]), records.reruns is not None)
    by_card.update({str(r["card_id"]): RERUN_CHARGE for r in mine if str(r.get("card_id")) in by_card})
    entries = list(by_unit.values())
    return RetryFold({**out, "by_unit": by_unit, "by_card": by_card, "units_total": len(entries),
                      "units_with_retries": sum(1 for e in entries if e["retries"] > 0),
                      "total_retries": sum(e["retries"] for e in entries)}, builds, reruns)


def unit_retries(tasks: Sequence[Row], runs: Any, records: RetryRecords, *, max_retries: Optional[int] = None,
                 implicit_unit: bool = False) -> dict[str, Any]:
    """The totals of `fold_retries`."""
    return fold_retries(tasks, runs, records, max_retries=max_retries, implicit_unit=implicit_unit).totals


class ChargeRow(NamedTuple):
    """One Build Card (``card_id``, its raw ``run_count``) or rerun (``decision_id``) of a Unit, with ids as recorded."""

    reason: Literal["first_build", "round_passed", "merge_only", "selected_findings", "rejected", "no_pass",
                    "specialist_rerun", "rerun_scope_unknown"]
    retries: int
    card_id: Optional[str] = None
    decision_id: Any = None
    run_count: Optional[int] = None
    check_ids: tuple[str, ...] = ()


def _rerun_row(record: Row) -> ChargeRow:
    return ChargeRow("rerun_scope_unknown" if _unit_of(record) is _UNKNOWN else "specialist_rerun", RERUN_CHARGE,
                     decision_id=record.get("id"))


def charge_rows(fold: RetryFold, tasks: Sequence[Row], runs: Mapping[Any, Any], records: RetryRecords
                ) -> dict[Any, list[ChargeRow]]:
    """What ``fold`` (of the same ``tasks``, one Workstream's, ``runs`` and ``records``) decided, per Unit: its Builds in
    board order, merge-only ones included, then its reruns in Trail order. It decides nothing."""
    units: dict[Any, list[ChargeRow]] = {unit: [] for unit in fold.totals["by_unit"]}
    owner = {cid: unit for unit, entry in fold.totals["by_unit"].items() for cid in entry["card_ids"]}
    for card in counted_cards(tasks, runs):
        cid = str(card["id"])
        ran = task_run_count(runs, card["id"])
        if cid in owner:
            charge = fold.builds[cid]
            units[owner[cid]].append(ChargeRow(charge.reason, charge.retries, cid, None, ran, charge.check_ids))
        elif cid in records.merge_only and _card_unit(card) in units:
            units[_card_unit(card)].append(ChargeRow("merge_only", 0, cid, None, ran))
    for unit, rows in fold.reruns.items():
        units[unit].extend(map(_rerun_row, rows))
    return units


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
