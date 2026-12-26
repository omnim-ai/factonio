"""`/v2` Unit ``sidebar`` facts (pure, zero I/O): what the Desktop sidebar draws of one Unit, the same object on
`GET /v2/workstreams` and `GET /v2/workstreams/{workstream}`.

Presentation only, never an authorization. Every rule is another module's: stages are `workstream_units.stage_flow`, marks
`unit_history`'s, Retry accounting `retry_charges`, assessments `retry_limit` and reviewers the served `specialist_review`.
This module only decides which of those facts belong to the round the Unit is in now. The Unit's newest Build governs from
the moment it is recorded, wherever its Card was grouped (a merge-only one keeps evidence while its commit has not changed),
and so does its newest local Mechanical Verification run, read from what Mechanical Verification recorded
(`live_progress.LOCAL_RUN_KEY`), never worked out from its results. Each check Card and reviewer attempt is then judged on its
own; a round Verify handed back to that run (`WorkstreamFacts.recorded`) counts whole. A round that is over says only that it
happened, and the last one of a merged Unit keeps its result only while the review it landed on can be read. A retry that names
no pull request owes the reviewers of its Unit's entry that does. Missing evidence is ``unknown`` or ``None``, never a pass, a
zero or idle work.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple, Optional

from ..metrics.workstream_summary import change_snapshot, chrono_key, norm_phase, unit_gate_snapshot
from ..metrics.workstream_summary.core import Panels, ts_seconds, unit_slug
from ..metrics.workstream_summary.evidence import RoundPlan, RoundReceipts, attribute
from ..metrics.workstream_summary.holds import round_checks
from ..metrics.workstream_summary.units import CountersignIndex, countersigned_rounds, verify_panel_hold
from ..trail.change_diff import normalize_diff
from ..trail.live_progress import LOCAL_RUN_KEY
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.retry_assessment import parse_retry_decision_stamp
from ..verification.retry_charges import unit_reruns
from .retry_limit import assessments_after
from .served import served_text
from .unit_history import REVIEWER_MARKS, UnitHistory, fold_marks, verify_state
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
_OWED = "owed"  # a reviewer whose result is still to come, whatever an older one said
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
    moved: bool = False  # ``build`` is on another entry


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
    lead = scope.held.get(newest or "", unit)
    return lead if _newest(lead, scope) == newest else unit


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
    if newest is None or newest[2] in {str(c.get("id")) for c in cards} or own is not None and newest < chrono_key(own):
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


def _ran(receipt: Row) -> Any:
    """The local run a receipt belongs to: its own, or the one it only read CI again for."""
    return (receipt.get(LOCAL_RUN_KEY) or {}).get("reuses") or receipt.get("decision_id")


def _own_receipts(last: RoundPlan, found: RoundReceipts, read: Sequence[Row], scope: _Scope) -> RoundReceipts:
    """``found`` by the recorded links, where `attribute` has only the time: without the receipts of an older Build, and with
    those of ``read`` (the target's) that the round's own Verify rows name at its commit."""
    links, mine = scope.facts.links, scope.order.get(str((last.build or {}).get("id")))
    named = {r for c in last.active if (link := links.rounds.get(str(c.get("id")))) is not None for r in link.receipts}

    def older(receipt: Row) -> bool:
        made = scope.order.get(links.receipts.get(str(receipt.get("decision_id")), ""))
        return receipt.get("decision_id") not in named and made is not None and mine is not None and made < mine

    known = [r for r in (*found.earlier, found.governing) if r is not None and not older(r)]
    ids = {r.get("decision_id") for r in known}
    every = [*(r for r in read if r.get("decision_id") in named - ids and r.get("head_sha") == last.head), *known]
    at = max((n for n, r in enumerate(every) if last.head is not None and r.get("head_sha") == last.head), default=None)
    return RoundReceipts(None, ()) if at is None else RoundReceipts(every[at], tuple(every[:at]))


def _made_for(build: Optional[Card], round_id: Any, card_id: str, at: Optional[float], scope: _Scope) -> bool:
    """Whether a reviewer Card of a round recorded ``at`` reviews ``build``: the round names its Build, else the board's own
    order tells, and without the Card the time, though not within one second."""
    if build is None:
        return True
    link = scope.facts.links.rounds.get(str(round_id))
    if link is not None and link.build in scope.status:
        return link.build == str(build.get("id"))
    placed = scope.order.get(card_id, None if at is None else (float(int(at)), -math.inf, ""))
    return placed is None or placed > chrono_key(build)


def _current(unit: UnitInput, plan: Sequence[RoundPlan], scope: _Scope) -> _Current:
    """What counts now. A check Card counts while its round stands on the governing run, and so does a reviewer unless it was
    asked again since that run started. Only without such a link does the time tell: a Card the board dates to the run's own
    second is then history. A merge changes none of this, except that the review its landing names is shown."""
    row, (build, moved) = unit.row, _governing(unit, plan, scope)
    amended = _amended(_view(unit, scope), build, scope.facts)
    at = _proven_at(plan, len(plan) - 1, scope)
    rounds, last, kept = plan[:at + 1], plan[at], not moved and at < len(plan) - 1
    window, index = attribute(rounds, scope.facts.evidence.receipts), scope.facts.evidence.receipts.recorded
    read = index.get(last.target, ()) if last.target is not None else ()
    found = (*window[:-1], _own_receipts(last, window[-1], read, scope))
    run, runs = _local_run(found[-1]), {r.get("decision_id"): _ran(r) for r in read}
    since = None if run is None else _started(run)
    review = row["specialist_review"] or {}
    asked, reviewers = review.get("round") or {}, review.get("reviewers") or ()

    def stands(key: Any) -> Optional[bool]:
        """Whether the round with this id or check Card was started on, or handed back to, a receipt of ``run``."""
        link = scope.facts.links.rounds.get(str(key))
        return any(runs.get(r, r) == _ran(run or {}) for r in link.receipts) if link is not None and link.receipts else None

    def before(linked: Optional[bool], said: Any) -> bool:
        return since is not None and (not linked if linked is not None else (t := ts_seconds(said)) is not None and t < since)

    old = {str(c.get("id")) for c in last.active if before(stands(c.get("id")), c.get("created_at"))}
    older, retired, whole = set[str](), set[str](), stands(asked.get("id"))
    for r in () if row["merged"] else reviewers:
        times = [a["ts"] for a in r["attempts"]] or [asked.get("ts")]
        if before(whole if whole or len(times) == 1 else None, times[-1]):
            older.add(r["id"])
        elif not _made_for(last.build, asked.get("id"), str(r["card_id"]), ts_seconds(times[-1]), scope):
            retired.add(r["id"])
    retired |= older
    active = tuple(c for c in last.active if str(c.get("id")) not in old)
    bare = run is not None and run.get("live") is True or bool(old or older) and not active
    clean = amended or moved or not kept and build is not None and card_stage(build) != "pass"
    if kept or old or retired or found[-1] != window[-1]:
        signed = at in countersigned_rounds(str(row["key"]), plan, scope.facts.meta.get("governing_trail"), scope.panels,
                                            indexed=scope.countersigns) if kept else row["countersigned"]
        required = {r["id"] for r in reviewers if r["role"] == "required"}
        last = last._replace(cards=tuple(c for c in last.cards if str(c.get("id")) not in old), active=active)
        row = {**row, "cards": [c for r in (*rounds[:-1], last) for c in r.cards], "round_plan": (*rounds[:-1], last),
               "round_receipts": found, "checks": round_checks(found), "panel_hold": verify_panel_hold(active, scope.panels),
               "countersigned": bool(signed and active),
               "specialist_review": None if required and required <= retired else row["specialist_review"]}
    return _Current(row, last, build, run, since, frozenset(retired), bare, kept, amended, clean, moved)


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
    read, asked = unit_gate_snapshot(row, facts.meta.get("change_gates")), ts_seconds(facts.links.asked.get(str((now.build or {}).get("id"))))
    older = read is not None and asked is not None and (ts_seconds(read["snapshot"].get("checked_at")) or 0) < asked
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
    if not row["merged"] and (now.bare or gate["status"] == "running" and early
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


def _review_mark(required: Sequence[tuple[str, bool]], checked: bool) -> Optional[str]:
    """The mark of the current round's ``required`` reviewers' ``(state, accepted)``; ``None`` once all passed or none is
    required. One nobody asked for yet is missing evidence only once the AI checks before it passed (``checked``)."""
    marks = ["warn" if accepted else "pending" if state == _OWED or state in ("missing", "not_started") and not checked
             else REVIEWER_MARKS.get(state, "fail") for state, accepted in required]
    present = [m for m in marks if m is not None]
    return fold_marks(present) if present else None


def _laid_out(unit: UnitInput, plan: Sequence[RoundPlan], now: _Current, scope: _Scope) -> _Strip:
    """The strip, in the order the board recorded what opened or followed each round. The Unit's own rounds are the first
    attempt and one per Retry it used (`UnitHistory.used`). A Build that cost none (a merge-only one, or one no rejection
    asked for) continues its round, an assessment follows the round it assessed, and a Retry the board no longer shows is still
    a round. The newest assessment is what an unsettled Unit waits for until a Verify starts."""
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
    if assessing:
        at = events[-1][0]
        asked = ts_seconds(facts.links.asked.get(at[2]))  # exact, as the run's start is; the board has only its second
        assessing = max(map(chrono_key, plan[-1].cards)) < at and (
            now.since is None or (int(now.since) <= at[0] if asked is None else now.since <= asked))
    return _Strip(before, rounds, reruns is not None, assessing)


def _current_result(unit: UnitInput, stages: Sequence[Row], now: _Current) -> str:
    """The mark of the stages and required reviewers shown; ``unknown`` once nothing more can come, and where only a specialist
    review nobody can read keeps it from being better."""
    build, checks, _, gate = (str(s["status"]) for s in stages)
    change = (unit.detail["change"] or {}).get("state")
    if now.clean:
        return UNKNOWN if change in _SETTLED else fold_marks([build, "pending"])
    row, review = now.row, unit.row["specialist_review"] or {"state": "not_applicable", "reviewers": ()}
    required = [r for r in review["reviewers"] if r["role"] == "required"]
    clear = review["state"] in SPECIALIST_CLEAR_STATES
    if change == "merged" and not (clear and all(r["state"] in _ANSWERED for r in required)):
        return UNKNOWN
    ai = verify_state(now.last, row["panel_hold"], row["countersigned"])
    reviews = _review_mark([(_OWED, False) if r["id"] in now.retired else (r["state"], _accepted(r, review)) for r in required],
                           ai in _PASSED)
    mark = fold_marks([card_stage(now.build) if now.build is not None else "pending", checks if row["checks"] is not None else "pending",
                       ai, reviews, gate if gate in ("running", "fail") else None])
    unread = not clear and not required or any(r["state"] == "stale" and r["id"] not in now.retired for r in required)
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


def _rounds(unit: UnitInput, plan: Sequence[RoundPlan], stages: Sequence[Row], now: _Current, scope: _Scope) -> dict[str, Any]:
    before, laid, known, assessing = _laid_out(unit, plan, now, scope)
    live = (unit.detail["change"] or {}).get("state") not in _SETTLED
    boxes: list[dict[str, Any]] = []
    lead = _lead(unit, scope)
    for index, assessed in enumerate(laid, start=1):
        current = index == len(laid) and not assessing
        result = None if not current else _current_result(unit, stages, now) if live or lead is unit else _last_result(lead, scope)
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
    """Names the evidence the facts rest on: it moves when a run, a review round or an attempt replaces another, never with a
    clock, a poll, a CI result read again, a finished run or the lines changed."""
    def runs(card: Card) -> tuple[str, int]:
        cid = str(card.get("id"))
        return cid, len(scope.facts.runs.get(cid, ()))

    run, review = now.run or {}, unit.row["specialist_review"] or {}
    said = run.get(LOCAL_RUN_KEY) or {}
    decision = ((_view(unit, scope) or {}).get("detail") or {}).get("decision") or {}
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
                 countersigns: CountersignIndex, idents: Mapping[str, Ident], stamped: Stamped, retries: Mapping[str, Row]
                 ) -> list[dict[str, Any]]:
    """Each Unit's detail with its ``sidebar``, in order (``idents``, ``stamped``: `Retirements.units` and ``.builds``;
    ``retries``: `retry_limit.unit_views`)."""
    board = (*facts.builds, *(facts.retry.tasks if facts.retry is not None else ()), *facts.cards)
    plans = [(u, unit_plan(u.row)) for u in units]
    held = {str(r.build.get("id")): u for u, plan in plans for r in plan if r.build is not None}
    named = _unit_builds(units, facts, idents, stamped)
    changes = {named[str(u.row["key"])][-1][2]: u for u, plan in sorted(plans, key=lambda p: chrono_key(p[1][-1].build or {}))
               if u.detail["change"] is not None and named[str(u.row["key"])]}  # several: the one built last
    builds = (*(c for u in units for c in u.row["cards"] if norm_phase(c) == "build"), *facts.builds)
    status = {str(b.get("id")): b.get("status") for b in builds}
    scope = _Scope(facts, allowed, panels, countersigns, {str(c.get("id")): c for c in facts.cards},
                   {str(c.get("id")): chrono_key(c) for c in board}, named, status, held, assessments_after(facts.retry), retries, changes)
    return [{**u.detail, "sidebar": _unit(u, scope)} for u in units]
