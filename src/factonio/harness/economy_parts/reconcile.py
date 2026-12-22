"""From admitted records to settled rounds of work: one attempt per round, one view of each job it ran.

Copies of one round complete each other where they agree. A job listed again by a later round is a pointer: it is checked
against the round that ran it and shown there, but it lends that round nothing and says nothing of the one that lists it.
A contradiction withdraws credit or a measurement, never picks a winner, and never drops what was reported.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Hashable, Iterable, Mapping, NamedTuple, Optional, Sequence, TypeVar

from .evidence import EARLIER_HEAD, OTHER_CHANGE, UNSETTLED, Attempt, Result, Source, attempt_order
from .intake import DIMENSIONS, Enclosing, Expected, Intake, Raw, admit, as_object, expected, listed_jobs, row_claims, unreadable
from .records import (
    CANCEL_REASONS, DISPUTED, OBJECT, Identity, Instant, Job, attempt_number, bounds_of, canonical, claim, ends_of, instant, one, ordered,
    positive_time, read_job, receipt_jobs, says, stated_points, status_of, usable,
)

T = TypeVar("T")
K = TypeVar("K", bound=Hashable)
Link = tuple[str, str]
Slot = tuple[Optional[str], ...]  # a job id, else job, shard and target
_RECEIPT_CHECKS = ("ok", "harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync")
CONFLICTING = "conflicting_records"
_CHECK_BLOCKS = ("mechanical_checks", "local_layer_a")  # the second is what older receipts call the first
RELISTED = "relisted_conflict"
RENAMED = "job_renamed"
# Disputes over whose work a round is, unlike those over its order or time: it is charged to and failed by nobody.
_OWNERLESS = frozenset({"scope_conflict", "trigger_conflict", "workflow_conflict", CONFLICTING, "shared_receipt", "shared_execution"})


class Pointer(NamedTuple):
    """A listed job that an earlier round of the run ran, and what the listing states of its context."""

    round: int
    job: Job
    claims: Mapping[str, str]


class Round(NamedTuple):
    attempt: Attempt
    pointers: tuple[Pointer, ...]


# --- one physical job from the records of it ---------------------------------------------------------------------------


def _same_instant(points: Sequence[Instant]) -> Instant:
    value, clash = one(p if p.ms is not None else None for p in points)
    return DISPUTED if clash or any(p.bad for p in points) else value or Instant(None)


def _case_items(job: Job) -> Optional[list[Any]]:
    return None if job.cases is None else sorted([*key, *outcomes] for key, outcomes in job.cases.items())


def _same_identity(group: Sequence[Job]) -> tuple[frozenset[Identity], bool]:
    """``(every identity stated, conflict)``: only a workflow may be left out of a record; a missing shard or target
    means the whole. A job under two names is disputed for whoever owes either."""
    workflow, clash = one(j.identity[0] for j in group)
    names = frozenset((name[0] or workflow, *name[1:]) for j in group for name in j.names)
    return names, clash or len({name[1:] for name in names}) > 1


def _same_cases(group: Sequence[Job]) -> tuple[Optional[Job], Optional[str], bool]:
    """``(a record with the agreed cases, reason when none, conflict)``; an unreadable report settles nothing."""
    items, clash = one(_case_items(j) for j in group)
    broken = any(j.case_reason == "case_evidence_invalid" for j in group)
    if items is None or broken:
        why = "conflicting_evidence" if clash else "case_evidence_invalid" if broken else "case_evidence_missing"
        return None, why, clash
    return next(j for j in group if j.cases is not None), None, False


def _same_detail(group: Sequence[Job]) -> tuple[dict[str, Optional[float]], bool]:
    found, disputed = {}, False
    for key in sorted({k for j in group for k in j.detail}):
        value, clash = one(j.detail.get(key) for j in group)
        disputed = disputed or clash
        found[key] = None if any(key in j.detail and j.detail[key] is None for j in group) else value
    return found, disputed


def _union(group: Iterable[T], read: Callable[[T], frozenset[K]]) -> frozenset[K]:
    return frozenset(item for member in group for item in read(member))


def _same_job(group: Sequence[Job]) -> Job:
    """One job from ``group``: a blank is filled in, a contradiction proves nothing about the result or cost."""
    if len(group) == 1:  # by far the most common group, with nothing to settle but its own two ends
        start, end = ordered(group[0].start, group[0].end)
        return group[0] if start == group[0].start and end == group[0].end else dataclasses.replace(group[0], start=start, end=end)
    names, renamed = _same_identity(group)
    told, case_reason, case_clash = _same_cases(group)
    status, reason = merged_result([(j.status, j.reason) for j in group])
    if case_clash or renamed:
        status, reason = "unknown", "conflicting_evidence"
    start, end = ordered(_same_instant([j.start for j in group]), _same_instant([j.end for j in group]))
    (parent, parent_clash), (runner, runner_clash) = one(j.parent for j in group), one(j.runner for j in group)
    detail, disputed = _same_detail(group)
    spent = one(j.detail.get("execution_ms") for j in group)[1]  # how long it ran is part of what it cost
    return dataclasses.replace(
        group[0], identity=(one(j.identity[0] for j in group)[0], *group[0].identity[1:]), names=names, status=status,
        reason=reason, start=start, end=end, starts=_union(group, lambda j: j.starts), ends=_union(group, lambda j: j.ends),
        parent=parent, runner=runner, allocated=not (parent_clash or runner_clash or spent) and all(j.allocated for j in group),
        cases=None if told is None else told.cases, case_reason=case_reason, faults=_union(group, lambda j: j.faults),
        quarantined=_union(group, lambda j: j.quarantined), detail=detail, worked=any(j.worked or bool(j.cases) for j in group),
        denied=any(j.denied for j in group), optional=any(j.optional for j in group) and not any(j.status == "passed" and not j.optional for j in group), hook=all(j.hook for j in group),
        notes=tuple(sorted({n for j in group for n in j.notes} | ({"conflicting_detail"} if disputed else set()))))


def _job_order(job: Job) -> str:
    """A total order over every field, so records that tie on identity never fall back to input order."""
    return canonical([job.identity, job.uid, job.start, job.end, job.status, job.reason, job.case_reason, job.runner,
                      job.parent, job.detail, _case_items(job), sorted(job.quarantined), job.notes, job.allocated, job.worked, job.denied, job.optional])


def _own_jobs(listings: Sequence[Sequence[Job]]) -> list[Job]:
    """The jobs one round ran, each from every record of it: by id, else by identity."""
    slots: dict[Slot, list[tuple[int, Job]]] = {}
    for index, jobs in enumerate(listings):
        for job in jobs:
            slots.setdefault((job.uid,) if job.uid is not None else job.identity[1:], []).append((index, job))
    for key in [key for key, rows in slots.items() if rows[0][1].uid is None]:
        _place_unnamed(slots, key)
    return sorted((_same_job(sorted((job for _, job in rows), key=_job_order)) for rows in slots.values()), key=_job_order)


def _place_unnamed(slots: dict[Slot, list[tuple[int, Job]]], key: Slot) -> None:
    """Join the records without a job id to the one job of that identity other records name. When it is not clear which
    job they mean, or whether they are one more, the time they state is no known allocation."""
    rows = slots[key]
    homes = [other for other, listed in slots.items() if listed[0][1].uid is not None
             and any(job.identity[1:] == rows[0][1].identity[1:] for _, job in listed)]
    if len(homes) == 1 and not {index for index, _ in rows} & {index for index, _ in slots[homes[0]]}:
        slots[homes[0]] += slots.pop(key)
    elif homes:
        slots[key] = [(index, dataclasses.replace(job, allocated=job.allocated and not (job.starts or job.ends))) for index, job in rows]


# --- one round from the records of it ---------------------------------------------------------------------------------


def merged_result(rows: Sequence[Result]) -> Result:
    """The one status several records agree on. A blank is filled in; a contradiction, or a statement no reader
    understands beside one that is, proves nothing."""
    unsettled = {reason for status, reason in rows if status == "unknown" and reason in UNSETTLED}
    known = {status for status, _ in rows if status != "unknown"}
    if "conflicting_evidence" in unsettled or len(known) + len(unsettled) > 1:
        return "unknown", "conflicting_evidence"
    if known:
        return next(iter(known)), None
    return "unknown", next((reason for _, reason in rows if reason in unsettled or not unsettled and reason), None)


def _whole(receipt: Raw) -> dict[str, Any]:
    """The outcome fields of a receipt as those of any record."""
    return {"outcome": receipt.get("status"), **{key: receipt.get(key) for key in ("conclusion", "ok", "exit_code")}}


def _stated_result(raw: Mapping[str, Any]) -> Result:
    """The outcome the attempt and its receipt state, with an unusable statement kept apart from none."""
    receipt = as_object(raw.get("receipt"))
    outer = merged_result([status_of(raw), status_of(_whole(receipt))])
    nested = [_nested_result(receipt.get(key)) for key in _CHECK_BLOCKS]
    status, reason = outer if outer[0] == "failed" else merged_result([outer, *nested])
    return status, reason if reason in UNSETTLED else None


def _nested_result(checks: Any) -> Result:
    """What the Mechanical Checks inside a receipt take away from it. Their pass is no pass of the whole receipt."""
    if checks is None:
        return "unknown", None
    if not isinstance(checks, OBJECT):
        return "unknown", "result_unrecognized"
    status, reason = status_of({"outcome": checks.get("status")})
    flags, ran = [checks[flag] for flag in _RECEIPT_CHECKS if checks.get(flag) is not None], checks.get("ran")
    if status == "failed" or any(flag is False for flag in flags):
        return "failed", None
    if not all(isinstance(flag, bool) for flag in (*flags, *([] if ran is None else [ran]))):
        return "unknown", "result_unrecognized"
    if ran is False:
        return "not_run", None
    return ("unknown", None) if status == "passed" else (status, reason)


def _context_reasons(values: Mapping[str, str], side: Expected, scope: Optional[str]) -> list[str]:
    """Why the context of a round is not shown to be the side's. An earlier head is history with its own base: spend,
    never credit."""
    pairs = ((name, values.get(name), side(name, scope)) for name in DIMENSIONS)
    found = [f"{name}_{'unverified' if None in (value, wanted) else 'mismatch'}" for name, value, wanted in pairs if value is None or value != wanted]
    if "head_sha_mismatch" in found:
        return [EARLIER_HEAD, *(why for why in found if why not in ("head_sha_mismatch", "base_sha_mismatch"))]
    return found


def _round(group: Sequence[Intake], side: Expected) -> Round:
    """One attempt from every record of one round, in their stable order."""
    raws, first = [record.raw for record in group], group[0]
    merged = {name: one(record.values.get(name) for record in group) for name in sorted({name for record in group for name in record.values})}
    number, renumbered = one(attempt_number(raw.get("attempt")) for raw in raws)
    values = {name: value for name, (value, _) in merged.items() if value is not None}
    partial = any(value != values.get(name, value) for record in group for name, value in record.partial.items())
    torn = renumbered or partial or any(clash for _, clash in merged.values()) or len({record.scope for record in group}) > 1
    faults = _union(group, lambda record: record.faults) | (frozenset([CONFLICTING]) if torn else frozenset())
    foreign = all(record.foreign for record in group) and not first.mixed
    context = [OTHER_CHANGE] if foreign else [] if first.mixed else _context_reasons(values, side, first.scope)
    runners = [claim(raw.get("runner_id")) for raw in raws]
    runner, clash = one(runners)
    start, end = ordered(*(_same_instant(points) for points in zip(*map(ends_of, raws), strict=True)))
    completed = _same_instant([_completion(raw) for raw in raws])
    bounds, cancel = [bounds_of(raw) for raw in raws], {raw.get("cancel_reason") for raw in raws if raw.get("cancel_reason") in CANCEL_REASONS}
    receipts = frozenset(name for name in (usable(claim(raw.get("receipt_id"))) for raw in raws) if name is not None)
    workflow = values.get("workflow")
    listings = [] if first.mixed else [[*(read_job(job, workflow) for at, job in enumerate(listed_jobs(record.raw)) if at not in record.pointers),
                                        *(read_job(job, workflow, hook=True) for job in receipt_jobs(as_object(record.raw.get("receipt"))))] for record in group]
    pointers = [] if first.mixed else [Pointer(attempt_number(job["run_attempt"]) or 0, read_job(job, workflow), row_claims(job, record.scope))
                                       for record in group for at, job in enumerate(listed_jobs(record.raw)) if at in record.pointers]
    own = tuple(_own_jobs(listings))
    denials = [holder for raw in raws for holder in (raw, _whole(as_object(raw.get("receipt"))))]
    unrun = any(as_object(as_object(raw.get("receipt")).get(key)).get("ran") is False for raw in raws for key in _CHECK_BLOCKS)
    renamed = any(len({name[1:] for name in job.names}) > 1 for job in own)  # no later round settles which job that was
    notes = ((len(group) > 1, "repeated_reference"), (clash or runner is not None and usable(runner) is None, "allocation_unresolved"))
    attempt = Attempt(
        order=first.order, source=Source(first.run, first.round, receipts), number=number, scope=first.scope, values=values,
        stated=("unknown", None) if first.mixed else merged_result([_stated_result(raw) for raw in raws]),
        cancel_reason=next(iter(cancel)) if len(cancel) == 1 else None, jobs=own, runner=usable(runner), start=start, end=end,
        triggered=_same_instant([instant(raw, "triggered_ms", "created_at") for raw in raws]), completed=DISPUTED if end.bad else completed,
        bounds=(_union(bounds, lambda both: both[0]), _union(bounds, lambda both: both[1])),
        triggers_at=_union(raws, lambda raw: stated_points(raw, "triggered_ms", "created_at")),
        completed_at=_union(raws, lambda raw: stated_points(raw, "completed_ms", "completed_at")),
        reasons=tuple(sorted({*faults, *context, *([RENAMED] if renamed else [])})), partial=any(map(unreadable, raws)),
        attributed=all(record.attributable for record in group) and not torn and "head_sha" in values,
        worked=any(map(positive_time, raws)) or any(positive_time(receipt) or any(bounds_of(receipt)) for receipt in (as_object(raw.get("receipt")) for raw in raws)),
        denied=any(says(holder, "not_run") for holder in denials) or unrun and any(job.hook and job.executed for job in own),
        notes=tuple(note for found, note in notes if found), references=len(group))
    return Round(attempt, tuple(sorted(pointers, key=lambda p: (p.round, _job_order(p.job), canonical(p.claims)))))


def _completion(raw: Raw) -> Instant:
    stated = instant(raw, "completed_ms", "completed_at")
    return stated if stated.ms is not None or stated.bad else ends_of(raw)[1]


def _rounds(records: Sequence[Intake], side: Expected) -> list[Round]:
    """The records grouped by the round they state. One that fails a check is joined only to its own copies."""
    groups: dict[str, list[Intake]] = {}
    for record in records:
        groups.setdefault(canonical([record.run, record.round] if record.numbered and not record.faults else record.order), []).append(record)
    return [_round(group, side) for group in groups.values()]


# --- the rounds against each other -------------------------------------------------------------------------------------


def _by_run(attempts: Iterable[Attempt]) -> dict[str, list[Attempt]]:
    """The attempts of each provider run, by round."""
    runs: dict[str, list[Attempt]] = {}
    for attempt in sorted(attempts, key=lambda a: a.source.round or 0):
        if attempt.source.run is not None:
            runs.setdefault(attempt.source.run, []).append(attempt)
    return runs


def _flagged(attempt: Attempt, *reasons: str) -> Attempt:
    return dataclasses.replace(attempt, reasons=tuple(sorted({*attempt.reasons, *reasons})),
                               attributed=attempt.attributed and _OWNERLESS.isdisjoint(reasons)) if reasons else attempt


def _links(attempt: Attempt) -> frozenset[Link]:
    """The identities ``attempt`` claims for itself: its run, its receipts and the jobs it ran."""
    return frozenset([*(("receipt", r) for r in attempt.source.receipts), *(("job", job.uid) for job in attempt.own if job.uid is not None),
                      *([("run", attempt.source.run)] if attempt.source.run is not None else [])])


def _shared_receipts(attempts: Iterable[Attempt]) -> frozenset[Link]:
    """Receipts that several runs claim; the rounds of one run may name one again."""
    seen: dict[Link, set[str]] = {}
    for a in attempts:
        for link in _links(a):
            if link[0] == "receipt":
                seen.setdefault(link, set()).add(canonical(["run", a.source.run] if a.source.run is not None else [a.order]))
    return frozenset(link for link, owners in seen.items() if len(owners) > 1)


class _Clock(NamedTuple):
    """What one attempt shows of its own time on one timeline, by every time that is stated of it there, whatever else is
    said of that moment; a job it only lists again is not its own work."""

    trigger: Optional[float]  # the last one stated
    opened: Optional[float]  # its trigger, else its first known start
    first: Optional[float]  # its earliest known moment
    finished: Optional[float]
    began: Optional[float]  # its last known start of any work
    last: Optional[float]  # its latest known moment, be it only a start


def _known(utc: bool, *groups: Iterable[Instant]) -> list[float]:
    return [p.ms for points in groups for p in points if p.ms is not None and p.utc == utc]


def _clock(attempt: Attempt, utc: bool) -> _Clock:
    trigger = _known(utc, attempt.triggers_at)
    starts = _known(utc, attempt.bounds[0], *(job.starts for job in attempt.own))
    ends = _known(utc, attempt.bounds[1], attempt.completed_at, *(job.ends for job in attempt.own))
    every = [*trigger, *starts, *ends]
    return _Clock(max(trigger, default=None), min(trigger or starts, default=None), min(every, default=None), max(ends, default=None),
                  max(starts, default=None), max(every, default=None))


def _came_first(later: _Clock, earlier: _Clock) -> bool:
    """Is the attempt numbered ``later`` shown to precede the one numbered before it?"""
    if earlier.trigger is not None and later.first is not None and later.first < earlier.trigger:
        return True
    if later.finished is None:
        return False
    if earlier.began is not None and later.finished < earlier.began:
        return True  # some work of the earlier one began only once the later one was over
    if earlier.trigger is None and earlier.opened is not None and later.finished <= earlier.opened:
        return later.opened is None or later.opened < earlier.opened
    unplaced = None in (later.opened, earlier.opened) or (later.trigger is None and earlier.trigger is None)
    return unplaced and earlier.finished is not None and later.finished < earlier.finished


def _overlapping(peers: Sequence[Attempt]) -> bool:
    """Does any round of one run show a time before an earlier one was over? A rerun waits for that."""
    for utc in (False, True):
        over = float("-inf")
        for clock in (_clock(a, utc) for a in peers):
            if clock.first is not None and clock.first < over:
                return True
            over = max(over, clock.last if clock.last is not None else over)
    return False


def disordered(attempts: Iterable[Attempt]) -> bool:
    """Do the attempt numbers of one scope contradict a run's own order, or any known time of the work?"""
    mine = sorted((a for a in attempts if a.number is not None), key=attempt_order)
    for peers in _by_run(mine).values():
        if any((b.number or 0) <= (a.number or 0) for a, b in zip(peers, peers[1:], strict=False)):
            return True
    for utc in (False, True):
        clocks = [(a.number or 0, _clock(a, utc)) for a in mine]
        if any(a[0] < b[0] and _came_first(b[1], a[1]) for i, a in enumerate(clocks) for b in clocks[i + 1:]):
            return True
    return False


