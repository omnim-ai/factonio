"""Attributable evidence: what each round of work shows, and how every obligation stands on the governing completed
execution, never on the best attempt or the latest listing. `intake` admits the records, `reconcile` settles them first.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from functools import cached_property
from typing import Iterable, NamedTuple, Optional, Sequence

from .intake import MIXED
from .records import (
    CONTRADICTED, FLAKY, INVALID, SCOPES, UNKNOWN, CaseKey, Fault, Identity, Instant, Interval, Job, Obligation, span_of,
)

# What a prior exclusion may explain; a completed or contradictory result always outranks it.
_EXCLUDABLE = frozenset({"no_evidence", "skipped", "not_run", "excluded_without_rule"})
_NOT_EXECUTED = frozenset({"skipped", "not_run", "not_applicable", "quarantined"})
# An outcome no reader can settle, as opposed to one that is only absent.
UNSETTLED = frozenset({"conflicting_evidence", "result_unrecognized"})
OTHER_CHANGE = "other_change"
EARLIER_HEAD = "earlier_head"
# Why a case is open when its report simply says nothing of it; any other reason is something that was reported.
_SILENT = frozenset({"case_not_reported", "case_evidence_missing"})
# What was reported against a case, worst first: it is told apart even where the result itself is disputed.
_ADVERSE = ("failed", "quarantined", "skipped", "not_run", "cancelled")
# Why a case of an unbound result is open: by what was reported of that very case, never of its job or another case.
_UNBOUND = ("unbound_failure", "unbound_result", "case_unbound")
_UNBOUND_CASE = {"failed": "unbound_failure", None: "case_unbound"}
# An attempt number that is not known: such work is never shown to have been superseded.
UNPLACED = 10**9


class Source(NamedTuple):
    """The provider run and round an attempt states, and its receipts."""

    run: Optional[str]
    round: Optional[int]
    receipts: frozenset[str]


Result = tuple[str, Optional[str]]  # status and reason


@dataclasses.dataclass(frozen=True)
class Attempt:
    """One round of work, from every record of it. ``reasons`` say why it is no evidence for the selected head; an
    ``unsound`` one fails the contract itself, so nothing on its side can be compared."""

    order: str
    source: Source
    number: Optional[int]
    scope: Optional[str]
    values: Mapping[str, str]  # its context, one value per field it states
    stated: Result  # its own outcome, before its jobs are considered
    cancel_reason: Optional[str]
    jobs: tuple[Job, ...]
    runner: Optional[str]
    start: Instant
    end: Instant
    triggered: Instant
    completed: Instant
    bounds: tuple[frozenset[Instant], frozenset[Instant]]  # every start and every end any record of it states
    triggers_at: frozenset[Instant]  # every trigger time any record of it states
    completed_at: frozenset[Instant]  # and every completion
    reasons: tuple[str, ...]
    attributed: bool  # it is known to be this Change's work, on a known head, that no other record counts
    partial: bool  # some of its job records are unreadable
    worked: bool  # it or its receipt reports a positive execution time, or its receipt a start or an end
    notes: tuple[str, ...] = ()
    references: int = 1
    denied: bool = False  # some record of it says that it did not run, whatever any other says
    explained: bool = False  # a job of its run that no later one had replaced by then failed

    @property
    def credited(self) -> bool:
        return not self.reasons

    @property
    def foreign(self) -> bool:
        return OTHER_CHANGE in self.reasons

    @property
    def mixed(self) -> bool:
        return MIXED in self.reasons

    @property
    def history(self) -> bool:
        """It tested an earlier head of this Change: spend and history, never credit."""
        return EARLIER_HEAD in self.reasons and not self.unsound

    @property
    def elsewhere(self) -> bool:
        """It is known to have run in another context than the side's."""
        return any(map(_elsewhere, self.reasons)) and not self.unsound

    @property
    def unsound(self) -> bool:
        return not all(why == OTHER_CHANGE or _elsewhere(why) for why in self.reasons)

    @property
    def place(self) -> int:
        return self.number or UNPLACED

    @property
    def trigger(self) -> Optional[str]:
        return self.values.get("trigger")

    @property
    def span(self) -> Optional[Interval]:
        return span_of(self.start, self.end)

    @property
    def bad_time(self) -> bool:
        return self.start.bad or self.end.bad

    @cached_property
    def own(self) -> tuple[Job, ...]:
        """The jobs it ran. One it only lists again is a reference to the round that ran it: it says nothing of this one."""
        return tuple(job for job in self.jobs if not job.reused)

    @property
    def status(self) -> str:
        status, reason = self.stated
        return status if status != "unknown" or reason in UNSETTLED or self.mixed else derived_status(self.own)

    @property
    def ran(self) -> bool:
        return any(job.executed for job in self.own)

    @property
    def signalled(self) -> bool:
        """Does anything it reports of itself, not of its jobs, show that it ran, whatever it says?"""
        return self.worked or self.bad_time or self.completed.bad or any((*self.bounds, self.completed_at))

    @property
    def went_ahead(self) -> bool:
        """Did it start work or report a result, without being cancelled? What it then leaves open is no interruption."""
        idle = self.stated[0] in _NOT_EXECUTED or self.stated == ("unknown", None)
        return self.stated[0] != "cancelled" and not (idle and not (self.signalled or any(job.signalled for job in self.own)))


