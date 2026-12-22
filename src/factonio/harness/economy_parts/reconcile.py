"""Reconciliation of evidence records in one pass: rounds of work, the physical jobs they list, one view of each job.

`coalesce` keeps every record as it was stated. It indexes the attempts that list a job apart from the execution that
ran it, so a job listed again stays in the round that ran it. `settle` then decides once, when all credit is known,
what each attempt may rely on. A record supplies a fact only to work of its own scope and verified context; any other
record of the same execution can only contradict. A contradiction withdraws credit or a measurement, never picks a
winner, and never drops what was reported.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Callable, Hashable, Iterable, Mapping, NamedTuple, Optional, Sequence, TypeVar

from .evidence import (
    BRANCH_OWED, BRANCHED, NUMBERED, OTHER_CHANGE, UNPLACED, Attempt, OwnTime, Source, attempt_order, expected, headless,
    listed_jobs, merged_result, read_attempt, refers_back,
)
from .records import (
    DISPUTED, INVALID, UNKNOWN, Fault, Identity, Instant, Job, canonical, one, ordered, usable,
)

T = TypeVar("T")
K = TypeVar("K", bound=Hashable)
Links = frozenset[tuple[str, str]]
Slot = tuple[Optional[str], ...]  # a job id, else job, shard and target


class Sighting(NamedTuple):
    """One record of a physical job, exactly as stated: the attempt that lists it (by position), the record of that
    attempt, and whether that record may supply a fact another one leaves out."""

    at: int
    record: int
    donor: bool
    job: Job


class Execution(NamedTuple):
    """One physical job of one run. ``ran_in`` is the run attempt that ran it, ``None`` when its records disagree on
    that; ``origin`` is the position of that attempt, ``None`` when it was not supplied. It is ``disputed`` when a later
    attempt lists it as work of another context than the one that ran it."""

    key: str
    ran_in: Optional[int]
    origin: Optional[int]
    seen: tuple[Sighting, ...]
    disputed: bool = False


class Ledger(NamedTuple):
    attempts: tuple[Attempt, ...]
    executions: tuple[Execution, ...]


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
    trigger, torn = one(j.trigger for j in group)
    return dataclasses.replace(
        group[0], trigger=INVALID if torn else trigger, identity=(one(j.identity[0] for j in group)[0], *group[0].identity[1:]), names=names, status=status,
        reason=reason, start=start, end=end, starts=_union(group, lambda j: j.starts), ends=_union(group, lambda j: j.ends),
        parent=parent, runner=runner, allocated=not (parent_clash or runner_clash) and all(j.allocated for j in group),
        cases=None if told is None else told.cases, case_reason=case_reason, faults=_union(group, lambda j: j.faults),
        rumours=_union(group, lambda j: j.rumours), context=_union(group, lambda j: j.context),
        quarantined=_union(group, lambda j: j.quarantined), detail=detail,
        notes=tuple(sorted({n for j in group for n in j.notes} | ({"conflicting_detail"} if disputed else set()))))


def _unclean(job: Job) -> frozenset[Fault]:
    """What the case report of ``job`` says beside plain passes, if only that it cannot be read."""
    broken = {(None, "unreadable")} if job.case_reason == "case_evidence_invalid" else set()
    return frozenset(broken | {(key, "unreadable") for key, words in (job.cases or {}).items() if words != ("passed",)})


def _limited(job: Job, known: Job) -> Job:
    """``job`` without whatever ``known`` leaves blank, so that it fills nothing in. A runner or parent that only it
    states leaves the allocation open, and an adverse result that only it states stays on record as a rumour."""
    silent = known.status == "unknown" and known.reason == "result_not_reported"
    unlisted = known.cases is None and known.case_reason == "case_evidence_missing"
    blank = Instant(None)
    faults = frozenset(fault for fault in job.faults if not (silent if fault[0] is None else unlisted))
    return dataclasses.replace(
        job, status="unknown" if silent else job.status, reason=known.reason if silent else job.reason, faults=faults,
        rumours=job.rumours | (job.faults - faults) | (_unclean(job) if unlisted else frozenset()), cases=None if unlisted else job.cases, case_reason=known.case_reason if unlisted else job.case_reason,
        start=blank if known.start == blank else job.start, end=blank if known.end == blank else job.end,
        runner=known.runner and job.runner, parent=known.parent and job.parent,
        allocated=job.allocated and (known.runner or job.runner) == known.runner and (known.parent or job.parent) == known.parent,
        names=frozenset((known.identity[0] and name[0], *name[1:]) for name in job.names),
        identity=(known.identity[0] and job.identity[0], *job.identity[1:]),
        detail={key: value for key, value in job.detail.items() if key in known.detail})


def _job_order(job: Job) -> str:
    """A total order over every field, so records that tie on identity never fall back to input order."""
    return canonical([job.identity, job.uid, job.start, job.end, job.status, job.reason, job.case_reason, job.runner,
                      job.parent, job.detail, _case_items(job), sorted(job.quarantined), job.notes, job.allocated,
                      sorted(job.scopes), job.round])


# --- one round of a run from the records of it -------------------------------------------------------------------------


def _common_scope(claimed: frozenset[str]) -> Optional[str]:
    """Local work stays local however it is linked; any other disagreement leaves the scope unresolved."""
    return "handoff" if "handoff" in claimed else next(iter(claimed)) if len(claimed) == 1 else None


def _donors(group: Sequence[Attempt], scope: Optional[str]) -> list[Attempt]:
    """The records whose facts stand for the round: those of its scope, and among them those with a settled context."""
    own = [a for a in group if scope in a.claimed] or list(group)
    return [a for a in own if a.donor] or own


def _all_history(group: Sequence[Attempt]) -> bool:
    """Is it an earlier head's work for every record that names a head? A record that disputes that keeps it current,
    so that what it did not pass still counts."""
    return any(a.history for a in group) and all(a.history or "head_sha_unverified" in a.unstated for a in group)


def _head_disputed(group: Sequence[Attempt]) -> bool:
    """Does any record state a head that is unusable or that another one contradicts? One that states none does not."""
    return any(a.history for a in group) and not _all_history(group) or any(
        {"head_sha_invalid", "head_sha_unverified"} & {*a.reasons} - a.unstated for a in group)


def _merged_reasons(group: Sequence[Attempt], donors: Sequence[Attempt], claimed: frozenset[str]) -> set[str]:
    """Every contradiction any record shows, plus each missing fact that no donor supplies. Where every record says
    that some of its context is unknown there is none: two of them do not vouch for each other."""
    kept = {r for a in group for r in a.reasons if r not in a.unstated} | {
        r for a in donors for r in a.unstated if not any(b.donor and r not in b.reasons for b in donors)}
    named = frozenset({NUMBERED, BRANCHED})
    targets = _union(group, lambda a: a.targets - named) | _union(donors, lambda a: a.targets & named)
    modes = targets - {NUMBERED, BRANCHED, BRANCH_OWED}
    unnamed = "pr" in modes and NUMBERED not in targets or BRANCH_OWED in targets and BRANCHED not in targets
    unsure = INVALID in modes or len(modes) > 1 or unnamed
    torn = any(a.history for a in group) and not _all_history(group) or one(a.source.round for a in group)[1]
    checks = ((_common_scope(claimed) is None and len(claimed) > 1, "scope_conflict"), (unsure, "receipt_target_unverified"),
              (torn, "mixed_executions"))
    return kept | {reason for bad, reason in checks if bad} | {*_disputes(group)}


def _disputes(group: Sequence[Attempt]) -> list[str]:
    """What ``group`` disagrees on although one run has one trigger and one workflow."""
    known = {"trigger_conflict": _union(group, lambda a: a.triggers), "workflow_conflict": _union(group, lambda a: a.workflows)}
    return [reason for reason, values in known.items() if len(values - {UNKNOWN}) > 1]


def _stated_instant(group: Sequence[Attempt], donors: Sequence[Attempt], read: Callable[[Attempt], Instant]) -> Instant:
    known = _same_instant([read(a) for a in donors])
    return known if known == Instant(None) else _same_instant([read(a) for a in group])


def _round(group: Sequence[Attempt]) -> Attempt:
    """One attempt from every record of one round, in their stable order; its jobs are indexed apart from it."""
    claimed = _union(group, lambda a: a.claimed)
    scope = _common_scope(claimed)
    donors = _donors(group, scope)
    runner, clash = one(a.runner for a in donors)
    clash = clash or any(a.runner not in (None, runner) for a in group)
    start, end, triggered, completed = (_stated_instant(group, donors, read) for read in (
        lambda a: a.start, lambda a: a.end, lambda a: a.triggered, lambda a: a.completed))
    start, end = ordered(start, end)
    stated, whole = merged_result([a.stated for a in donors]), merged_result([a.stated for a in group])
    notes = ((len(group) > 1, "repeated_reference"), (scope is not None and len(claimed) > 1, "scope_conflict"),
             (clash, "allocation_unresolved"))
    return dataclasses.replace(
        group[0], number=min((a.number for a in group if a.number is not None), default=None),
        source=Source(next((a.source.run for a in group if a.source.run is not None), None),
                      _union(group, lambda a: a.source.receipts), one(a.source.round for a in group)[0], all(a.source.named for a in group)),
        scope=scope, claimed=claimed, triggers=_union(donors, lambda a: a.triggers), workflows=_union(donors, lambda a: a.workflows),
        targets=_union(group, lambda a: a.targets), stated=stated if stated == ("unknown", None) and whole[0] == "passed" else whole,
        cancel_reason=one(a.cancel_reason for a in group)[0], jobs=(), runner=runner, start=start, end=end, triggered=triggered,
        completed=DISPUTED if end.bad else completed,
        bounds=(_union(group, lambda a: a.bounds[0]), _union(group, lambda a: a.bounds[1])),
        triggers_at=_union(group, lambda a: a.triggers_at), completed_at=_union(group, lambda a: a.completed_at),
        reasons=tuple(sorted(_merged_reasons(group, donors, claimed))), history=_all_history(group),
        elsewhere=all(a.elsewhere for a in group), attributed=any(a.attributed for a in group) and not _head_disputed(group),
        partial=any(a.partial for a in group), references=sum(a.references for a in group), uids=_union(group, lambda a: a.uids),
        notes=tuple(sorted({n for a in group for n in a.notes} | {note for found, note in notes if found})))


def _links(attempts: Iterable[Attempt]) -> Links:
    """The source identities ``attempts`` name: a receipt or a provider job id, whatever the wrapper says."""
    return frozenset((kind, value) for a in attempts for kind, values in (("job", a.uids), ("receipt", a.source.receipts))
                     for value in values)


def _claimed(attempt: Attempt) -> Links:
    """The identities ``attempt`` claims for itself: a job of another attempt that it lists again is that one's."""
    return _links([attempt]) - {("job", uid) for uid in attempt.borrowed}


