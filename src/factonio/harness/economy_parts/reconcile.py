"""Reconciliation of evidence records: one attempt per physical execution, one job per physical job.

Every record of one thing is merged in a single step from what each states, so a contradiction can never be read as a
blank by a later one. A contradiction withdraws credit or a measurement; it never picks a winner.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Hashable, Iterable, NamedTuple, Optional, Sequence, TypeVar

from .evidence import (
    BRANCH_OWED, BRANCHED, NUMBERED, UNPLACED, Attempt, Execution, attempt_order, doubt, merged_result,
)
from .records import DISPUTED, FLAKY, INVALID, SCOPES, CaseKey, Identity, Instant, Job, canonical, one, ordered

K = TypeVar("K", bound=Hashable)

_FOREIGN = "other_change"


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


def _faults(group: Sequence[Job]) -> frozenset[Optional[CaseKey]]:
    """Every failure any record states. A contradiction withdraws the result, never the fact that a failure was reported."""
    cases = {key for j in group for key, outcomes in (j.cases or {}).items() if {"failed", FLAKY} & {*outcomes}}
    return frozenset().union(cases, *(j.faults for j in group), *([None] for j in group if j.status == "failed"))


def _same_job(group: Sequence[Job]) -> Job:
    """One job from every record of it: a blank is filled in, a contradiction proves nothing about the result or cost."""
    names, renamed = _same_identity(group)
    told, case_reason, case_clash = _same_cases(group)
    status, reason = merged_result([(j.status, j.reason) for j in group])
    if case_clash or renamed:
        status, reason = "unknown", "conflicting_evidence"
    start, end = ordered(_same_instant([j.start for j in group]), _same_instant([j.end for j in group]))
    (parent, parent_clash), (runner, runner_clash) = one(j.parent for j in group), one(j.runner for j in group)
    detail, disputed = _same_detail(group)
    return dataclasses.replace(
        group[0], identity=(one(j.identity[0] for j in group)[0], *group[0].identity[1:]), names=names,
        scopes=frozenset().union(*(j.scopes for j in group)), status=status, reason=reason, start=start, end=end,
        parent=parent, runner=runner, allocated=not (parent_clash or runner_clash) and all(j.allocated for j in group),
        cases=None if told is None else told.cases, case_reason=case_reason,
        quarantined=frozenset().union(*(j.quarantined for j in group)), detail=detail, faults=_faults(group),
        notes=tuple(sorted({n for j in group for n in j.notes} | ({"conflicting_detail"} if disputed else set()))))


def _job_order(job: Job) -> str:
    """A total order over every field, so records that tie on identity never fall back to input order."""
    return canonical([job.identity, job.uid, job.start, job.end, job.status, job.reason, job.case_reason, job.runner,
                      job.parent, job.detail, _case_items(job), sorted(job.quarantined), job.notes, job.allocated])


Listing = tuple[int, Job]  # the position of the record or attempt that lists a job, and the job as it lists it


def _merge_jobs(records: Sequence[Sequence[Job]]) -> tuple[Job, ...]:
    groups: dict[str, list[Listing]] = {}
    for at, job in ((at, job) for at, jobs in enumerate(records) for job in jobs):
        groups.setdefault(canonical(["id", job.uid] if job.uid is not None else job.identity), []).append((at, job))
    for key in [key for key, rows in groups.items() if rows[0][1].uid is None]:
        _place_unnamed(groups, key)
    merged = (_same_job(sorted((job for _, job in rows), key=_job_order)) for rows in groups.values())
    return tuple(sorted(merged, key=_job_order))


def _place_unnamed(groups: dict[str, list[Listing]], key: str) -> None:
    """Join the records without a job id to the one job of that identity other records name. When it is not clear which
    job they mean, or whether they are one more, the time they state is no known allocation."""
    rows = groups[key]
    homes = [other for other, listed in groups.items() if listed[0][1].uid is not None
             and any(job.identity[1:] == rows[0][1].identity[1:] for _, job in listed)]
    if len(homes) == 1 and not {at for at, _ in rows} & {at for at, _ in groups[homes[0]]}:
        groups[homes[0]] += groups.pop(key)
    elif homes:
        groups[key] = [(at, dataclasses.replace(job, allocated=job.allocated and job.start.ms is None and job.end.ms is None))
                       for at, job in rows]


def _common_scope(claimed: frozenset[str]) -> Optional[str]:
    """Local work stays local however it is linked; any other disagreement leaves the scope unresolved."""
    return "handoff" if "handoff" in claimed else next(iter(claimed)) if len(claimed) == 1 else None


def _union(group: Sequence[Attempt], read: Callable[[Attempt], frozenset[str]]) -> frozenset[str]:
    return frozenset().union(*map(read, group))


def _all_history(group: Sequence[Attempt]) -> bool:
    """Is it an earlier head's work for every record that names a head? A record that disputes that keeps it current,
    so that what it did not pass still counts."""
    return any(a.history for a in group) and all(a.history or "head_sha_unverified" in a.unstated for a in group)


def _merged_reasons(group: Sequence[Attempt], claimed: frozenset[str], targets: frozenset[str]) -> set[str]:
    """Every contradiction any record shows, plus each missing fact that no other record supplies."""
    kept = {r for a in group for r in a.reasons if r not in a.unstated or all(r in b.reasons for b in group)}
    modes = targets - {NUMBERED, BRANCHED, BRANCH_OWED}
    unnamed = "pr" in modes and NUMBERED not in targets or BRANCH_OWED in targets and BRANCHED not in targets
    unsure = INVALID in modes or len(modes) > 1 or unnamed
    checks = ((len(_union(group, lambda a: a.triggers)) > 1, "trigger_conflict"),
              (len(_union(group, lambda a: a.workflows)) > 1, "workflow_conflict"),
              (_common_scope(claimed) is None and len(claimed) > 1, "scope_conflict"),
              (unsure, "receipt_target_unverified"),
              (any(a.history for a in group) and not _all_history(group), "mixed_executions"))
    return kept | {reason for bad, reason in checks if bad}


def _in_workflow(job: Job, workflow: str) -> Job:
    identity = (workflow, *job.identity[1:])
    return dataclasses.replace(job, identity=identity, names=frozenset([identity]))


def _merged(group: Sequence[Attempt]) -> Attempt:
    """One attempt from every record of one execution, in their stable order."""
    claimed, targets = _union(group, lambda a: a.claimed), _union(group, lambda a: a.targets)
    workflows, scope = _union(group, lambda a: a.workflows), _common_scope(claimed)
    jobs = [a.jobs for a in group]
    if len(workflows) == 1:  # a run has one workflow, whichever record names it
        jobs = [tuple(_in_workflow(job, *workflows) for job in listed) for listed in jobs]
    runner, runner_clash = one(a.runner for a in group)
    start, end = ordered(_same_instant([a.start for a in group]), _same_instant([a.end for a in group]))
    notes = ((len(group) > 1, "repeated_reference"), (scope is not None and len(claimed) > 1, "scope_conflict"),
             (runner_clash, "allocation_unresolved"))
    return dataclasses.replace(
        group[0], number=min((a.number for a in group if a.number is not None), default=None),
        execution=Execution(next((a.execution.run for a in group if a.execution.run is not None), None),
                            _union(group, lambda a: a.execution.receipts)),
        scope=scope, claimed=claimed, triggers=_union(group, lambda a: a.triggers), workflows=workflows, targets=targets,
        stated=merged_result([a.stated for a in group]), cancel_reason=one(a.cancel_reason for a in group)[0],
        jobs=_merge_jobs(jobs), runner=runner, start=start, end=end, triggered=_same_instant([a.triggered for a in group]),
        completed=DISPUTED if end.bad else _same_instant([a.completed for a in group]),
        reasons=tuple(sorted(_merged_reasons(group, claimed, targets))),
        history=_all_history(group), elsewhere=all(a.elsewhere for a in group), attributed=any(a.attributed for a in group),
        partial=any(a.partial for a in group), references=sum(a.references for a in group),
        notes=tuple(sorted({n for a in group for n in a.notes} | {note for found, note in notes if found})))


def _links(attempts: Iterable[Attempt]) -> frozenset[tuple[str, str]]:
    """The source identities ``attempts`` name: a receipt or a provider job id, whatever the wrapper says."""
    return frozenset((kind, value) for a in attempts for kind, values in (("job", a.uids), ("receipt", a.execution.receipts))
                     for value in values)


def _clusters(attempts: Iterable[Attempt]) -> list[list[Attempt]]:
    """``attempts`` joined, transitively, by any source identity they share."""
    clusters: list[tuple[frozenset[tuple[str, str]], list[Attempt]]] = []
    for attempt in attempts:
        links, members, apart = _links([attempt]), [attempt], []
        for known, others in clusters:
            if known & links:
                links, members = links | known, others + members
            else:
                apart.append((known, others))
        clusters = [*apart, (links, members)]
    return [members for _, members in clusters]


def _by_run(attempts: Iterable[Attempt], key: Callable[[tuple[str, int]], K]) -> dict[K, list[Attempt]]:
    """The attempts that name a run, in order, grouped by ``key`` of its id and attempt number."""
    runs: dict[K, list[Attempt]] = {}
    for attempt in attempts:
        if attempt.execution.run is not None:
            runs.setdefault(key(attempt.execution.run), []).append(attempt)
    return runs


def _flagged(attempt: Attempt, *reasons: str) -> Attempt:
    return dataclasses.replace(attempt, reasons=tuple(sorted({*attempt.reasons, *reasons}))) if reasons else attempt


def coalesce(attempts: Iterable[Attempt]) -> tuple[Attempt, ...]:
    """One attempt per physical execution, however many wrappers reference it, in a stable order. Records of another
    Repository or Change are merged on their own: what they claim is never a fact of this Change's work, and one that
    names the very same execution disputes whose work that is."""
    records = sorted(attempts, key=lambda a: a.order)
    others = _executions([a for a in records if _FOREIGN in a.reasons])
    mine = _executions([a for a in records if _FOREIGN not in a.reasons])
    return _reconciled([*(_flagged(a, *["mixed_executions"] * any(_twins(a, other) for other in others)) for a in mine), *others])


def _twins(one_record: Attempt, other: Attempt) -> bool:
    runs = one_record.execution.run, other.execution.run
    return runs[0] == runs[1] if None not in runs else bool(_links([one_record]) & _links([other]))


def _executions(records: Sequence[Attempt]) -> list[Attempt]:
    """``records`` merged by execution. One without a run joins the one run it shares a receipt or job with; one that
    spans several runs proves nothing."""
    runs = _by_run(records, lambda run: run)
    links, spanning = {run: _links(group) for run, group in runs.items()}, []
    for cluster in _clusters(a for a in records if a.execution.run is None):
        homes = [run for run, known in links.items() if known & _links(cluster)]
        if len(homes) == 1:
            runs[homes[0]] += cluster
        else:
            spanning.append(_flagged(_merged(cluster), *(["mixed_executions"] if homes else [])))
    return [*(_merged(sorted(group, key=lambda a: a.order)) for group in runs.values()), *spanning]


def _shared_interval(job: Job, trigger: Instant, old: Job) -> bool:
    """Is ``job`` the earlier ``old`` under a new id: the same work with a boundary in common and none that differs,
    unless it is shown to have started after its own attempt was triggered?"""
    pairs = [(a, b) for a, b in ((job.start, old.start), (job.end, old.end)) if a.ms is not None and b.ms is not None]
    if job.identity[1:] != old.identity[1:] or not pairs or any(a != b for a, b in pairs):
        return False
    if trigger.ms is None:
        return True
    return job.start.ms < trigger.ms if job.start.ms is not None else (job.end.ms or 0) <= trigger.ms


def _homes(groups: Sequence[Sequence[Listing]], attempt: Attempt) -> dict[int, int]:
    """The earlier physical job each listed job repeats, both by position: by id first, then by interval."""
    homes: dict[int, int] = {}
    tests: tuple[Callable[[Job, Job], bool], ...] = (
        lambda job, old: job.uid is not None and job.uid == old.uid,
        lambda job, old: _shared_interval(job, attempt.triggered, old))
    for test in tests:
        for at, job in enumerate(attempt.jobs):
            free = (i for i in range(len(groups)) if at not in homes and i not in homes.values())
            home = next((i for i in free if any(test(job, old) for _, old in groups[i])), None)
            if home is not None:
                homes[at] = home
    return homes


def _relisted(peers: Sequence[Attempt]) -> list[Attempt]:
    """The attempts of one run, in run order, with every job a later one lists again marked as one physical job that only
    the first of them ran. What each listing states is left as it is: `_with_facts` settles that once credit is known."""
    groups: list[list[Listing]] = []
    for index, attempt in enumerate(peers):
        homes = _homes(groups, attempt)
        for at, job in enumerate(attempt.jobs):
            if at in homes:
                groups[homes[at]].append((index, job))
            else:
                groups.append([(index, job)])
    listed: list[list[Job]] = [[] for _ in peers]
    for group in groups:
        marks = frozenset(canonical(["job", job.uid]) if job.uid is not None else canonical([peers[i].order, job.identity])
                          for i, job in group)
        first = group[0][0]
        for position, (index, job) in enumerate(group):  # another Change's listing matters only if it is the first
            before = tuple(peers[i].order for i, _ in group[:position] if i == first or _FOREIGN not in peers[i].reasons)
            listed[index].append(dataclasses.replace(job, marks=marks, earlier=before))
    return [dataclasses.replace(attempt, jobs=tuple(jobs)) for attempt, jobs in zip(peers, listed, strict=True)]


def _reused(attempts: Sequence[Attempt]) -> frozenset[tuple[str, str]]:
    """Job ids and receipts several distinct executions claim; the attempts of one run may name one again."""
    seen: dict[tuple[str, str], set[str]] = {}
    for attempt in attempts:
        run = attempt.execution.run
        for link in _links([attempt]):
            seen.setdefault(link, set()).add(canonical(["run", run[0]] if run is not None else ["record", attempt.order]))
    return frozenset(link for link, owners in seen.items() if len(owners) > 1)


class _Clock(NamedTuple):
    """What one attempt shows of its own time on one timeline; a job it only lists again is not its own work."""

    trigger: Optional[float]
    opened: Optional[float]  # its trigger, else its first known start
    first: Optional[float]  # its earliest known moment
    finished: Optional[float]


def _clock(attempt: Attempt, utc: bool) -> _Clock:
    def known(*points: Instant) -> list[float]:
        return [p.ms for p in points if p.ms is not None and p.utc == utc]

    own = [job for job in attempt.jobs if not job.earlier]
    trigger = known(attempt.triggered)
    starts, ends = known(attempt.start, *(j.start for j in own)), known(attempt.completed, attempt.end, *(j.end for j in own))
    return _Clock(min(trigger, default=None), min(trigger or starts, default=None),
                  min([*trigger, *starts, *ends], default=None), max(ends, default=None))


def _came_first(later: _Clock, earlier: _Clock) -> bool:
    """Is the attempt numbered ``later`` shown to precede the one numbered before it?"""
    if earlier.trigger is not None and later.first is not None and later.first < earlier.trigger:
        return True
    if later.finished is None:
        return False
    if earlier.trigger is None and earlier.opened is not None and later.finished <= earlier.opened:
        return later.opened is None or later.opened < earlier.opened
    unplaced = None in (later.opened, earlier.opened) or (later.trigger is None and earlier.trigger is None)
    return unplaced and earlier.finished is not None and later.finished < earlier.finished


def disordered(attempts: Iterable[Attempt]) -> bool:
    """Do the attempt numbers of one scope contradict a run's own attempt order, or any known time of the work?"""
    mine = sorted((a for a in attempts if a.number is not None), key=attempt_order)
    for peers in _by_run(mine, lambda run: run[0]).values():
        orders = sorted((a.number or 0, a.execution.run[1]) for a in peers if a.execution.run is not None)
        if any(b[1] < a[1] or b[0] == a[0] for a, b in zip(orders, orders[1:], strict=False)):
            return True
    for utc in (False, True):
        clocks = [(a.number or 0, _clock(a, utc)) for a in mine]
        if any(a[0] < b[0] and _came_first(b[1], a[1]) for i, a in enumerate(clocks) for b in clocks[i + 1:]):
            return True
    return False


