"""Cost and feedback of a verification plan: allocated runner time and elapsed feedback are measured independently.

An unknown boundary or allocation leaves that one dimension unmeasured (a known subtotal is only ever partial); child
spans, waits and repeated references are never added to a total.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, NamedTuple, Optional, Sequence

from .evidence import UNPLACED, Attempt, attempt_order, judge, matches
from .records import WAIT_KEYS, Instant, Interval, Job, Obligation, canonical, milliseconds, public_name, shown_ms

Names = Mapping[str, Sequence[Obligation]]  # the readable obligations of each (scope, job, shard, target)

VIEWS: tuple[str, ...] = ("recurring", "delivery")
METRICS: tuple[str, ...] = ("runner_ms", "elapsed_ms")
# Statuses of a job that never held a runner.
_FREE = frozenset({"skipped", "not_run", "not_applicable"})


class Contributor(NamedTuple):
    label: str
    scope: Optional[str]
    attempt: Optional[int]
    ms: float


class Cost(NamedTuple):
    """One side of one view. ``runner`` / ``elapsed`` are ``None`` when unmeasured, each with its own reason."""

    runner: Optional[float]
    elapsed: Optional[float]
    runner_reason: Optional[str]
    elapsed_reason: Optional[str]
    partial: Optional[float]
    contributors: tuple[Contributor, ...]


class _Charge(NamedTuple):
    """One allocation of one runner; ``marks`` are the ways a second record of it could look."""

    span: Interval
    runner: Optional[str]
    marks: frozenset[str]
    uid: Optional[str]
    label: str
    attempt: Attempt


def group_obligations_by_job(obligations: Iterable[Obligation]) -> Names:
    """``obligations`` by the scope, job, shard and target they name."""
    found: dict[str, list[Obligation]] = {}
    for ob in obligations:
        found.setdefault(canonical([ob.scope, ob.identity[1:]]), []).append(ob)
    return found


def label_names(obligations: Iterable[Obligation]) -> Names:
    return group_obligations_by_job(ob for ob in obligations if ob.problem is None)


def job_label(attempt: Attempt, job: Job, names: Names) -> str:
    """The public obligation(s) a job answers, else its opaque position: raw job names never reach a report."""
    scopes = {attempt.scope} if attempt.scope in job.scopes else job.scopes
    known = {ob.label for scope in scopes for name in job.names for ob in names.get(canonical([scope, name[1:]]), ())
             if matches(ob.identity, name) and (not attempt.trigger or ob.trigger in (None, attempt.trigger))}
    return "+".join(sorted(known)) or f"job#{attempt.jobs.index(job) + 1}"


def _marks(attempt: Attempt, job: Job) -> frozenset[str]:
    """Every form in which this one physical job is listed: all of them are one charge."""
    return job.marks or frozenset([canonical(["job", job.uid] if job.uid is not None else [attempt.order, job.identity])])


def _inside(job: Job, span: Optional[Interval], runner: Optional[str]) -> bool:
    """Is ``job`` covered by an allocation of ``runner`` over ``span``? Only then is its own time already charged; a
    single known end of it outside is enough to say no."""
    if span is None or not job.allocated or job.bad_time or job.runner not in (None, runner):
        return False
    return all(p.ms is None or (p.utc == span.utc and span.start <= p.ms <= span.end) for p in (job.start, job.end))


def included(attempt: Attempt, job: Job) -> bool:
    """Does every step from this child up to a job without a parent lie inside the next one?"""
    seen: set[Optional[str]] = set()
    while job.parent is not None:
        parent = next((other for other in attempt.jobs if other.uid == job.parent), None)
        if job.uid in seen or parent is None or not _inside(job, parent.span, parent.runner):
            return False
        seen.add(job.uid)
        job = parent
    return True


def _job_charge(attempt: Attempt, job: Job, names: Names) -> tuple[Optional[_Charge], bool]:
    """``(charge, known)``: no charge for a child span or a job that never ran, unknown without a sound interval."""
    if job.span is None and job.status in _FREE:
        return None, not job.bad_time
    if job.parent is not None:
        return None, included(attempt, job)
    if job.span is None or not job.allocated or job.bad_time:
        return None, False
    return _Charge(job.span, job.runner, _marks(attempt, job), job.uid, job_label(attempt, job, names),
                   attempt), True


def _charges(attempt: Attempt, names: Names) -> tuple[list[_Charge], bool]:
    """The runner allocations of one attempt: its one runner when it names one (its jobs are then child spans)."""
    if attempt.runner is not None:
        if attempt.span is None or attempt.bad_time or not all(_inside(j, attempt.span, attempt.runner) for j in attempt.jobs):
            return [], False
        mark = frozenset([canonical(["attempt", attempt.order, attempt.span])])
        return [_Charge(attempt.span, attempt.runner, mark, None, "session", attempt)], True
    rows = [_job_charge(attempt, job, names) for job in attempt.jobs]
    known = bool(rows) and not attempt.partial and "allocation_unresolved" not in attempt.notes
    return [charge for charge, _ in rows if charge is not None], known and all(sound for _, sound in rows)


def _distinct(rows: Iterable[Sequence[_Charge]]) -> tuple[list[_Charge], bool]:
    """``(charges, undisputed)``: what an earlier attempt already charged is dropped, and so is every interval of a
    job whose records disagree on it. Two jobs of one attempt are always two charges."""
    seen: set[str] = set()
    out, spans = [], dict[str, set[Interval]]()
    for charges in rows:
        out += [charge for charge in charges if not seen & charge.marks]
        seen = seen.union(*(charge.marks for charge in charges))
        for charge in charges:
            if charge.uid is not None:
                spans.setdefault(charge.uid, set()).add(charge.span)
    disputed = {uid for uid, found in spans.items() if len(found) > 1}
    return [charge for charge in out if charge.uid not in disputed], not disputed


def _uncovered(start: float, end: float, until: float) -> tuple[float, float]:
    """``(time not yet covered, new cover)`` of one more span, taken in start order."""
    return max(end - max(start, until), 0), max(end, until)


def _contributions(charges: Sequence[_Charge]) -> list[Contributor]:
    """What each allocation adds: time one named runner already spent is not charged twice."""
    until: dict[str, float] = {}
    out = []
    for charge in sorted(charges, key=lambda c: (c.span, c.label, attempt_order(c.attempt))):
        key = canonical([charge.runner, charge.span.utc]) if charge.runner is not None else canonical(sorted(charge.marks))
        added, until[key] = _uncovered(charge.span.start, charge.span.end, until.get(key, 0))
        out.append(Contributor(charge.label, charge.attempt.scope, charge.attempt.number, added))
    return sorted(out, key=lambda c: (-c.ms, c.label, c.scope or "", c.attempt or 0))


class _Window(NamedTuple):
    start: float
    end: float
    utc: bool


def _final(attempt: Attempt) -> tuple[Optional[float], Optional[bool]]:
    """The attempt's final result: its own completion, else its last job end when every job that ran has one. Nothing
    it measured, its own allocation included, may be later."""
    ends = [job.end for job in attempt.jobs if job.end.ms is not None]
    known = not attempt.partial and all(job.end.ms is not None or (job.status in _FREE and not job.end.bad)
                                        for job in attempt.jobs)
    stated = attempt.completed.ms is not None
    if attempt.completed.bad or not (stated or ends and known):
        return None, None
    final = attempt.completed if stated else max(ends)
    points = (attempt.start, attempt.end, *(p for job in attempt.jobs for p in (job.start, job.end)))
    late = any(p.utc != final.utc or p.ms > (final.ms or 0) for p in points if p.ms is not None)
    return (None, None) if late else (final.ms, final.utc)


def _before(start: Instant, end: Instant, trigger: Instant) -> bool:
    """Is this work shown to have begun before ``trigger``, or on another timeline? Work of unknown start that was over
    by then had begun."""
    known = [p for p in (start, end) if p.ms is not None]
    if any(p.utc != trigger.utc for p in known):
        return True
    moment = trigger.ms or 0
    return any((p.ms or 0) < moment for p in known) or (start.ms is None and end.ms == moment)


def _unexplained(attempt: Attempt, job: Job) -> bool:
    """Work before the trigger, unless this run is shown to have carried the whole job over from an earlier attempt."""
    whole = job.end.ms is not None and job.end.utc == attempt.triggered.utc and job.end.ms <= (attempt.triggered.ms or 0)
    return _before(job.start, job.end, attempt.triggered) and not (job.earlier and whole)


def window(attempt: Attempt) -> Optional[_Window]:
    """From trigger to final result on the attempt's one timeline, or ``None``."""
    end, utc = _final(attempt)
    start = attempt.triggered
    if start.ms is None or end is None or utc is None or start.utc != utc or start.ms > end:
        return None
    if _before(attempt.start, attempt.end, start) or any(_unexplained(attempt, job) for job in attempt.jobs):
        return None
    if start.ms == end and all(p.ms is None for p in (attempt.start, *(job.start for job in attempt.jobs))):
        return None  # no work is known to have begun, so nothing shows that it took no time
    return _Window(start.ms, end, utc)


