"""Cost and feedback of a verification plan: allocated runner time and elapsed feedback are measured independently.

`allocate` turns the settled jobs of one side into one record per physical allocation, under the round that ran it. The
delivery total, every attempt's own cost and the recurring plan are read from that one record, so none of them can
measure other work than the others. An unknown boundary or allocation leaves that one dimension unmeasured (a known
subtotal is only ever partial); child spans, waits and repeated references are never added to a total.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any, Iterable, NamedTuple, Optional, Sequence

from .evidence import SURE, UNPLACED, Attempt, Finding, answers, attempt_order, matches
from .records import SHOWN_DIGITS, WAIT_KEYS, Instant, Interval, Job, Names, Obligation, Private, canonical, milliseconds, public_name, shown_ms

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


class Work(NamedTuple):
    """One allocation of a runner: a physical job, or the session of an attempt that held one runner throughout."""

    key: str
    owner: Attempt  # the attempt that ran it
    job: Optional[Job]
    label: str
    runner: Optional[str]
    span: Optional[Interval]  # ``None`` unless its interval and its runner are both known
    session: Optional[str]
    free: bool  # it never held a runner

    @property
    def place(self) -> int:
        return self.owner.place

    @property
    def parent(self) -> Optional[str]:
        return None if self.job is None else self.job.parent


class Allocation(NamedTuple):
    works: Mapping[str, Work]
    open: frozenset[str]  # the attempts (by ``order``) whose work is not all known
    loose: frozenset[str]  # the jobs not covered by the parent they name


class Bill(NamedTuple):
    """What a selection of the works costs: the time each one adds, and those whose time is not known."""

    slices: tuple[tuple[Work, float], ...]
    unknown: tuple[Work, ...]


def job_label(attempt: Attempt, job: Job, names: Names) -> str:
    """The public obligation(s) a job answers, else its opaque position: raw job names never reach a report."""
    known = {ob.label for name in job.names for ob in names.get((attempt.scope, name[1:]), ())
             if matches(ob.identity, name) and (attempt.trigger is None or ob.trigger in (None, attempt.trigger))}
    return "+".join(sorted(known)) or f"job#{attempt.jobs.index(job) + 1}"


def _inside(job: Job, span: Optional[Interval], runner: Optional[str]) -> bool:
    """Is ``job`` covered by an allocation of ``runner`` over ``span``? Only then is its own time already charged; a
    single known end of it outside is enough to say no."""
    if span is None or not job.allocated or job.bad_time or job.runner not in (None, runner):
        return False
    return all(p.ms is None or (p.utc == span.utc and span.start <= p.ms <= span.end) for p in (job.start, job.end))


def _session(attempt: Attempt) -> Optional[Work]:
    """The one runner an attempt held, when it names one: the jobs it ran are then child spans of it."""
    if attempt.runner is None:
        return None
    sound = attempt.span is not None and not attempt.bad_time and all(_inside(j, attempt.span, attempt.runner) for j in attempt.own)
    return Work(_session_key(attempt), attempt, None, "session", attempt.runner, attempt.span if sound else None, None, False)


def _session_key(attempt: Attempt) -> str:
    return canonical(["session", attempt.order])


def observed_scopes(attempts: Iterable[Attempt]) -> frozenset[str]:
    """Every scope whose work ``attempts`` show."""
    return frozenset(a.scope for a in attempts if a.scope is not None)


def allocate(attempts: Sequence[Attempt], names: Names) -> Allocation:
    """Every allocation of this Change's attempts, each once, in the round that ran it. Work of another Change is not
    here."""
    mine = [a for a in attempts if not a.foreign]
    works = {job.execution: Work(job.execution, a, job, job_label(a, job, names), job.runner, job.span if job.allocated and not (job.bad_time or job.hook) else None,
                                 None if a.runner is None else _session_key(a), job.status in _FREE and not job.signalled) for a in mine for job in a.own}
    loose = frozenset(key for key, work in works.items() if work.parent is not None and _cover_of(work, works, works.keys()) is None)
    works.update({work.key: work for work in map(_session, mine) if work is not None})
    unknown = frozenset(a.order for a in mine if a.runner is None and (a.partial or a.mixed or "allocation_unresolved" in a.notes or not a.own
                                                                        or _untimed(a)))
    return Allocation(works, unknown, loose)


def _untimed(attempt: Attempt) -> bool:
    """Did an attempt that says it never ran show that it did, without a job that accounts for it? That is not known to be free."""
    return attempt.stated[0] == "not_run" and attempt.signalled and all(job.status in _FREE and not job.signalled for job in attempt.own)


def _cover_of(work: Work, works: Mapping[str, Work], chosen: Iterable[str]) -> Optional[str]:
    """The nearest ancestor among ``chosen``, which already pays for ``work``; its own key when there is none, ``None``
    when any step up to the job without a parent is not covered by the next one."""
    seen, step, payer = {work.key}, work, None
    while step.parent is not None:
        parent = works.get(step.parent)
        if parent is None or parent.key in seen or step.job is None or not _inside(step.job, parent.span, parent.runner):
            return None
        payer = payer or (parent.key if parent.key in chosen else None)
        seen.add(parent.key)
        step = parent
    return payer or work.key


def _uncovered(start: float, end: float, until: float) -> tuple[float, float]:
    """``(time not yet covered, new cover)`` of one more span, taken in start order."""
    return max(end - max(start, until), 0), max(end, until)


def bill(allocation: Allocation, chosen: frozenset[str]) -> Bill:
    """What the ``chosen`` works add up to: time one named runner already spent is not charged twice, and spans of one
    runner on clocks that cannot be compared are not known to be apart. Each share has the precision it is shown with, so
    that every total is the sum of what is shown of it."""
    paying, unknown = [], []
    for work in (allocation.works[key] for key in sorted(chosen)):
        if work.free or work.session in chosen:
            continue
        cover = _cover_of(work, allocation.works, chosen)
        if cover == work.key and work.span is not None:
            paying.append((work, work.span))
        elif cover in (None, work.key):
            unknown.append(work)
    clocks: dict[Optional[str], set[bool]] = {}
    for work, span in paying:
        clocks.setdefault(work.runner, set()).add(span.utc)
    split = {runner for runner, found in clocks.items() if runner is not None and len(found) > 1}
    until: dict[tuple[str, str], float] = {}
    slices = []
    for work, span in sorted(paying, key=lambda row: (row[1], row[0].label, attempt_order(row[0].owner), row[0].key)):
        if work.runner in split:
            unknown.append(work)
            continue
        key = ("runner", work.runner) if work.runner is not None else ("work", work.key)
        added, until[key] = _uncovered(span.start, span.end, until.get(key, 0))
        slices.append((work, round(added, SHOWN_DIGITS)))
    return Bill(tuple(slices), tuple(unknown))


def _contributors(found: Bill) -> tuple[Contributor, ...]:
    rows = [Contributor(work.label, work.owner.scope, work.owner.number, ms) for work, ms in found.slices]
    return tuple(sorted(rows, key=lambda c: (-c.ms, c.label, c.scope or "", c.attempt or 0)))


class _Window(NamedTuple):
    start: float
    end: float
    utc: bool


def _comparable(points: Iterable[Instant], utc: bool) -> list[Instant]:
    """``points`` without the other-timeline half of any that is stated on both."""
    return [p for p in points if p.utc == utc or not p.bad]


def _final(attempt: Attempt, chosen: Optional[frozenset[str]]) -> tuple[Optional[float], Optional[bool]]:
    """The attempt's final result: its own completion, else its last job end when every job it ran has one. For ``chosen``
    works it is the end of the last of these, since the attempt may stay open longer; its completion only stands in where
    none of them has a time. Nothing any record states of an end, disputed or not, may be later."""
    ran = [job for job in attempt.own if chosen is None or job.execution in chosen]
    held = chosen is not None and _session_key(attempt) in chosen and attempt.end.ms is not None
    ends = [job.end for job in ran if job.end.ms is not None] + ([attempt.end] if held else [])
    known = not attempt.partial and (held or all(job.end.ms is not None or (job.status in _FREE and not job.end.bad) for job in ran))
    timed = chosen is not None and any(job.starts or job.ends or job.bad_time for job in ran)
    stated = attempt.completed.ms is not None and not timed and not held
    if attempt.completed.bad or not (stated or ends and known) or len({end.utc for end in ends}) > 1 and not stated:
        return None, None
    final = attempt.completed if stated else max(ends)
    whole = () if timed or held else (attempt.bounds,)
    points = [point for holder in (*whole, *((job.starts, job.ends) for job in ran)) for some in holder for point in some]
    late = any(p.utc != final.utc or (p.ms or 0) > (final.ms or 0) for p in _comparable(points, final.utc))
    late = late or not stated and any(p.utc != final.utc or (p.ms or 0) < (final.ms or 0) for p in _comparable({*attempt.completed_at, *attempt.bounds[1]}, final.utc))
    return (None, None) if late else (final.ms, final.utc)


def _before(starts: Iterable[Instant], ends: Iterable[Instant], trigger: Instant) -> bool:
    """Is this work reported to have begun before ``trigger``, or on another timeline? Work of unknown start that was
    over by then had begun."""
    begun, over, moment = _comparable(starts, trigger.utc), _comparable(ends, trigger.utc), trigger.ms or 0
    if any(p.utc != trigger.utc for p in (*begun, *over)):
        return True
    return any((p.ms or 0) < moment for p in (*begun, *over)) or not begun and any(p.ms == moment for p in over)


def window(attempt: Attempt, chosen: Optional[frozenset[str]] = None) -> Optional[_Window]:
    """From trigger to final result, of the ``chosen`` works or of all, on the attempt's one timeline, or ``None``."""
    end, utc = _final(attempt, chosen)
    start = attempt.triggered
    if start.ms is None or end is None or utc is None or start.utc != utc or start.ms > end:
        return None
    if _before(*attempt.bounds, start) or any(_before(job.starts, job.ends, start) for job in attempt.own):
        return None
    if start.ms == end and not attempt.bounds[0] and not any(job.starts for job in attempt.own):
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
        if attempt.scope is not None and attempt.place != UNPLACED and not attempt.foreign:
            rounds.setdefault((attempt.scope, attempt.place), []).append((position, window(attempt)))
    delays = {}
    for (scope, place), rows in rounds.items():
        now, before = (_joined([span for _, span in found]) for found in (rows, rounds.get((scope, place - 1), [])))
        if now is not None and before is not None and now.utc == before.utc and now.start >= before.end:
            delays.update({at: now.start - before.end for at, span in rows if span is not None and span.start == now.start})
    return delays