def _run_conflicts(peers: Sequence[Attempt]) -> list[str]:
    """What the records of one run disagree on anywhere, although a run has one scope, one trigger and one workflow."""
    checks = ((_union(peers, lambda a: a.claimed), "scope_conflict"), (_union(peers, lambda a: a.triggers), "trigger_conflict"),
              (_union(peers, lambda a: a.workflows), "workflow_conflict"))
    return [reason for found, reason in checks if len(peers) > 1 and len(found) > 1]


def _place(attempt: Attempt, attempts: Sequence[Attempt]) -> int:
    """The attempt's number, else where the run's own order puts it among its numbered attempts. Without any, that order
    is its place only if the scope saw no other run."""
    run = attempt.execution.run
    if attempt.number is not None or run is None:
        return attempt.number or UNPLACED
    mine = [a for a in attempts if a.scope == attempt.scope and _FOREIGN not in a.reasons and a is not attempt]
    peers = [(a.execution.run[1], a.number) for a in mine
             if a.execution.run is not None and a.execution.run[0] == run[0] and a.number is not None]
    if peers:
        order, number = max((peer for peer in peers if peer[0] <= run[1]), default=min(peers))
        return max(number + run[1] - order, 0)
    return UNPLACED if any(a.execution.run is None or a.execution.run[0] != run[0] for a in mine) else run[1]