def _run_conflicts(peers: Sequence[Attempt]) -> list[str]:
    """What the rounds of one run disagree on, although a run has one subject, scope, trigger and workflow."""
    told: dict[str, list[Optional[str]]] = {"scope_conflict": [a.scope for a in peers], "trigger_conflict": [a.trigger for a in peers],
            "workflow_conflict": [a.values.get("workflow") for a in peers], CONFLICTING: [str(a.foreign) for a in peers]}
    return [why for why, values in told.items() if one(values)[1]] + (["order_conflict"] if _overlapping(peers) else [])


def _reconciled(rounds: Sequence[Round]) -> list[Round]:
    """Distinct rounds checked against each other; one that already failed a check disputes no other."""
    sound = [a for a, _ in rounds if not a.unsound]
    conflicts, shared = {run: _run_conflicts(peers) for run, peers in _by_run(sound).items()}, _shared_receipts(sound)
    swapped = {scope for scope in {a.scope for a in sound} if disordered(a for a in sound if a.scope == scope and not (a.history or a.foreign))}

    def found(a: Attempt) -> list[str]:
        checks = ((bool(shared & _links(a)), "shared_receipt"), (a.scope in swapped and not (a.history or a.foreign), "order_conflict"))
        return [*conflicts.get(a.source.run or "", []), *(why for bad, why in checks if bad)]
    return [row if row.attempt.unsound else row._replace(attempt=_flagged(row.attempt, *found(row.attempt))) for row in rounds]


