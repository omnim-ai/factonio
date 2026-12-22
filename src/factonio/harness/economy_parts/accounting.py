"""Cost and feedback of a verification plan: allocated runner time and elapsed feedback are measured independently.

`allocate` turns the settled jobs of one side into one record per physical allocation, under the round that ran it. The
delivery total, every attempt's own cost and the recurring plan are read from that one record, so none of them can
measure other work than the others. An unknown boundary or allocation leaves that one dimension unmeasured (a known
subtotal is only ever partial); child spans, waits and repeated references are never added to a total.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Iterable, NamedTuple, Optional, Sequence

from .evidence import SURE, UNPLACED, UNSCOPED, Attempt, Finding, answers, attempt_order, event_of, matches
from .records import WAIT_KEYS, Instant, Interval, Job, Names, Obligation, Private, canonical, milliseconds, public_name, shown_ms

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
    owner: Attempt  # the attempt that ran it, or that lists it when that one was not supplied
    scope: Optional[str]  # the one its own records made it for, which need not be its owner's
    job: Optional[Job]
    place: int
    number: Optional[int]
    label: str
    runner: Optional[str]
    span: Optional[Interval]  # ``None`` unless its interval and its runner are both known
    measured: frozenset[str]  # the scopes whose own records state that interval
    parent: Optional[str]
    session: Optional[str]
    free: bool  # it never held a runner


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
    scopes = {attempt.scope} if attempt.scope in job.scopes else job.scopes
    event = event_of(attempt, job)
    known = {ob.label for scope in scopes for name in job.names for ob in names.get(canonical([scope, name[1:]]), ())
             if matches(ob.identity, name) and (not event or ob.trigger in (None, event))}
    return "+".join(sorted(known)) or f"job#{sorted((*attempt.jobs, *attempt.asides), key=lambda known: known.reused).index(job) + 1}"


def _inside(job: Job, span: Optional[Interval], runner: Optional[str]) -> bool:
    """Is ``job`` covered by an allocation of ``runner`` over ``span``? Only then is its own time already charged; a
    single known end of it outside is enough to say no."""
    if span is None or not job.allocated or job.bad_time or job.runner not in (None, runner):
        return False
    return all(p.ms is None or (p.utc == span.utc and span.start <= p.ms <= span.end) for p in (job.start, job.end))


def _held(attempt: Attempt, job: Job) -> bool:
    """Is ``job`` part of the session of the attempt that ran it? One made for another scope is only where the session
    covers it: it may have had a runner of its own."""
    return not job.scopes or attempt.scope in job.scopes or _inside(job, attempt.span, attempt.runner)


def _session(attempt: Attempt) -> Optional[Work]:
    """The one runner an attempt held, when it names one: the jobs it ran are then child spans of it."""
    if attempt.runner is None:
        return None
    sound = attempt.span is not None and not attempt.bad_time and all(
        _inside(j, attempt.span, attempt.runner) for j in attempt.own if _held(attempt, j))
    return Work(canonical(["session", attempt.order]), attempt, attempt.scope, None, attempt.place, attempt.number, "session", attempt.runner,
                attempt.span if sound else None, attempt.claimed, None, None, False)


Listing = tuple[Attempt, Job]


def _made_for(owner: Attempt, views: Iterable[Job]) -> Optional[str]:
    """The scope of one physical job: its attempt's where a record says so, else its own, ``None`` when that is open. Local
    work linked from another scope stays local."""
    listed = list(views)
    scopes = {scope for job in listed for scope in job.scopes}
    if not scopes and any(UNSCOPED in job.context for job in listed):
        return None  # it says that its scope is not known, so its owner's is not it
    return owner.scope if not scopes or owner.scope in scopes else "handoff" if "handoff" in scopes else min(scopes)


def observed_scopes(attempts: Sequence[Attempt]) -> frozenset[str]:
    """Every scope whose work ``attempts`` show: that of each physical job once, and what each attempt says of itself."""
    views: dict[str, list[Listing]] = {}
    for attempt in attempts:
        for job in attempt.answerable:
            views.setdefault(job.execution, []).append((attempt, job))
    found = {_made_for(rows[0][0], [job for _, job in rows]) for rows in views.values()}
    found |= {"handoff" if "handoff" in a.claimed else scope for a in attempts for scope in a.claimed}
    return frozenset(scope for scope in found if scope is not None)


def _work(rows: Sequence[Listing], owners: Mapping[str, Attempt], names: Names, teller: Listing) -> Work:
    """One physical job as the attempt that ran it shows it. When that one was not supplied, the attempts that earn credit
    do, else the first one that lists it: the others can dispute its time but never supply it."""
    ranked = sorted(rows, key=lambda row: (not row[0].credited, row[1].reused, attempt_order(row[0])))
    lead, job = ranked[0]
    peers = [j for a, j in ranked if (a.credited if lead.credited else a is lead)]
    owner = owners.get(job.ran_by, lead)
    spans = {j.span for j in peers if j.span is not None}
    sound = len(spans) == 1 and lead.attributed and all(j.allocated and not (j.bad_time or j.unconfirmed) for j in peers)
    parents = {j.parent for j in peers if j.parent is not None}
    free = all(j.span is None and not j.bad_time and not j.executed and j.status in _FREE for j in peers)
    session = canonical(["session", owner.order]) if owner.runner is not None and job.ran_by and _held(owner, job) else None
    return Work(job.execution, owner, _made_for(owner, [j for _, j in rows]), job, job.place, job.number, job_label(*(next(((a, j) for a, j in rows if a is owner and j in (*a.jobs, *a.asides)), teller)), names), next((j.runner for j in peers if j.runner), None),
                next(iter(spans)) if sound else None, frozenset(s for j in peers if j.span is not None for s in j.scopes),
                next(iter(sorted(parents)), None), session, free)


def _apart(works: Mapping[str, Work], listings: Mapping[str, Sequence[Listing]]) -> dict[str, Work]:
    """``works`` with each provider job id charged once: attempts whose run is disputed may list one job as several.
    When these disagree on its time, none of them is known."""
    claims: dict[str, list[Work]] = {}
    for key, rows in listings.items():
        for uid in sorted({job.uid for _, job in rows if job.uid is not None}):
            claims.setdefault(uid, []).append(works[key])
    out = dict(works)
    for twins in (found for found in claims.values() if len(found) > 1):
        first, *rest = sorted(twins, key=lambda work: (not work.owner.credited, work.owner.source.torn, attempt_order(work.owner)))
        agreed = len({work.span for work in twins if work.span is not None}) < 2
        out[first.key] = out[first.key] if agreed else first._replace(span=None)
        out.update({work.key: work._replace(span=None, free=agreed) for work in rest})
    return out


def allocate(attempts: Sequence[Attempt], names: Names) -> Allocation:
    """Every allocation of this Change's attempts, each once, whatever lists it. Work another Change ran is not here."""
    owners = {a.order: a for a in attempts}
    listings: dict[str, list[Listing]] = {}
    tellers = {job.execution: (a, job) for a in reversed(attempts) if not a.foreign for job in (*reversed(a.asides), *reversed(a.jobs))}
    for attempt in attempts:
        for job in () if attempt.foreign else attempt.answerable:
            if job.ran_by not in owners or not owners[job.ran_by].foreign:
                listings.setdefault(job.execution, []).append((attempt, job))
    works = _apart({key: _work(rows, owners, names, tellers[key]) for key, rows in listings.items()}, listings)
    loose = frozenset(key for key, work in works.items() if work.parent is not None and _cover_of(work, works, works.keys()) is None)
    works.update({work.key: work for work in map(_session, (a for a in attempts if not a.foreign)) if work is not None})
    unknown = frozenset(a.order for a in attempts if a.runner is None and (
        a.partial or "allocation_unresolved" in a.notes or not a.own))
    return Allocation(works, unknown, loose)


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
    runner on clocks that cannot be compared are not known to be apart."""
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
    until: dict[str, float] = {}
    slices = []
    for work, span in sorted(paying, key=lambda row: (row[1], row[0].label, attempt_order(row[0].owner), row[0].key)):
        if work.runner in split:
            unknown.append(work)
            continue
        key = canonical(["runner", work.runner] if work.runner is not None else ["work", work.key])
        added, until[key] = _uncovered(span.start, span.end, until.get(key, 0))
        slices.append((work, added))
    return Bill(tuple(slices), tuple(unknown))


def _contributors(found: Bill) -> tuple[Contributor, ...]:
    rows = [Contributor(work.label, work.scope, work.number, ms) for work, ms in found.slices]
    return tuple(sorted(rows, key=lambda c: (-c.ms, c.label, c.scope or "", c.attempt or 0)))


class _Window(NamedTuple):
    start: float
    end: float
    utc: bool


def _comparable(points: Iterable[Instant], utc: bool) -> list[Instant]:
    """``points`` without the other-timeline half of any that is stated on both."""
    return [p for p in points if p.utc == utc or not p.bad]


def _final(attempt: Attempt) -> tuple[Optional[float], Optional[bool]]:
    """The attempt's final result: its own completion, else its last job end when every job it ran has one. A job that
    only unverified records state gives no end, but nothing any record states, disputed or not, may be later."""
    ran = attempt.own
    ends = [job.end for job in ran if job.end.ms is not None and not job.unconfirmed]
    known = not attempt.partial and all(job.end.ms is not None or (job.status in _FREE and not job.end.bad) for job in ran)
    stated = attempt.completed.ms is not None
    if attempt.completed.bad or not (stated or ends and known):
        return None, None
    final = attempt.completed if stated else max(ends)
    points = [point for holder in (attempt.bounds, *((job.starts, job.ends) for job in ran)) for some in holder for point in some]
    late = any(p.utc != final.utc or (p.ms or 0) > (final.ms or 0) for p in _comparable(points, final.utc))
    return (None, None) if late else (final.ms, final.utc)


def _before(starts: Iterable[Instant], ends: Iterable[Instant], trigger: Instant) -> bool:
    """Is this work reported to have begun before ``trigger``, or on another timeline? Work of unknown start that was
    over by then had begun."""
    begun, over, moment = _comparable(starts, trigger.utc), _comparable(ends, trigger.utc), trigger.ms or 0
    if any(p.utc != trigger.utc for p in (*begun, *over)):
        return True
    return any((p.ms or 0) < moment for p in (*begun, *over)) or not begun and any(p.ms == moment for p in over)


def window(attempt: Attempt) -> Optional[_Window]:
    """From trigger to final result on the attempt's one timeline, or ``None``."""
    end, utc = _final(attempt)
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