def _reconciled(attempts: Sequence[Attempt]) -> tuple[Attempt, ...]:
    """Distinct executions checked against each other: a contradiction withdraws credit, never picks a winner."""
    settled = [a for a in attempts if a.execution.run is None]
    for peers in _by_run(attempts, lambda run: run[0]).values():
        settled += _relisted(sorted(peers, key=lambda a: (a.execution.run or ("", 0), _FOREIGN in a.reasons)))
    settled = [dataclasses.replace(a, place=_place(a, settled)) for a in settled]
    runs = _by_run((a for a in settled if _FOREIGN not in a.reasons), lambda run: run[0])
    sound = [a for a in settled if not {"mixed_executions", _FOREIGN} & {*a.reasons}]
    reused, conflicts = _reused(sound), {run: _run_conflicts(peers) for run, peers in runs.items()}
    swapped = {scope for scope in SCOPES if disordered(a for a in sound if a.scope == scope and not a.history)}
    out = []
    for a in settled:
        run = a.execution.run[0] if a.execution.run is not None else ""
        shared = {kind for kind, _ in reused & _links([a])}
        checks = (("job" in shared, "shared_job"), ("receipt" in shared, "shared_receipt"), (a.scope in swapped and not a.history, "order_conflict"))
        found = [why for bad, why in checks if bad] if "mixed_executions" not in a.reasons else []
        out.append(a if _FOREIGN in a.reasons else _flagged(a, *conflicts.get(run, []), *found))
    return tuple(sorted(out, key=attempt_order))