def _elapsed(rounds: Sequence[Sequence[Attempt]], chosen: Optional[frozenset[str]] = None) -> tuple[Optional[float], Optional[str]]:
    """Feedback time: each of ``rounds`` from its first trigger to its last result, delays inside it included. Nothing
    between two of them is feedback."""
    known = [[window(a, chosen) for a in attempts] for attempts in rounds]
    found = [span for spans in known for span in spans if span is not None]
    if not found or len(found) != sum(map(len, known)):
        return None, "feedback_unknown"
    if len({span.utc for span in found}) > 1:
        return None, "mixed_timelines"
    return _covered([joined for joined in map(_joined, known) if joined is not None]), None


def _cost(found: Bill, known: bool, elapsed: tuple[Optional[float], Optional[str]]) -> Cost:
    contributors = _contributors(found)
    total = sum(c.ms for c in contributors)
    if not known or found.unknown:
        return Cost(None, elapsed[0], "runner_time_unknown", elapsed[1], total if contributors else None, contributors)
    return Cost(total, elapsed[0], None, elapsed[1], None, contributors)


def _billed(allocation: Allocation) -> Bill:
    return bill(allocation, frozenset(key for key, work in allocation.works.items() if work.owner.attributed))


def delivery(attempts: Sequence[Attempt], allocation: Allocation, *, complete: bool) -> Cost:
    """The `Cost` of all ``attempts``; ``complete`` is False when some of the work is known to be unobserved."""
    found = _billed(allocation)
    cost = _cost(found, bool(attempts) and not allocation.open & {a.order for a in attempts}, _elapsed([attempts]))
    if complete:
        return cost
    return Cost(None, None, "work_unobserved", "work_unobserved", sum(ms for _, ms in found.slices), cost.contributors)


