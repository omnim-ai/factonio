"""`/v2` Unit ``sidebar`` facts (pure, zero I/O): what the Desktop sidebar draws of one Unit, the same object on
`GET /v2/workstreams` and `GET /v2/workstreams/{workstream}`.

Presentation only, never an authorization. Every rule is another module's: stages are `workstream_units.stage_flow`,
round results `unit_history`'s marks, Retry accounting `retry_charges`, assessments `retry_limit`, reviewers the served
`specialist_review` and a Unit's Builds `workstream_actions.Retirements`. This module only decides which of those facts belong
to the round the Unit is in now: a newer Build of the Unit (wherever its Card was grouped), a Verify running again or a
Specification amendment starts the later stages and the reviewers clean at once, while a merge-only Build keeps what was
proven on the commit it has not changed. Missing evidence is ``unknown`` or ``None``, never a pass, a zero or idle work.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..metrics.workstream_summary import change_snapshot, chrono_key, unit_gate_snapshot
from ..metrics.workstream_summary.core import Panels, ts_seconds, unit_slug
from ..metrics.workstream_summary.evidence import RoundPlan, attribute
from ..metrics.workstream_summary.holds import round_checks
from ..metrics.workstream_summary.units import CountersignIndex, countersigned_rounds, verify_panel_hold
from ..trail.change_diff import normalize_diff
from ..verification.retry_charges import unit_reruns
from .retry_limit import assessments_after
from .served import served_text
from .unit_history import REVIEWER_MARKS, UnitHistory, fold_marks
from .workstream_units import (
    QUEUED, Card, WorkstreamFacts, attempt_timer, attempts_span, card_stage, epoch_ms, mv_receipt, specialist_hold,
    stage_flow, stage_row, unit_plan,
)

Row = Mapping[str, Any]
Chrono = tuple[float, float, str]  # `chrono_key`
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
    builds: Sequence[Chrono]  # every Build the board stamped for it (archived ones too), oldest first: `Retirements.builds_of`


class _Scope(NamedTuple):
    """What every Unit of the Workstream reads, indexed once."""

    facts: WorkstreamFacts
    allowed: Optional[int]  # rounds a Unit may use: `max_rounds`
    panels: Panels
    countersigns: CountersignIndex
    cards: Mapping[str, Card]
    results: Mapping[str, str]  # Build id -> the mark of the round it opened, whichever Unit row holds it
    assessments: Mapping[str, Sequence[tuple[str, str]]]


class _Current(NamedTuple):
    """The evidence governing a Unit now."""

    at: int  # the round of its plan whose checks still count
    build: Optional[Card]  # the newest Build of the Unit
    moved: bool  # that Build is on another row: a queued retry, or one that opened a new Change
    amended: bool  # an owner-chosen Specification amendment no Build has followed yet
    kept: bool  # only merge-only Builds came after round ``at``, and its commit has not changed


# --- which round is current --------------------------------------------------------------------------------------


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


def _current(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> _Current:
    own = plan[-1].build if plan else None
    newest = unit.builds[-1] if unit.builds else None
    settled = (unit.detail["change"] or {}).get("state") in _SETTLED
    moved = newest is not None and not settled and newest[2] not in {str(c.get("id")) for c in unit.row["cards"]} \
        and newest > max(map(chrono_key, unit.row["cards"]))
    at = len(plan) - 1
    while at > 0 and _unchanged(plan[at], plan[at - 1], scope.facts.retries.merge_only):
        at -= 1
    build = scope.cards.get(newest[2]) if moved and newest is not None else own
    return _Current(at, build, moved, _amended(unit.retry, build), at < len(plan) - 1)


# --- stages -----------------------------------------------------------------------------------------------------


def _kept_flow(unit: UnitInput, plan: Sequence[RoundPlan], now: _Current, scope: _Scope) -> list[dict[str, Any]]:
    """`stage_flow` of the Unit as it stood in round ``now.at``, under that round's own Panel hold and countersign."""
    row, facts, rounds = unit.row, scope.facts, tuple(plan[:now.at + 1])
    signed = countersigned_rounds(str(row["key"]), plan, facts.meta.get("governing_trail"), scope.panels,
                                  indexed=scope.countersigns)
    then = {**row, "cards": [c for r in rounds for c in r.cards], "round_plan": rounds,
            "panel_hold": verify_panel_hold(rounds[-1].active, scope.panels), "countersigned": now.at in signed,
            "checks": round_checks(attribute(rounds, facts.evidence.receipts))}
    return stage_flow(then, unit_gate_snapshot(then, facts.meta.get("change_gates")), facts.attempts)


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


