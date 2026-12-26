"""`/v2` Unit ``sidebar`` facts (pure, zero I/O): what the Desktop sidebar draws of one Unit, the same object on
`GET /v2/workstreams` and `GET /v2/workstreams/{workstream}`.

Presentation only, never an authorization. Every rule is another module's: stages are `workstream_units.stage_flow`, marks
`unit_history`'s, Retry accounting `retry_charges`, assessments `retry_limit` and reviewers the served `specialist_review`.
This module only decides which of those facts belong to the round the Unit is in now. The Unit's newest Build governs from
the moment it is recorded, wherever its Card was grouped (a merge-only one keeps evidence while its commit has not changed),
and so does its newest local Mechanical Verification run, read from what Mechanical Verification recorded
(`live_progress.LOCAL_RUN_KEY`), never worked out from its results. Each check Card and reviewer attempt is then judged on its
own. A round that is over reads what its own checks and required reviews had said by then, never what the owner accepted. A
retry that names no pull request owes the reviewers of its Unit's entry that does. Missing evidence is ``unknown`` or ``None``,
never a pass, a zero or idle work.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..metrics.workstream_summary import change_snapshot, chrono_key, norm_phase, unit_gate_snapshot
from ..metrics.workstream_summary.core import Panels, ts_seconds, unit_slug
from ..metrics.workstream_summary.evidence import RoundPlan, RoundReceipts, active_checks, attribute, card_target_heads
from ..metrics.workstream_summary.holds import receipt_status, round_checks
from ..metrics.workstream_summary.units import CountersignIndex, block_display, countersigned_rounds, verify_panel_hold
from ..trail.change_diff import normalize_diff
from ..trail.live_progress import LOCAL_RUN_KEY
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.retry_charges import unit_reruns
from .retry_limit import assessments_after
from .served import served_text
from .specialists import RECORDED_ROUNDS
from .unit_history import REVIEWER_MARKS, UnitHistory, fold_marks, verify_state
from .workstream_units import (
    CHECK_STAGE, QUEUED, Card, WorkstreamFacts, attempt_timer, build_stage, card_stage, epoch_ms, mv_receipt, specialist_hold,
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
_OWED = "owed"  # a reviewer whose result is still to come, whatever an older one said
# What a required review gave a round that is over; any other state is a result nobody can read.
_REVIEWED = {"pass": "pass", "reject": "fail", "crashed": "fail", "inconclusive": "warn"}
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
    status: Mapping[str, Any]  # Build id -> its board status, archived Builds included
    rounds: Mapping[str, tuple[UnitInput, Sequence[RoundPlan], int]]  # Build id -> its round, whichever Unit row holds it
    assessments: Mapping[str, Sequence[tuple[str, str]]]
    changes: Mapping[str, UnitInput]  # newest Build id of a Unit -> its entry that has a Change, wherever that Build is


class _Current(NamedTuple):
    """The evidence governing a Unit now."""

    row: Row  # the Unit row without the results that are history
    last: RoundPlan  # the round whose checks count, without them too
    build: Optional[Card]  # the newest Build of the Unit
    run: Optional[Row]  # the receipt of the governing local run (`_local_run`)
    since: Optional[float] = None  # when that run started (epoch s); ``None``: not recorded, so it retires nothing
    retired: frozenset[str] = frozenset()  # reviewers whose controlling attempt is history
    bare: bool = False  # the run retired results and no check of its own has started
    kept: bool = False  # only merge-only Builds came after that round, and its commit has not changed
    amended: bool = False  # an owner-chosen Specification amendment no Build has followed yet
    clean: bool = False  # nothing after Build can have a result yet


class _Close(NamedTuple):
    """When a round was over: nothing recorded from then on changes how it ended."""

    at: float  # epoch s, exclusive
    order: Chrono  # the place on the board of what closed it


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


def _newest(unit: UnitInput, scope: _Scope) -> Optional[str]:
    builds = scope.builds[str(unit.row["key"])]
    return builds[-1][2] if builds else None


def _lead(unit: UnitInput, scope: _Scope) -> UnitInput:
    """The entry that holds the newest Build of ``unit``, itself when the board shows none."""
    newest = _newest(unit, scope)
    lead = scope.rounds.get(newest or "", (unit,))[0]
    return lead if _newest(lead, scope) == newest else unit


def _linked(unit: UnitInput, scope: _Scope) -> Optional[UnitInput]:
    """The Unit's entry with a Change, for one that names none."""
    return scope.changes.get(_newest(unit, scope) or "") if unit.detail["change"] is None else None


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


