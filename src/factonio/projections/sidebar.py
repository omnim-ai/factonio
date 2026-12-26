"""`/v2` Unit ``sidebar`` facts (pure, zero I/O): what the Desktop sidebar draws of one Unit, the same object on
`GET /v2/workstreams` and `GET /v2/workstreams/{workstream}`.

Presentation only, never an authorization. Every rule is another module's: stages are `workstream_units.stage_flow`,
round results `unit_history`'s marks, Retry accounting `retry_charges`, assessments `retry_limit`, reviewers the served
`specialist_review` and a Unit's Builds `workstream_actions.Retirements`. This module only decides which of those facts belong
to the round the Unit is in now, by one rule: the order in which they were recorded. What was recorded before the Unit's
newest Build (wherever its Card was grouped), its newest Mechanical Verification run or a Specification amendment is
history, however that Build or run ended. A merge-only Build is no such start while the commit it follows has not changed.
Missing evidence is ``unknown`` or ``None``, never a pass, a zero or idle work.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..foundation.vocabulary import duration_or_none
from ..metrics.workstream_summary import change_snapshot, chrono_key, norm_phase, unit_gate_snapshot
from ..metrics.workstream_summary.core import Panels, ts_seconds, unit_slug
from ..metrics.workstream_summary.evidence import RoundPlan, RoundReceipts, active_checks, attribute
from ..metrics.workstream_summary.holds import receipt_status, round_checks
from ..metrics.workstream_summary.units import CountersignIndex, countersigned_rounds, verify_panel_hold
from ..trail.change_diff import normalize_diff
from ..verification.retry_charges import unit_reruns
from .retry_limit import assessments_after
from .served import served_text
from .unit_history import REVIEWER_MARKS, UnitHistory, fold_marks, unit_history
from .workstream_units import (
    QUEUED, Card, WorkstreamFacts, attempt_timer, attempts_span, card_stage, epoch_ms, mv_receipt, specialist_hold,
    stage_flow, stage_row, unit_plan,
)

Row = Mapping[str, Any]
Chrono = tuple[float, float, str]  # `chrono_key`
Ident = tuple[str, str]  # (Unit stamp, registered Repository slug)
Stamped = Mapping[Ident, Sequence[tuple[Chrono, Optional[int]]]]
SHOWN_BOXES = 8  # more history than this is counted in ``hidden``, all but its last `KEPT_BOXES`
KEPT_BOXES = 7
FINDING_MAX_CHARS = 280
UNKNOWN = "unknown"
_PASSED = ("pass", "warn", "skipped")
_SETTLED = ("merged", "closed")
# What a box says in ``description`` (its accessible text); any other result is unknown.
_ROUND_WORDS = {"pass": "passed", "fail": "failed", "warn": "passed with a warning or inconclusive", "running": "running",
                "pending": "not finished", "needs_input": "needs input"}
_ASSESSMENT_WORDS = {"pass": "assessment done", "warn": "assessment without a usable result", "running": "assessment running",
                     "pending": "assessment queued", "needs_input": "assessment needs input", "fail": "assessment blocked"}


class UnitInput(NamedTuple):
    """One Unit as `workstreams.project_view` projected it."""

    row: Row  # its `lifecycle_unit` row
    detail: Row  # its served detail
    history: UnitHistory
    retry: Optional[Row]  # its `retry_limit.view_of`


class _Scope(NamedTuple):
    """What every Unit of the Workstream reads, indexed once."""

    facts: WorkstreamFacts
    allowed: Optional[int]  # rounds a Unit may use: `max_rounds`
    panels: Panels
    countersigns: CountersignIndex
    cards: Mapping[str, Card]
    order: Mapping[str, Chrono]  # Card id -> its place on the board, archived Cards included
    builds: Mapping[str, Sequence[Chrono]]  # Unit key -> `_unit_builds`
    results: Mapping[str, str]  # Build id -> the mark of the round it opened, whichever Unit row holds it
    assessments: Mapping[str, Sequence[tuple[str, str]]]


class _Standing(NamedTuple):
    """One round of a Unit without what a newer Mechanical Verification run made history."""

    row: Row  # the Unit row as that round leaves it
    plan: Sequence[RoundPlan]
    since: Optional[int] = None  # when that run started (epoch s)
    bare: bool = False  # the run retired every check: nothing after Mechanical Verification has a result yet
    unreviewed: bool = False  # the run retired the specialist review


class _Current(NamedTuple):
    """The evidence governing a Unit now."""

    standing: _Standing  # the round whose checks still count
    build: Optional[Card]  # the newest Build of the Unit
    moved: bool  # that Build is on another row: a queued retry, or one that opened a new Change
    amended: bool  # an owner-chosen Specification amendment no Build has followed yet
    kept: bool  # only merge-only Builds came after that round, and its commit has not changed


# --- which round is current --------------------------------------------------------------------------------------


def _unit_builds(units: Sequence[UnitInput], facts: WorkstreamFacts, idents: Mapping[str, Ident],
                 stamped: Stamped) -> dict[str, list[Chrono]]:
    """Per Unit key every Build the board stamped for it, archived ones too, oldest first. `Retirements` knows a Build only
    by its Unit and Repository stamps together. One that names no Repository belongs to the Unit it stamps, as in the Retry
    accounting, unless Units of several Repositories share that stamp."""
    owners: dict[str, set[tuple[str, str]]] = {}
    for ident in (*idents.values(), *stamped):
        owners.setdefault(ident[0], set()).add(ident)
    unnamed: dict[str, list[Chrono]] = {}
    for build in facts.builds:
        if (slug := unit_slug(build)) and build.get("repo_stamp") is None:
            unnamed.setdefault(slug, []).append(chrono_key(build))
    out: dict[str, list[Chrono]] = {}
    for unit in units:
        cards, found = unit.row["cards"], idents.get(str(unit.row["key"]))
        slugs = {s for c in cards if (s := unit_slug(c))}
        shared = owners.get(next(iter(slugs)), set()) if len(slugs) == 1 else set()
        if found is None and len(shared) == 1 and unit.detail["change"] is None and all(c.get("repo_stamp") is None for c in cards):
            found = next(iter(shared))
        named = [at for at, _ in stamped.get(found, ())] if found is not None else []
        out[str(unit.row["key"])] = sorted(named + (unnamed.get(found[0], []) if found is not None and shared <= {found} else []))
    return out


def _amended(view: Optional[Row], build: Optional[Card]) -> bool:
    detail = view["detail"] if view is not None else None
    if detail is None or detail["state"] != "amendment" and not (detail["state"] == "build_allowed" and detail["amendment"]):
        return False
    decided, built = (detail["decision"] or {}).get("decided_ms"), epoch_ms(build.get("created_at")) if build else None
    return decided is None or built is None or built < decided


def _unchanged(later: RoundPlan, before: RoundPlan, merge_only: Any) -> bool:
    """Whether ``later`` is a merge-only Build that has not moved the commit ``before`` verified. A finished one proves
    that only by naming the same head."""
    if later.build is None or str(later.build.get("id")) not in merge_only or later.active or before.head is None:
        return False
    return later.head == before.head or later.head is None and later.build.get("status") != "done"


def _proven_at(plan: Sequence[RoundPlan], at: int, scope: _Scope) -> int:
    """The round whose checks count for round ``at``: an earlier one while only merge-only Builds followed it."""
    while at > 0 and _unchanged(plan[at], plan[at - 1], scope.facts.retries.merge_only):
        at -= 1
    return at


def _same_run(earlier: Row, later: Row) -> bool:
    """Whether ``later`` only logged a new CI result over the local proof ``earlier`` recorded
    (`orchestrator.mechanical_verify.mv_reuse`): such a row repeats the measured times of the run it reuses."""
    def proof(receipt: Row) -> list[Any]:
        groups = receipt.get("check_group_durations") or {}
        return [*(receipt.get(k) for k in ("head_sha", "mechanical_checks", "formal_spec", "hooks", "duration_s")),
                *(groups.get(k) for k in ("harness", "formal"))]

    return later.get("live") is not True and later.get("duration_s") is not None \
        and earlier.get("ci_gate") != later.get("ci_gate") and proof(earlier) == proof(later)


def _run_started(found: RoundReceipts) -> Optional[int]:
    """When the Mechanical Verification run behind a round's governing receipt started (epoch s), live or recorded."""
    last = found.governing
    if last is None:
        return None
    run = next((r for r in found.earlier if _same_run(r, last)), last)
    if run.get("live") is True:
        at = ts_seconds(run.get("started_at"))
    elif (at := ts_seconds(run.get("ts"))) is not None:
        at -= duration_or_none(run.get("duration_s")) or 0
    return None if at is None else int(at)