def _with_evidence(flow: Sequence[dict[str, Any]], unit: UnitInput, plan: Sequence[RoundPlan]) -> list[dict[str, Any]]:
    """``flow`` of a round whose Build passed: its live Mechanical Verification clock, the recorded landing as the end of
    a merged Unit, and ``unknown`` for a stage a later one proves was reached but nothing records."""
    build, checks, ai, gate = flow
    row, landed = unit.row, (unit.detail["change"] or {}).get("merged_ms")
    verified = bool(plan and plan[-1].active)
    if build["status"] == "pending" and (verified or row["checks"] is not None or row["merged"]):
        build = {**build, "status": UNKNOWN}
    if checks["status"] == "pending" and row["checks"] is None and verified:
        checks = {**checks, "status": UNKNOWN}
    if checks["status"] == "running":
        checks = {**checks, "started_ms": _live_since(row), "ended_ms": None}
        ai, gate = _not_reached(ai), _not_reached(gate)  # Verify is running again: its last results are history
    if gate["status"] == "warn" and ai["status"] not in _PASSED and specialist_hold(row):
        gate = _not_reached(gate)  # a review still owed is no Merge Gate result before the checks end
    if row["merged"] and landed is not None:
        gate = stage_row(gate["stage"], gate["label"], gate["status"], gate["started_ms"], landed)
    return [build, checks, ai, gate]


def _stages(unit: UnitInput, plan: Sequence[RoundPlan], now: _Current, scope: _Scope) -> tuple[list[dict[str, Any]], bool]:
    """``(the four stages, whether everything after Build starts clean)``."""
    flow = _kept_flow(unit, plan, now, scope) if now.kept else unit.detail["stage_flow"]
    first, *later = flow
    if now.amended:
        return [_not_reached(s) for s in flow], True
    if now.moved:
        return [_build_row(first, now.build, scope.facts), *map(_not_reached, later)], True
    if now.kept:
        return [_build_row(first, now.build, scope.facts), *_with_evidence(flow, unit, plan[:now.at + 1])[1:]], False
    if now.build is not None and first["status"] != "pass" and not unit.row["merged"]:
        return [dict(first), *map(_not_reached, later)], True
    return _with_evidence(flow, unit, plan), False