# --- pointers ----------------------------------------------------------------------------------------------------------


def _apart(told: Instant, known: Instant) -> bool:
    return told.bad and not known.bad or None not in (told.ms, known.ms) and told != known


def _misplaced(told: Job, job: Job, ran: Attempt, peers: Iterable[Attempt]) -> bool:
    """Is a time that only the listing states impossible for ``job``? It must agree with the other end of it, lie within
    the round ``ran`` that ran it, and be after every earlier and before every later one of the ``peers`` of its run."""
    pairs = ((told.start, job.start), (told.end, job.end))
    added = [new for new, known in pairs if known.ms is None and not known.bad and new.ms is not None]
    if not added:
        return False
    start, end = (known if known.ms is not None or known.bad else new for new, known in pairs)
    if None not in (start.ms, end.ms) and start.utc == end.utc and (end.ms or 0) < (start.ms or 0):
        return True
    here = ran.source.round or 0
    for point in added:
        clocks = [(peer.source.round or 0, _clock(peer, point.utc)) for peer in peers]
        since = [*_known(point.utc, ran.triggers_at, ran.bounds[0]), *(c.last for at, c in clocks if at < here and c.last is not None)]
        until = [*_known(point.utc, ran.completed_at, ran.bounds[1]), *(c.first for at, c in clocks if at > here and c.first is not None)]
        if (point.ms or 0) < max(since, default=float("-inf")) or (point.ms or 0) > min(until, default=float("inf")):
            return True
    return False