def _elsewhere(why: str) -> bool:
    return why == EARLIER_HEAD or why.endswith("_mismatch")


EXECUTION_CONFLICT = "execution_conflict"


def ran_unsaid(attempt: Attempt) -> bool:
    """Does the attempt or a job of it say that it did not run, and show that it did? Neither another record that says
    otherwise nor a later round settles what that was."""
    worked = any(job.executed or _held(job) for job in attempt.own)
    idle = (attempt.denied or attempt.stated[0] in _NOT_EXECUTED) and worked or attempt.denied and attempt.signalled
    return idle or any(job.denied and job.signalled for job in attempt.own)


def _held(job: Job) -> bool:
    """Does the job show work, if only work that was stopped? One that was left out has at most one moment to its name."""
    return job.signalled and (job.status not in ("skipped", "not_applicable") or job.worked or bool(job.cases) or len(job.starts | job.ends) > 1)


def doubt(attempt: Attempt) -> Optional[str]:
    """Why the attempt's own result cannot be relied on although it is bound, or ``None``."""
    if attempt.stated[1] in UNSETTLED:
        return attempt.stated[1]
    if ran_unsaid(attempt):
        return EXECUTION_CONFLICT
    if attempt.status == "failed" and not attempt.explained:
        return "unattributed_failure"
    return None


def derived_status(jobs: Sequence[Job]) -> str:
    found = {job.status for job in jobs} - {"skipped", "not_applicable"}
    worst = next((w for w in ("failed", "cancelled", "unknown", "not_run", "quarantined") if w in found), None)
    return worst or ("passed" if found else "unknown")


def attempt_order(attempt: Attempt) -> tuple[int, int, str]:
    scope = SCOPES.index(attempt.scope) if attempt.scope is not None else len(SCOPES)
    return attempt.place, scope, attempt.order


class Finding(NamedTuple):
    """How one obligation stands on one side, with a status and reason per declared case."""

    status: str
    reason: Optional[str]
    attempt: Optional[int] = None  # the number of the round that did the work, not of one that lists it again
    precision: Optional[str] = None
    rule: Optional[str] = None
    cases: tuple[Result, ...] = ()
    doubt: Optional[str] = None  # why the attempt it comes from cannot be relied on
    earlier_failure: bool = False  # some record of the job also states a failure of it or of a required case
    reported: bool = False  # its report lists some case, required or not
    ran: int = 0  # the place of the round that did the work
    work: frozenset[str] = frozenset()  # the physical executions it rests on
    adverse: tuple[Optional[str], ...] = ()  # per case, the worst that any record reports, even where that is disputed
    interrupted: bool = False  # it never completed, so an earlier completed result still governs
    unresolved: bool = False  # it is not settled which owed check the work it rests on answers