def _same_round(attempts: Iterable[Attempt]) -> Links:
    """What shows that records without a run list the same round: one receipt or one attempt number."""
    return frozenset(link for a in attempts for link in (*(("receipt", r) for r in a.source.receipts), ("number", str(a.number))))


def _clusters(attempts: Iterable[Attempt], read: Callable[[Iterable[Attempt]], Links] = _links) -> list[list[Attempt]]:
    """``attempts`` joined, transitively, by any link they share."""
    clusters: list[tuple[Links, list[Attempt]]] = []
    for attempt in attempts:
        links, members, apart = read([attempt]), [attempt], []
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
        if attempt.source.run is not None:
            runs.setdefault(key(attempt.source.run), []).append(attempt)
    return runs


def _flagged(attempt: Attempt, *reasons: str) -> Attempt:
    return dataclasses.replace(attempt, reasons=tuple(sorted({*attempt.reasons, *reasons}))) if reasons else attempt


Round = tuple[Attempt, Sequence[Attempt]]  # a round and the records it was read from


def _home(homes: Mapping[tuple[str, int], Links], cluster: Sequence[Attempt]) -> Optional[tuple[str, int]]:
    """The round that records without a run list: the one they state, else the first one of their one run that lists every
    job of it they do."""
    owed, stated = _links(cluster) & _union(homes.values(), lambda links: links), {a.source.round for a in cluster} - {None}
    if len({run for run, _ in homes}) != 1:
        return None
    return next((home for home in sorted(homes, key=lambda home: home[1]) if owed <= homes[home] and stated <= {home[1]}), None)