def refuse_shared(attempts: Sequence[Attempt], others: Sequence[Attempt]) -> tuple[Attempt, ...]:
    """An execution both sides claim, by its run, a receipt or one job, is evidence for neither. Credit is final here,
    so the jobs that several attempts list are settled last."""
    runs, links = _by_run(others, lambda run: run[0]), _links(others)
    return _with_origins(_with_facts([_flagged(a, "shared_execution") if _links([a]) & links or (
        a.execution.run is not None and a.execution.run[0] in runs) else a for a in attempts]))


def _physical(attempt: Attempt, job: Job) -> str:
    return canonical([attempt.execution.run and attempt.execution.run[0], sorted(job.marks)])


def _with_facts(attempts: Sequence[Attempt]) -> list[Attempt]:
    """Every physical job of a run settled from all its listings. A parent is the physical job it names, in whichever
    listing that is stated; another Change's listings neither give nor take anything."""
    groups: dict[str, list[Listing]] = {}
    for at, attempt in enumerate(attempts):
        for job in attempt.jobs if attempt.execution.run is not None and _FOREIGN not in attempt.reasons else ():
            groups.setdefault(_physical(attempt, job), []).append((at, job))
    homes: dict[tuple[Any, str], str] = {}  # the physical job behind an id, by attempt and by run
    for key, rows in groups.items():
        homes.update({(holder, job.uid): key for at, job in rows if job.uid is not None
                      for holder in (at, (attempts[at].execution.run or ("",))[0])})
    named = {(at, key): job.uid for key, rows in groups.items() for at, job in rows}

    def parent_of(at: int, job: Job) -> Optional[str]:
        run = (attempts[at].execution.run or ("",))[0]
        return job.parent and (homes.get((at, job.parent)) or homes.get((run, job.parent)) or job.parent)

    credited = [a.credited for a in attempts]
    facts: dict[tuple[int, str], Job] = {}
    for key, rows in groups.items():
        listings = [(at, dataclasses.replace(job, parent=parent_of(at, job))) for at, job in rows]
        for at, job in rows if len(rows) > 1 else ():
            found = _settled_listing(at, listings, credited)
            parent = found.parent and (named.get((at, found.parent)) or job.parent or found.parent)
            facts[at, key] = dataclasses.replace(found, identity=(found.identity[0], *job.identity[1:]), uid=job.uid,
                                                 parent=parent, earlier=job.earlier)
    return [dataclasses.replace(a, jobs=tuple(sorted((facts.get((at, _physical(a, job)), job) for job in a.jobs), key=_job_order)))
            for at, a in enumerate(attempts)]