SURE, LIKELY, POSSIBLE = 3, 2, 1  # how firmly a job is known to be the owed work; only the first can earn credit


def _case_result(outcomes: tuple[str, ...], quarantined: bool) -> Result:
    """One required case: quarantine is a fact beside its outcome, so it never hides a recorded failure."""
    if len(outcomes) > 1:
        return "unknown", "ambiguous_case"
    if outcomes in ((FLAKY,), (CONTRADICTED,)):
        return "unknown", "case_rerun" if outcomes == (FLAKY,) else "case_totals_conflict"
    if quarantined:
        return ("failed", "case_failed_quarantined") if outcomes == ("failed",) else ("quarantined", "quarantined")
    if not outcomes:
        return "unknown", "case_not_reported"
    return outcomes[0], {"passed": None, "unknown": "case_status_unsupported"}.get(outcomes[0], outcomes[0])


def _case_results(ob: Obligation, job: Job) -> tuple[Result, ...]:
    results = job.cases
    if results is None:  # a quarantine is known without any report, but takes the place of no failure that was reported
        return tuple(("quarantined", "quarantined") if case.key in job.quarantined and (case.key, "failed") not in job.faults else ("unknown", job.case_reason) for case in ob.cases)
    return tuple(_case_result(results.get(case.key, ()), case.key in job.quarantined) for case in ob.cases)


def _worst(faults: Iterable[Fault], key: Optional[CaseKey]) -> Optional[str]:
    found = {word for of, word in faults if of == key}
    return next((word for word in _ADVERSE if word in found), None)


def _told(rows: Iterable[Result]) -> bool:
    """Does a report say anything of these cases that is no pass, if only that it cannot be read?"""
    return any(status != "passed" and reason not in _SILENT for status, reason in rows)


def _with_cases(ob: Obligation, attempt: Attempt, job: Job) -> Finding:
    """A case roster is judged case by case: a green parent never discharges it, a red one never clears it."""
    rows, precision = _case_results(ob, job), "case" if job.cases is not None else "job"
    if job.status != "passed" and not any(status == "failed" for status, _ in rows):
        plain = _plain(attempt, job, precision)
        if plain.interrupted and _told(rows):  # an interruption takes back nothing that was reported
            plain = Finding("unknown", "result_incomplete", precision=precision)
        return plain._replace(cases=rows)
    for word in ("failed", "unknown", "not_run", "skipped", "quarantined"):
        reason = next((why for status, why in rows if status == word), None)
        if reason is not None:
            return Finding(word, f"case_{word}" if word != "unknown" else reason, precision=precision, cases=rows)
    return Finding("passed", None, precision=precision, cases=rows)


def _plain(attempt: Attempt, job: Job, precision: Optional[str]) -> Finding:
    """What the job itself shows. One that began, ended or reported cases, or is listed by an attempt that ran to its
    end, has no known result: that is no interruption, which an earlier result could outlive, unless it was cancelled."""
    if job.status == "cancelled":
        return Finding("unknown", "cancelled", precision=precision, interrupted=True)
    if job.status == "not_run":
        return Finding("unknown", EXECUTION_CONFLICT, precision=precision) if job.signalled else Finding(
            "not_run", job.reason or "not_run", precision=precision, interrupted=True)
    if job.reason == "result_not_reported":
        over = bool(job.ends) or job.end.bad or job.cases is not None
        if over or job.signalled and attempt.stated[0] != "cancelled":
            return Finding("unknown", "result_incomplete", precision=precision)
        return Finding("unknown", job.reason, precision=precision, interrupted=not attempt.went_ahead)
    if job.status == "not_applicable":
        return Finding("unknown", "excluded_without_rule", precision=precision)
    return Finding(job.status, job.reason or (None if job.status == "passed" else job.status), precision=precision)