def _covered(windows: Sequence[_Window]) -> float:
    total, until = 0.0, float("-inf")
    for start, end, _ in sorted(windows):
        added, until = _uncovered(start, end, until)
        total += added
    return total


def _joined(windows: Sequence[Optional[_Window]]) -> Optional[_Window]:
    """From the first trigger to the last result of ``windows``; ``None`` unless all are known on one timeline."""
    known = [w for w in windows if w is not None]
    if not known or len(known) != len(windows) or len({w.utc for w in known}) > 1:
        return None
    return _Window(min(w.start for w in known), max(w.end for w in known), known[0].utc)


def retry_delays(attempts: Sequence[Attempt]) -> dict[int, float]:
    """By position in ``attempts``: how long after the end of the round before it a round of the same scope was first
    triggered. Runs of one round wait on no retry, and a missing round leaves the delay unknown."""
    rounds: dict[tuple[Optional[str], int], list[tuple[int, Optional[_Window]]]] = {}
    for position, attempt in enumerate(attempts):
        if attempt.scope is not None and attempt.place != UNPLACED and "other_change" not in attempt.reasons:
            rounds.setdefault((attempt.scope, attempt.place), []).append((position, window(attempt)))
    delays = {}
    for (scope, place), rows in rounds.items():
        now, before = (_joined([span for _, span in found]) for found in (rows, rounds.get((scope, place - 1), [])))
        if now is not None and before is not None and now.utc == before.utc and now.start >= before.end:
            delays.update({at: now.start - before.end for at, span in rows if span is not None and span.start == now.start})
    return delays