def _unnamed_run(cluster: Sequence[Attempt]) -> list[list[Attempt]]:
    """Records that share a job but name no run: rounds of one unnamed run when their numbers tell them apart. Each has
    the run attempt it states where every one does, else its number."""
    rounds = [list(cluster)] if any(a.number is None for a in cluster) else _clusters(cluster, _same_round)
    if len(rounds) < 2:
        return [list(cluster)]
    run = canonical(["unnamed", min(a.order for a in cluster)])
    stated = [one(a.source.round for a in group)[0] for group in rounds]
    numbers = [min(a.number or 0 for a in group) for group in rounds]
    places = numbers if None in stated or len({*stated}) < len(rounds) else stated
    return [[dataclasses.replace(a, source=a.source._replace(run=(run, place or 0), named=False)) for a in group]
            for group, place in zip(rounds, places, strict=True)]


def _rounds(records: Sequence[Attempt]) -> list[Round]:
    """``records`` grouped by the round they list. One that spans several runs or rounds proves nothing."""
    runs = _by_run((a for a in records if not a.source.torn), lambda run: run)
    links, apart, spanning = {run: _links(group) for run, group in runs.items()}, [], []
    for cluster in _clusters(a for a in records if a.source.run is None and not a.source.torn):
        homes = {run: known for run, known in links.items() if known & _links(cluster)}
        home = _home(homes, cluster) if homes else None
        if home is not None:
            runs[home] += cluster
        elif homes:
            spanning.append((_flagged(_round(cluster), "mixed_executions"), cluster))
        else:
            apart += _unnamed_run(cluster)
    for cluster in _clusters(a for a in records if a.source.torn):
        apart += _unnamed_run([dataclasses.replace(a, source=a.source._replace(run=None)) for a in cluster])
    groups = [sorted(group, key=lambda a: a.order) for group in (*runs.values(), *apart)]
    return [*((_round(group), group) for group in groups), *spanning]


# --- the physical jobs of a run ----------------------------------------------------------------------------------------


def _in_workflow(job: Job, ran: Attempt, own: bool) -> Job:
    """``job`` under the one workflow that the records of the round that ran it name. Another round that lists it, so
    not its ``own``, adds none."""
    workflow = usable(one(ran.workflows)[0])
    if job.identity[0] in (UNKNOWN, INVALID, workflow) or own and workflow is None or job.apart and job.identity[0] is not None:
        return job
    identity = (workflow, *job.identity[1:])
    return dataclasses.replace(job, identity=identity, names=frozenset([identity]))


def _slots(at: int, listed: Round) -> list[list[Sighting]]:
    """The jobs one round lists, each with every record of it: by id, else by identity."""
    _, records = listed
    slots: dict[Slot, list[Sighting]] = {}
    for index, record in enumerate(records):
        donor = record.donor or not any(other.donor for other in records if other.claimed == record.claimed)
        for job in record.jobs:
            key = (job.uid,) if job.uid is not None else job.identity[1:]
            slots.setdefault(key, []).append(Sighting(at, index, donor and not headless(job) and not job.stray, job))
    for key in [key for key, rows in slots.items() if rows[0].job.uid is None]:
        _place_unnamed(slots, key)
    ranked = [rows if len(rows) == 1 else sorted(rows, key=lambda s: _job_order(s.job)) for rows in slots.values()]
    return ranked if len(ranked) < 2 else sorted(ranked, key=lambda rows: _job_order(rows[0].job))