def _strays(pointer: Pointer, *known: Attempt) -> bool:
    """Does the listing claim another context than the first of ``known`` that states one?"""
    context = {name: value for a in reversed(known) for name, value in (*a.values.items(), *([("scope", a.scope)] if a.scope else []))}
    return any(value != context.get(name, value) for name, value in pointer.claims.items())


def _contradicts(pointer: Pointer, ran: Attempt, job: Job, peers: Iterable[Attempt]) -> bool:
    """Does the listing say anything of ``job`` that the round that ran it does not bear out? A pass or a time only the
    listing states is no contradiction, but supplies nothing either; anything adverse is one."""
    told = pointer.job
    silent = (job.status, job.reason) == ("unknown", "result_not_reported")
    status = (told.status, told.reason) not in ((job.status, job.reason), ("unknown", "result_not_reported")) and not (silent and told.status == "passed")
    cases = told.cases is not None and job.cases is not None and told.cases != job.cases or told.case_reason == "case_evidence_invalid" != job.case_reason
    named = any(value is not None and all(value != name[at] for name in job.names) for at, value in enumerate(told.identity) if at)
    held = any(None not in pair and pair[0] != pair[1] for pair in ((told.runner, job.runner), (told.parent, job.parent)))
    spent = told.detail.get("execution_ms")
    timed = "execution_ms" in told.detail and (spent != job.detail.get("execution_ms", spent) or spent is None and "execution_ms" not in job.detail)
    ran_after_all = job.status == "not_run" and told.signalled and not job.signalled
    unread = "quarantine_unreadable" in told.notes and "quarantine_unreadable" not in job.notes
    return any((status, cases, named, held, timed, ran_after_all, unread, bool(told.faults - job.faults),
                _apart(told.start, job.start), _apart(told.end, job.end), _misplaced(told, job, ran, peers)))


