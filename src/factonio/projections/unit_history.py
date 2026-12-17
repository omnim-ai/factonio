"""`/v2` Unit retry and rerun history (pure, zero I/O): each Card's ``superseded`` and ``earlier_runs``, each round's
``mechanical`` receipt history and the Unit's ``retry_summary`` (`UnitSummaryV2` / `RoundV2` / `CardV2`).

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
from typing import Any, NamedTuple, Optional

from ..foundation.vocabulary import duration_or_none
from ..metrics.workstream_summary import ts_seconds, verdict_tone
from ..metrics.workstream_summary.core import Panels
from ..metrics.workstream_summary.evidence import RoundPlan, RoundReceipts, attribute
from ..metrics.workstream_summary.holds import receipt_status
from ..metrics.workstream_summary.units import countersigned_round, verify_panel_hold
from ..repos.specialist_gate import SIGNED_ROUNDS
from ..verification.land_gate import SPECIALIST_CLEAR_STATES
from ..verification.panel import summarize_unit_retries
from .workstream_units import CARD_STAGE, CHECK_STAGE, QUEUED, WorkstreamFacts, ai_status, run_seconds, unit_plan

Run = Mapping[str, Any]  # one kanban run of a Card: ``started_at``, ``ended_at``, ``outcome`` (+ budget evidence)

# Served ``(label, tone)`` of an earlier run by its recorded kanban outcome (never its error text).
RUN_WORDS: dict[str, tuple[str, str]] = {
    "completed": ("Done", "ok"), "blocked": ("Blocked", "bad"), "crashed": ("Crashed", "bad"),
    "timed_out": ("Timed out", "bad"), "spawn_failed": ("Failed to start", "bad"), "gave_up": ("Gave up", "bad"),
    "reclaimed": ("Interrupted", "warn"), "rate_limited": ("Rate limited", "warn"),
    "review_requested": ("Review", "info"), "changes_requested": ("Changes requested", "warn"),
    "dependency_wait": ("Waiting", "muted"),
}
RUN_ENDED: tuple[str, str] = ("Ended", "muted")  # an unknown or unrecorded outcome
_FORMAL = frozenset({"pass", "fail", "skipped"})
# Round mark of one required reviewer state (any other state fails closed); unavailable evidence never reads as pass.
_REVIEWER_MARKS = {"pass": None, "pending": "running", "reject": "fail", "crashed": "fail", "malformed": "fail",
                   "inconclusive": "warn", "stale": "warn", "missing": "warn", "not_started": "warn"}


def earlier_runs(runs: Sequence[Run], status: Any) -> list[dict[str, Any]]:
    """Every execution before a Card's current one, oldest first: all runs of a queued Card (`QUEUED`, its next run
    has not started), else all but its newest."""
    prior = list(runs) if status in QUEUED else list(runs)[:-1]
    out = []
    for run in prior:
        label, tone = RUN_WORDS.get(str(run.get("outcome")), RUN_ENDED)
        out.append({"label": label, "tone": tone, "active_seconds": run_seconds(run)})
    return out


def mechanical_run(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """One `MechanicalRunV2`: the receipt's state (`holds.receipt_status`), its required Harness hooks (never Formal
    or CI), its Formal outcome (``None``: not run) and recorded wall time (``None`` while live or unknown)."""
    hooks = receipt.get("hooks")
    harness = [h for h in (hooks if isinstance(hooks, (list, tuple)) else ())
               if isinstance(h, Mapping) and h.get("optional") is not True and h.get("kind") != "formal_spec"]
    formal = receipt.get("formal_spec")
    return {"state": CHECK_STAGE.get(receipt_status(receipt), "pending"),
            "harness_passed": sum(1 for h in harness if h.get("status") == "pass"), "harness_total": len(harness),
            "formal": formal if formal in _FORMAL else None,
            "duration_seconds": None if receipt.get("live") is True else duration_or_none(receipt.get("duration_s"))}


def round_mechanical(found: RoundReceipts) -> Optional[dict[str, Any]]:
    """A round's `MechanicalRoundV2`: its governing receipt and the distinct executions it replaced, oldest first."""
    if found.governing is None:
        return None
    return {**mechanical_run(found.governing), "earlier_runs": [mechanical_run(r) for r in found.earlier]}


# --- per-round marks and the retry summary ----------------------------------------------------------------------


def fold_marks(states: Sequence[Optional[str]]) -> str:
    """One governing mark of a round's stage states: ``running`` while any runs, then ``fail`` > ``warn``; ``pass``
    only when every present state passed or was skipped and one passed; otherwise ``pending`` (missing evidence
    never reads as success)."""
    present = [s for s in states if s is not None]
    for state in ("running", "fail", "warn"):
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