def _place_unnamed(slots: dict[Slot, list[Sighting]], key: Slot) -> None:
    """Join the records without a job id to the one job of that identity other records name. When it is not clear which
    job they mean, or whether they are one more, the time they state is no known allocation."""
    rows = slots[key]
    homes = [other for other, listed in slots.items() if listed[0].job.uid is not None
             and any(s.job.identity[1:] == rows[0].job.identity[1:] for s in listed)]
    if len(homes) == 1 and not {s.record for s in rows} & {s.record for s in slots[homes[0]]}:
        slots[homes[0]] += slots.pop(key)
    elif homes:
        slots[key] = [s._replace(job=dataclasses.replace(s.job, allocated=s.job.allocated and not (s.job.starts or s.job.ends)))
                      for s in rows]


def _shared_interval(job: Job, trigger: Instant, old: Job) -> bool:
    """Is ``job`` the earlier ``old`` under a new id: the same work with a boundary in common and none that differs,
    unless it is shown to have started after its own attempt was triggered?"""
    pairs = [(a, b) for a, b in ((job.start, old.start), (job.end, old.end)) if a.ms is not None and b.ms is not None]
    if job.identity[1:] != old.identity[1:] or not pairs or any(a != b for a, b in pairs):
        return False
    if trigger.ms is None:
        return True
    return job.start.ms < trigger.ms if job.start.ms is not None else (job.end.ms or 0) <= trigger.ms


def _begun(groups: Iterable[Iterable[Instant]], utc: bool) -> Optional[float]:
    """The earliest time stated on one timeline."""
    return min((p.ms for points in groups for p in points if p.utc == utc and p.ms is not None), default=None)


class _Peers(NamedTuple):
    """The rounds of one run in run order, with their positions."""

    attempts: Sequence[Attempt]
    rows: Sequence[tuple[int, Round]]

    def ordinal(self, at: int) -> int:
        source = self.attempts[at].source
        return source.round or 0 if source.run is None else source.run[1]

    def ran_in(self, seen: Sequence[Sighting]) -> Optional[int]:
        """The run attempt that ran a job: the one its records state, else the first that lists it, unless it had begun
        before that one. ``None`` when they state several, or one that had not begun when the job was first listed."""
        first, stated = min(self.ordinal(s.at) for s in seen), {s.job.round for s in seen if s.job.round is not None}
        foreign = self.attempts[seen[0].at].foreign
        jobs = [s.job for s in seen if self.attempts[s.at].foreign == foreign]
        if not stated:
            return self._begun_in(first, first, jobs)
        told = next(iter(stated))
        if len(stated) > 1 or told == INVALID:
            return None
        known = [self.ordinal(at) for at, _ in self.rows if self.attempts[at].source.round == int(told)]
        ran = max((place for place in known if place <= first), default=int(told))
        return self._begun_in(first, ran, jobs) if ran <= first else None

    def _begun_in(self, first: int, told: int, jobs: Sequence[Job]) -> Optional[int]:
        """The run attempt that can have run ``jobs``, first listed by number ``first`` and by every time any listing of
        them states: ``told``, unless they began before it did or, where that is an earlier one, after it was over. A
        number they state themselves is then no answer. Else it is the only earlier one with room for them, supplied or
        not; ``None`` when there are several."""
        times = [(utc, _begun([j.starts for j in jobs], utc), _begun([j.ends for j in jobs], utc)) for utc in (False, True)]

        def early(number: int) -> bool:
            opened = [(self._opened(number, utc), start, end) for utc, start, end in times]
            return any(at is not None and (start < at if start is not None else end is not None and end <= at) for at, start, end in opened)

        def over(number: int) -> bool:
            closed = [(self._closed(number, utc), start) for utc, start, _ in times]
            return any(at is not None and start is not None and start >= at for at, start in closed)

        if told < first:
            supplied = any(self.ordinal(at) == told for at, _ in self.rows)
            return None if told > 1 and early(told) or supplied and over(told) else told
        if first < 2 or not early(first):
            return first
        if any(job.round is not None for job in jobs):
            return None
        near = {1, first - 1, *(self.ordinal(at) + step for at, _ in self.rows for step in (-1, 0, 1))}
        room = [number for number in near if 0 < number < first and not early(number) and not over(number)]
        return room[0] if len(room) == 1 else None

    def _opened(self, number: int, utc: bool) -> Optional[float]:
        """The trigger of run attempt ``number`` on that timeline, else the last known end of an earlier one there: a rerun
        waits for that."""
        rows = [(self.ordinal(at), listed) for at, listed in self.rows]
        own = _begun([a.triggers_at for order, (a, _) in rows if order == number], utc)
        if own is not None:
            return own
        past = [ends for order, (a, records) in rows if order < number for ends in (a.bounds[1], a.completed_at, *(j.ends for r in records for j in r.jobs))]
        return max((p.ms for ends in past for p in ends if p.utc == utc and p.ms is not None), default=None)

    def _closed(self, number: int, utc: bool) -> Optional[float]:
        """When run attempt ``number`` was over: by its own completion or the trigger of the next one."""
        rows = [(self.ordinal(at), a) for at, (a, _) in self.rows]
        return _begun([a.triggers_at if order > number else a.completed_at for order, a in rows if order in (number, number + 1)], utc)