def _at_odds(group: Sequence[Pointer]) -> tuple[bool, bool]:
    """``(any, of context)``: do the listings of one job contradict each other, whatever the round that ran it says? Each may
    fit that alone, and still no two of them can be true."""
    jobs = [pointer.job for pointer in group]
    facts: list[list[Any]] = [[_case_items(job), job.runner, job.parent, job.detail.get("execution_ms"), *job.identity[1:],
                               *(end if end.ms is not None else None for end in (job.start, job.end))] for job in jobs]
    context = any(one(p.claims.get(name) for p in group)[1] for name in {name for p in group for name in p.claims})
    starts, ends = _union(jobs, lambda j: j.starts), _union(jobs, lambda j: j.ends)
    backwards = any(start.utc == end.utc and (end.ms or 0) < (start.ms or 0) for start in starts for end in ends)
    return context or backwards or any(one(values)[1] for values in zip(*facts, strict=True)), context


def _disputed(job: Job, told: Iterable[Job]) -> Job:
    """``job`` after a listing contradicted it: no result and no known cost, with every adverse thing said of it kept."""
    return dataclasses.replace(job, status="unknown", reason=RELISTED, cases=None, case_reason=RELISTED, allocated=False,
                               rumours=job.rumours | (_union(told, lambda other: other.faults) - job.faults))