def attempt_costs(attempts: Sequence[Attempt], allocation: Allocation) -> list[tuple[Optional[float], Optional[float]]]:
    """``(runner time, feedback)`` of each attempt: its own share of the delivery bill, so the shares of a fully measured
    delivery add up to its total. Work it only lists again is charged where it ran."""
    found = _billed(allocation)
    unknown = allocation.open | {work.owner.order for work in found.unknown}
    shares: dict[str, float] = {}
    for work, ms in found.slices:
        shares[work.owner.order] = shares.get(work.owner.order, 0) + ms
    return [(None if a.order in unknown or not a.attributed else shares.get(a.order, 0), _elapsed([[a]])[0]) for a in attempts]


UNAVAILABLE = Cost(None, None, "no_complete_run", "no_complete_run", None, ())


class Plan(NamedTuple):
    """One complete execution of the owed plan: the works that stand for it and the round of each scope it began in."""

    works: frozenset[str]
    rounds: tuple[tuple[Attempt, ...], ...]
    known: bool  # every work of its attempts is known
    rerun: bool  # a later round of the same run completed it, or only listed it again
    repeated: bool = False  # several runs of one round each did the same owed work, so together they are no single execution


def _began(due: Sequence[Obligation], works: Sequence[Work], latest: int) -> Optional[int]:
    """The last round, up to ``latest``, that ran a job for everything in ``due``, whatever came of it."""
    places = sorted({work.place for work in works if work.place <= latest}, reverse=True)
    return next((place for place in places if all(
        any(work.place == place and work.job is not None and answers(ob, work.owner, work.job) == SURE for work in works) for ob in due)), None)