def _settled_listing(at: int, listings: Sequence[Listing], credited: Sequence[bool]) -> Job:
    """The job as the attempt at ``at`` lists it, completed by the listings that earn credit as it does. Any other one
    can only contradict it. Listings that state different facts leave its result unknown wherever it is listed, so that
    no earlier result of it is relied on either."""
    trusted = [job for i, job in listings if i == at or credited[i] and credited[at]]
    known = _same_job(trusted)
    jobs = [*trusted, *(_limited(job, known) for i, job in listings if not (i == at or credited[i] and credited[at]))]
    merged = _same_job(jobs)
    results = {merged.reason, merged.case_reason} - {why for job in jobs for why in (job.reason, job.case_reason)}
    moved = any(point(merged).bad and not any(point(job).bad for job in jobs)
                for point in (lambda job: job.start, lambda job: job.end))
    if moved or "conflicting_evidence" in results:
        return dataclasses.replace(merged, status="unknown", reason="relisted_conflict")
    return merged


def _limited(job: Job, known: Job) -> Job:
    """``job`` without whatever ``known`` leaves blank, so that it fills nothing in. A runner or parent that only it
    states leaves the allocation open."""
    silent = known.status == "unknown" and known.reason == "result_not_reported"
    unlisted = known.cases is None and known.case_reason == "case_evidence_missing"
    blank = Instant(None)
    return dataclasses.replace(
        job, status="unknown" if silent else job.status, reason=known.reason if silent else job.reason,
        faults=frozenset(fault for fault in job.faults if not (silent if fault is None else unlisted)),
        cases=None if unlisted else job.cases, case_reason=known.case_reason if unlisted else job.case_reason,
        start=blank if known.start == blank else job.start, end=blank if known.end == blank else job.end,
        runner=known.runner and job.runner, parent=known.parent and job.parent,
        allocated=job.allocated and (known.runner or job.runner) == known.runner and (known.parent or job.parent) == known.parent,
        names=frozenset((known.identity[0] and name[0], *name[1:]) for name in job.names),
        identity=(known.identity[0] and job.identity[0], *job.identity[1:]),
        detail={key: value for key, value in job.detail.items() if key in known.detail})


def _with_origins(attempts: Sequence[Attempt]) -> tuple[Attempt, ...]:
    """Each job listed again placed in the round that ran it, and marked ``unbound`` when an attempt that listed it
    before earns no credit or cannot be relied on: a new wrapper neither lends it another context nor settles what that
    attempt left open. Time spent on the one runner of an earlier attempt was charged there and is not known job by job."""
    ran = {a.order: a for a in attempts if a.execution.run is not None}

    def settle(job: Job) -> Job:
        before = [ran[order] for order in job.earlier]
        own_time = all(a.runner is None and "allocation_unresolved" not in a.notes for a in before)
        return dataclasses.replace(job, unbound=any(not a.credited or doubt(a) is not None for a in before),
                                   origin=before[0].place if before else None, allocated=job.allocated and own_time)

    return tuple(dataclasses.replace(a, jobs=tuple(settle(job) for job in a.jobs)) for a in attempts)