def _precedes(value: Any, since: Optional[int]) -> bool:
    """Whether ``value`` was recorded in a second before ``since``: the board dates its Cards to the second."""
    at = epoch_ms(value)
    return at is not None and since is not None and at // 1000 < since


def _open_after(card: Optional[Card], ended: Any) -> bool:
    """Whether ``card`` had no result yet when a run ``ended``."""
    if card is None:
        return False
    at, until = epoch_ms(card.get("completed_at")), epoch_ms(ended)
    return card.get("status") != "done" or at is not None and until is not None and at > until


def _stand(row: Row, rounds: Sequence[RoundPlan], found: Sequence[RoundReceipts], review: Optional[Row], countersigned: bool,
           scope: _Scope) -> _Standing:
    """The last of ``rounds`` without the checks and the ``review`` recorded before its newest Mechanical Verification run
    (``found``: the receipts of each round). A run that passed hands back the whole earlier round while one of its Cards is
    open (`verification.rounds.decide_round`), so that round keeps counting until a new one starts."""
    last, governing = rounds[-1], found[-1].governing
    since = None if row["merged"] else _run_started(found[-1])
    old = {str(c.get("id")) for c in last.cards if norm_phase(c) != "build" and _precedes(c.get("created_at"), since)}
    active = tuple(c for c in last.active if str(c.get("id")) not in old)
    unreviewed = review is not None and _precedes((review["round"] or {}).get("ts"), since)
    if (old or unreviewed) and not active and governing is not None and receipt_status(governing) in ("pass", "skipped"):
        asked = [scope.cards.get(str(r["card_id"])) for r in review["reviewers"]] if review is not None and unreviewed else []
        if any(_open_after(c, governing.get("ts")) for c in (*last.active, *asked)):
            old, active, unreviewed = set(), last.active, False
    if old:
        last = last._replace(cards=tuple(c for c in last.cards if str(c.get("id")) not in old), active=active)
    plan = (*rounds[:-1], last)
    return _Standing({**row, "cards": [c for r in plan for c in r.cards], "round_plan": plan, "round_receipts": tuple(found),
                      "checks": round_checks(found), "panel_hold": verify_panel_hold(active, scope.panels),
                      "countersigned": countersigned and bool(active), "specialist_review": None if unreviewed else review},
                     plan, since, bool(old or unreviewed) and not active, unreviewed)


