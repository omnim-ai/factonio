"""`/v2` Unit retry and rerun history (pure, zero I/O): each Card's ``superseded``, ``earlier_runs``, ``run_counts`` and
``crash_stop``, each round's ``mechanical`` receipt history and the Unit's ``retry_summary`` (`UnitSummaryV2` / `RoundV2` / `CardV2`).

Nothing is re-decided here. `build_unit` already planned the rounds (`evidence.round_plan`: windows, scopes, heads,
governing checks) and attributed their receipts (`evidence.attribute`, the current round's being the one its status
read); the Build Retry budget is the stamped `summarize_unit_retries` entry (`WorkstreamFacts.budgets`), Panel holds
are `units.verify_panel_hold`, countersigns `units.countersigned_round` and specialist results the recorded rounds of
the served `specialist_review`, the live gate capping only the current round. Every round is marked by the same rules
from its own evidence, so a new Build, a policy change or a later review never repaints an earlier round.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any, NamedTuple, Optional

from ..foundation.hook_accounting import FORMAL_KIND
from ..foundation.vocabulary import duration_or_none
from ..metrics.workstream_summary import norm_phase, ts_seconds, verdict_tone
from ..metrics.workstream_summary.core import Panels
from ..metrics.workstream_summary.evidence import RoundPlan, RoundReceipts, attribute
from ..metrics.workstream_summary.holds import receipt_status
from ..metrics.workstream_summary.units import (
    CountersignIndex,
    countersigned_rounds,
    index_countersigns as index_countersigns,
    verify_panel_hold,
)
from ..repos.specialist_gate import SIGNED_ROUNDS, UNSHOWN_HISTORY
from ..trail.live_progress import REQUIRED_HARNESS_KEY
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.merge_only import repair_cards
from ..verification.panel import classify_phase_from_card, parse_unit_slug
from ..verification.retry_charges import NO_RECORDS, RetryRecords, unit_retries
from .workstream_units import CHECK_STAGE, QUEUED, WorkstreamFacts, ai_status, card_stage, run_seconds, unit_plan

Run = Mapping[str, Any]  # one kanban run of a Card: ``started_at``, ``ended_at``, ``outcome`` (+ budget evidence)

# Served ``(label, tone)`` of an earlier run by its recorded kanban outcome (never its error text).
RUN_WORDS: dict[str, tuple[str, str]] = {
    "completed": ("Done", "ok"), "blocked": ("Blocked", "bad"), "crashed": ("Crashed", "bad"),
    "timed_out": ("Timed out", "bad"), "spawn_failed": ("Failed to start", "bad"), "gave_up": ("Gave up", "bad"),
    "reclaimed": ("Interrupted", "warn"), "rate_limited": ("Rate limited", "warn"),
    "review_requested": ("Review", "info"), "changes_requested": ("Changes requested", "warn"),
    "dependency_wait": ("Waiting", "muted"),
}
RUN_ASKED: tuple[str, str] = ("Needs input", "warn")  # a run whose own block asked the owner
RUN_ENDED: tuple[str, str] = ("Ended", "muted")  # an unknown or unrecorded outcome
CRASHED = frozenset({"crashed", "timed_out"})  # run outcomes (and breaker triggers) of a worker that died
WAIT_KINDS = frozenset({"needs_input", "capability"})  # block kinds that wait for the owner
_BLOCKS = frozenset({"blocked", "block_loop_detected"})
_FORMAL = frozenset({"pass", "fail", "skipped"})
# Round mark of one required reviewer state (any other state fails closed); unavailable evidence never reads as pass.
_REVIEWER_MARKS = {"pass": None, "pending": "running", "queued": "running", "reject": "fail", "crashed": "fail", "malformed": "fail",
                   "inconclusive": "warn", "stale": "warn", "missing": "warn", "not_started": "warn"}


def prior_runs(runs: Sequence[Run], status: Any) -> list[Run]:
    """Every execution before a Card's current one, oldest first: all runs of a queued Card (`QUEUED`, its next run
    has not started), else all but its newest."""
    return list(runs) if status in QUEUED else list(runs)[:-1]


def earlier_runs(runs: Sequence[Run], status: Any) -> list[dict[str, Any]]:
    """`prior_runs` as served `EarlierRunV2` rows."""
    out = []
    for run in prior_runs(runs, status):
        outcome = str(run.get("outcome"))
        asked = outcome == "blocked" and run.get("block_kind") == "needs_input"
        label, tone = RUN_ASKED if asked else RUN_WORDS.get(outcome, RUN_ENDED)
        hint = "needs_input" if asked else "waiting" if outcome == "dependency_wait" else None
        out.append({"label": label, "tone": tone, "active_seconds": run_seconds(run), "display_status": hint})
    return out


def run_counts(prior: Sequence[Run]) -> dict[str, int]:
    """`RunCountsV2` of the executions before a row's current one: how many, how many of them crashed or timed out, and
    how many ended waiting for the owner (`WAIT_KINDS` recorded by that very run's block; any other block is none)."""
    return {"restarts": len(prior), "crashed": sum(1 for r in prior if r.get("outcome") in CRASHED),
            "waits": sum(1 for r in prior if r.get("block_kind") in WAIT_KINDS)}


def crash_stop(status: Any, events: Sequence[tuple[str, Mapping[str, Any]]]) -> Optional[dict[str, int]]:
    """``{crashes}`` of a ``blocked`` Card whose standing block is the dispatcher's give-up after crashed runs, else
    ``None``. ``events``: its `workstream_reads.STOP_EVENTS`, oldest first. ``crashes`` are the crashes recorded since
    the last unblock or completion, at most what the give-up itself counted. A later block replaces the stop, except
    one that only classified the give-up in place."""
    crashes, stop = 0, None
    for kind, payload in events:
        if kind in ("unblocked", "completed"):
            crashes, stop = 0, None
        elif kind == "gave_up":
            counted = payload.get("protocol_violations", payload.get("failures"))
            stop = min(crashes, counted) if payload.get("trigger_outcome") in CRASHED and type(counted) is int else None
        elif kind in _BLOCKS:
            stop = stop if payload.get("classified_in_place") is True else None
        elif kind != "claimed":
            crashes += 1
    return {"crashes": stop} if status == "blocked" and stop is not None and stop > 0 else None


def without_answered_block(card: Mapping[str, Any], events: Sequence[tuple[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """``card`` without the ``block_kind`` of an earlier, already answered block when the dispatcher's give-up, whatever
    triggered it, is what blocks it now (kanban keeps the old kind across every release): it is ``Blocked``, never still
    waiting for that reply. An unblock or a later run (``claimed``: a promotion or a move to todo records no unblock)
    ends a block; one with neither after it stays: a run can ask and then exhaust its own budget."""
    last = next((kind for kind, _ in reversed(events) if kind in _BLOCKS or kind in ("unblocked", "claimed")), None)
    stale = card.get("status") == "blocked" and bool(events) and events[-1][0] == "gave_up" and last != "blocked"
    return {**card, "block_kind": None} if stale else dict(card)


def _required_harness(receipt: Mapping[str, Any]) -> tuple[int, int]:
    """``(passed, total)`` required hooks except Formal: the receipt's own accounting (`REQUIRED_HARNESS_KEY`, withheld
    and unstarted hooks included), else its rows."""
    if REQUIRED_HARNESS_KEY in receipt:
        passed, total = receipt[REQUIRED_HARNESS_KEY]
        return passed, total
    hooks = receipt.get("hooks")
    rows = [h for h in (hooks if isinstance(hooks, (list, tuple)) else ())
            if isinstance(h, Mapping) and h.get("optional") is not True and h.get("kind") != FORMAL_KIND]
    return sum(1 for h in rows if h.get("status") == "pass"), len(rows)


def mechanical_run(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """One `MechanicalRunV2`: the receipt's state (`holds.receipt_status`), its required Harness hooks (never Formal
    or CI), its Formal outcome (``None``: not run) and recorded wall time (``None`` while live or unknown)."""
    passed, total = _required_harness(receipt)
    formal = receipt.get("formal_spec")
    return {"state": CHECK_STAGE.get(receipt_status(receipt), "pending"),
            "harness_passed": passed, "harness_total": total,
            "formal": formal if formal in _FORMAL else None,
            "duration_seconds": None if receipt.get("live") is True else duration_or_none(receipt.get("duration_s"))}


def round_mechanical(found: RoundReceipts) -> Optional[dict[str, Any]]:
    """A round's `MechanicalRoundV2`: its governing receipt and the distinct executions it replaced, oldest first."""
    if found.governing is None:
        return None
    return {**mechanical_run(found.governing), "earlier_runs": [mechanical_run(r) for r in found.earlier],
            "run_counts": {"restarts": len(found.earlier), "crashed": 0, "waits": 0}}


# --- per-round marks and the retry summary ----------------------------------------------------------------------


def fold_marks(states: Sequence[Optional[str]]) -> str:
    """One governing mark of a round's stage states: ``running`` while any runs, then ``fail`` > ``needs_input`` >
    ``warn``; ``pass`` only when every present state passed or was skipped and one passed; otherwise ``pending`` (missing evidence
    never reads as success)."""
    present = [s for s in states if s is not None]
    for state in ("running", "fail", "needs_input", "warn"):
        if state in present:
            return state
    return "pass" if "pass" in present and set(present) <= {"pass", "skipped"} else "pending"


def _worst(a: Optional[str], b: Optional[str]) -> Optional[str]:
    return fold_marks([a, b]) if a and b else a or b


def verify_state(rnd: RoundPlan, hold: Any, countersigned: bool) -> str:
    """AI Verification of one round (`workstream_units.ai_status` of its governing checks under its own Panel
    ``hold`` and countersign); a pass needs every governing check's own passing verdict."""
    if not rnd.active:
        return "pending"
    status = ai_status(rnd.active, hold, countersigned)
    return "pending" if status == "pass" and any(verdict_tone(c.get("verdict")) != "pass" for c in rnd.active) \
        else status


def round_mark(rnd: RoundPlan, checks: Optional[str], hold: Any, countersigned: bool, *others: Optional[str]) -> str:
    """The one mark of a round: its Build, its Mechanical Verification ``checks`` (``None``: no receipt), its AI Verification
    (`verify_state`) and ``others`` (its required reviewers: `review_mark`)."""
    build = card_stage(rnd.build) if rnd.build is not None else "pending"
    return fold_marks([build, checks or "pending", verify_state(rnd, hold, countersigned), *others])


def review_mark(reviewers: Any, covered: bool = False) -> Optional[str]:
    """The required reviewers' fold (``running`` > ``fail`` > ``warn``; ``None`` once all passed or none is
    required); advisory reviewers never count, and a rejection an owner countersign ``covered`` reads ``warn``."""
    marks = [_REVIEWER_MARKS.get(str(r.get("state")), "fail") for r in reviewers or ()
             if isinstance(r, Mapping) and r.get("role") == "required"]
    mark = next((s for s in ("running", "fail", "warn") if s in marks), None)
    return "warn" if mark == "fail" and covered else mark


Recorded = tuple[Any, Any, Optional[str], bool, Optional[str]]  # (head, ts, required mark, has required, base_branch)


def _base_ok(round_base: Optional[str], rev_base: Optional[str]) -> bool:
    """Whether a recorded review's base is compatible with its round, from that round's own evidence only: Cards with
    conflicting bases (``""``) never match; a base named on the Cards needs the same recorded review base; Cards naming
    no base (normal PR Cards) attribute the review by revision and window alone."""
    if round_base is None:
        return True
    return round_base != "" and round_base == rev_base


def recorded_rounds(review: Mapping[str, Any], signed: Sequence[str] = ()) -> list[Recorded]:
    """Every specialist round of ``review`` oldest first, marked by its own recorded roster, roles, revision, base
    and brief (`history`, plus a blocked landing's `UNSHOWN_HISTORY`; the gate keeps the newest round there too once a
    policy change staled its current rows, which then only decide live eligibility) with a required rejection an owner
    countersign covers reading ``warn``
    (``signed``: the round ids the gate found covered; the newest round's when it is ``countersigned``)."""
    signed_ids = frozenset(signed)
    current = review.get("round") if isinstance(review.get("round"), Mapping) else None
    listed = (*(review.get("history") or ()), *(review.get(UNSHOWN_HISTORY) or ()))
    rows = [(h, h.get("id") in signed_ids) for h in listed if isinstance(h, Mapping)]
    if current is not None and (current.get("id") is None or current.get("id") not in {h.get("id") for h, _ in rows}):
        rows.append(({**current, "reviewers": review.get("reviewers")},
                     review.get("state") == "countersigned" or current.get("id") in signed_ids))
    out = []
    for row, covered in sorted(rows, key=lambda r: int(r[0]["index"]) if type(r[0].get("index")) is int else 0):
        reviewers = row.get("reviewers")
        mark = review_mark(reviewers, covered)
        has_req = any(isinstance(r, Mapping) and r.get("role") == "required" for r in reviewers or ())
        raw_base = row.get("base_branch")
        base = raw_base.strip() or None if isinstance(raw_base, str) else None
        out.append((row.get("head_sha"), row.get("ts"), mark, has_req, base))
    return out


def _start_index(plan: Sequence[RoundPlan], idxs: Iterable[int]) -> tuple[list[float], list[int]]:
    pairs = sorted((s, i) for i in idxs if (s := plan[i].start) is not None)
    starts, max_idx, hi = [], [], -1
    for start, idx in pairs:
        hi = idx if idx > hi else hi
        starts.append(start)
        max_idx.append(hi)
    return starts, max_idx


def _head_windows(plan: Sequence[RoundPlan]
                  ) -> tuple[dict[str, list[int]], tuple[list[float], list[int]], list[tuple[Optional[str], Optional[str]]]]:
    """Per governing head its round indexes, every round's ``(sorted starts, prefix max index)`` (a review's Build
    window is found among all rounds, never only among those at its revision) and each round's ``(head, base)``."""
    by_head: dict[str, list[int]] = {}
    keys: list[tuple[Optional[str], Optional[str]]] = []
    for i, rnd in enumerate(plan):
        keys.append((rnd.head, rnd.base))
        if rnd.head is not None:
            by_head.setdefault(rnd.head, []).append(i)
    return by_head, _start_index(plan, range(len(plan))), keys


def _place_recorded(records: Sequence[Recorded], keys: Sequence[tuple[Optional[str], Optional[str]]],
                    by_head: Mapping[str, list[int]], windows: tuple[list[float], list[int]]
                    ) -> tuple[dict[int, list[Optional[str]]], dict[str, Optional[str]],
                               dict[str, tuple[list[int], list[Optional[str]]]]]:
    """``(placed, unattributed, later_hold)``: each recorded review lands in the round whose Build window holds its
    time only when that round's governing revision and base (``keys``) match it; otherwise (outside every window,
    untimed, another round's revision or base) it is unattributed and may only hold rounds at its revision."""
    placed: dict[int, list[Optional[str]]] = {}
    unattributed: dict[str, Optional[str]] = {}
    later_hold: dict[str, tuple[list[int], list[Optional[str]]]] = {}
    starts, max_idx = windows
    for sha, ts, mark, _, rev_base in records:
        head, at = str(sha or "").lower(), ts_seconds(ts)
        pos = bisect_right(starts, at) - 1 if at is not None else -1
        ridx = max_idx[pos] if pos >= 0 else -1
        if ridx >= 0 and keys[ridx][0] == head and _base_ok(keys[ridx][1], rev_base):
            placed.setdefault(ridx, []).append(mark)
            if mark is not None:
                js, marks = later_hold.setdefault(head, ([], []))
                js.append(ridx)
                marks.append(mark)
        elif head in by_head:
            unattributed[head] = _worst(unattributed.get(head), mark)
    for head, (js, marks) in later_hold.items():
        if len(js) > 1:
            pairs = sorted(zip(js, marks, strict=True), key=lambda p: p[0])
            later_hold[head] = ([p[0] for p in pairs], [p[1] for p in pairs])
    return placed, unattributed, later_hold


def specialist_marks(review: Optional[Mapping[str, Any]], plan: Sequence[RoundPlan], signed: Sequence[str] = ()
                     ) -> list[Optional[str]]:
    """Per Build round its required specialist result (``None``: none), decided from that round's own Cards and the
    specialist rounds recorded in its Build window (`_place_recorded`). Unattributed reviews and later same-head
    reviews may hold a round, never clear it. Whenever required specialists apply (a recorded required review or a
    required reviewer on the live roster), a round without an attributed review of its own reads ``warn``, never
    ``pass``; a cleared live gate is the current round's own review. The live gate (never persisted) caps only the
    current round: uncleared, it never reads as passed."""
    out: list[Optional[str]] = [None] * len(plan)
    if not review or not plan:
        return out
    records = recorded_rounds(review, signed)
    by_head, windows, keys = _head_windows(plan)
    placed, unattributed, later_hold = _place_recorded(records, keys, by_head, windows)
    required = any(has_req for _, _, _, has_req, _ in records) or any(
        isinstance(r, Mapping) and r.get("role") == "required" for r in review.get("reviewers") or ())
    last, cleared = len(plan) - 1, review.get("state") in SPECIALIST_CLEAR_STATES
    for i, (rhead, _) in enumerate(keys):
        if own := placed.get(i):  # a round's own attributed review alone decides it
            out[i] = own[-1]
            continue
        holds = [unattributed.get(rhead)] if rhead is not None else []
        if rhead is not None and (entry := later_hold.get(rhead)) is not None:
            pos = bisect_right(entry[0], i)
            holds.append(entry[1][pos] if pos < len(entry[0]) else None)
        for mark in holds:  # unattributed or later evidence may only hold; a historical round never runs
            out[i] = _worst(out[i], "warn" if mark == "running" and i != last else mark)
        if required and out[i] is None and not (cleared and i == last):
            out[i] = "warn"
    if not cleared:
        live = review_mark(review.get("reviewers")) or "warn"
        out[last] = _worst(out[last], live if last in placed or live != "fail" else "warn")
    return out


def implicit_charges(cards: Sequence[Mapping[str, Any]], records: RetryRecords) -> dict[str, int]:
    """What the Build guard charges each Card of a Workstream with an unstamped Build, from all its ``cards`` with their
    ``runs`` (served Cards carry no Verdict history to tell a free Build by); ``{}`` when every Build is stamped."""
    if not any(classify_phase_from_card(c) == "build" and c.get("unit") is None for c in cards):
        return {}
    return dict(unit_retries(cards, {c["id"]: c["runs"] for c in cards}, records, implicit_unit=True)["by_card"])


def retry_used(plan: Sequence[RoundPlan], runs: Mapping[str, Sequence[Run]],
               budgets: Mapping[str, Mapping[str, Any]], records: RetryRecords = NO_RECORDS,
               charges: Mapping[str, int] = MappingProxyType({})) -> int:
    """Retries the Unit consumed: the stamped `unit_retries` entry (archived executions included) of its newest Build
    counted in one, else the implicit Unit of its own Builds, each at its `implicit_charges` ``charges``. ``records``: its
    merge-only Builds are no Retry and each of its specialist reruns is one, also without a Build."""
    builds = repair_cards([rnd.build for rnd in plan if rnd.build is not None], records.merge_only)
    entry = next((budgets[i] for i in (str(b.get("id")) for b in reversed(builds)) if i in budgets), None)
    if entry is None and builds:
        ids = {str(b.get("id")) for b in builds}
        entry = next((e for e in unit_retries(builds, runs, records, implicit_unit=True)["by_unit"].values()
                      if ids & {str(i) for i in e["card_ids"]}), None)
        if entry is not None and ids <= set(charges):
            reruns = entry["retries"] - (entry["executions"] - 1)  # ``executions`` never counts a rerun
            return int(reruns + sum(charges[i] for i in ids))
    if entry is None and not builds and records.reruns:
        cards = [c for rnd in plan for c in rnd.cards]
        units = {c["unit"] if "unit" in c else parse_unit_slug(c.get("body")) for c in cards}
        entry = next((e for e in unit_retries(cards, runs, records, implicit_unit=True)["by_unit"].values()
                      if e["unit"] in units), None)
    return int(entry["retries"]) if entry is not None else 0


class UnitHistory(NamedTuple):
    cards: list[list[dict[str, Any]]]  # per round, per card (round order): `card_history`
    mechanical: list[Optional[dict[str, Any]]]  # per round: `round_mechanical`
    retry_summary: Optional[dict[str, Any]]
    used: int  # `retry_used`


def card_history(rnd: RoundPlan, facts: WorkstreamFacts) -> list[dict[str, Any]]:
    """Per card of the round ``{superseded, earlier_runs, run_counts, crash_stop}``. A row is its current Card: the
    executions of the Cards it replaced in this round count on it, and a replaced Card serves no counts of its own."""
    ids = [str(c.get("id")) for c in rnd.cards]
    replaced: dict[Any, list[Run]] = {}
    for cid, card in zip(ids, rnd.cards, strict=True):
        if cid in rnd.superseded:
            replaced.setdefault(norm_phase(card), []).extend(facts.runs.get(cid, ()))
    out = []
    for cid, card in zip(ids, rnd.cards, strict=True):
        runs, status, old = facts.runs.get(cid, ()), card.get("status"), cid in rnd.superseded
        before = [] if card.get("panel_id") else replaced.get(norm_phase(card), [])
        out.append({"superseded": old, "earlier_runs": earlier_runs(runs, status),
                    "run_counts": None if old else run_counts([*before, *prior_runs(runs, status)]),
                    "crash_stop": crash_stop(status, facts.stop_events.get(cid, ()))})
    return out


def _round_marks(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Panels, plan: Sequence[RoundPlan],
                 mechanical: Sequence[Optional[Mapping[str, Any]]], *,
                 countersigns: Optional[CountersignIndex] = None) -> list[str]:
    """One governing mark per round from its own Build, receipt, AI Verification (its own Panel hold and countersign;
    the current round's exactly as `stage_flow` folds it) and required specialist result."""
    raw = (facts.specialist_reviews.get(str(unit["key"])) or {}).get("review") or {}
    served = unit.get("specialist_review")  # plus the gate's private, never served, keys
    specialist = specialist_marks(served and {**served, UNSHOWN_HISTORY: raw.get(UNSHOWN_HISTORY)}, plan,
                                  raw.get(SIGNED_ROUNDS) or ())
    signed_ai = countersigned_rounds(str(unit["key"]), plan, facts.meta.get("governing_trail"), panels,
                                     indexed=countersigns)
    marks = []
    for i, (rnd, mech, spec) in enumerate(zip(plan, mechanical, specialist, strict=True)):
        current = i == len(plan) - 1
        hold = unit["panel_hold"] if current else verify_panel_hold(rnd.active, panels)
        marks.append(round_mark(rnd, str(mech["state"]) if mech else None, hold, unit["countersigned"] if current else i in signed_ai, spec))
    return marks


def unit_history(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Panels, *,
                 countersigns: Optional[CountersignIndex] = None) -> UnitHistory:
    """The Unit's display history. ``retry_summary`` is ``None`` when it used no Build retry and replaced nothing;
    ``reruns`` counts exactly the earlier runs of its Build Cards, the replaced receipts and the superseded built-in
    check Cards over every round (never Panel lanes, specialists or new rounds); ``limit`` is the effective
    ``max_retries`` (``None`` when unknown), never a round count."""
    plan = unit_plan(unit)
    found = unit.get("round_receipts") or attribute(plan, facts.evidence.receipts)
    cards = [card_history(rnd, facts) for rnd in plan]
    mechanical = [round_mechanical(f) for f in found]
    reruns = (sum(len(row[0]["earlier_runs"]) for rnd, row in zip(plan, cards, strict=True) if rnd.build is not None)
              + sum(len(f.earlier) for f in found if f.governing is not None) + sum(len(r.superseded) for r in plan))
    used = retry_used(plan, facts.runs, facts.budgets, facts.retries, facts.charges)
    if used == 0 and reruns == 0:
        return UnitHistory(cards, mechanical, None, used)
    max_retries = facts.meta.get("max_retries")
    return UnitHistory(cards, mechanical, {
        "used": used, "limit": max_retries if type(max_retries) is int and max_retries >= 0 else None,
        "rounds": _round_marks(unit, facts, panels, plan, mechanical, countersigns=countersigns), "reruns": reruns}, used)