def _governing(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> tuple[Optional[Card], bool]:
    """``(the Unit's newest Build, whether it is on another row)``. That one governs from the moment it is recorded: a late
    Card of an older Build never brings the older one back. Only a Card made for it, or one made after it was archived, does."""
    own, cards, builds = plan[-1].build, unit.row["cards"], scope.builds[str(unit.row["key"])]
    newest = builds[-1] if builds else None
    if newest is None or (unit.detail["change"] or {}).get("state") in _SETTLED \
            or newest[2] in {str(c.get("id")) for c in cards} or own is not None and newest < chrono_key(own):
        return own, False
    status, older = scope.status.get(newest[2]), scope.status.keys() - {newest[2]}
    later = [c for c in cards if chrono_key(c) > newest]
    if status == "archived" and later or status == "done" and any(older.isdisjoint(map(str, c.get("parents") or ())) for c in later):
        return own, False
    return scope.cards.get(newest[2]), True


def _started(run: Row) -> Optional[float]:
    """When the local checks of a recorded or live run started, as Mechanical Verification recorded it."""
    said = (run.get("check_groups") or {}).get("harness") if run.get("live") is True else run.get(LOCAL_RUN_KEY)
    return ts_seconds((said or {}).get("started_at"))


def _local_run(found: RoundReceipts) -> Optional[Row]:
    """The receipt of a round's governing local run. A live one governs once its local checks started: until then it only
    reads CI, and may still reuse the run recorded before it."""
    last = found.governing
    if last is None or last.get("live") is not True or _started(last) is not None:
        return last
    return next((r for r in reversed(found.earlier) if r.get("head_sha") == last.get("head_sha")), None)


def _created(card: Card, scope: _Scope) -> Optional[float]:
    """When a check Card was created: as its Verify round recorded it, else the second the board keeps."""
    return ts_seconds(scope.facts.recorded.get(str(card.get("id"))) or card.get("created_at"))


def _made_for(build: Optional[Card], card: Optional[Card], at: Optional[float], scope: _Scope) -> bool:
    """Whether a reviewer Card, asked for ``at``, reviews ``build``: its own parent says so, else the time does."""
    if build is None:
        return True
    linked = scope.status.keys() & set(map(str, (card or {}).get("parents") or ()))
    start = ts_seconds(build.get("created_at"))
    return str(build.get("id")) in linked if linked else at is None or start is None or at >= start


def _decided(unit: UnitInput, scope: _Scope) -> Row:
    """The review as its gate decided it, with every attempt."""
    return (scope.facts.specialist_reviews.get(str(unit.row["key"])) or {}).get("review") or {}


def _open_since(card: Optional[Card], at: float) -> bool:
    """Whether ``card`` had no result yet ``at``."""
    done = ts_seconds(card.get("completed_at")) if card is not None else None
    return card is not None and (card.get("status") not in ("done", "archived") or done is not None and done >= at)


def _in_force(attempts: Any, at: float) -> Row:
    """The newest of a reviewer's ``attempts`` recorded before ``at``."""
    return next((a for a in reversed(attempts or ()) if (ts_seconds(a.get("ts")) or 0) < at), {})


def _current(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> _Current:
    """What counts now. A check Card or reviewer attempt older than the governing run is history, unless the run did not
    fail and one of them had no result yet when it started: Verify then hands that whole round back
    (`verification.rounds.decide_round`) and creates no other."""
    row, (build, moved) = unit.row, _governing(unit, plan, scope)
    amended = _amended(unit.retry, build)
    at = _proven_at(plan, len(plan) - 1, scope)
    rounds, last, kept = plan[:at + 1], plan[at], not moved and at < len(plan) - 1
    found = attribute(rounds, scope.facts.evidence.receipts)
    run = _local_run(found[-1])
    since = None if row["merged"] or run is None else _started(run)
    review, settled = row["specialist_review"] or {}, row["merged"] or (unit.detail["change"] or {}).get("state") == "closed"
    asked, reviewers = (review.get("round") or {}).get("ts"), review.get("reviewers") or ()
    attempts = {r.get("id"): r.get("attempts") for r in _decided(unit, scope).get("reviewers") or ()}
    times = {r["id"]: ts_seconds((attempts.get(r["id"]) or [{"ts": asked}])[-1].get("ts")) for r in reviewers}
    older = {r["id"] for r in reviewers if since is not None and (t := times[r["id"]]) is not None and t < since}
    old = {str(c.get("id")) for c in last.active if since is not None and (t := _created(c, scope)) is not None and t < since}
    if since is not None and run is not None and receipt_status(run) != "fail" and len(old) == len(last.active):
        asked_of = (_in_force(attempts.get(r["id"]), since).get("card_id") or r["card_id"] for r in reviewers)
        if any(_open_since(c, since) for c in (*last.active, *(scope.cards.get(str(cid)) for cid in asked_of))):
            old, older = set(), set()
    retired = older if settled else older | {
        r["id"] for r in reviewers if not _made_for(last.build, scope.cards.get(str(r["card_id"])), times[r["id"]], scope)}
    active = tuple(c for c in last.active if str(c.get("id")) not in old)
    bare = run is not None and run.get("live") is True or bool(old or older) and not active
    clean = amended or moved or not kept and not row["merged"] and build is not None and card_stage(build) != "pass"
    if kept or old or retired:
        signed = at in countersigned_rounds(str(row["key"]), plan, scope.facts.meta.get("governing_trail"), scope.panels,
                                            indexed=scope.countersigns) if kept else row["countersigned"]
        required = {r["id"] for r in reviewers if r["role"] == "required"}
        last = last._replace(cards=tuple(c for c in last.cards if str(c.get("id")) not in old), active=active)
        row = {**row, "cards": [c for r in (*rounds[:-1], last) for c in r.cards], "round_plan": (*rounds[:-1], last),
               "round_receipts": found, "checks": round_checks(found), "panel_hold": verify_panel_hold(active, scope.panels),
               "countersigned": bool(signed and active),
               "specialist_review": None if required and required <= retired else row["specialist_review"]}
    return _Current(row, last, build, run, since, frozenset(retired), bare, kept, amended, clean)


# --- stages -----------------------------------------------------------------------------------------------------


def _not_reached(row: Row) -> dict[str, Any]:
    return stage_row(row["stage"], row["label"], "pending")


def _stages(unit: UnitInput, now: _Current, scope: _Scope) -> list[dict[str, Any]]:
    """The four stages: with the live Mechanical Verification clock, the recorded landing as the end of a merged Unit, and
    ``unknown`` for a stage a later one proves was reached but nothing records."""
    row, facts, landed = now.row, scope.facts, (unit.detail["change"] or {}).get("merged_ms")
    first, checks, ai, gate = unit.detail["stage_flow"] if row is unit.row else \
        stage_flow(row, unit_gate_snapshot(row, facts.meta.get("change_gates")), facts.attempts)
    build = stage_row(first["stage"], first["label"], *build_stage(now.build, facts.attempts))
    if now.clean:
        return [*map(_not_reached, (first, checks, ai, gate))] if now.amended else [build, *map(_not_reached, (checks, ai, gate))]
    verified = bool(now.last.active)
    if build["status"] == "pending" and not now.kept and (verified or row["checks"] is not None or row["merged"]):
        build = {**build, "status": UNKNOWN}
    if checks["status"] == "pending" and row["checks"] is None and verified:
        checks = {**checks, "status": UNKNOWN}
    if checks["status"] == "running":
        checks = {**checks, "started_ms": epoch_ms(mv_receipt(row).get("started_at")), "ended_ms": None}
    early = checks["status"] not in _PASSED and ai["status"] not in _PASSED
    if now.bare or gate["status"] == "running" and early \
            or gate["status"] == "warn" and ai["status"] not in _PASSED and specialist_hold(row):
        gate = _not_reached(gate)  # the Merge Gate is not reached before the checks end, whatever CI or a review still owes
    if row["merged"] and landed is not None:
        gate = stage_row(gate["stage"], gate["label"], gate["status"], gate["started_ms"], landed)
    return [build, checks, ai, gate]


def _served_stage(stage: Row) -> dict[str, Any]:
    started, ended = stage["started_ms"], stage["ended_ms"]
    return {"stage": stage["stage"], "status": stage["status"], "started_ms": started, "ended_ms": ended,
            "duration_seconds": (ended - started) // 1000 if started is not None and ended is not None else None}


# --- rounds -----------------------------------------------------------------------------------------------------


class _Box:
    """One round while the strip is laid out: the Builds it holds, its result once it is over, and the status of each
    assessment that followed it."""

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


def _review_mark(required: Sequence[tuple[str, bool]], checked: bool) -> Optional[str]:
    """The mark of the current round's ``required`` reviewers' ``(state, accepted)``; ``None`` once all passed or none is
    required. One nobody asked for yet is missing evidence only once the AI checks before it passed (``checked``)."""
    marks = ["warn" if accepted else "pending" if state == _OWED or state in ("missing", "not_started") and not checked
             else REVIEWER_MARKS.get(state, "fail") for state, accepted in required]
    present = [m for m in marks if m is not None]
    return fold_marks(present) if present else None


def _reviewed(build: Optional[Card], shown: Row) -> bool:
    """Whether the recorded round ``shown`` verified ``build``: it says so, else the time does."""
    if build is None or shown["build"]:
        return build is None or shown["build"] == str(build.get("id"))
    return (ts_seconds(shown["ts"]) or 0) >= (ts_seconds(build.get("created_at")) or 0)


def _reviews_then(unit: UnitInput, build: Optional[Card], close: _Close, scope: _Scope) -> list[str]:
    """What each required reviewer had said by the end of a round, in the newest review of ``build`` recorded before it;
    ``unknown`` for a result still owed or unreadable, and for a review that applies but is not recorded."""
    review = _decided(unit, scope)
    shown = next((r for r in review.get(RECORDED_ROUNDS) or () if (ts_seconds(r["ts"]) or 0) < close.at and _reviewed(build, r)),
                 {"required": None})  # newest first
    if shown["required"] is None:
        return [UNKNOWN] if review else []
    forced = [_in_force(attempts, close.at) for attempts in shown["required"]]
    return [UNKNOWN if _open_since(scope.cards.get(str(a.get("card_id"))), close.at) else _REVIEWED.get(str(a.get("state")), UNKNOWN)
            for a in forced]


def _before(plan: RoundPlan, close: _Close) -> RoundPlan:
    """``plan`` without the Cards recorded later, which may even name another commit."""
    active = active_checks([c for c in plan.cards if chrono_key(c) < close.order])
    heads = set[str]().union(*(card_target_heads(c) for c in (plan.build, *active) if c is not None))
    return plan._replace(active=active, head=next(iter(heads)) if len(heads) == 1 else None)


def _result_then(unit: UnitInput, plan: Sequence[RoundPlan], at: int, close: _Close, scope: _Scope) -> str:
    """How round ``at`` of ``plan`` had ended when it was over, from all of its evidence recorded by then."""
    rounds = [_before(r, close) for r in plan[:at + 1]]
    rounds = rounds[:_proven_at(rounds, at, scope) + 1]
    last, active, found = rounds[-1], rounds[-1].active, attribute(rounds, scope.facts.evidence.receipts)[-1]
    told = [r for r in (*found.earlier, found.governing) if r is not None and r.get("live") is not True
            and r.get("head_sha") == last.head and (ts_seconds(r.get("ts")) or math.inf) < close.at]
    late = {str(c.get("id")) for c in active if not block_display(c) and _open_since(c, close.at)}
    active = tuple({**c, "status": "todo", "verdict": None} if str(c.get("id")) in late else c for c in active)
    then = last._replace(cards=(*([last.build] if last.build is not None else []), *active), active=active)
    ai = verify_state(then, None if late else verify_panel_hold(active, scope.panels), False)  # never what the owner accepted
    reviews = _reviews_then(unit, last.build, close, scope)
    build = plan[at].build
    mark = fold_marks([card_stage(build) if build is not None else "pending",
                       CHECK_STAGE.get(receipt_status(told[-1]), "pending") if told else "pending", ai,
                       *(r for r in reviews if r != UNKNOWN)])
    return UNKNOWN if mark in ("pending", "running") or UNKNOWN in reviews and mark in ("pass", "warn") else mark


def _settle(box: _Box, close: _Close, unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> None:
    """Settle ``box``, whose round is over: by the newest of its Builds the board still shows."""
    if box.result is None:
        held = next((scope.rounds[b] for b in reversed(box.builds) if b in scope.rounds), None)
        found = held or (None if box.builds else (unit, plan, 0))
        box.result = _result_then(*found, close, scope) if found is not None else UNKNOWN


def _at(order: Chrono) -> _Close:
    return _Close(order[0] + 1, order)  # the board dates its Cards to the second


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
    for box, after in zip(before, [*(b.builds[0] for b in before[1:]), *(at[2] for at in builds[:1])], strict=False):
        _settle(box, _at(order[after]), unit, plan, scope)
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
    for at, kind, what in events:
        if kind == "rerun":
            close = _Close(ts_seconds((reruns or ())[what].get("ts")) or at[0], at)
            _settle(boxes[-1], close, unit, plan, scope)
            boxes.append(_Box(boxes[-1].builds[-1] if boxes[-1].builds else None))
        elif kind == "retry":
            _settle(boxes[-1], _at(at), unit, plan, scope)
            boxes.append(_Box(what))
        else:
            (boxes[-1].builds if kind == "build" else boxes[-1].assessments).append(what)
    assessing = bool(events) and events[-1][1] == "assessment"
    if assessing:  # unless a Verify started since
        at = events[-1][0]
        assessing = max(map(chrono_key, plan[-1].cards)) < at and (now.since is None or int(now.since) <= at[0])
    if assessing:  # the assessed round is over, with all it has recorded
        _settle(boxes[-1], _Close(math.inf, (math.inf, math.inf, "")), unit, plan, scope)
    return _Strip(before, boxes, reruns is not None, assessing)


def _current_result(unit: UnitInput, stages: Sequence[Row], now: _Current) -> str:
    """The mark of the stages and required reviewers shown."""
    build, checks, _, gate = (str(s["status"]) for s in stages)
    if now.clean:
        return fold_marks([build, "pending"])
    row, review = now.row, unit.row["specialist_review"] or {"state": "not_applicable", "reviewers": ()}
    ai = verify_state(now.last, row["panel_hold"], row["countersigned"])
    reviews = _review_mark([(_OWED, False) if r["id"] in now.retired else (r["state"], _accepted(r, review))
                            for r in review["reviewers"] if r["role"] == "required"], ai in _PASSED)
    if reviews is None and review["state"] not in SPECIALIST_CLEAR_STATES:
        reviews = _review_mark([("missing", False)], ai in _PASSED)
    mark = fold_marks([card_stage(now.build) if now.build is not None else "pending", checks if row["checks"] is not None else "pending",
                       ai, reviews, gate if gate in ("running", "fail") else None])
    return UNKNOWN if mark == "pending" and (unit.detail["change"] or {}).get("state") in _SETTLED else mark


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
    return next(str(b["result"]) for b in reversed(_unit(unit, scope)["rounds"]["boxes"]) if b["kind"] == "round")


def _rounds(unit: UnitInput, plan: Sequence[RoundPlan], stages: Sequence[Row], now: _Current, scope: _Scope) -> dict[str, Any]:
    before, laid, known, assessing = _laid_out(unit, plan, now, scope)
    live = (unit.detail["change"] or {}).get("state") not in _SETTLED
    boxes: list[dict[str, Any]] = []
    lead = _lead(unit, scope)
    for index, box in enumerate(laid, start=1):
        result = box.result or (_current_result(unit, stages, now) if live or lead is unit else _last_result(lead, scope))
        boxes.append({"kind": "round", "index": index, "result": result, "current": index == len(laid) and not assessing})
        boxes += [{"kind": "assessment", "index": index, "result": status, "current": False} for status in box.assessments]
    if assessing:
        boxes[-1]["current"] = True
    allowed, count = scope.allowed, len(laid) if known else None
    label = _label(count, allowed, live, boxes[-1]["result"] if assessing else None)
    said = [(_ROUND_WORDS if b["kind"] == "round" else _ASSESSMENT_WORDS).get(b["result"], "result unknown")
            for b in [*({"kind": "round", "result": b.result} for b in before), *boxes]]
    hidden = len(boxes) - KEPT_BOXES if len(boxes) > SHOWN_BOXES else 0
    left = max(0, allowed - count) if live and allowed is not None and count is not None else 0
    return {"current": count, "allowed": allowed, "label": label, "description": f"{label}. {', '.join(said)}",
            "hidden": hidden + len(before), "boxes": boxes[hidden:] + [
                {"kind": "remaining", "index": len(laid) + n, "result": None, "current": False} for n in range(1, left + 1)]}


# --- reviewers --------------------------------------------------------------------------------------------------


def _accepted(shown: Row, review: Row) -> bool:
    return review["state"] == "countersigned" and shown["id"] in review["failing_reviewer_ids"]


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
    raw = {str(r.get("id")): r for r in _decided(unit, scope).get("reviewers") or ()}
    history = {r["id"] for r in review["reviewers"] if linked is not None or r["id"] in now.retired or now.clean and not settled}
    items = [_reviewer(r, raw.get(r["id"], {}), review, r["id"] in history, scope) for r in review["reviewers"]]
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
    """Names the evidence the facts rest on: it moves when a run, a review round or an attempt replaces another, never with a
    clock, a poll, a CI result read again, a finished run or the lines changed."""
    def runs(card: Card) -> tuple[str, int]:
        cid = str(card.get("id"))
        return cid, len(scope.facts.runs.get(cid, ()))

    run, review = now.run or {}, unit.row["specialist_review"] or {}
    said = run.get(LOCAL_RUN_KEY) or {}
    decision = ((unit.retry or {}).get("detail") or {}).get("decision") or {}
    rests_on = [
        unit.row["key"], runs(now.build) if now.build is not None else None, now.kept, now.clean,
        decision.get("id") if now.amended else None,
        [] if now.clean else [_started(run) or said.get("reuses") or run.get("decision_id"), now.last.head,
                              [runs(c) for c in now.last.active],
                              [[r["id"], r["card_id"], (review.get("round") or {}).get("id")] for r in review.get("reviewers") or ()
                               if r["id"] not in now.retired]]]
    return "r_" + hashlib.sha256(json.dumps(rests_on, default=str).encode("utf-8")).hexdigest()[:16]


def _unit(unit: UnitInput, scope: _Scope) -> dict[str, Any]:
    plan, lead = unit_plan(unit.row), _lead(unit, scope)
    if lead is not unit and unit.detail["change"] is None:  # a later retry replaced this one
        return {**_unit(lead, scope), "created_ms": _created_ms(unit, scope), "pr_status": "none", "diff": None}
    now = _current(unit, plan, scope)
    stages, snapshot = _stages(unit, now, scope), change_snapshot(unit.row, scope.facts.meta.get("change_gates"))
    return {"created_ms": _created_ms(unit, scope), "pr_status": _pr_status(unit, snapshot),
            "stages": [_served_stage(s) for s in stages], "rounds": _rounds(unit, plan, stages, now, scope),
            "reviewers": _reviewers(unit, now, scope), "diff": _diff(plan, snapshot, scope.facts),
            "revision": _revision(unit, now, scope)}


def with_sidebar(units: Sequence[UnitInput], facts: WorkstreamFacts, allowed: Optional[int], panels: Panels,
                 countersigns: CountersignIndex, idents: Mapping[str, Ident], stamped: Stamped) -> list[dict[str, Any]]:
    """Each Unit's detail with its ``sidebar``, in order (``idents``, ``stamped``: `Retirements.units` and ``.builds``)."""
    board = (*(facts.retry.tasks if facts.retry is not None else ()), *facts.cards)
    plans = [(u, unit_plan(u.row)) for u in units]
    rounds = {str(r.build.get("id")): (u, plan, at) for u, plan in plans for at, r in enumerate(plan) if r.build is not None}
    named = _unit_builds(units, facts, idents, stamped)
    changes = {named[str(u.row["key"])][-1][2]: u for u, plan in sorted(plans, key=lambda p: chrono_key(p[1][-1].build or {}))
               if u.detail["change"] is not None and named[str(u.row["key"])]}  # several: the one built last
    builds = (*(c for u in units for c in u.row["cards"] if norm_phase(c) == "build"), *facts.builds)
    status = {str(b.get("id")): b.get("status") for b in builds}
    scope = _Scope(facts, allowed, panels, countersigns, {str(c.get("id")): c for c in facts.cards},
                   {str(c.get("id")): chrono_key(c) for c in board}, named, status, rounds, assessments_after(facts.retry), changes)
    return [{**u.detail, "sidebar": _unit(u, scope)} for u in units]