def _homes(groups: Sequence[Sequence[Sighting]], slots: Sequence[Sequence[Sighting]], peers: _Peers, at: int) -> dict[int, int]:
    """The earlier physical job each listed job repeats, both by position: by id first, then by the round it states and
    last by its interval."""
    trigger, now = peers.attempts[at].triggered, str(peers.ordinal(at))

    def by_id(slot: Sequence[Sighting], old: Sequence[Sighting]) -> bool:
        return slot[0].job.uid is not None and any(s.job.uid == slot[0].job.uid for s in old)

    def by_round(slot: Sequence[Sighting], old: Sequence[Sighting]) -> bool:
        job = slot[0].job
        return (job.uid is None and job.round is not None and job.round != now and job.round == str(peers.ran_in(old))
                and any(s.job.identity[1:] == job.identity[1:] for s in old))

    def by_interval(slot: Sequence[Sighting], old: Sequence[Sighting]) -> bool:
        return all(s.job.round != now for s in slot) and any(_shared_interval(s.job, trigger, o.job) for s in slot for o in old)

    homes: dict[int, int] = {}
    for test in (by_id, by_round, by_interval):
        for position, slot in enumerate(slots):
            free = (i for i in range(len(groups)) if position not in homes and i not in homes.values())
            home = next((i for i in free if test(slot, groups[i])), None)
            if home is not None:
                homes[position] = home
    return homes


def _strays(listing: Sighting, origin: int, ran: Attempt, seen: Sequence[Sighting]) -> bool:
    """Does a later ``listing`` place the job in another context than the attempt at ``origin`` that ``ran`` it does? Repeating what
    that one says of it does not."""
    job, own = listing.job, [s.job for s in seen if s.at == origin]
    if ran.reasons or job.apart or any(other.context for other in own):
        return False
    stated = ((usable(job.trigger), {other.trigger for other in own} - {None} or ran.triggers),
              (usable(job.identity[0]), {other.identity[0] for other in own} - {None} or ran.workflows))
    return any(value is not None and known and value not in known for value, known in stated) or any(
        why == OTHER_CHANGE or why.endswith("_mismatch") for why in job.stray)


def _index(peers: _Peers) -> list[Execution]:
    """Every physical job of one run with all its sightings, under the round that ran it."""
    groups: list[list[Sighting]] = []
    for at, listed in peers.rows:
        slots = _slots(at, listed)
        homes = _homes(groups, slots, peers, at)
        for position, slot in enumerate(slots):
            if position in homes:
                groups[homes[position]] += slot
            else:
                groups.append(list(slot))
    owner = peers.attempts[peers.rows[0][0]]
    run = owner.order if owner.source.run is None else owner.source.run[0]
    keys = [canonical([run, seen[0].job.uid or [seen[0].job.identity[1:], peers.ordinal(seen[0].at)]]) for seen in groups]
    ids = {s.job.uid: key for key, seen in zip(keys, groups, strict=True) for s in seen if s.job.uid is not None}
    out = []
    for key, seen in zip(keys, groups, strict=True):
        ran_in = peers.ran_in(seen)
        origin = next((at for at, _ in peers.rows if peers.ordinal(at) == ran_in), None)
        disputed = origin is not None and any(_strays(s, origin, peers.attempts[origin], seen) for s in seen if s.at != origin)
        named = [_in_workflow(s.job, peers.attempts[s.at if origin is None else origin], origin in (None, s.at)) for s in seen]
        rows = [s._replace(job=job if job.parent is None else dataclasses.replace(job, parent=ids.get(job.parent, f"?{job.parent}")))
                for s, job in zip(seen, named, strict=True)]
        out.append(Execution(key, ran_in, origin, tuple(rows), disputed))
    return out


# --- the rounds against each other -------------------------------------------------------------------------------------


def _twins(one_record: Attempt, other: Attempt) -> bool:
    runs = [a.source.run if a.source.named else None for a in (one_record, other)]
    return runs[0] == runs[1] if None not in runs else bool(_links([one_record]) & _links([other]))


def _with_lanes(attempts: Sequence[Attempt]) -> list[Attempt]:
    """Each attempt in its scope, or, when it states none, in the one its run is known by."""
    runs = _by_run((a for a in attempts if not a.foreign), lambda run: run[0])

    def lane(attempt: Attempt) -> Optional[str]:
        if attempt.claimed or attempt.source.run is None:
            return attempt.scope
        known = _union(runs.get(attempt.source.run[0], []), lambda a: a.claimed)
        return next(iter(known)) if len(known) == 1 else None

    return [dataclasses.replace(a, lane=lane(a)) for a in attempts]