def _elapsed(attempts: Sequence[Attempt], whole: bool) -> tuple[Optional[float], Optional[str]]:
    """Feedback time: trigger to final result over ``whole`` deliveries (delays between attempts included), else over the
    representative round of each scope (nothing between scopes is suite time). A run that only lists part of the plan
    again was never triggered for the whole of it."""
    if not whole and any(job.earlier and job.status not in _FREE for a in attempts for job in a.jobs):
        return None, "partial_rerun"
    found = [window(a) for a in attempts]
    known = [w for w in found if w is not None]
    if len(known) != len(found) or not known:
        return None, "feedback_unknown"
    if len({w.utc for w in known}) > 1:
        return None, "mixed_timelines"
    rounds: dict[Optional[str], list[_Window]] = {}
    for attempt, span in zip(attempts, known, strict=True):
        rounds.setdefault(None if whole else attempt.scope, []).append(span)
    return _covered([joined for joined in map(_joined, rounds.values()) if joined is not None]), None


def measure(attempts: Sequence[Attempt], names: Names, *, whole: bool,
            complete: bool = True) -> Cost:
    """The `Cost` of distinct ``attempts``; ``complete`` is False when some of the work is known to be unobserved."""
    rows = [_charges(a, names) for a in attempts]
    charges, undisputed = _distinct([found for found, _ in rows])
    contributors = _contributions(charges)
    total = sum(c.ms for c in contributors)
    elapsed, why = _elapsed(attempts, whole)
    if not complete:
        return Cost(None, None, "work_unobserved", "work_unobserved", total, tuple(contributors))
    if not rows or not undisputed or not all(known for _, known in rows):
        return Cost(None, elapsed, "runner_time_unknown", why, total if contributors else None, tuple(contributors))
    return Cost(total, elapsed, None, why, None, tuple(contributors))


UNAVAILABLE = Cost(None, None, "no_complete_run", "no_complete_run", None, ())