def _review_mark(reviewers: Any) -> Optional[str]:
    """The required reviewers' fold (``running`` > ``fail`` > ``warn``; ``None`` once all passed or none is
    required); advisory reviewers never count."""
    marks = [_REVIEWER_MARKS.get(str(r.get("state")), "fail") for r in reviewers or ()
             if isinstance(r, Mapping) and r.get("role") == "required"]
    return next((s for s in ("running", "fail", "warn") if s in marks), None)


Recorded = tuple[Any, Any, Optional[str]]  # (reviewed head, round time, required mark) of one specialist round


def recorded_rounds(review: Mapping[str, Any], signed: Sequence[str] = ()) -> list[Recorded]:
    """Every specialist round of ``review`` oldest first, marked by its own recorded roster, roles, revision and
    brief (`history`; the gate keeps the newest round there too once a policy change staled its current rows, which
    then only decide live eligibility) with a required rejection an owner countersign covers reading ``warn``
    (``signed``: the round ids the gate found covered; the newest round's when it is ``countersigned``)."""
    current = review.get("round") if isinstance(review.get("round"), Mapping) else None
    rows = [(h, h.get("id") in signed) for h in review.get("history") or () if isinstance(h, Mapping)]
    if current is not None and (current.get("id") is None or current.get("id") not in {h.get("id") for h, _ in rows}):
        rows.append(({**current, "reviewers": review.get("reviewers")},
                     review.get("state") == "countersigned" or current.get("id") in signed))
    out = []
    for row, covered in sorted(rows, key=lambda r: int(r[0]["index"]) if type(r[0].get("index")) is int else 0):
        mark = _review_mark(row.get("reviewers"))
        out.append((row.get("head_sha"), row.get("ts"), "warn" if mark == "fail" and covered else mark))
    return out


def _head_windows(plan: Sequence[RoundPlan]) -> tuple[dict[str, list[int]], dict[str, tuple[list[float], list[int]]]]:
    """Per proven head its round indexes and ``(sorted starts, prefix max round index)`` for O(log R) placement."""
    by_head: dict[str, list[int]] = {}
    for i, rnd in enumerate(plan):
        for head in rnd.proven:
            by_head.setdefault(head, []).append(i)
    windows: dict[str, tuple[list[float], list[int]]] = {}
    for head, idxs in by_head.items():
        pairs = sorted((s, i) for i in idxs if (s := plan[i].start) is not None)
        starts, max_idx, hi = [], [], -1
        for start, idx in pairs:
            hi = idx if idx > hi else hi
            starts.append(start)
            max_idx.append(hi)
        windows[head] = (starts, max_idx)
    return by_head, windows


def _later_by_head(placed: Mapping[int, Sequence[tuple[str, Optional[str]]]]
                   ) -> dict[str, tuple[list[int], list[tuple[int, int, Optional[str]]]]]:
    """Per head its ascending placed rounds ``(js, [(j, order, mark), ...])``, first entry per ``(head, j)``."""
    out: dict[str, tuple[list[int], list[tuple[int, int, Optional[str]]]]] = {}
    for j in sorted(placed):
        seen: set[str] = set()
        for order, (head, mark) in enumerate(placed[j]):
            if head not in seen:
                seen.add(head)
                js, items = out.setdefault(head, ([], []))
                js.append(j)
                items.append((j, order, mark))
    return out


def _first_later(i: int, proven: Iterable[str],
                 later: Mapping[str, tuple[list[int], list[tuple[int, int, Optional[str]]]]]) -> Optional[str]:
    best: Optional[tuple[int, int, Optional[str]]] = None
    for head in proven:
        if (entry := later.get(head)) is None:
            continue
        pos = bisect_right(entry[0], i)
        if pos < len(entry[0]) and (best is None or entry[1][pos][:2] < best[:2]):
            best = entry[1][pos]
    return None if best is None else best[2]


def specialist_marks(review: Optional[Mapping[str, Any]], plan: Sequence[RoundPlan], signed: Sequence[str] = ()
                     ) -> list[Optional[str]]:
    """Per Build round its required specialist result (``None``: none). A specialist round lands in the round whose
    Build window holds its time among those whose governing sources prove its head (each round keeps its newest);
    one it cannot place exactly may only hold those rounds. A round reviewed by none takes the first such result of a
    later round at one of its heads, never a later rerun's. The live gate caps the current round: uncleared, it
    never reads as passed (a rejection recorded in another round reads ``warn`` there, never copied)."""
    out: list[Optional[str]] = [None] * len(plan)
    if not review or not plan:
        return out
    by_head, windows = _head_windows(plan)
    placed: dict[int, list[tuple[str, Optional[str]]]] = {}
    unplaced: dict[str, Optional[str]] = {}
    for sha, ts, mark in recorded_rounds(review, signed):
        head, at = str(sha or "").lower(), ts_seconds(ts)
        if head not in by_head:
            continue
        starts, max_idx = windows[head]
        pos = bisect_right(starts, at) - 1 if at is not None else -1
        if pos >= 0:
            placed.setdefault(max_idx[pos], []).append((head, mark))
        else:
            unplaced[head] = _worst(unplaced.get(head), mark)
    for head, mark in unplaced.items():
        for i in by_head[head]:
            out[i] = _worst(out[i], mark)
    later = _later_by_head(placed)
    for i, rnd in enumerate(plan):
        own = placed.get(i)
        out[i] = _worst(out[i], own[-1][1] if own else _first_later(i, rnd.proven, later))
    last = len(plan) - 1
    if review.get("state") not in SPECIALIST_CLEAR_STATES:
        live = _review_mark(review.get("reviewers")) or "warn"
        out[last] = _worst(out[last], live if last in placed or live != "fail" else "warn")
    return out