def coalesce(records: Iterable[Attempt]) -> Ledger:
    """One attempt per round, however many wrappers reference it, and every physical job they list. Records of another
    Repository or Change are merged on their own: what they claim is never a fact of this Change's work, and one that
    names the very same round disputes whose work that is."""
    known = sorted(records, key=lambda a: a.order)
    mine, others = _rounds([a for a in known if not a.foreign]), _rounds([a for a in known if a.foreign])
    rounds = [((_flagged(a, "mixed_executions") if any(_twins(a, other) for other, _ in others) else a), group) for a, group in mine]
    rounds += others
    attempts = [a for a, _ in rounds]
    runs: dict[str, list[tuple[int, Round]]] = {}
    for at, listed in enumerate(rounds):
        run = listed[0].source.run
        runs.setdefault(canonical(["run", run[0]] if run is not None else ["record", at]), []).append((at, listed))
    executions = []
    for rows in runs.values():
        rows.sort(key=lambda row: (row[1][0].source.run or ("", 0), row[1][0].foreign, row[0]))
        executions += _index(_Peers(attempts, rows))
    times: dict[int, list[OwnTime]] = {}
    borrowed: dict[int, set[str]] = {}
    for execution in executions:
        if any(s.at == execution.origin for s in execution.seen):
            for s in execution.seen:
                if s.at != execution.origin and s.job.uid is not None:
                    borrowed.setdefault(s.at, set()).add(s.job.uid)
        first = execution.seen[0].at
        ran = first if execution.ran_in is None else execution.origin
        if ran is not None and attempts[ran].foreign == attempts[first].foreign:
            for confirmed in (True, False):
                told = [s for s in execution.seen if s.donor == confirmed and attempts[s.at].foreign == attempts[ran].foreign]
                times.setdefault(ran, []).append(OwnTime(_union(told, lambda s: s.job.starts), _union(told, lambda s: s.job.ends), confirmed))
    attempts = _with_lanes([dataclasses.replace(a, own_times=tuple(times.get(at, ())), borrowed=frozenset(borrowed.get(at, ()))) for at, a in enumerate(attempts)])
    return Ledger(_reconciled(attempts), tuple(executions))


def read_side(records: Sequence[Mapping[str, Any]], side: Mapping[str, Any], subject: Mapping[str, str]) -> Ledger:
    """The attempts of one side. Only when all of them are indexed is it known which listed jobs are references to work of
    an earlier round, or cannot be placed in the one that lists them: these bind nothing there, so it is read without them."""
    known = [frozenset(at for at, job in enumerate(listed_jobs(raw)) if refers_back(raw, job)) for raw in records]
    wanted = expected(side)
    read = [read_attempt(raw, wanted, subject, index, known[index]) for index, raw in enumerate(records)]
    ledger = coalesce(read)
    found: dict[int, set[int]] = {}
    for execution in ledger.executions:
        for s in execution.seen:
            if s.at != execution.origin and not ledger.attempts[s.at].foreign:
                found.setdefault(s.job.at[0], set()).add(s.job.at[1])
    late = {index: known[index] | positions for index, positions in found.items() if not positions <= known[index]}
    if not late:  # every reference says so itself
        return ledger
    return coalesce(read_attempt(records[index], wanted, subject, index, late[index]) if index in late else attempt
                    for index, attempt in enumerate(read))


def _reused(attempts: Sequence[Attempt]) -> Links:
    """Job ids and receipts several distinct executions claim; the attempts of one run may name one again."""
    seen: dict[tuple[str, str], set[str]] = {}
    for attempt in attempts:
        run = attempt.source.run
        for link in _claimed(attempt):
            seen.setdefault(link, set()).add(canonical(["run", run[0]] if run is not None else ["record", attempt.order]))
    return frozenset(link for link, owners in seen.items() if len(owners) > 1)


class _Clock(NamedTuple):
    """What one attempt shows of its own time on one timeline, by every time that is stated of it there, whatever else is
    said of that moment; a job it only lists again is not its own work."""

    trigger: Optional[float]  # the last one stated
    opened: Optional[float]  # its trigger, else its first known start
    first: Optional[float]  # its earliest known moment
    finished: Optional[float]  # this and ``opened`` by the records that may supply a fact, where any does


def _clock(attempt: Attempt, utc: bool) -> _Clock:
    def known(*groups: Iterable[Instant]) -> list[float]:
        return [p.ms for points in groups for p in points if p.ms is not None and p.utc == utc]

    trigger, own = known(attempt.triggers_at), attempt.own_times
    whole = (attempt.bounds[1], attempt.completed_at)
    starts, ends = known(attempt.bounds[0], *(t.starts for t in own)), known(*whole, *(t.ends for t in own))
    begun = known(attempt.bounds[0], *(t.starts for t in own if t.confirmed)) or starts
    over = known(*whole, *(t.ends for t in own if t.confirmed)) or ends
    return _Clock(max(trigger, default=None), min(trigger or begun, default=None),
                  min([*trigger, *starts, *ends], default=None), max(over, default=None))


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
    if len(mine) < 2:
        return False
    for peers in _by_run(mine, lambda run: run[0]).values():
        orders = sorted((a.number or 0, a.source.run[1]) for a in peers if a.source.run is not None)
        if any(b[1] < a[1] or b[0] == a[0] for a, b in zip(orders, orders[1:], strict=False)):
            return True
    for utc in (False, True):
        clocks = [(a.number or 0, _clock(a, utc)) for a in mine]
        if any(a[0] < b[0] and _came_first(b[1], a[1]) for i, a in enumerate(clocks) for b in clocks[i + 1:]):
            return True
    return False