def _pointed(rounds: Sequence[Round]) -> list[Attempt]:
    """The attempts with every pointer checked against its original and shown as that."""
    homes = {(a.source.run, a.source.round): at for at, (a, _) in enumerate(rounds) if not a.unsound}
    attempts = [a for a, _ in rounds]
    runs = _by_run(a for a in attempts if not a.unsound)
    wrong: dict[tuple[int, Optional[str]], list[Job]] = {}
    liars: set[int] = set()
    strays: set[int] = set()  # the liars that claim another context: it is open whose work they are
    listed: dict[tuple[int, str], list[tuple[int, Pointer]]] = {}
    shown: dict[int, dict[str, tuple[Optional[int], Job]]] = {}
    for at, (attempt, pointers) in enumerate(rounds):
        for pointer in pointers:
            uid = pointer.job.uid or ""
            home = homes.get((attempt.source.run, pointer.round))
            ran = None if home is None else next((job for job in attempts[home].own if job.uid == uid), None)
            shown.setdefault(at, {})[canonical([pointer.round, uid])] = (None if ran is None else home, pointer.job if ran is None else ran)
            stray = _strays(pointer, attempt) if home is None or ran is None else _strays(pointer, attempts[home], attempt)
            strays |= {at} if stray else set()  # where nothing else vouches for its context, only that of the listing could
            if home is not None and ran is not None and not attempt.unsound:
                listed.setdefault((home, uid), []).append((at, pointer))
                if stray or _contradicts(pointer, attempts[home], ran, peers=runs[attempt.source.run or ""]):
                    wrong.setdefault((home, uid), []).append(pointer.job)
                    liars.add(at)
    for key, rows in listed.items():
        odd, context = _at_odds([pointer for _, pointer in rows])
        if odd:
            wrong[key] = [pointer.job for _, pointer in rows]
            liars |= {at for at, _ in rows}
            strays |= {at for at, _ in rows if context}
    liars |= strays
    own = [tuple(_disputed(job, wrong[at, job.uid]) if (at, job.uid) in wrong else job for job in a.jobs) for at, a in enumerate(attempts)]

    def copy(home: Optional[int], job: Job) -> Job:
        now = job if home is None else next(known for known in own[home] if known.uid == job.uid)
        return dataclasses.replace(now, reused=True, number=None if home is None else attempts[home].number)
    return [_flagged(dataclasses.replace(a, attributed=a.attributed and at not in strays, jobs=(*own[at], *(copy(*shown[at][key]) for key in sorted(shown.get(at, {}))))), *([RELISTED] if at in liars else []))
            for at, a in enumerate(attempts)]