def _standing(row: Row, plan: Sequence[RoundPlan], at: int, scope: _Scope) -> _Standing:
    """The Unit at round ``at`` of its ``plan``, the newest whose checks count (`_proven_at`)."""
    rounds, review = plan[:at + 1], row["specialist_review"]
    found = attribute(rounds, scope.facts.evidence.receipts)
    if at < len(plan) - 1:
        signed = countersigned_rounds(str(row["key"]), plan, scope.facts.meta.get("governing_trail"), scope.panels,
                                      indexed=scope.countersigns)
        return _stand(row, rounds, found, review, at in signed, scope)
    now = _stand(row, rounds, found, review, bool(row["countersigned"]), scope)
    if now.unreviewed or len(now.plan[-1].cards) < len(plan[-1].cards):
        return now
    return _Standing(row, plan, now.since)  # nothing is history: the Unit exactly as it was projected


def _current(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> _Current:
    row, builds = unit.row, scope.builds[str(unit.row["key"])]
    own = plan[-1].build if plan else None
    newest = builds[-1] if builds else None
    settled = (unit.detail["change"] or {}).get("state") in _SETTLED
    moved = newest is not None and not settled and newest[2] not in {str(c.get("id")) for c in row["cards"]} \
        and newest > max(map(chrono_key, row["cards"]))
    build = scope.cards.get(newest[2]) if moved and newest is not None else own
    at = _proven_at(plan, len(plan) - 1, scope)
    return _Current(_standing(row, plan, at, scope) if plan else _Standing(row, plan), build, moved,
                    _amended(unit.retry, build), at < len(plan) - 1)


# --- stages -----------------------------------------------------------------------------------------------------


def _build_row(row: Row, build: Optional[Card], facts: WorkstreamFacts) -> dict[str, Any]:
    if build is None:
        return stage_row(row["stage"], row["label"], "pending")
    status = card_stage(build)
    return stage_row(row["stage"], row["label"], status, *attempts_span([build], facts.attempts, status == "running"))


def _not_reached(row: Row) -> dict[str, Any]:
    return stage_row(row["stage"], row["label"], "pending")


def _live_since(row: Row) -> Optional[int]:
    """When the Mechanical Verification running now for the Unit started (epoch ms), else ``None``."""
    receipt = mv_receipt(row)
    return epoch_ms(receipt.get("started_at")) if receipt.get("live") is True else None


def _with_evidence(flow: Sequence[dict[str, Any]], unit: UnitInput, now: _Standing) -> list[dict[str, Any]]:
    """``flow`` of a round whose Build passed: its live Mechanical Verification clock, the recorded landing as the end of
    a merged Unit, and ``unknown`` for a stage a later one proves was reached but nothing records."""
    build, checks, ai, gate = flow
    row, landed = now.row, (unit.detail["change"] or {}).get("merged_ms")
    verified = bool(now.plan and now.plan[-1].active)
    if build["status"] == "pending" and (verified or row["checks"] is not None or row["merged"]):
        build = {**build, "status": UNKNOWN}
    if checks["status"] == "pending" and row["checks"] is None and verified:
        checks = {**checks, "status": UNKNOWN}
    if checks["status"] == "running":
        checks = {**checks, "started_ms": _live_since(row), "ended_ms": None}
    if checks["status"] == "running" or now.bare:  # Verify ran again: what it reached before is history
        ai, gate = _not_reached(ai), _not_reached(gate)
    if gate["status"] == "warn" and ai["status"] not in _PASSED and specialist_hold(row):
        gate = _not_reached(gate)  # a review still owed is no Merge Gate result before the checks end
    if row["merged"] and landed is not None:
        gate = stage_row(gate["stage"], gate["label"], gate["status"], gate["started_ms"], landed)
    return [build, checks, ai, gate]


def _stages(unit: UnitInput, now: _Current, scope: _Scope) -> tuple[list[dict[str, Any]], bool]:
    """``(the four stages, whether everything after Build starts clean)``."""
    row, facts = now.standing.row, scope.facts
    flow = unit.detail["stage_flow"] if row is unit.row else \
        stage_flow(row, unit_gate_snapshot(row, facts.meta.get("change_gates")), facts.attempts)
    first, *later = flow
    if now.amended:
        return [_not_reached(s) for s in flow], True
    if now.moved:
        return [_build_row(first, now.build, facts), *map(_not_reached, later)], True
    if now.kept:
        return [_build_row(first, now.build, facts), *_with_evidence(flow, unit, now.standing)[1:]], False
    if now.build is not None and first["status"] != "pass" and not unit.row["merged"]:
        return [dict(first), *map(_not_reached, later)], True
    return _with_evidence(flow, unit, now.standing), False


def _served_stage(stage: Row) -> dict[str, Any]:
    started, ended = stage["started_ms"], stage["ended_ms"]
    return {"stage": stage["stage"], "status": stage["status"], "started_ms": started, "ended_ms": ended,
            "duration_seconds": (ended - started) // 1000 if started is not None and ended is not None else None}


# --- rounds -----------------------------------------------------------------------------------------------------


class _Box:
    """One round while the strip is laid out: the Builds it holds, its result once a reviewer rerun closed it, and the
    status of each assessment that followed it."""

    def __init__(self, build: Optional[str], result: Optional[str] = None) -> None:
        self.builds, self.result = [build] if build is not None else [], result
        self.assessments: list[str] = []


class _Strip(NamedTuple):
    before: list[_Box]  # the rounds an earlier budget paid for
    rounds: list[_Box]  # the Unit's own, oldest first
    known: bool  # whether their number is known
    assessing: bool  # nothing happened since the newest assessment


def _charge(build: str, scope: _Scope, counted: Optional[Collection[str]]) -> Optional[int]:
    """The Retries ``build`` cost the budget of ``counted`` Builds when it was created; ``None`` when the live Cards cannot
    say (an archived one)."""
    facts, card = scope.facts, scope.cards.get(build)
    if build in facts.retries.merge_only or counted is not None and build not in counted:
        return 0
    if build in facts.charges:
        return facts.charges[build]
    return None if card is None else int(card.get("retries", 1))


def _mark(standing: _Standing, scope: _Scope) -> str:
    """`unit_history`'s mark of the round as it stands."""
    return unit_history(standing.row, scope.facts, scope.panels, countersigns=scope.countersigns).marks[-1]


def _checks_before(unit: UnitInput, plan: Sequence[RoundPlan], build: Optional[str], rerun: Row, scope: _Scope) -> str:
    """The mark of ``build``'s round from its Build and checks alone, as recorded when the reviewer ``rerun`` was."""
    at = next((i for i, r in enumerate(plan) if (str(r.build.get("id")) if r.build is not None else None) == build), None)
    if at is None:
        return "pending"
    rounds, until = plan[:_proven_at(plan, at, scope) + 1], ts_seconds(rerun.get("ts")) or math.inf
    card = scope.order.get(str(rerun.get("card_id")), (until, math.inf, ""))
    cards = tuple(c for c in rounds[-1].cards if chrono_key(c) < card)
    *past, last = attribute(rounds, scope.facts.evidence.receipts)
    told = [r for r in (*last.earlier, last.governing) if r is not None and r.get("live") is not True
            and (ts_seconds(r.get("ts")) or math.inf) <= until]
    then = rounds[-1]._replace(cards=cards, active=active_checks(cards))
    return _mark(_stand(unit.row, (*rounds[:-1], then), (*past, RoundReceipts(told[-1] if told else None, tuple(told[:-1]))),
                        None, False, scope), scope)


def _closed_result(unit: UnitInput, plan: Sequence[RoundPlan], build: Optional[str], reruns: Sequence[Row], scope: _Scope) -> str:
    """How the round the first of ``reruns`` closed had ended, by all of its evidence: its Build, its checks and the attempt
    of every required reviewer in force before that rerun (``reruns``: it and every later one)."""
    review = (scope.facts.specialist_reviews.get(str(unit.row["key"])) or {}).get("review") or {}
    later = {r.get("card_id") for r in reruns}
    for shown in (review, *(review.get("history") or ())):
        reviewers = shown.get("reviewers") or ()
        if any(a.get("card_id") == reruns[0].get("card_id") for r in reviewers for a in r.get("attempts") or ()):
            in_force = [next((a for a in reversed(r.get("attempts") or ()) if a.get("card_id") not in later), r)
                        for r in reviewers if r.get("role") == "required"]
            marks = [_checks_before(unit, plan, build, reruns[0], scope),
                     *(REVIEWER_MARKS.get(str(a.get("state")), "fail") for a in in_force)]
            return fold_marks(["pending" if m == "running" else m for m in marks])  # the round is over: none of it runs
    return UNKNOWN


def _former(builds: Sequence[Chrono], scope: _Scope) -> list[_Box]:
    """The rounds of the ``builds`` an earlier budget paid for: the same Change under the Unit's former name."""
    boxes: list[_Box] = []
    for at in builds:
        if boxes and _charge(at[2], scope, None) == 0:
            boxes[-1].builds.append(at[2])
        else:
            boxes.append(_Box(at[2]))
    return boxes


def _laid_out(unit: UnitInput, plan: Sequence[RoundPlan], now: _Current, scope: _Scope) -> _Strip:
    """The strip, in the order the board recorded what opened or followed each round. The Unit's own rounds are the first
    attempt and one per Retry it used (`UnitHistory.used`). A Build that cost none (a merge-only one, or one no rejection
    asked for) continues its round, an assessment follows the round it assessed, and a Retry the board no longer shows is a
    round of ``unknown`` result, never a missing one."""
    facts, row = scope.facts, unit.row
    order = {at[2]: at for at in scope.builds[str(row["key"])]}
    order.update({str(r.build.get("id")): chrono_key(r.build) for r in plan if r.build is not None})
    builds = sorted(order.values())
    entry = next((facts.budgets[at[2]] for at in reversed(builds) if at[2] in facts.budgets), None)  # as `retry_used` picks it
    counted = {str(i) for i in entry["card_ids"]} if entry is not None else None
    first = next((n for n, at in enumerate(builds) if counted is None or at[2] in counted), 0)
    before, builds = _former(builds[:first], scope), builds[first:]
    slug = unit_slug(scope.cards.get(builds[-1][2], {})) if builds else next((s for c in row["cards"] if (s := unit_slug(c))), None)
    reruns = unit_reruns(facts.retries, facts.workstream, slug)
    charges = [_charge(at[2], scope, counted) for at in builds[1:]]
    owed = unit.history.used - len(reruns or ()) - sum(c or 0 for c in charges)  # what the Cards on the board do not show
    events: list[tuple[Chrono, str, Any]] = []
    for at, charge in zip(builds[1:], charges, strict=True):
        if charge is None:
            charge, owed = (1, owed - 1) if owed > 0 else (0, owed)
        events.append((at, "retry" if charge else "build", at[2]))
    for n, rerun in enumerate(reruns or ()):  # a deleted Card leaves only the second its rerun was recorded in
        cid = str(rerun.get("card_id"))
        events.append((scope.order.get(cid, (float(int(ts_seconds(rerun.get("ts")) or 0)), math.inf, cid)), "rerun", n))
    events += [(scope.order[cid], "assessment", status) for at in builds for cid, status in scope.assessments.get(at[2], ())]
    events.sort(key=lambda e: e[0])
    boxes = [_Box(None, UNKNOWN) for _ in range(owed)] + [_Box(builds[0][2] if builds else None)]
    for _, kind, what in events:
        if kind == "rerun":
            build = boxes[-1].builds[-1] if boxes[-1].builds else None
            boxes[-1].result = _closed_result(unit, plan, build, (reruns or ())[what:], scope)
            boxes.append(_Box(build))
        elif kind == "retry":
            boxes.append(_Box(what))
        else:
            (boxes[-1].builds if kind == "build" else boxes[-1].assessments).append(what)
    assessing = bool(events) and events[-1][1] == "assessment"
    if assessing:  # unless a Verify started since
        at, since = events[-1][0], now.standing.since
        assessing = max(map(chrono_key, row["cards"])) < at and (since is None or since <= at[0])
    return _Strip(before, boxes, reruns is not None, assessing)


def _current_result(unit: UnitInput, stages: Sequence[Row], now: _Current, clean: bool, scope: _Scope) -> str:
    if clean and not now.amended:
        return fold_marks([str(stages[0]["status"]), "pending"])
    standing, gate = now.standing, str(stages[3]["status"])
    if standing.row is unit.row:
        mark = unit.history.marks[-1] if unit.history.marks else "pending"
    else:  # the round the stages show, under the newest Build and the reviews its last run still owes
        owed = standing.unreviewed and any(r["role"] == "required" for r in unit.row["specialist_review"]["reviewers"])
        mark = fold_marks([_mark(standing, scope), str(stages[0]["status"]), "pending" if owed else None])
    mark = fold_marks([mark, gate]) if gate in ("running", "fail") else mark
    return UNKNOWN if mark == "pending" and (unit.detail["change"] or {}).get("state") in _SETTLED else mark


def _past_result(box: _Box, scope: _Scope) -> str:
    result = box.result or next((r for i in reversed(box.builds) if (r := scope.results.get(i))), UNKNOWN)
    return UNKNOWN if result == "pending" else result  # it is over: nothing recorded how it ended


def _label(count: Optional[int], allowed: Optional[int], live: bool, assessment: Optional[str]) -> str:
    if count is None:
        return "Rounds unknown"
    rounds = f"{count} round{'' if count == 1 else 's'}"
    limit = "" if allowed is None else f" - limit {allowed}"
    if not live:
        return rounds
    if assessment is not None:
        return f"Assessing {rounds}" if assessment == "running" else f"{rounds}{limit}"
    return f"Round {count}{limit}" if allowed is None or count > allowed else f"Round {count} of {allowed}"


def _rounds(unit: UnitInput, plan: Sequence[RoundPlan], stages: Sequence[Row], now: _Current, clean: bool,
            scope: _Scope) -> dict[str, Any]:
    before, laid, known, assessing = _laid_out(unit, plan, now, scope)
    live = (unit.detail["change"] or {}).get("state") not in _SETTLED
    boxes: list[dict[str, Any]] = []
    for index, box in enumerate(laid, start=1):
        result = _current_result(unit, stages, now, clean, scope) if index == len(laid) else _past_result(box, scope)
        boxes.append({"kind": "round", "index": index, "result": result, "current": index == len(laid) and not assessing})
        boxes += [{"kind": "assessment", "index": index, "result": status, "current": False} for status in box.assessments]
    if assessing:
        boxes[-1]["current"] = True
    allowed, count = scope.allowed, len(laid) if known else None
    label = _label(count, allowed, live, boxes[-1]["result"] if assessing else None)
    said = [(_ROUND_WORDS if b["kind"] == "round" else _ASSESSMENT_WORDS).get(b["result"], "result unknown")
            for b in [*({"kind": "round", "result": _past_result(b, scope)} for b in before), *boxes]]
    hidden = len(boxes) - KEPT_BOXES if len(boxes) > SHOWN_BOXES else 0
    left = max(0, allowed - count) if live and allowed is not None and count is not None else 0
    return {"current": count, "allowed": allowed, "label": label, "description": f"{label}. {', '.join(said)}",
            "hidden": hidden + len(before), "boxes": boxes[hidden:] + [
                {"kind": "remaining", "index": len(laid) + n, "result": None, "current": False} for n in range(1, left + 1)]}


# --- reviewers --------------------------------------------------------------------------------------------------


def _reviewer(shown: Row, raw: Row, review: Row, clean: bool, scope: _Scope) -> dict[str, Any]:
    """One reviewer of the review: its own state, or ``not_started`` once what it reviewed is history (``clean``)."""
    required = shown["role"] == "required"
    out = {"id": shown["id"], "name": shown["name"], "role": shown["role"], "state": "not_started", "verdict": None,
           "label": "Not started", "blocks": False, "accepted": False, "active_seconds": None, "anchor_epoch_ms": None,
           "first_finding": None, "more_count": 0}
    if clean:
        return out
    state, label, card = shown["state"], shown["label"], scope.cards.get(str(shown["card_id"]))
    if state == "pending" and card is not None and card.get("status") in QUEUED:
        state, label = "queued", "Queued"
    elif state == "pending" and len(raw.get("attempts") or ()) > 1:
        label = "Running again"
    elif state == "missing" and review["round"] is None:
        state, label = "not_started", "Not started"  # no round ever asked for it: not a result that went missing
    accepted = review["state"] == "countersigned" and shown["id"] in review["failing_reviewer_ids"]
    active, anchor = attempt_timer(scope.facts.attempts.get(str(shown["card_id"]), (None, None)))
    findings = shown["findings"] or ([shown["reason"]] if shown["reason"] and state != "pass" else [])
    return {**out, "state": state, "verdict": shown["verdict"], "label": label, "accepted": accepted,
            "blocks": required and state != "pass" and not accepted, "active_seconds": active, "anchor_epoch_ms": anchor,
            "first_finding": served_text(findings[0], FINDING_MAX_CHARS, scope.facts.host_roots) or findings[0][:FINDING_MAX_CHARS]
            if findings else None, "more_count": max(0, len(findings) - 1)}


def _reviewers(unit: UnitInput, now: _Current, clean: bool, scope: _Scope) -> dict[str, Any]:
    """``items`` is ``None`` when who must review cannot be told (``state`` says why), and empty only when nobody does."""
    review = unit.row["specialist_review"]
    if review is None:
        return {"state": "not_applicable", "passed": 0, "total": 0, "items": []}
    if not review["reviewers"] and review["state"] != "not_applicable":
        return {"state": review["state"], "passed": None, "total": None, "items": None}
    settled = unit.row["merged"] or (unit.detail["change"] or {}).get("state") == "closed"
    build = now.standing.plan[-1].start if now.standing.plan else None
    older = build is not None and _precedes((review["round"] or {}).get("ts"), int(build))
    clean = now.standing.unreviewed or not settled and (clean or older)
    decided = (scope.facts.specialist_reviews.get(str(unit.row["key"])) or {}).get("review") or {}
    raw = {str(r.get("id")): r for r in decided.get("reviewers") or ()}
    items = [_reviewer(r, raw.get(r["id"], {}), review, clean, scope) for r in review["reviewers"]]
    if settled:
        items = [{**i, "blocks": False} for i in items]  # nothing is left to block
    return {"state": "not_started" if clean else review["state"],
            "passed": sum(1 for i in items if i["state"] == "pass" or i["accepted"]), "total": len(items), "items": items}


# --- the Change -------------------------------------------------------------------------------------------------


def _pr_status(unit: UnitInput, snapshot: Optional[Row]) -> str:
    change = unit.detail["change"]
    if change is None:
        return "none"
    if change["state"] in _SETTLED:
        return str(change["state"])
    if change["forge"] == "local":
        return "branch"
    if change["state"] == "open" and snapshot is not None and (snapshot.get("branch") or {}).get("draft") is True:
        return "draft"
    return str(change["state"])


def _diff(plan: Sequence[RoundPlan], snapshot: Optional[Row], facts: WorkstreamFacts) -> Optional[dict[str, Any]]:
    """The Change's own size as last read, whatever round or head it is at now: its Merge Gate snapshot's, or the newest
    one recorded with a local branch's Mechanical Verification."""
    found = normalize_diff(snapshot.get("diff")) if snapshot is not None else None
    target = next((r.target for r in reversed(plan) if r.target is not None), None)
    if found is None and target is not None and target[1] == "local":
        read = facts.evidence.receipts.recorded.get(target, ())
        found = next((d for r in reversed(read) if (d := normalize_diff(r.get("diff"))) is not None), None)
    return None if found is None else {k: found[k] for k in ("added", "removed", "files", "generated")}


# --- assembly ---------------------------------------------------------------------------------------------------


def _created_ms(unit: UnitInput, scope: _Scope) -> Optional[int]:
    times = [at[0] for at in scope.builds[str(unit.row["key"])]] + [c.get("created_at") for c in unit.row["cards"]]
    return min((ms for t in times if (ms := epoch_ms(t)) is not None), default=None)


def _revision(unit: UnitInput, now: _Current, clean: bool, scope: _Scope) -> str:
    """Names the evidence the facts rest on: it moves when a run, a receipt, a review round or an attempt replaces another,
    never with a clock, a poll, a finished run or the lines changed."""
    def runs(card: Card) -> tuple[str, int]:
        cid = str(card.get("id"))
        return cid, len(scope.facts.runs.get(cid, ()))

    row, last = now.standing.row, now.standing.plan[-1] if now.standing.plan else None
    receipt, review = mv_receipt(row), row["specialist_review"] or {}
    decision = ((unit.retry or {}).get("detail") or {}).get("decision") or {}
    rests_on = [
        row["key"], runs(now.build) if now.build is not None else None, now.moved, now.kept, clean,
        decision.get("id") if now.amended else None,
        [] if clean else [receipt.get("decision_id"), _live_since(row), last.head if last is not None else None,
                          [runs(c) for c in (last.active if last is not None else ())], (review.get("round") or {}).get("id"),
                          [[r["id"], r["card_id"]] for r in review.get("reviewers") or ()]]]
    return "r_" + hashlib.sha256(json.dumps(rests_on, default=str).encode("utf-8")).hexdigest()[:16]


def _unit(unit: UnitInput, scope: _Scope) -> dict[str, Any]:
    plan = unit_plan(unit.row)
    now = _current(unit, plan, scope)
    stages, clean = _stages(unit, now, scope)
    snapshot = change_snapshot(unit.row, scope.facts.meta.get("change_gates"))
    return {"created_ms": _created_ms(unit, scope), "pr_status": _pr_status(unit, snapshot),
            "stages": [_served_stage(s) for s in stages], "rounds": _rounds(unit, plan, stages, now, clean, scope),
            "reviewers": _reviewers(unit, now, clean, scope), "diff": _diff(plan, snapshot, scope.facts),
            "revision": _revision(unit, now, clean, scope)}


def _round_results(unit: UnitInput, merge_only: Any) -> dict[str, str]:
    """``{Build id: the mark of its round}``: a merge-only Build's is that of the evidence it kept, under its own status."""
    out: dict[str, str] = {}
    before: Optional[RoundPlan] = None
    proven = "pending"
    for rnd, mark in zip(unit_plan(unit.row), unit.history.marks, strict=True):
        if before is not None and rnd.build is not None and _unchanged(rnd, before, merge_only):
            mark = fold_marks([proven, card_stage(rnd.build)])
        else:
            proven = mark
        before = rnd
        if rnd.build is not None:
            out[str(rnd.build.get("id"))] = mark
    return out


def with_sidebar(units: Sequence[UnitInput], facts: WorkstreamFacts, allowed: Optional[int], panels: Panels,
                 countersigns: CountersignIndex, idents: Mapping[str, Ident], stamped: Stamped) -> list[dict[str, Any]]:
    """Each Unit's detail with its ``sidebar``, in order (``idents``, ``stamped``: `Retirements.units` and ``.builds``)."""
    board = (*(facts.retry.tasks if facts.retry is not None else ()), *facts.cards)
    results = {i: mark for u in units for i, mark in _round_results(u, facts.retries.merge_only).items()}
    scope = _Scope(facts, allowed, panels, countersigns, {str(c.get("id")): c for c in facts.cards},
                   {str(c.get("id")): chrono_key(c) for c in board}, _unit_builds(units, facts, idents, stamped), results,
                   assessments_after(facts.retry))
    return [{**u.detail, "sidebar": _unit(u, scope)} for u in units]