def matches(owed: Identity, ran: Identity) -> bool:
    """Job, shard and target must be equal, absent included: a part never proves the whole. A workflow is compared
    when the policy names one."""
    return owed[1:] == ran[1:] and (owed[0] is None or owed[0] == ran[0])


def _named(owed: Identity, ran: Identity) -> int:
    """How firmly a job of identity ``ran`` is the owed one: a part of its name that is unusable or, for a workflow or
    the job itself, missing leaves that open."""
    if matches(owed, ran):
        return SURE
    lost = [value in (INVALID, UNKNOWN) or value is None and at < 2 for at, value in enumerate(ran)]
    if any(not (gone or want == have or at == 0 and want is None)
           for at, (gone, want, have) in enumerate(zip(lost, owed, ran, strict=True))):
        return 0
    return POSSIBLE if any(lost[1:]) else LIKELY


def answers(ob: Obligation, attempt: Attempt, job: Job) -> int:
    """How firmly ``job`` is the owed work, under any name its records give it; 0 when it is not. An unresolved scope can
    be any."""
    if attempt.scope not in (None, ob.scope) or ob.trigger and attempt.trigger not in (None, ob.trigger):
        return 0
    named = max(_named(ob.identity, name) for name in job.names)
    return named if attempt.scope is not None else min(named, POSSIBLE)


def _open(ob: Obligation, found: Finding, why: str) -> Finding:
    """``found`` when the execution may as well be the work of another owed check: it settles neither, but what it
    reported stays on record."""
    return found._replace(status="unknown", reason=why, cases=(("unknown", why),) * len(ob.cases), unresolved=True,
                          earlier_failure=found.earlier_failure or found.status == "failed")


def _observed_job(ob: Obligation, attempt: Attempt, job: Job) -> Finding:
    """What ``job`` shows for ``ob``, credit aside. Without a recorded trigger a pass cannot be told from another
    event's, and nothing can where that event has an owed check of its own."""
    found = _with_cases(ob, attempt, job) if ob.cases else _plain(attempt, job, ob.level)
    unread = "quarantine_unreadable" in job.notes
    if unread and (found.reason in _EXCLUDABLE or ob.cases and found.interrupted):
        found = found._replace(status="unknown", reason="quarantine_unreadable", interrupted=False)
    silent = bool(ob.trigger) and attempt.trigger is None
    checks = ((silent, "trigger_unverified"), (unread, "quarantine_unreadable"), (ob.owed and job.optional, "optional_result"))
    why = next((reason for bad, reason in checks if bad), None)
    if why and found.status == "passed":
        found = Finding("unknown", why, precision=found.precision)
    elif why:  # what it did not pass stands, but its other cases are no clearer than a pass would be
        found = found._replace(cases=tuple(("unknown", why) if status == "passed" else (status, reason) for status, reason in found.cases))
    proven, adverse = (tuple(_worst(faults, case.key) for case in ob.cases) for faults in (job.faults, job.faults | job.rumours))
    shown = [status for status, _ in found.cases] or ["unknown"] * len(adverse)
    hidden = any(word == "failed" != now for word, now in zip(proven, shown, strict=True))
    found = found._replace(attempt=attempt.number, ran=attempt.place, work=frozenset([job.execution]), adverse=adverse,
                           reported=bool(job.cases),
                           earlier_failure=hidden or found.status != "failed" and _worst(job.faults, None) is not None)
    if ob.restaged:
        return _open(ob, found, "stage_unverified")
    return _open(ob, found, "trigger_unverified") if ob.contested and silent else found


def _ambiguous(ob: Obligation, found: Sequence[Finding]) -> Finding:
    """Several jobs of one round answer one check: none of them is chosen, and what each reports is kept."""
    adverse = tuple(next((word for word in _ADVERSE if word in words), None) for words in zip(*(f.adverse for f in found), strict=True))
    return Finding("unknown", "ambiguous_evidence", found[0].attempt, cases=(("unknown", "ambiguous_evidence"),) * len(ob.cases),
                   earlier_failure=any(f.earlier_failure or f.status == "failed" for f in found), ran=found[0].ran,
                   work=frozenset().union(*(f.work for f in found)), adverse=adverse)