# --- one side ----------------------------------------------------------------------------------------------------------


def _identified(attempt: Attempt) -> Attempt:
    """``attempt`` with every job it ran known by its run, round and id, and its parent by that too."""
    origin = [attempt.source.run, attempt.source.round] if attempt.source.run is not None and not attempt.unsound else [attempt.order]
    return dataclasses.replace(attempt, jobs=tuple(dataclasses.replace(
        job, execution=canonical([origin, job.uid or [job.identity[1:]]]), number=attempt.number,
        parent=job.parent and canonical([origin, job.parent])) for job in attempt.jobs))


def read_side(records: Iterable[Raw], side: Raw, subject: Mapping[str, str], around: Enclosing) -> list[Attempt]:
    """The attempts of one side, each round once, settled among themselves."""
    rounds = _reconciled(_rounds(admit(records, side, subject, around), expected(side)))
    return _pointed([row._replace(attempt=_identified(row.attempt), pointers=tuple(
        p._replace(job=dataclasses.replace(p.job, parent=p.job.parent and canonical([[row.attempt.source.run, p.round], p.job.parent]))) for p in row.pointers))
        for row in rounds])


def settle(mine: Sequence[Attempt], others: Sequence[Attempt]) -> tuple[Attempt, ...]:
    """``mine`` in order. An execution both sides claim, by its run, a receipt or one job, is evidence for neither."""
    links = _union(others, _links)
    failing = _failing(mine)
    return tuple(sorted((_flagged(dataclasses.replace(a, explained=a.order in failing), *(["shared_execution"] if _links(a) & links else []))
                         for a in mine), key=attempt_order))


def _failing(attempts: Sequence[Attempt]) -> frozenset[str]:
    """The attempts whose failure a failed job explains: one it ran, or one of its run that no round up to it replaced."""
    found = {a.order for a in attempts if any(job.status == "failed" for job in a.own)}
    for peers in _by_run(a for a in attempts if not (a.unsound or a.foreign)).values():
        last: dict[str, bool] = {}
        for a in peers:
            rows = [(canonical(job.identity[1:]), job.status == "failed") for job in a.own]
            last.update({name: any(failed for other, failed in rows if other == name) for name, _ in rows})
            if any(last.values()):
                found.add(a.order)
    return frozenset(found)