def _served_stage(stage: Row) -> dict[str, Any]:
    started, ended = stage["started_ms"], stage["ended_ms"]
    return {"stage": stage["stage"], "status": stage["status"], "started_ms": started, "ended_ms": ended,
            "duration_seconds": (ended - started) // 1000 if started is not None and ended is not None else None}


# --- rounds -----------------------------------------------------------------------------------------------------


class _Box:
    """One round while the strip is laid out: the Builds it holds, and its result once a reviewer rerun closed it."""

    def __init__(self, build: Optional[str], result: Optional[str] = None) -> None:
        self.builds, self.result = [build] if build is not None else [], result


def _charge(build: str, scope: _Scope, counted: Optional[Collection[str]]) -> Optional[int]:
    """The Retries ``build`` cost the budget of ``counted`` Builds when it was created; ``None`` when the live Cards cannot
    say (an archived one)."""
    facts, card = scope.facts, scope.cards.get(build)
    if build in facts.retries.merge_only or counted is not None and build not in counted:
        return 0
    if build in facts.charges:
        return facts.charges[build]
    return None if card is None else int(card.get("retries", 1))


def _replaced_result(unit: UnitInput, card_id: Any, facts: WorkstreamFacts) -> str:
    """The round mark of the reviewer attempt that the rerun whose Card is ``card_id`` replaced."""
    review = (facts.specialist_reviews.get(str(unit.row["key"])) or {}).get("review") or {}
    for shown in (review, *(review.get("history") or ())):
        for reviewer in shown.get("reviewers") or ():
            attempts = reviewer.get("attempts") or ()
            for before, after in zip(attempts, attempts[1:], strict=False):
                if after.get("card_id") == card_id:
                    return REVIEWER_MARKS.get(str(before.get("state")), "fail") or "pass"
    return UNKNOWN


def _before(builds: Sequence[Chrono], scope: _Scope) -> list[_Box]:
    """The rounds of the ``builds`` an earlier budget paid for: the same Change under the Unit's former name."""
    boxes: list[_Box] = []
    for at in builds:
        if boxes and _charge(at[2], scope, None) == 0:
            boxes[-1].builds.append(at[2])
        else:
            boxes.append(_Box(at[2]))
    return boxes


def _laid_out(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> tuple[list[_Box], list[_Box], bool]:
    """``(rounds an earlier budget paid for, the Unit's own rounds, whether their number is known)``, oldest first. Its own
    are the first attempt and one per Retry it used (`UnitHistory.used`). A Build that cost none (a merge-only one, or one
    no rejection asked for) continues its round; a Retry the board no longer shows is a round of ``unknown`` result, never
    a missing one."""
    facts, row = scope.facts, unit.row
    order = {at[2]: at for at in unit.builds}
    order.update({str(r.build.get("id")): chrono_key(r.build) for r in plan if r.build is not None})
    builds = sorted(order.values())
    entry = next((facts.budgets[at[2]] for at in reversed(builds) if at[2] in facts.budgets), None)  # as `retry_used` picks it
    counted = {str(i) for i in entry["card_ids"]} if entry is not None else None
    first = next((n for n, at in enumerate(builds) if counted is None or at[2] in counted), 0)
    before, builds = _before(builds[:first], scope), builds[first:]
    slug = unit_slug(scope.cards.get(builds[-1][2], {})) if builds else next((s for c in row["cards"] if (s := unit_slug(c))), None)
    reruns = unit_reruns(facts.retries, facts.workstream, slug)
    charges = [_charge(at[2], scope, counted) for at in builds[1:]]
    owed = unit.history.used - len(reruns or ()) - sum(c or 0 for c in charges)  # what the Cards on the board do not show
    events: list[tuple[float, int, Any]] = []
    for at, charge in zip(builds[1:], charges, strict=True):
        if charge is None:
            charge, owed = (1, owed - 1) if owed > 0 else (0, owed)
        events.append((at[0], charge, at[2]))
    events += [(ts_seconds(r.get("ts")) or 0.0, -1, r.get("card_id")) for r in reruns or ()]
    boxes = [_Box(None, UNKNOWN) for _ in range(owed)] + [_Box(builds[0][2] if builds else None)]
    for _, charge, ident in sorted(events, key=lambda e: e[0]):
        if charge < 0:
            boxes[-1].result = _replaced_result(unit, ident, facts)
            boxes.append(_Box(boxes[-1].builds[-1] if boxes[-1].builds else None))
        elif charge:
            boxes.append(_Box(ident))
        else:
            boxes[-1].builds.append(ident)
    return before, boxes, reruns is not None


def _current_result(unit: UnitInput, stages: Sequence[Row], now: _Current, clean: bool) -> str:
    if clean and not now.amended:
        return fold_marks([str(stages[0]["status"]), "pending"])
    mark, gate = unit.history.marks[-1] if unit.history.marks else "pending", str(stages[3]["status"])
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
    before, laid, known = _laid_out(unit, plan, scope)
    live = (unit.detail["change"] or {}).get("state") not in _SETTLED
    boxes: list[dict[str, Any]] = []
    for index, box in enumerate(laid, start=1):
        last = index == len(laid)
        result = _current_result(unit, stages, now, clean) if last else _past_result(box, scope)
        boxes.append({"kind": "round", "index": index, "result": result, "current": False})
        boxes += [{"kind": "assessment", "index": index, "result": status, "current": False}
                  for i in box.builds if last or i not in laid[index].builds for _, status in scope.assessments.get(i, ())]
    boxes[-1]["current"] = True
    assessment = boxes[-1]["result"] if boxes[-1]["kind"] == "assessment" else None
    allowed, count = scope.allowed, len(laid) if known else None
    label = _label(count, allowed, live, assessment)
    said = [(_ROUND_WORDS if b["kind"] == "round" else _ASSESSMENT_WORDS).get(b["result"], "result unknown")
            for b in [*({"kind": "round", "result": _past_result(b, scope)} for b in before), *boxes]]
    hidden = len(boxes) - KEPT_BOXES if len(boxes) > SHOWN_BOXES else 0
    left = max(0, allowed - count) if live and allowed is not None and count is not None else 0
    return {"current": count, "allowed": allowed, "label": label, "description": f"{label}. {', '.join(said)}",
            "hidden": hidden + len(before), "boxes": boxes[hidden:] + [
                {"kind": "remaining", "index": len(laid) + n, "result": None, "current": False} for n in range(1, left + 1)]}


# --- reviewers --------------------------------------------------------------------------------------------------


def _review_is_past(review: Row, plan: Sequence[RoundPlan], now: _Current, row: Row) -> bool:
    """Whether the review's round was started before the current Build, or before the Verify running now."""
    at = epoch_ms((review["round"] or {}).get("ts"))
    start = plan[now.at].start if plan else None
    since = [ms for ms in (epoch_ms(start), _live_since(row)) if ms is not None]
    return at is not None and bool(since) and at < max(since)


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


def _reviewers(unit: UnitInput, plan: Sequence[RoundPlan], now: _Current, clean: bool, scope: _Scope) -> dict[str, Any]:
    """``items`` is ``None`` when who must review cannot be told (``state`` says why), and empty only when nobody does."""
    review = unit.row["specialist_review"]
    if review is None:
        return {"state": "not_applicable", "passed": 0, "total": 0, "items": []}
    if not review["reviewers"] and review["state"] != "not_applicable":
        return {"state": review["state"], "passed": None, "total": None, "items": None}
    settled = unit.row["merged"] or (unit.detail["change"] or {}).get("state") == "closed"
    clean = not settled and (clean or _review_is_past(review, plan, now, unit.row))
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


def _created_ms(unit: UnitInput) -> Optional[int]:
    times = [at[0] for at in unit.builds] + [c.get("created_at") for c in unit.row["cards"]]
    return min((ms for t in times if (ms := epoch_ms(t)) is not None), default=None)


def _revision(unit: UnitInput, plan: Sequence[RoundPlan], now: _Current, clean: bool, scope: _Scope) -> str:
    """Names the evidence the facts rest on: it moves when a run, a receipt, a review round or an attempt replaces another,
    never with a clock, a poll, a finished run or the lines changed."""
    def runs(card: Card) -> tuple[str, int]:
        cid = str(card.get("id"))
        return cid, len(scope.facts.runs.get(cid, ()))

    receipt, review = mv_receipt(unit.row), unit.row["specialist_review"] or {}
    decision = ((unit.retry or {}).get("detail") or {}).get("decision") or {}
    rests_on = [
        unit.row["key"], runs(now.build) if now.build is not None else None, now.moved, now.kept, clean,
        decision.get("id") if now.amended else None,
        [] if clean else [receipt.get("decision_id"), _live_since(unit.row), plan[now.at].head if plan else None,
                          [runs(c) for c in (plan[now.at].active if plan else ())], (review.get("round") or {}).get("id"),
                          [[r["id"], r["card_id"]] for r in review.get("reviewers") or ()]]]
    return "r_" + hashlib.sha256(json.dumps(rests_on, default=str).encode("utf-8")).hexdigest()[:16]


def _unit(unit: UnitInput, scope: _Scope) -> dict[str, Any]:
    plan = unit_plan(unit.row)
    now = _current(unit, plan, scope)
    stages, clean = _stages(unit, plan, now, scope)
    snapshot = change_snapshot(unit.row, scope.facts.meta.get("change_gates"))
    return {"created_ms": _created_ms(unit), "pr_status": _pr_status(unit, snapshot),
            "stages": [_served_stage(s) for s in stages], "rounds": _rounds(unit, plan, stages, now, clean, scope),
            "reviewers": _reviewers(unit, plan, now, clean, scope), "diff": _diff(plan, snapshot, scope.facts),
            "revision": _revision(unit, plan, now, clean, scope)}


def with_sidebar(units: Sequence[UnitInput], facts: WorkstreamFacts, allowed: Optional[int], panels: Panels,
                 countersigns: CountersignIndex) -> list[dict[str, Any]]:
    """Each Unit's detail with its ``sidebar``, in order."""
    results = {str(r.build.get("id")): mark for u in units
               for r, mark in zip(unit_plan(u.row), u.history.marks, strict=True) if r.build is not None}
    scope = _Scope(facts, allowed, panels, countersigns, {str(c.get("id")): c for c in facts.cards}, results,
                   assessments_after(facts.retry))
    return [{**u.detail, "sidebar": _unit(u, scope)} for u in units]