def representative(owed: Sequence[Obligation], attempts: Sequence[Attempt]) -> Optional[tuple[Attempt, ...]]:
    """The final clean run of the whole owed plan: per owed scope, the latest attempt number whose attempts alone pass
    every owed obligation. ``None`` when any scope has none; never the cheapest run or a mix of attempts."""
    chosen: list[Attempt] = []
    for scope in sorted({ob.scope for ob in owed if ob.scope is not None}):
        due = [ob for ob in owed if ob.scope == scope]
        numbers = sorted({a.number for a in attempts if a.scope == scope and a.number is not None}, reverse=True)
        rounds = ([a for a in attempts if a.scope == scope and a.number == n and not a.history] for n in numbers)
        clean = next((r for r in rounds if _clean(due, r)), None)
        if clean is None:
            return None
        chosen += clean
    return tuple(chosen) or None


def _clean(due: Sequence[Obligation], attempts: Sequence[Attempt]) -> bool:
    return (bool(attempts) and all(a.credited and a.status == "passed" for a in attempts)
            and all(judge(ob, attempts).status == "passed" for ob in due))


def compare(costs: Mapping[str, Cost], metric: str, blockers: Sequence[str]) -> dict[str, Any]:
    """One public metric row: observed values stay visible, the signed proposal-minus-baseline delta only when every
    ``blockers`` check passed and both sides are measured."""
    pairs = {side: (cost.runner, cost.runner_reason) if metric == "runner_ms" else (cost.elapsed, cost.elapsed_reason)
             for side, cost in costs.items()}
    codes = [*blockers, *(f"{side}_{why}" for side, (_, why) in pairs.items() if why is not None)]
    base, head = pairs["baseline"][0], pairs["proposed"][0]
    delta = None if codes or base is None or head is None else shown_ms(head - base)
    return {"baseline": shown_ms(base), "proposed": shown_ms(head), "delta": delta, "valid": delta is not None,
            "reason_codes": codes,
            "partial": {side: shown_ms(cost.partial) if metric == "runner_ms" else None
                        for side, cost in costs.items()}}


def _bounds(raw: Mapping[str, Any]) -> Optional[dict[str, float]]:
    given = {key: milliseconds(raw[key]) for key in ("ceiling_ms", "allowance_ms") if raw.get(key) is not None}
    known = {key: value for key, value in given.items() if value is not None}
    return known if known and len(known) == len(given) else None


def limit_row(raw: Any, views: Mapping[str, Mapping[str, Any]], base_usable: Mapping[str, bool]) -> Optional[dict[str, Any]]:
    """One advisory limit with both supplied bounds and the tighter applicable one; ``None`` when it is not usable.
    An allowance applies only on a baseline that is itself valid."""
    if not isinstance(raw, Mapping) or raw.get("view") not in VIEWS or raw.get("metric") not in METRICS:
        return None
    bounds = _bounds(raw)
    if bounds is None:
        return None
    row = views[raw["view"]][raw["metric"]]
    ceiling, allowance = bounds.get("ceiling_ms"), bounds.get("allowance_ms")
    base = row["baseline"] if base_usable[raw["view"]] else None
    relative = None if allowance is None or base is None else base + allowance
    applicable = min((v for v in (ceiling, relative) if v is not None), default=None)
    observed = row["proposed"]
    return {"view": raw["view"], "metric": raw["metric"], "ceiling_ms": shown_ms(ceiling),
            "allowance_ms": shown_ms(allowance), "baseline_ms": base, "relative_ms": shown_ms(relative),
            "applicable_ms": shown_ms(applicable), "observed_ms": observed,
            "exceeded": None if applicable is None or observed is None else observed > applicable,
            "reason": "baseline_unavailable" if allowance is not None and relative is None else None}


def public_contributors(view: str, side: str, cost: Cost) -> list[dict[str, Any]]:
    return [{"view": view, "side": side, "contributor": c.label, "scope": c.scope, "attempt": c.attempt,
             "runner_ms": shown_ms(c.ms)} for c in cost.contributors]


def public_waits(job: Job) -> dict[str, Any]:
    """The explanatory breakdown of one job, and the batch a v5 receipt names."""
    return {key: shown_ms(job.detail[key]) for key in (*WAIT_KEYS, "batch") if job.detail.get(key) is not None}


def public_receipt(attempt: Attempt, position: int) -> str:
    shown = (public_name(receipt) for receipt in sorted(attempt.execution.receipts))
    return next((name for name in shown if name is not None), None) or f"receipt#{position}"
