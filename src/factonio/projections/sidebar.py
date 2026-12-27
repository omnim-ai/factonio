"""`/v2` Unit ``sidebar`` facts (pure, zero I/O): what the Desktop sidebar draws of one Unit, the same object on
`GET /v2/workstreams` and `GET /v2/workstreams/{workstream}`.

Presentation only, never an authorization. Every rule is another module's: stages are `workstream_units.stage_flow`, marks
`unit_history`'s, receipts `evidence.attribute`, Retry accounting `retry_charges`, assessments `retry_limit` and reviewers the
served `specialist_review`. This module only decides which of those facts belong to the round the Unit is in now. The Unit's
newest Build governs from the moment it is recorded, wherever its Card was grouped (a merge-only one keeps evidence while its
commit has not changed). A newer Mechanical Verification replaces Checks and nothing else: an AI or reviewer result stays until
a newer one, a new Build or a Specification amendment replaces it. A round that is over says only that it happened, and the last
one of a merged Unit keeps its result only while the review it landed on can be read. A retry that names no pull request owes
the reviewers of its Unit's entry that does. Missing evidence is ``unknown`` or ``None``, never a pass, a zero or idle work.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..metrics.workstream_summary import change_snapshot, chrono_key, norm_phase, unit_gate_snapshot
from ..metrics.workstream_summary.core import Panels, ts_seconds, unit_slug
from ..metrics.workstream_summary.evidence import RoundPlan, attribute, live_run, predates
from ..metrics.workstream_summary.holds import round_checks
from ..metrics.workstream_summary.units import CountersignIndex, countersigned_rounds, verify_panel_hold
from ..trail.change_diff import normalize_diff
from ..trail.reserved_rows import LandTry
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.retry_assessment import parse_retry_decision_stamp
from ..verification.retry_charges import unit_reruns
from .retry_limit import assessments_after
from .served import served_text
from .unit_history import UnitHistory, fold_marks, review_mark, round_mark, verify_state
from .workstream_units import (
    QUEUED, Card, WorkstreamFacts, attempt_timer, build_stage, card_stage, epoch_ms, mv_receipt, specialist_hold,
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
# What a required reviewer said; in any other state its review of a merged Change cannot be read.
_ANSWERED = frozenset({"pass", "reject", "crashed", "inconclusive"})
# What a box says in ``description`` (its accessible text): a past round only that it happened, any other result is unknown.
_ROUND_WORDS = {None: "earlier round", "pass": "passed", "fail": "failed", "warn": "passed with a warning or inconclusive", "running": "running",
                "pending": "not finished", "needs_input": "needs input"}
_ASSESSMENT_WORDS = {"pass": "assessment done", "warn": "assessment without a usable result", "running": "assessment running",
                     "pending": "assessment queued", "needs_input": "assessment needs input", "fail": "assessment blocked"}


class UnitInput(NamedTuple):
    """One Unit as `workstreams.project_view` projected it."""

    row: Row  # its `lifecycle_unit` row
    detail: Row  # its served detail
    history: UnitHistory


class _Scope(NamedTuple):
    """What every Unit of the Workstream reads, indexed once."""

    facts: WorkstreamFacts
    allowed: Optional[int]  # rounds a Unit may use: `max_rounds`
    panels: Panels
    countersigns: CountersignIndex
    cards: Mapping[str, Card]
    order: Mapping[str, Chrono]  # Card id -> its place on the board, archived Cards included
    builds: Mapping[str, Sequence[Chrono]]  # Unit key -> `_unit_builds`
    status: Mapping[str, Any]  # Build id -> its board status, archived Builds included
    held: Mapping[str, UnitInput]  # Build id -> the Unit row that holds it
    assessments: Mapping[str, Sequence[tuple[str, str]]]
    retries: Mapping[str, Row]  # `retry_limit.unit_views`
    changes: Mapping[str, UnitInput]  # newest Build id of a Unit -> its entry that has a Change, wherever that Build is
    leads: Mapping[str, Optional[UnitInput]]  # newest Build id of a Unit -> the entry that holds its newest Build still on the board


class _Current(NamedTuple):
    """The evidence governing a Unit now."""

    row: Row  # the Unit row without the results that are history
    last: RoundPlan  # the round whose checks count
    build: Optional[Card]  # the newest Build of the Unit
    retired: frozenset[str]  # reviewers whose newest attempt reviewed an older Build
    kept: bool  # only merge-only Builds came after that round, and its commit has not changed
    amended: bool  # an owner-chosen Specification amendment no Build has followed yet
    clean: bool  # nothing after Build can have a result yet
    moved: bool  # ``build`` is on another entry


# --- which round is current --------------------------------------------------------------------------------------


def _unit_builds(units: Sequence[UnitInput], facts: WorkstreamFacts, idents: Mapping[str, Ident],
                 stamped: Stamped) -> dict[str, list[Chrono]]:
    """Per Unit key every Build the board stamped for it, archived ones too, oldest first. `Retirements` knows a Build only
    by its Unit and Repository stamps together. A Build or an entry that names no Repository belongs to the Unit it stamps, as in
    the Retry accounting, unless Units of several Repositories share that stamp."""
    idents_of: dict[str, set[Ident]] = {}
    for ident in (*idents.values(), *stamped):
        idents_of.setdefault(ident[0], set()).add(ident)
    only = {slug: next(iter(found)) for slug, found in idents_of.items() if len(found) == 1}
    builds = {ident: [at for at, _ in found] for ident, found in stamped.items()}
    for build in facts.builds:
        if build.get("repo_stamp") is None and (owner := only.get(unit_slug(build) or "")) is not None:
            builds.setdefault(owner, []).append(chrono_key(build))
    out: dict[str, list[Chrono]] = {}
    for unit in units:
        key, cards = str(unit.row["key"]), unit.row["cards"]
        slugs = {s for c in cards if (s := unit_slug(c))}
        unnamed = unit.detail["change"] is None and len(slugs) == 1 and all(c.get("repo_stamp") is None for c in cards)
        mine = idents.get(key) or (only.get(slugs.pop()) if unnamed else None)
        out[key] = sorted(builds.get(mine, ())) if mine is not None else []
    return out


def _newest(unit: UnitInput, scope: _Scope) -> Optional[str]:
    builds = scope.builds[str(unit.row["key"])]
    return builds[-1][2] if builds else None


def _lead(unit: UnitInput, scope: _Scope) -> UnitInput:
    """The one entry that holds the newest Build of the Unit of ``unit`` that is still on the board."""
    return scope.leads.get(_newest(unit, scope) or "") or unit


def _linked(unit: UnitInput, scope: _Scope) -> Optional[UnitInput]:
    """The Unit's entry with a Change, for one that names none."""
    return scope.changes.get(_newest(unit, scope) or "") if unit.detail["change"] is None else None