def _elapsed(rounds: Sequence[Sequence[Attempt]]) -> tuple[Optional[float], Optional[str]]:
    """Feedback time: each of ``rounds`` from its first trigger to its last result, delays inside it included. Nothing
    between two of them is feedback."""
    known = [[window(a) for a in attempts] for attempts in rounds]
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


def unplaced(allocation: Allocation) -> bool:
    """Is there work of an attempt that was not supplied? No attempt then answers for its cost."""
    return any(work.job is not None and not work.job.ran_by and not work.free for work in allocation.works.values())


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
        if work.job is None or work.job.ran_by:
            shares[work.owner.order] = shares.get(work.owner.order, 0) + ms
    return [(None if a.order in unknown or not a.attributed else shares.get(a.order, 0), _elapsed([[a]])[0]) for a in attempts]


UNAVAILABLE = Cost(None, None, "no_complete_run", "no_complete_run", None, ())


class Plan(NamedTuple):
    """One complete execution of the owed plan: the works that stand for it and the round of each scope it began in."""

    works: frozenset[str]
    rounds: tuple[tuple[Attempt, ...], ...]
    known: bool  # every work of its attempts is known, and measured for the scope it answers
    rerun: bool  # a later round of the same run completed it, or only listed it again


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
    works = [work for work in allocation.works.values() if work.owner.order in owned and work.scope in (scope, None)]
    chosen = frozenset().union(*(standing[ob.raw_id].work for ob in due))
    core = [work for work in works if work.key in chosen]
    start = _began(due, works, min((work.place for work in core), default=0)) if len(core) == len(chosen) else None
    if start is None:
        return None
    last = max(work.place for work in core)
    first = [a for a in mine if a.place == start]
    runs = {a.source.run[0] for a in first if a.source.run is not None}
    after = [a for a in attempts if a.lane in (scope, None) and a.place > start and a.status not in ("cancelled", "not_run")
             and not (a.history or a.foreign or a.elsewhere)]
    if any(not a.credited for a in after):
        return None  # it may have run the plan again, so what came before it is not known to be the last run
    later = [a for a in mine if a.place > start and a.source.run is not None and a.source.run[0] in runs]
    used = [*first, *(a for a in later if a.place <= last)]
    final, ran = [a for a in used if a.place == last], {a.order for a in used}
    if not {work.owner.order for work in core} <= ran or not all(a.credited for a in (*first, *final)) or any(
            a.status != "passed" for a in final):
        return None
    chosen |= _rest_of_plan(core, [work for work in works if work.owner.order in ran and (work.job is not None or start == last)])
    sessions = _sessions(chosen, allocation)
    chosen |= sessions
    measured = not any(_mixed(key, chosen, allocation) for key in sessions) and all(scope in work.measured for work, _ in bill(allocation, chosen).slices)
    return Plan(chosen, (tuple(first),), measured and not allocation.open & ran,
                last > start or any(a in after and a.status == "passed" for a in later))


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
    """What a rerun of ``work`` replaces: the same job, shard and target of the same run. One run has one workflow and one
    event, whether each attempt repeats them or not; an independent job has its own."""
    run, job = work.owner.source.run, work.job
    part = [run[0]] if run is not None else [None, work.owner.order]
    return canonical([part, None if job is None else [job.identity[1:], [job.identity[0], event_of(work.owner, job)] if job.apart else None]])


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
                any(p.rerun for p in plans))


def recurring(plan: Optional[Plan], allocation: Allocation) -> Cost:
    """The `Cost` of ``plan``. No single feedback time covers one that a later round completed."""
    if plan is None:
        return UNAVAILABLE
    return _cost(bill(allocation, plan.works), plan.known, (None, "partial_rerun") if plan.rerun else _elapsed(plan.rounds))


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