def _scope_plan(scope: str, due: Sequence[Obligation], standing: Mapping[str, Finding], attempts: Sequence[Attempt],
                allocation: Allocation) -> Optional[Plan]:
    """The plan of one scope from the very executions its protection rests on. They must belong to one run (or one round
    of several) that began with the whole plan and ended clean; an older or cheaper job never stands in for them."""
    mine = [a for a in attempts if a.scope == scope and not (a.history or a.foreign)]
    owned = {a.order for a in mine}
    works = [work for work in allocation.works.values() if work.owner.order in owned ]
    chosen = frozenset().union(*(standing[ob.raw_id].work for ob in due))
    core = [work for work in works if work.key in chosen]
    start = _began(due, works, min((work.place for work in core), default=0)) if len(core) == len(chosen) else None
    if start is None:
        return None
    last = max(work.place for work in core)
    first = [a for a in mine if a.place == start]
    runs = {a.source.run for a in first if a.source.run is not None}
    after = [a for a in attempts if a.scope in (scope, None) and a.place > start and a.status not in ("cancelled", "not_run")
             and not (a.history or a.foreign or a.elsewhere)]
    if any(not a.credited for a in after):
        return None  # it may have run the plan again, so what came before it is not known to be the last run
    later = [a for a in mine if a.place > start and a.source.run in runs]
    used = [*first, *(a for a in later if a.place <= last)]
    final, ran = [a for a in used if a.place == last], {a.order for a in used}
    if not {work.owner.order for work in core} <= ran or not all(a.credited for a in (*first, *final)) or any(
            a.status != "passed" for a in final):
        return None
    chosen |= _rest_of_plan(core, [work for work in works if work.owner.order in ran and (work.job is not None or start == last)])
    sessions = _sessions(chosen, allocation)
    chosen |= sessions
    measured = not any(_mixed(key, chosen, allocation) for key in sessions)
    return Plan(chosen, (tuple(first),), measured and not allocation.open & ran,
                last > start or any(a in after and a.status == "passed" for a in later), any(len(standing[ob.raw_id].work) > 1 for ob in due))