def _unbound(found: Finding, attempt: Attempt) -> Optional[Finding]:
    """A result that is not bound to this head, context and check earns nothing, but its failure still raises a doubt. So
    does any other result that is no pass, unless it is known to come from another context."""
    completed = not found.interrupted and found.status != "passed"
    if found.status == "failed" or completed and found.earlier_failure:
        why = "unbound_failure"
    elif completed and not attempt.elsewhere:
        why = "unbound_result"
    else:
        return None
    return Finding("unknown", why, found.attempt, ran=found.ran, work=found.work, adverse=found.adverse, earlier_failure=found.earlier_failure,
                   cases=tuple(("unknown", _UNBOUND_CASE.get(word, "unbound_result")) for word in found.adverse))


def _of_job(ob: Obligation, attempt: Attempt, job: Job, firm: int) -> Optional[Finding]:
    """What one job shows for ``ob``, or the doubt it raises where it is not bound or may be other work."""
    found = _observed_job(ob, attempt, job)
    if attempt.credited and firm == SURE:
        return found._replace(doubt=doubt(attempt))
    return _unbound(found, attempt)


def _of_round(ob: Obligation, attempt: Attempt) -> list[Finding]:
    """What the jobs one round ran show."""
    rows = [(job, answers(ob, attempt, job)) for job in attempt.own]
    certain = [job for job, firm in rows if firm == SURE]
    if len(certain) < 2:
        return [f for f in (_of_job(ob, attempt, job, firm) for job, firm in rows if firm) if f is not None]
    both: Optional[Finding] = _ambiguous(ob, [_observed_job(ob, attempt, job) for job in certain])
    if both is not None and not attempt.credited:
        both = _unbound(both, attempt)
    rest = [_of_job(ob, attempt, job, firm) for job, firm in rows if 0 < firm < SURE]
    return [f for f in (both, *rest) if f is not None]


def _standing(ob: Obligation, attempts: Sequence[Attempt]) -> list[Finding]:
    """What every execution that is, or may be, the owed work shows. A past head is history only."""
    return [found for attempt in attempts if not (attempt.foreign or attempt.history) for found in _of_round(ob, attempt)]


def reported_by(ob: Obligation, attempt: Attempt) -> list[Finding]:
    """What ``attempt`` itself reports for ``ob``, credit aside. A job that may be the owed one or not is told apart from
    one that is."""
    rows = sorted(((answers(ob, attempt, job), job) for job in attempt.own), key=lambda row: -row[0])
    least = SURE if any(firm == SURE for firm, _ in rows) else LIKELY
    best = [_observed_job(ob, attempt, job) for firm, job in rows if firm >= least]
    if len(best) > 1:
        best = [_ambiguous(ob, best)]
    possible = [(found, _unbound(found, attempt)) for found in (_observed_job(ob, attempt, job) for firm, job in rows if 0 < firm < least)]
    return best + [found._replace(status="unknown", reason=open_.reason, unresolved=True) for found, open_ in possible if open_ is not None]


def _governing(found: Sequence[Finding]) -> Finding:
    """The latest completed execution, by the round that ran it; distinct executions of the same round must agree."""
    done = [f for f in found if not f.interrupted] or list(found)
    latest = max(f.ran for f in done)
    last = [f for f in done if f.ran == latest]
    if all(f.reason in _UNBOUND for f in last):  # none of them settles it: each case keeps the worst reason
        cases = tuple(min(rows, key=lambda row: _UNBOUND.index(str(row[1]))) for rows in zip(*(f.cases for f in last), strict=True))
        last = [f._replace(cases=cases) for f in sorted(last, key=lambda f: _UNBOUND.index(str(f.reason)))]
    if len({(f.status, f.cases) for f in last}) > 1:
        return Finding("unknown", "conflicting_evidence", max((f.attempt for f in last if f.attempt), default=None), ran=latest,
                       work=frozenset().union(*(f.work for f in last)))
    return last[0]._replace(doubt=next((f.doubt for f in last if f.doubt is not None), None),
                            work=frozenset().union(*(f.work for f in last)))


