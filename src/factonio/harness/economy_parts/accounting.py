"""Cost and feedback of a verification plan: allocated runner time and elapsed feedback are measured independently.

An unknown boundary or allocation leaves that one dimension unmeasured (a known subtotal is only ever partial); child
spans, waits and repeated references are never added to a total.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, NamedTuple, Optional, Sequence

from .evidence import Attempt, attempt_order, judge
from .records import Interval, Job, Obligation, canonical, milliseconds, public_name, shown_ms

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
    label: str
    attempt: Attempt


def job_label(attempt: Attempt, job: Job, names: Mapping[str, str]) -> str:
    """The public obligation(s) a job answers, else its opaque position: raw job names never reach a report."""
    known = names.get(canonical([attempt.scope, job.identity[1:]]))
    return known or f"job#{attempt.jobs.index(job) + 1}"


def _marks(attempt: Attempt, job: Job, span: Interval) -> frozenset[str]:
    """A rerun lists the jobs it carries over under new ids with their first interval; both forms are one charge."""
    facts = [job.identity[1:], span]
    keys = [canonical(["uid", job.uid, *facts])] if job.uid is not None else []
    if attempt.execution.run is not None:
        keys.append(canonical(["run", attempt.execution.run[0], *facts]))
    return frozenset(keys or [canonical([attempt.order, *facts])])


def _job_charge(attempt: Attempt, job: Job, names: Mapping[str, str]) -> tuple[Optional[_Charge], bool]:
    """``(charge, known)``: no charge for a child span or a job that never ran, unknown without a sound interval."""
    if job.parent is not None:
        return None, any(other.uid == job.parent for other in attempt.jobs if other is not job)
    if job.span is None:
        return None, job.status in _FREE and not job.bad_time
    return _Charge(job.span, job.runner, _marks(attempt, job, job.span), job_label(attempt, job, names), attempt), True


def _charges(attempt: Attempt, names: Mapping[str, str]) -> tuple[list[_Charge], bool]:
    """The runner allocations of one attempt: its one runner when it names one (its jobs are then child spans)."""
    if attempt.runner is not None:
        if attempt.span is None:
            return [], False
        mark = frozenset([canonical(["attempt", attempt.execution, attempt.span])])
        return [_Charge(attempt.span, attempt.runner, mark, "session", attempt)], True
    rows = [_job_charge(attempt, job, names) for job in attempt.jobs]
    return [charge for charge, _ in rows if charge is not None], bool(rows) and all(known for _, known in rows)


def _distinct(charges: Iterable[_Charge]) -> list[_Charge]:
    seen: set[str] = set()
    out = []
    for charge in charges:
        if not seen & charge.marks:
            out.append(charge)
        seen |= charge.marks
    return out


def _contributions(charges: Sequence[_Charge]) -> list[Contributor]:
    """What each allocation adds: time one named runner already spent is not charged twice."""
    until: dict[str, float] = {}
    out = []
    for charge in sorted(charges, key=lambda c: (c.span, c.label, attempt_order(c.attempt))):
        key = canonical([charge.runner, charge.span.utc]) if charge.runner is not None else canonical(sorted(charge.marks))
        start = max(charge.span.start, until.get(key, 0))
        until[key] = max(charge.span.end, until.get(key, 0))
        out.append(Contributor(charge.label, charge.attempt.scope, charge.attempt.number,
                               max(charge.span.end - start, 0)))
    return sorted(out, key=lambda c: (-c.ms, c.label, c.scope or "", c.attempt or 0))


class _Window(NamedTuple):
    start: float
    end: float
    utc: bool


def _final(attempt: Attempt) -> tuple[Optional[float], Optional[bool]]:
    """The attempt's final result: its own completion, else its last job end when every job that ran has one."""
    ends = [job.span for job in attempt.jobs if job.span is not None]
    known = all(job.span is not None or job.status in _FREE for job in attempt.jobs)
    if attempt.completed.ms is not None:
        late = any(span.utc != attempt.completed.utc or span.end > attempt.completed.ms for span in ends)
        return (None, None) if late else (attempt.completed.ms, attempt.completed.utc)
    if attempt.completed.bad or not ends or not known or len({span.utc for span in ends}) > 1:
        return None, None
    return max(span.end for span in ends), ends[0].utc


def window(attempt: Attempt) -> Optional[_Window]:
    """From trigger to final result on the attempt's one timeline, or ``None``."""
    end, utc = _final(attempt)
    start = attempt.triggered
    if start.ms is None or end is None or utc is None or start.utc != utc or start.ms > end:
        return None
    # A job may only start before the trigger when it was carried over whole from an earlier attempt.
    if any(job.span is not None and job.span.start < start.ms < job.span.end for job in attempt.jobs):
        return None
    return _Window(start.ms, end, utc)


def _covered(windows: Sequence[_Window]) -> float:
    total, until = 0.0, float("-inf")
    for start, end, _ in sorted(windows):
        total += max(end - max(start, until), 0)
        until = max(until, end)
    return total


def _elapsed(attempts: Sequence[Attempt], whole: bool) -> tuple[Optional[float], Optional[str]]:
    """Feedback time: trigger to final result over ``whole`` deliveries (delays between attempts included), else the
    time some run of the representative plan was pending (nothing between its scopes is suite time)."""
    found = [window(a) for a in attempts]
    known = [w for w in found if w is not None]
    if len(known) != len(found) or not known:
        return None, "feedback_unknown"
    if len({w.utc for w in known}) > 1:
        return None, "mixed_timelines"
    return (max(w.end for w in known) - min(w.start for w in known) if whole else _covered(known)), None


def measure(attempts: Sequence[Attempt], names: Mapping[str, str], *, whole: bool,
            complete: bool = True) -> Cost:
    """The `Cost` of distinct ``attempts``; ``complete`` is False when some of the work is known to be unobserved."""
    rows = [_charges(a, names) for a in attempts]
    contributors = _contributions(_distinct(charge for charges, _ in rows for charge in charges))
    total = sum(c.ms for c in contributors)
    elapsed, why = _elapsed(attempts, whole)
    if not complete:
        return Cost(None, None, "work_unobserved", "work_unobserved", total, tuple(contributors))
    if not rows or not all(known for _, known in rows):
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
    return {**{key: shown_ms(value) for key, value in job.waits.items()},
            **({} if job.batch is None else {"batch": job.batch})}


def public_receipt(attempt: Attempt, position: int) -> str:
    return public_name(attempt.execution.receipt) or f"receipt#{position}"