def _sessions(chosen: frozenset[str], allocation: Allocation) -> frozenset[str]:
    """The sessions that held a runner for ``chosen`` jobs, setup included. One that also ran work a later round replaced
    is left out when its jobs account for all of its time: each of them is then charged its own."""
    found = {work.session for key, work in allocation.works.items() if key in chosen and work.session is not None and not work.free}
    return frozenset(key for key in found - chosen if key in allocation.works and not _separable(key, chosen, allocation))


def _mixed(session: str, chosen: frozenset[str], allocation: Allocation) -> bool:
    """Did the session also run work that is not ``chosen``? Its total is then no cost of the chosen work."""
    return any(work.session == session and not work.free and key not in chosen for key, work in allocation.works.items())


def _separable(session: str, chosen: frozenset[str], allocation: Allocation) -> bool:
    jobs = {key: work for key, work in allocation.works.items() if work.session == session and not work.free}
    held = allocation.works[session].span
    if held is None or not _mixed(session, chosen, allocation) or any(work.span is None for work in jobs.values()):
        return False
    return _covered([_Window(*work.span) for work in jobs.values() if work.span is not None]) == held.end - held.start


def _work_name(work: Work) -> str:
    """What a rerun of ``work`` replaces: the same job, shard and target of the same run, which has one workflow and event."""
    return canonical([work.owner.source.run or [work.owner.order], None if work.job is None else [work.job.identity[1:]]])


def executed_work(plan: Plan, allocation: Allocation) -> Counter[str]:
    """What the jobs ``plan`` measures are, owed or not, and how often each ran: it must match on both sides, also where the policy leaves the
    workflow or event of a check open."""
    works = (allocation.works[key] for key in plan.works)
    return Counter(canonical([work.owner.scope, work.owner.values.get("workflow"), work.owner.trigger, work.job.identity[1:]]) for work in works if work.job is not None)


def _rest_of_plan(core: Sequence[Work], works: Sequence[Work]) -> frozenset[str]:
    """What else the same runs held a runner for: the last execution of each job that is not owed, and its session."""
    owed = {_work_name(work) for work in core}
    latest: dict[str, int] = {}
    others = [(work, _work_name(work)) for work in works if not work.free]
    for work, name in others:
        latest[name] = max(latest.get(name, 0), work.place)
    return frozenset(work.key for work, name in others if name not in owed and work.place == latest[name])


def representative(owed: Sequence[Obligation], standing: Mapping[str, Finding], attempts: Sequence[Attempt],
                   allocation: Allocation) -> Optional[Plan]:
    """The one complete, clean execution of the whole owed plan that its protection rests on, scope by scope. ``None``
    when any scope has none."""
    if not owed or any(standing[ob.raw_id].status != "passed" for ob in owed):
        return None
    found = [_scope_plan(scope, [ob for ob in owed if ob.scope == scope], standing, attempts, allocation)
             for scope in sorted({ob.scope for ob in owed if ob.scope is not None})]
    plans = [plan for plan in found if plan is not None]
    if len(plans) != len(found) or not plans:
        return None
    return Plan(frozenset().union(*(p.works for p in plans)), tuple(r for p in plans for r in p.rounds), all(p.known for p in plans),
                any(p.rerun for p in plans), any(p.repeated for p in plans))


def recurring(plan: Optional[Plan], allocation: Allocation) -> Cost:
    """The `Cost` of ``plan``. No single feedback time covers one that a later round completed."""
    if plan is None:
        return UNAVAILABLE
    if plan.repeated:
        return UNAVAILABLE._replace(runner_reason="plan_repeated", elapsed_reason="plan_repeated")
    return _cost(bill(allocation, plan.works), plan.known, (None, "partial_rerun") if plan.rerun else _elapsed(plan.rounds, plan.works))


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


def public_receipt(attempt: Attempt, position: int, private: Private) -> str:
    """The receipt id, unless it holds one of the ``private`` names."""
    shown = (public_name(receipt) for receipt in sorted(attempt.source.receipts) if receipt not in private)
    return next((name for name in shown if name is not None), None) or f"receipt#{position}"