def _run_conflicts(peers: Sequence[Attempt]) -> list[str]:
    """What the records of one run disagree on anywhere, although a run has one scope, one trigger and one workflow."""
    return [] if len(peers) < 2 else [*_disputes(peers), *(["scope_conflict"] if len(_union(peers, lambda a: a.claimed)) > 1 else [])]


def _place(attempt: Attempt, attempts: Sequence[Attempt]) -> int:
    """The attempt's number, else where the run's own order puts it among its numbered attempts. Without any, that order
    is its place only if the scope saw no other run."""
    run = attempt.source.run
    if attempt.number is not None or run is None:
        return attempt.number or UNPLACED
    mine = [a for a in attempts if a.lane == attempt.lane and not a.foreign and a is not attempt]
    peers = [(a.source.run[1], a.number) for a in mine
             if a.source.run is not None and a.source.run[0] == run[0] and a.number is not None]
    if peers:
        order, number = max((peer for peer in peers if peer[0] <= run[1]), default=min(peers))
        return max(number + run[1] - order, 0)
    return UNPLACED if any(a.source.run is None or a.source.run[0] != run[0] for a in mine) else run[1]


def _reconciled(attempts: Sequence[Attempt]) -> tuple[Attempt, ...]:
    """Distinct rounds checked against each other: a contradiction withdraws credit, never picks a winner."""
    settled = [dataclasses.replace(a, place=_place(a, attempts)) for a in attempts]
    runs = _by_run((a for a in settled if not a.foreign), lambda run: run[0])
    sound = [a for a in settled if "mixed_executions" not in a.reasons and not a.foreign]
    reused, conflicts = _reused(sound), {run: _run_conflicts(peers) for run, peers in runs.items()}
    swapped = {scope for scope in {a.scope for a in sound} if scope is not None and disordered(a for a in sound if a.scope == scope and not a.history)}
    out = []
    for a in settled:
        run = a.source.run[0] if a.source.run is not None else ""
        shared = {kind for kind, _ in reused & _claimed(a)}
        checks = (("job" in shared, "shared_job"), ("receipt" in shared, "shared_receipt"), (a.scope in swapped and not a.history, "order_conflict"))
        found = [why for bad, why in checks if bad] if "mixed_executions" not in a.reasons else []
        out.append(a if a.foreign else _flagged(a, *conflicts.get(run, []), *found))
    return tuple(out)


# --- what each attempt may rely on -------------------------------------------------------------------------------------


def settle(ledger: Ledger, others: Optional[Ledger]) -> tuple[Attempt, ...]:
    """The attempts with one view per physical job they list. An execution both sides claim, by its run, a receipt or
    one job, is evidence for neither; with that, credit is final and every job is decided once."""
    rivals = () if others is None else others.attempts
    runs, links = _by_run(rivals, lambda run: run[0]), _union(rivals, _claimed)
    attempts = [_flagged(a, "shared_execution") if _claimed(a) & links or (a.source.run is not None and a.source.run[0] in runs) else a
                for a in ledger.attempts]
    jobs: dict[int, list[Job]] = {}
    asides: dict[int, list[Job]] = {}
    unlisted: dict[int, list[Job]] = {}
    for execution in ledger.executions:
        views: dict[tuple[int, frozenset[str]], Job] = {}
        for at in dict.fromkeys(s.at for s in execution.seen):
            for position, scope in enumerate(_ordered_scopes(execution, at, attempts)):
                key = (-1 if attempts[at].credited else at), scope
                if key not in views:
                    views[key] = _view(execution, at, scope, attempts)
                (asides if position else jobs).setdefault(at, []).append(_placed(execution, at, views[key], attempts))
        late = _late(execution, attempts)
        if late is not None and execution.origin is not None:
            unlisted.setdefault(execution.origin, []).append(late)
    failing = _failing(ledger.executions, jobs, attempts)
    settled = [dataclasses.replace(a, explained=at in failing, jobs=tuple(sorted(jobs.get(at, ()), key=_job_order)), asides=tuple(asides.get(at, ())),
                                   unlisted=tuple(sorted(unlisted.get(at, ()), key=_job_order)))
               for at, a in enumerate(attempts)]
    return tuple(sorted(settled, key=attempt_order))


def _ordered_scopes(execution: Execution, at: int, attempts: Sequence[Attempt]) -> list[frozenset[str]]:
    """The scopes the attempt at ``at`` lists the job for, its own first."""
    return sorted({s.job.scopes for s in execution.seen if s.at == at}, key=lambda found: (found != {attempts[at].scope}, sorted(found)))


def _late(execution: Execution, attempts: Sequence[Attempt]) -> Optional[Job]:
    """The job as the attempt that ran it but does not list it is known by: what the first attempts to list it state."""
    origin, listed = execution.origin, [at for at in dict.fromkeys(s.at for s in execution.seen) if not attempts[at].foreign]
    if origin is None or not listed or attempts[origin].foreign or any(s.at == origin for s in execution.seen):
        return None
    at = next((at for at in listed if attempts[at].credited), listed[0])
    scope = _ordered_scopes(execution, at, attempts)[0]
    job = _placed(execution, origin, _view(execution, at, scope, attempts), attempts)
    return dataclasses.replace(job, apart=bool(job.scopes) and attempts[origin].scope not in job.scopes, restated=not attempts[at].credited,
                               unconfirmed=job.unconfirmed or not attempts[at].attributed)