def _view(unit: UnitInput, scope: _Scope) -> Optional[Row]:
    """The Retry-limit view of the Unit, the same on each of its entries and after its Change ended."""
    mine = {at[2] for at in scope.builds[str(unit.row["key"])]} or {str(c.get("id")) for c in unit.row["cards"]}
    return next((v for build, v in scope.retries.items() if build in mine), None)


def _amended(view: Optional[Row], build: Optional[Card], facts: WorkstreamFacts) -> bool:
    """Whether the Unit still waits for the Build its amendment asked for. Factonio stamps each such Build with the decision it
    follows. Only a Card stamped by nobody is told by the clock, and then not in the decision's own second."""
    detail = view["detail"] if view is not None else None
    if detail is None or detail["state"] != "amendment" and not (detail["state"] == "build_allowed" and detail["amendment"]):
        return False
    decision = detail["decision"] or {}
    if any(parse_retry_decision_stamp(t.get("body")) == decision.get("id") for t in (facts.retry.tasks if facts.retry else ())):
        return False
    decided, built = decision.get("decided_ms"), epoch_ms(build.get("created_at")) if build else None
    return decided is None or built is None or built < decided or build is not None and str(build.get("id")) in facts.retries.merge_only


def _proven_at(plan: Sequence[RoundPlan], merge_only: Collection[str]) -> int:
    """The round whose checks count: an earlier one while only merge-only Builds followed it and none has moved the commit it
    verified. A finished one proves that only by naming the same head."""
    at = len(plan) - 1
    while at > 0 and (later := plan[at]).build is not None and str(later.build.get("id")) in merge_only and not later.active \
            and (head := plan[at - 1].head) is not None \
            and (later.head == head or later.head is None and later.build.get("status") != "done"):
        at -= 1
    return at