def retry_used(plan: Sequence[RoundPlan], runs: Mapping[str, Sequence[Run]],
               budgets: Mapping[str, Mapping[str, Any]]) -> int:
    """Build retries the Unit consumed: the stamped `summarize_unit_retries` entry (archived executions included) of
    its newest Build counted in one, else the implicit Unit of its own Builds; ``0`` without a Build."""
    builds = [rnd.build for rnd in plan if rnd.build is not None]
    entry = next((budgets[i] for i in (str(b.get("id")) for b in reversed(builds)) if i in budgets), None)
    if entry is None and builds:
        ids = {str(b.get("id")) for b in builds}
        entry = next((e for e in summarize_unit_retries(builds, runs, implicit_unit=True)["by_unit"].values()
                      if ids & {str(i) for i in e["card_ids"]}), None)
    return int(entry["retries"]) if entry is not None else 0


class UnitHistory(NamedTuple):
    cards: list[list[dict[str, Any]]]  # per round, per card (round order): ``{superseded, earlier_runs}``
    mechanical: list[Optional[dict[str, Any]]]  # per round: `round_mechanical`
    retry_summary: Optional[dict[str, Any]]


def _round_marks(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Panels, plan: Sequence[RoundPlan],
                 mechanical: Sequence[Optional[Mapping[str, Any]]]) -> list[str]:
    """One governing mark per round from its own Build, receipt, AI Verification (its own Panel hold and countersign;
    the current round's exactly as `stage_flow` folds it) and required specialist result."""
    decided = facts.specialist_reviews.get(str(unit["key"])) or {}
    specialist = specialist_marks(unit.get("specialist_review"), plan,
                                  (decided.get("review") or {}).get(SIGNED_ROUNDS) or ())
    marks = []
    for i, (rnd, mech, spec) in enumerate(zip(plan, mechanical, specialist, strict=True)):
        current = i == len(plan) - 1
        hold = unit["panel_hold"] if current else verify_panel_hold(rnd.active, panels)
        ai = verify_state(rnd, hold, unit["countersigned"] if current else False)
        if not current and ai in ("fail", "warn") and countersigned_round(
                str(unit["key"]), [c for r in plan[:i + 1] for c in r.cards], facts.meta.get("governing_trail"),
                panels):
            ai = verify_state(rnd, hold, True)
        build = CARD_STAGE.get(str(rnd.build.get("status")), "pending") if rnd.build is not None else "pending"
        marks.append(fold_marks([build, str(mech["state"]) if mech else "pending", ai, spec]))
    return marks


def unit_history(unit: Mapping[str, Any], facts: WorkstreamFacts, panels: Panels) -> UnitHistory:
    """The Unit's display history. ``retry_summary`` is ``None`` when it used no Build retry and replaced nothing;
    ``reruns`` counts exactly the earlier runs of its Build Cards, the replaced receipts and the superseded built-in
    check Cards over every round (never Panel lanes, specialists or new rounds); ``limit`` is the effective
    ``max_retries`` (``None`` when unknown), never a round count."""
    plan = unit_plan(unit)
    found = unit.get("round_receipts") or attribute(plan, facts.evidence.receipts)
    prior = [[earlier_runs(facts.runs.get(str(c.get("id")), ()), c.get("status")) for c in rnd.cards] for rnd in plan]
    cards = [[{"superseded": str(c.get("id")) in rnd.superseded, "earlier_runs": before}
              for c, before in zip(rnd.cards, row, strict=True)] for rnd, row in zip(plan, prior, strict=True)]
    mechanical = [round_mechanical(f) for f in found]
    reruns = (sum(len(row[0]) for rnd, row in zip(plan, prior, strict=True) if rnd.build is not None)
              + sum(len(f.earlier) for f in found if f.governing is not None) + sum(len(r.superseded) for r in plan))
    used = retry_used(plan, facts.runs, facts.budgets)
    if used == 0 and reruns == 0:
        return UnitHistory(cards, mechanical, None)
    max_retries = facts.meta.get("max_retries")
    return UnitHistory(cards, mechanical, {
        "used": used, "limit": max_retries if type(max_retries) is int and max_retries >= 0 else None,
        "rounds": _round_marks(unit, facts, panels, plan, mechanical), "reruns": reruns})