def excusable(found: Finding) -> bool:
    """May a verified prior exclusion explain this? Never once a case was reported: that job did run."""
    return found.reason in _EXCLUDABLE and not (found.reported or found.earlier_failure or any(found.adverse) or _told(found.cases))


def _excluded(result: Finding, found: Sequence[Finding]) -> bool:
    """An exclusion explains work left out; it never settles a completed result that was not a clean pass."""
    return excusable(result) and all(
        f.status == "passed" and not f.earlier_failure or f.interrupted or excusable(f) for f in found)


def _lost(attempt: Attempt) -> bool:
    """Did the attempt run without a record of what its jobs did? A cancelled one was interrupted, and one that says it
    never ran, with nothing of its own to contradict that, left nothing out. A job that is only named, only listed again,
    interrupted or never run is no such record, whatever times it states. A failure or dispute that no job of an attempt
    without credit explains is lost work too."""
    if attempt.partial or attempt.mixed:
        return True
    if any(job.status in ("passed", "failed") for job in attempt.own):
        return not attempt.credited and doubt(attempt) is not None
    return attempt.went_ahead and attempt.status != "cancelled"


def _reports(attempt: Attempt, work: frozenset[str]) -> bool:
    """Does the attempt account for itself, by a job of that ``work`` or by leaving all of its jobs out?"""
    return any(job.execution in work for job in attempt.own) or bool(attempt.own) and all(job.status in ("skipped", "not_applicable") for job in attempt.own)


def _outlasts(attempt: Attempt, begun: Iterable[Instant]) -> bool:
    """Was the attempt still open when the later one had ``begun``? Then that is no rerun of what it lost."""
    ends = [p for p in (*attempt.bounds[1], *attempt.completed_at) if p.ms is not None]
    return any(p.ms is not None and p.utc == end.utc and p.ms < (end.ms or 0) for p in begun for end in ends)


def _unread(ob: Obligation, attempts: Iterable[Attempt], after: int, work: frozenset[str]) -> Optional[Finding]:
    """The last attempt past the round ``after``, or of another run beside the one that did the ``work``, whose lost job
    records may hold a newer result of ``ob``, if any: a number alone does not make work later than what it ran beside. One
    of several contexts may hold a result of any scope and event."""
    rows = list(attempts)
    begun = [p for a in rows for job in a.own if job.execution in work for p in job.starts]

    def newer(a: Attempt) -> bool:
        return a.place > after or not (a.unsound or _reports(a, work)) and (a.place == after or _outlasts(a, begun))
    lost = [a for a in rows if newer(a) and not (a.foreign or a.elsewhere) and _lost(a) and (
        a.mixed or a.scope in (None, ob.scope) and (not ob.trigger or a.trigger in (None, ob.trigger)))]
    if not lost:
        return None
    last = max(lost, key=attempt_order)
    why = MIXED if last.mixed else "job_unreadable" if last.partial else "result_not_reported"
    return Finding("unknown", why, last.number, ran=last.place)


def judge(ob: Obligation, attempts: Sequence[Attempt], rule: Optional[str] = None) -> Finding:
    """The standing of ``ob`` over ``attempts``; ``rule`` is its verified prior exclusion, if any."""
    if ob.problem is not None:
        return Finding("unknown", ob.problem)
    found = _standing(ob, attempts)
    result = _governing(found) if found else Finding("unknown", "no_evidence")
    if result.status != "failed":
        result = _unread(ob, attempts, result.ran, result.work) or result
    if rule is not None and _excluded(result, found):
        return Finding("not_applicable", None, result.attempt, None, rule, ran=result.ran)
    return result if result.cases or not ob.cases else result._replace(
        cases=tuple((result.status, result.reason) for _ in ob.cases))