def _failing(executions: Sequence[Execution], jobs: Mapping[int, Sequence[Job]], attempts: Sequence[Attempt]) -> set[int]:
    """The attempts whose failure a failed job explains: one it ran, or one of its run that no job up to its round had
    replaced."""
    status = {(at, job.execution): job.status for at, listed in jobs.items() for job in listed}
    ran: dict[str, list[tuple[int, str, bool]]] = {}
    for execution in executions:
        first, run = execution.seen[0], attempts[execution.seen[0].at].source.run
        if execution.ran_in is not None and run is not None and not (first.job.apart or attempts[first.at].foreign):
            name = canonical(first.job.identity[1:])
            ran.setdefault(run[0], []).append((execution.ran_in, name, status[first.at, execution.key] == "failed"))
    found = {at for at, listed in jobs.items() if any(job.status == "failed" and not job.reused and not job.apart for job in listed)}
    for at, attempt in enumerate(attempts):
        last: dict[str, tuple[int, bool]] = {}
        for order, name, failed in sorted(ran.get(attempt.source.run[0], ())) if attempt.source.run is not None else ():
            if attempt.source.run is not None and order <= attempt.source.run[1]:
                last[name] = (order, failed or last.get(name) == (order, True))
        if any(failed for _, failed in last.values()):
            found.add(at)
    return found


def _view(execution: Execution, at: int, scope: frozenset[str], attempts: Sequence[Attempt]) -> Job:
    """The job as the attempt at ``at`` may rely on it for ``scope``: what records of that scope state in it and in the
    attempts that earn credit as it does. Every other record can only contradict that. Attempts that state different
    facts leave the result unknown wherever the job is listed, so no earlier result of it is relied on either."""
    seen = [s for s in execution.seen if s.at == at or not (attempts[s.at].foreign or attempts[at].foreign)]
    trusted = [s for s in seen if s.donor and s.job.scopes == scope and (s.at == at or attempts[s.at].credited and attempts[at].credited)]
    lent = trusted or [s for s in seen if s.at == at and s.job.scopes == scope]
    known = _same_job([s.job for s in lent])
    jobs = [(s.at, s.job if s in lent else _limited(s.job, known)) for s in (*lent, *(s for s in seen if s not in lent))]
    merged = _same_job([job for _, job in jobs])
    alone = [_same_job([job for of, job in jobs if of == listed]) for listed in dict.fromkeys(of for of, _ in jobs)]
    results = {merged.reason, merged.case_reason} - {why for job in alone for why in (job.reason, job.case_reason)}
    moved = any(point(merged).bad and not any(point(job).bad for job in alone)
                for point in (lambda job: job.start, lambda job: job.end))
    if execution.ran_in is None:
        merged = dataclasses.replace(merged, allocated=False)
    if moved or "conflicting_evidence" in results or execution.ran_in is None:
        merged = dataclasses.replace(merged, status="unknown", reason="relisted_conflict")
    context = _union(lent, lambda s: s.job.context)
    apart = any(s.job.apart for s in seen if s.at == at and s.job.scopes == scope)
    if trusted and merged.scopes == scope and merged.context == context and merged.apart == apart:
        return merged
    return dataclasses.replace(merged, scopes=scope, context=context, apart=apart, unbound=not trusted, unconfirmed=not trusted)


def _placed(execution: Execution, at: int, view: Job, attempts: Sequence[Attempt]) -> Job:
    """``view`` in the round that ran it. It is ``unbound`` when that round was not supplied, or when it or the first
    attempt that listed the job earns no credit: a later wrapper lends it no other context, and no number."""
    first, origin, listed = execution.seen[0].at, execution.origin, {s.at for s in execution.seen}
    ran = attempts[first if origin is None else origin]
    place, number, by = ran.place, ran.number, ran.order
    if execution.ran_in is None:
        number, by = None, ""  # it ran no later than the first attempt that lists it
    elif origin is None:  # the round that ran it was not supplied
        order = ran.source.round or 0 if ran.source.run is None else ran.source.run[1]
        place = UNPLACED if place == UNPLACED else max(place - order + execution.ran_in, 0)
        number, by = None, ""
    reused = at != (first if execution.ran_in is None else origin)
    told = {of: {(s.job.status, s.job.reason, s.job.case_reason, None if s.job.cases is None else frozenset(s.job.cases.items()), s.job.quarantined)
                 for s in execution.seen if s.at == of} for of in ((at, first) if at != first else ())}
    others = {first, first if origin is None else origin} - {at}
    return dataclasses.replace(
        view, execution=execution.key, ran_by=by, place=place, number=number, reused=reused, restated=at != first and told[at] <= told[first],
        unbound=view.unbound or execution.disputed or origin is None and execution.ran_in is not None or any(not attempts[i].credited for i in others),
        untriggered=ran.trigger is None,
        halted=origin is not None and ran.stated[0] == "cancelled",
        finished=any(attempts[i].went_ahead for i in (listed if origin is None else {origin}) if not attempts[i].foreign))