def _governing(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> tuple[Optional[Card], bool]:
    """``(the Unit's newest Build, whether it is on another row)``. That one governs from the moment it is recorded: a late
    Card of an older Build never brings the older one back. Only a Card made for it, or one made after it was archived, does."""
    own, cards, builds = plan[-1].build, unit.row["cards"], scope.builds[str(unit.row["key"])]
    newest = builds[-1] if builds else None
    if newest is None or newest[2] in {str(c.get("id")) for c in cards} or own is not None and newest < chrono_key(own):
        return own, False
    status, older = scope.status.get(newest[2]), scope.status.keys() - {newest[2]}
    later = [c for c in cards if chrono_key(c) > newest]
    if status == "archived" and later or status == "done" and any(older.isdisjoint(map(str, c.get("parents") or ())) for c in later):
        return own, False
    return scope.cards.get(newest[2]), True


def _made_for(build: Optional[Card], round_id: Any, card_id: str, at: Optional[float], scope: _Scope) -> bool:
    """Whether a reviewer Card of a round recorded ``at`` reviews ``build``: the round names its Build, else the board's own
    order tells, and without the Card the time, though not within one second."""
    if build is None:
        return True
    named = scope.facts.links.rounds.get(str(round_id))
    if named in scope.status:
        return named == str(build.get("id"))
    placed = scope.order.get(card_id, None if at is None else (float(int(at)), -math.inf, ""))
    return placed is None or placed > chrono_key(build)


def _current(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> _Current:
    """What counts now: the round of the newest Build (`_governing`, `_proven_at`) and the reviewers whose newest attempt reviewed
    it. A merge or a close changes none of this, except that a merged Unit shows the review its landing names."""
    row, (build, moved), receipts = unit.row, _governing(unit, plan, scope), scope.facts.evidence.receipts
    amended = _amended(_view(unit, scope), build, scope.facts)
    at = _proven_at(plan, scope.facts.retries.merge_only)
    last, kept = plan[at], not moved and at < len(plan) - 1
    review = row["specialist_review"] or {}
    asked, reviewers = review.get("round") or {}, () if row["merged"] else review.get("reviewers") or ()
    retired = frozenset(r["id"] for r in reviewers if not _made_for(
        last.build, asked.get("id"), str(r["card_id"]), ts_seconds((r["attempts"] or [asked])[-1].get("ts")), scope))
    required = {r["id"] for r in reviewers if r["role"] == "required"}
    if required and required <= retired:
        row = {**row, "specialist_review": None}
    if kept:
        rounds = plan[:at + 1]
        signed = countersigned_rounds(str(row["key"]), plan, scope.facts.meta.get("governing_trail"), scope.panels,
                                      indexed=scope.countersigns)
        row = {**row, "cards": [c for r in rounds for c in r.cards], "round_plan": rounds,
               "checks": round_checks(attribute(rounds, receipts)), "panel_hold": verify_panel_hold(last.active, scope.panels),
               "countersigned": at in signed}
    checks = mv_receipt(row)
    if checks and not last.active and predates(last.build, checks.get("ts") or checks.get("started_at"), receipts):
        row = {**row, "checks": None}  # also one that failed, which `attribute` keeps because it holds landing
    clean = amended or moved or not kept and build is not None and card_stage(build) != "pass"
    return _Current(row, last, build, retired, kept, amended, clean, moved)


# --- stages -----------------------------------------------------------------------------------------------------


def _not_reached(row: Row) -> dict[str, Any]:
    return stage_row(row["stage"], row["label"], "pending")


def _stages(unit: UnitInput, now: _Current, scope: _Scope) -> list[dict[str, Any]]:
    """`_reached`; nothing of an ended Change still runs, whatever was last stored of it, so how that ended is ``unknown``."""
    stages = _reached(unit, now, scope)
    if now.moved or (unit.detail["change"] or {}).get("state") not in _SETTLED:
        return stages
    return [{**s, "status": UNKNOWN} if s["status"] == "running" else s for s in stages]


def _reached(unit: UnitInput, now: _Current, scope: _Scope) -> list[dict[str, Any]]:
    """The four stages: with the live Mechanical Verification clock, the recorded landing as the end of a merged Unit, and
    ``unknown`` for a stage a later one proves was reached but nothing records. A merge skips no stage by itself."""
    row, facts, landed = now.row, scope.facts, (unit.detail["change"] or {}).get("merged_ms")
    read = unit_gate_snapshot(row, facts.meta.get("change_gates"))
    asked = now.last.build if now.kept else now.build  # evidence a merge-only Build keeps is as old as the round it is of
    older = read is not None and predates(asked, read["snapshot"].get("checked_at"), facts.evidence.receipts)
    first, checks, ai, gate = unit.detail["stage_flow"] if row is unit.row and not older else \
        stage_flow(row, {**read, "stale": True} if read is not None and older else read, facts.attempts)
    build = _not_reached(first) if now.amended else stage_row(first["stage"], first["label"], *build_stage(now.build, facts.attempts))
    verified = bool(now.last.active)
    if now.clean or row["checks"] is None:
        checks = _not_reached(checks)
    if now.clean or not verified:
        ai = _not_reached(ai)
    if row["merged"]:
        gate = stage_row(gate["stage"], gate["label"], gate["status"], None if now.clean else gate["started_ms"],
                         gate["ended_ms"] if landed is None else landed)
    if now.clean:
        return [build, checks, ai, gate if row["merged"] else _not_reached(gate)]
    if build["status"] == "pending" and not now.kept and (verified or row["checks"] is not None or row["merged"]):
        build = {**build, "status": UNKNOWN}
    if checks["status"] == "pending" and row["checks"] is None and verified:
        checks = {**checks, "status": UNKNOWN}
    if checks["status"] == "running":
        checks = {**checks, "started_ms": epoch_ms(mv_receipt(row).get("started_at")), "ended_ms": None}
    early = checks["status"] not in _PASSED and ai["status"] not in _PASSED
    if not row["merged"] and (gate["status"] == "running" and early
                              or gate["status"] == "warn" and ai["status"] not in _PASSED and specialist_hold(row)):
        gate = _not_reached(gate)  # the Merge Gate is not reached before the checks end, whatever CI or a review still owes
    return [build, checks, ai, gate]


def _served_stage(stage: Row) -> dict[str, Any]:
    started, ended = stage["started_ms"], stage["ended_ms"]
    return {"stage": stage["stage"], "status": stage["status"], "started_ms": started, "ended_ms": ended,
            "duration_seconds": (ended - started) // 1000 if started is not None and ended is not None else None}


# --- rounds -----------------------------------------------------------------------------------------------------


class _Strip(NamedTuple):
    before: int  # rounds an earlier budget paid for
    rounds: list[list[str]]  # the Unit's own, oldest first: the status of each assessment that followed it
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


def _laid_out(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> _Strip:
    """The strip, in the order the board recorded what opened or followed each round. The Unit's own rounds are the first
    attempt and one per Retry it used (`UnitHistory.used`). A Build that cost none (a merge-only one, or one no rejection
    asked for) continues its round, an assessment follows the round it assessed, and a Retry the board no longer shows is still
    a round. The newest assessment is what an unsettled Unit waits for until a newer Card starts."""
    facts, row = scope.facts, unit.row
    order = {at[2]: at for at in scope.builds[str(row["key"])]}
    order.update({str(r.build.get("id")): chrono_key(r.build) for r in plan if r.build is not None})
    builds = sorted(order.values())
    entry = next((facts.budgets[at[2]] for at in reversed(builds) if at[2] in facts.budgets), None)  # as `retry_used` picks it
    counted = {str(i) for i in entry["card_ids"]} if entry is not None else None
    first = next((n for n, at in enumerate(builds) if counted is None or at[2] in counted), 0)
    before = sum(1 for n, at in enumerate(builds[:first]) if n == 0 or _charge(at[2], scope, None) != 0)
    builds = builds[first:]
    slug = unit_slug(scope.cards.get(builds[-1][2], {})) if builds else next((s for c in row["cards"] if (s := unit_slug(c))), None)
    reruns = unit_reruns(facts.retries, facts.workstream, slug)
    charges = [_charge(at[2], scope, counted) for at in builds[1:]]
    owed = unit.history.used - len(reruns or ()) - sum(c or 0 for c in charges)  # what the Cards on the board do not show
    events: list[tuple[Chrono, Optional[str]]] = []  # what opened a round (``None``) or the status of an assessment
    for at, charge in zip(builds[1:], charges, strict=True):
        if charge is None:
            charge, owed = (1, owed - 1) if owed > 0 else (0, owed)
        if charge:
            events.append((at, None))
    for rerun in reruns or ():  # a deleted Card leaves only the second its rerun was recorded in
        cid = str(rerun.get("card_id"))
        events.append((scope.order.get(cid, (float(int(ts_seconds(rerun.get("ts")) or 0)), math.inf, cid)), None))
    events += [(scope.order[cid], status) for at in builds for cid, status in scope.assessments.get(at[2], ())]
    events.sort(key=lambda e: e[0])
    rounds: list[list[str]] = [[] for _ in range(max(0, owed) + 1)]
    for _, assessed in events:
        if assessed is None:
            rounds.append([])
        else:
            rounds[-1].append(assessed)
    assessing = bool(rounds[-1]) and (_lead(unit, scope).detail["change"] or {}).get("state") not in _SETTLED
    return _Strip(before, rounds, reruns is not None, assessing and max(map(chrono_key, plan[-1].cards)) < events[-1][0])


def _current_result(unit: UnitInput, stages: Sequence[Row], items: Sequence[Row], now: _Current) -> str:
    """`unit_history.round_mark` of the stages and reviewers shown, with what its history never needs: the Merge Gate's own
    progress, and no warning for a review nobody asks for before the AI checks passed. ``unknown`` once nothing more can come, and
    where only a specialist review nobody can read keeps it from being better."""
    build, checks, _, gate = (str(s["status"]) for s in stages)
    change = (unit.detail["change"] or {}).get("state")
    if now.clean:
        return UNKNOWN if change in _SETTLED else fold_marks([build, "pending"])
    row, review = now.row, unit.row["specialist_review"] or {"state": "not_applicable"}
    required, clear = [i for i in items if i["role"] == "required"], review["state"] in SPECIALIST_CLEAR_STATES
    if change == "merged" and not (clear and all(i["state"] in _ANSWERED for i in required)):
        return UNKNOWN
    hold, signed = row["panel_hold"], row["countersigned"]
    checked = verify_state(now.last, hold, signed) in _PASSED
    reviews = review_mark([i for i in required if checked or i["state"] not in ("missing", "not_started")], review["state"] == "countersigned")
    mark = round_mark(now.last._replace(build=now.build), checks if row["checks"] is not None else None, hold, signed, reviews,
                      gate if gate in ("running", "fail") else None)
    unread = not clear and not required or any(i["state"] == "stale" for i in required)
    return UNKNOWN if unread and mark in ("pass", "warn") or change in _SETTLED and mark in ("pending", "running") else mark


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


def _last_result(unit: UnitInput, scope: _Scope) -> str:
    return next(str(b["result"] or UNKNOWN) for b in reversed(_unit(unit, scope)["rounds"]["boxes"]) if b["kind"] == "round")


def _rounds(unit: UnitInput, plan: Sequence[RoundPlan], stages: Sequence[Row], items: Sequence[Row], now: _Current,
            scope: _Scope) -> dict[str, Any]:
    before, laid, known, assessing = _laid_out(unit, plan, scope)
    live = (unit.detail["change"] or {}).get("state") not in _SETTLED
    boxes: list[dict[str, Any]] = []
    lead = _lead(unit, scope)
    for index, assessed in enumerate(laid, start=1):
        current = index == len(laid) and not assessing
        result = None if not current else _current_result(unit, stages, items, now) if live or lead is unit else _last_result(lead, scope)
        boxes.append({"kind": "round", "index": index, "result": result, "current": current})
        boxes += [{"kind": "assessment", "index": index, "result": status, "current": False} for status in assessed]
    if assessing:
        boxes[-1]["current"] = True
    allowed, count = scope.allowed, len(laid) if known else None
    label = _label(count, allowed, live, boxes[-1]["result"] if assessing else None)
    said = [(_ROUND_WORDS if b["kind"] == "round" else _ASSESSMENT_WORDS).get(b["result"], "result unknown")
            for b in [*[{"kind": "round", "result": None}] * before, *boxes]]
    hidden = len(boxes) - KEPT_BOXES if len(boxes) > SHOWN_BOXES else 0
    left = max(0, allowed - count) if live and allowed is not None and count is not None else 0
    return {"current": count, "allowed": allowed, "label": label, "description": f"{label}. {', '.join(said)}",
            "hidden": hidden + before, "boxes": boxes[hidden:] + [
                {"kind": "remaining", "index": len(laid) + n, "result": None, "current": False} for n in range(1, left + 1)]}


# --- reviewers --------------------------------------------------------------------------------------------------


def _accepted(shown: Row, review: Row) -> bool:
    return review["state"] == "countersigned" and shown["id"] in review["failing_reviewer_ids"]


def _reviewer(shown: Row, review: Row, clean: bool, scope: _Scope) -> dict[str, Any]:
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
    elif state == "pending" and len(shown["attempts"]) > 1:
        label = "Running again"
    elif state == "missing" and review["round"] is None:
        state, label = "not_started", "Not started"  # no round ever asked for it: not a result that went missing
    accepted = _accepted(shown, review)
    active, anchor = attempt_timer(scope.facts.attempts.get(str(shown["card_id"]), (None, None)))
    findings = shown["findings"] or ([shown["reason"]] if shown["reason"] and state != "pass" else [])
    return {**out, "state": state, "verdict": shown["verdict"], "label": label, "accepted": accepted,
            "blocks": required and state != "pass" and not accepted, "active_seconds": active, "anchor_epoch_ms": anchor,
            "first_finding": served_text(findings[0], FINDING_MAX_CHARS, scope.facts.host_roots) or findings[0][:FINDING_MAX_CHARS]
            if findings else None, "more_count": max(0, len(findings) - 1)}


def _reviewers(unit: UnitInput, now: _Current, scope: _Scope) -> dict[str, Any]:
    """``items`` is ``None`` when who must review cannot be told (``state`` says why), and empty only when nobody does. A retry
    that names no Change owes the reviewers its Unit's Change shows; none of them has started."""
    linked = _linked(unit, scope)
    review = (linked or unit).row["specialist_review"]
    if review is None:
        return {"state": "not_applicable", "passed": 0, "total": 0, "items": []}
    if not review["reviewers"] and review["state"] != "not_applicable":
        return {"state": review["state"], "passed": None, "total": None, "items": None}
    settled = unit.row["merged"] or (unit.detail["change"] or {}).get("state") == "closed"
    history = {r["id"] for r in review["reviewers"] if linked is not None or r["id"] in now.retired or now.clean}
    items = [_reviewer(r, review, r["id"] in history, scope) for r in review["reviewers"]]
    if settled:
        items = [{**i, "blocks": False} for i in items]  # nothing is left to block
    state = "not_started" if history and len(history) == len(items) else \
        "blocked" if any(i["role"] == "required" and i["id"] in history for i in items) else review["state"]
    return {"state": state, "passed": sum(1 for i in items if i["state"] == "pass" or i["accepted"]), "total": len(items),
            "items": items}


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


def _revision(unit: UnitInput, now: _Current, scope: _Scope) -> str:
    """Names the evidence the facts rest on: it moves when a receipt, a review round or an attempt replaces another, never with a
    clock, a poll or the lines changed."""
    def runs(card: Card) -> tuple[str, int]:
        cid = str(card.get("id"))
        return cid, len(scope.facts.runs.get(cid, ()))

    checks, review = mv_receipt(now.row), unit.row["specialist_review"] or {}
    decision = ((_view(unit, scope) or {}).get("detail") or {}).get("decision") or {}
    rests_on = [
        unit.row["key"], runs(now.build) if now.build is not None else None, now.kept, now.clean,
        decision.get("id") if now.amended else None,
        [] if now.clean else [checks.get("decision_id") or checks.get("started_at"), now.last.head,
                              [runs(c) for c in now.last.active],
                              [[r["id"], r["card_id"], (review.get("round") or {}).get("id")] for r in review.get("reviewers") or ()
                               if r["id"] not in now.retired]]]
    return "r_" + hashlib.sha256(json.dumps(rests_on, default=str).encode("utf-8")).hexdigest()[:16]


def _unit(unit: UnitInput, scope: _Scope) -> dict[str, Any]:
    plan, lead = unit_plan(unit.row), _lead(unit, scope)
    if lead is not unit and unit.detail["change"] is None:  # a later retry replaced this one
        return {**_unit(lead, scope), "created_ms": _created_ms(unit, scope), "pr_status": "none", "diff": None}
    now = _current(unit, plan, scope)
    reviewers = _reviewers(unit, now, scope)
    stages, snapshot = _stages(unit, now, scope), change_snapshot(unit.row, scope.facts.meta.get("change_gates"))
    return {"created_ms": _created_ms(unit, scope), "pr_status": _pr_status(unit, snapshot),
            "stages": [_served_stage(s) for s in stages], "rounds": _rounds(unit, plan, stages, reviewers["items"] or (), now, scope),
            "reviewers": reviewers, "diff": _diff(plan, snapshot, scope.facts),
            "revision": _revision(unit, now, scope)}


def with_sidebar(units: Sequence[UnitInput], facts: WorkstreamFacts, allowed: Optional[int], panels: Panels,
                 countersigns: CountersignIndex, idents: Mapping[str, Ident], stamped: Stamped, retries: Mapping[str, Row]
                 ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """``(each Unit's detail with its ``sidebar``, in order; by its own served key, that of the entry which holds the newest Build of
    its Unit (``leads``), and by that one what decides the Unit's state (``units``: `_applicable`))`` (``idents``, ``stamped``:
    `Retirements.units` and ``.builds``; ``retries``: `retry_limit.unit_views`)."""
    board = (*facts.builds, *(facts.retry.tasks if facts.retry is not None else ()), *facts.cards)
    plans = sorted(((u, unit_plan(u.row)) for u in units), key=lambda p: chrono_key(p[1][-1].build or {}))
    held = {str(r.build.get("id")): u for u, plan in plans for r in plan if r.build is not None}
    named = _unit_builds(units, facts, idents, stamped)
    changes = {named[str(u.row["key"])][-1][2]: u for u, _ in plans if u.detail["change"] is not None and named[str(u.row["key"])]}  # several: the one built last
    leads: dict[str, Optional[UnitInput]] = {}
    for found in named.values():
        if found and found[-1][2] not in leads:
            entries = (held.get(at[2]) for at in reversed(found))
            leads[found[-1][2]] = next((h for h in entries if h is not None and named[str(h.row["key"])][-1:] == found[-1:]), None)
    builds = (*(c for u in units for c in u.row["cards"] if norm_phase(c) == "build"), *facts.builds)
    status = {str(b.get("id")): b.get("status") for b in builds}
    scope = _Scope(facts, allowed, panels, countersigns, {str(c.get("id")): c for c in facts.cards},
                   {str(c.get("id")): chrono_key(c) for c in board}, named, status, held, assessments_after(facts.retry), retries, changes, leads)
    details = {u.detail["key"]: {**u.detail, "sidebar": _unit(u, scope)} for u in units}
    groups: dict[str, list[UnitInput]] = {}  # the entries of each Unit by the key of its lead, oldest Build first
    for unit, _ in plans:
        groups.setdefault(_lead(unit, scope).detail["key"], []).append(unit)
    return list(details.values()), {"leads": {u.detail["key"]: key for key, group in groups.items() for u in group}, "units": {
        key: _applicable(group, details, scope) for key, group in groups.items()}}


# --- what still applies to a Unit -------------------------------------------------------------------------------


def _deciding(lead: UnitInput, group: Sequence[UnitInput], scope: _Scope) -> tuple[UnitInput, Optional[str], Optional[str]]:
    """``(the entry whose evidence decides, how its Change ended when that settles the Unit, the board status of a Build that comes
    before all of that)``. A Build still to run or running displaces what came before it, and so does a blocked one until the Change
    it is on ends or a merge delivered the Unit. Else a merge of the newest Change settles it, then the newest pull request not known to
    have ended decides, then any other merge, then the close. One that nobody has read is not known to have ended."""
    plan, newest = unit_plan(lead.row), _linked(lead, scope) or lead
    build = _governing(lead, plan, scope)[0] or plan[-1].build or {}  # not the last on that row: another Repository's Unit can share its branch
    state, merged = (newest.detail["change"] or {}).get("state"), any((u.detail["change"] or {}).get("state") == "merged" for u in group)
    if build.get("status") in (*QUEUED, "running"):
        works = newest is not lead or state != "merged"
    else:
        works = card_stage(build) in ("fail", "needs_input") and (state not in _SETTLED or newest is not lead and not merged)
    if works:
        return lead, None, str(build.get("status"))
    if state not in _SETTLED:
        return lead, None, None
    if state == "closed":
        # A local branch older than a pull request of its Unit is that one's past, not another Change.
        changed = [(u, u.detail["change"]["state"]) for u in reversed(group) if u.detail["change"] is not None]
        unsettled = next((u for u, ended in changed if u.row["kind"] == "pr" and ended not in _SETTLED), None)
        if unsettled is not None:
            own = unit_plan(unsettled.row)[-1].build or {}
            return unsettled, None, str(own.get("status")) if own.get("status") in (*QUEUED, "running") or card_stage(own) in ("fail", "needs_input") else None
        newest, state = next(((u, ended) for u, ended in changed if ended == "merged"), (newest, state))
    return newest, state, None


def _retired_at(unit: UnitInput, scope: _Scope) -> Optional[Chrono]:
    """The newest archived Build of the Unit after the newest one on ``unit``, unless a Card of ``unit`` was made since: it retired what
    ``unit`` had come to, though nobody will run it."""
    own = chrono_key(unit_plan(unit.row)[-1].build or {})
    found = next((at for at in reversed(scope.builds[str(unit.row["key"])]) if at > own and scope.status.get(at[2]) == "archived"), None)
    return None if found is None or any(chrono_key(c) > found for c in unit.row["cards"]) else found


def _own_evidence(unit: UnitInput, scope: _Scope, retired: bool) -> dict[str, Any]:
    """The stages and reviewers of the Change of ``unit`` itself, which a later Build of its Unit elsewhere clears from its entry.
    ``retired``: its results are history, so they stay ``unknown``, and only what never had one is still not reached."""
    plan, key = unit_plan(unit.row), str(unit.row["key"])
    own = chrono_key(plan[-1].build or {})
    alone = scope._replace(builds={key: [at for at in scope.builds[key] if at <= own]})
    now = _current(unit, plan, alone)
    stages, reviewers = [_served_stage(s) for s in _stages(unit, now, alone)], _reviewers(unit, now, alone)["items"] or []
    if retired:
        checked = {"ai_verification": bool(plan[-1].active), "mechanical_verification": stages[1]["status"] not in (*_PASSED, "pending", "running")}
        stages, reviewers = [{**s, "status": UNKNOWN} if checked.get(s["stage"]) else s for s in stages], []
    return {"stages": stages, "reviewers": reviewers}


def _applicable(group: Sequence[UnitInput], details: Mapping[str, Row], scope: _Scope) -> dict[str, Any]:
    """What decides the state of the Unit of the entries ``group`` (oldest Build first), by served key: its ``entries`` whose workers
    count, the one that decides (``by``) with its ``stages`` and ``reviewers``, how the Unit ``ended``, whether a later retry was closed
    (``closed_retry``), the status of its current ``build``, when an archived Build ``retired`` its results, and the Retry-limit
    ``step`` the Unit is at, which `retry_limit.view_of` hides once the entry that holds it ended."""
    lead = _lead(group[-1], scope)
    by, ended, build = _deciding(lead, group, scope)
    retired = _retired_at(by, scope) if build is None and ended is None else None
    side, view = details[by.detail["key"]]["sidebar"], _view(lead, scope)
    evidence = _own_evidence(by, scope, retired is not None) if by is not lead or retired is not None else \
        {"stages": side["stages"], "reviewers": side["reviewers"]["items"] or []}
    newest = (_linked(lead, scope) or lead) if ended is not None else by
    entries = group[group.index(by) + 1:] if ended == "merged" and by is not newest else group  # what is left of a merged Change does not reopen it
    return {"entries": [u.detail["key"] for u in entries], "by": by.detail["key"], "ended": ended, "delivered": ended == "merged" and by is newest,
            "closed_retry": ended is None and by is not lead, "build": build, "retired_ms": None if retired is None else epoch_ms(retired[0]),
            "step": view["detail"] if view is not None and view["detail"]["featured"] else None,
            "round": details[lead.detail["key"]]["sidebar"]["rounds"]["current"], **evidence}


def _at_work(unit: Row, views: Sequence[Row], cards: Mapping[str, Card], reviewing: Mapping[str, Sequence[Card]], facts: WorkstreamFacts) -> dict[str, list[Any]]:
    """By Card id ``[phase, since when]`` of each Card of the entry that really runs, an assessment or amendment by its badge (``views``:
    its `retry_limit.unit_views`), a reviewer also of an earlier round, which its newest review no longer lists (``reviewing``: by Build),
    and of a local check run of any of its rounds."""
    review = unit["specialist_review"] or {}
    mine = [(norm_phase(c), c) for c in unit["cards"]] + [
        ("verify-specialist", cards.get(str(r["card_id"]), {})) for r in review.get("reviewers") or ()] + [
        ("verify-specialist", c) for build in unit["cards"] for c in reviewing.get(str(build.get("id")), ())] + [
        (live["badge"], cards.get(live["card_id"], {})) for v in views if (live := v["live"]) is not None]
    out: dict[str, list[Any]] = {str(c["id"]): [str(phase), attempt_timer(facts.attempts.get(str(c["id"]), (None, None)))[1]]
                                 for phase, c in mine if c.get("status") == "running"}
    runs = [live[1] for r in unit_plan(unit) if (live := live_run(r, facts.evidence.receipts)) is not None]
    return {**out, **{f"checks:{run.get('started_at')}": ["mechanical", epoch_ms(run.get("started_at"))] for run in runs}}


def _landing(tries: Sequence[LandTry]) -> dict[str, Optional[int]]:
    """When the forge last accepted a merge (``queued_ms``), when one was last sent since that nobody could confirm (``sent_ms``)
    and when the last try was refused (``refused_ms``). A refusal answers neither of the others: it may be of a gate nobody could
    read."""
    queued = next((t for t in reversed(tries) if t.result == "queued"), None)
    sent = next((t for t in reversed(tries) if t.unconfirmed or t is queued), None)
    refused = tries[-1] if tries[-1].result in ("refused", "unconfirmed") else None
    return {"queued_ms": epoch_ms(queued.ts) if queued else None, "sent_ms": epoch_ms(sent.ts) if sent and sent.unconfirmed else None,
            "refused_ms": epoch_ms(refused.ts) if refused else None}


def recorded(units: Sequence[Row], keys: Sequence[str], retries: Mapping[str, Row], facts: WorkstreamFacts) -> dict[str, Any]:
    """What `sidebar_state.states` needs beyond the detail and `with_sidebar`, by served entry key: those whose Verify passed its
    checks and is creating its Cards (``verifying``), those whose last read listed only some CI checks (``cut``), the recorded
    tries to land each at its head (``landing``), what runs (``working``) and the id and status of each reviewer's Card (``reviews``);
    and by Card id the Unit a reviewer, assessment or amendment works for (``helps``): the Inbox knows none for those."""
    landing, working, reviews, helps, verifying, cut = dict[str, Any](), dict[str, Any](), dict[str, Any](), dict[str, str](), [], []
    cards = {str(c.get("id")): c for c in facts.cards}
    reviewing: dict[str, list[Card]] = {}
    for card in facts.cards:
        for parent in (card.get("parents") or ()) if card.get("status") == "running" and norm_phase(card) == "verify-specialist" else ():
            reviewing.setdefault(str(parent), []).append(card)
    tried: dict[tuple[Any, ...], list[LandTry]] = {}
    for t in facts.land_tries:
        if epoch_ms(t.ts) is not None:
            tried.setdefault((t.head_sha, t.change_id, t.repo), []).append(t)
    for unit, key in zip(units, keys, strict=True):
        last, gate = unit_plan(unit)[-1], unit_gate_snapshot(unit, facts.meta.get("change_gates"))
        if live_run(last, facts.evidence.receipts, handoff=True) is not None:
            verifying.append(key)
        if gate is not None and (gate["snapshot"].get("ci") or {}).get("checks_truncated") is True:
            cut.append(key)
        if tries := tried.get((last.head, unit["number"], str(unit["repo"]).lower())):
            landing[key] = _landing(tries)
        views = [v for c in unit["cards"] if (v := retries.get(str(c.get("id")))) is not None]
        working[key] = _at_work(unit, views, cards, reviewing, facts)
        reviewers = (unit["specialist_review"] or {}).get("reviewers") or ()
        reviews[key] = {r["id"]: [r["card_id"], cards.get(str(r["card_id"]), {}).get("status")] for r in reviewers}
        helps.update({str(cid): key for cid in (*(r["card_id"] for r in reviewers), *((v["item"] or {}).get("card_id") for v in views),
                                                *((v["detail"]["amendment"] or {}).get("id") for v in views)) if cid})
    return {"landing": landing, "verifying": verifying, "cut": cut, "working": working, "reviews": reviews, "helps": helps}
