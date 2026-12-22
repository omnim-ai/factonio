"""Attributable evidence: reads each attempt with its own recorded context and judges every obligation from the governing
completed execution, never from the best attempt or the latest listing. `reconcile` settles every physical job in between.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any, Callable, Iterable, NamedTuple, Optional, Sequence

from ...foundation.validators import full_sha_or_none
from .records import (
    CANCEL_REASONS, CONTRADICTED, FLAKY, INPUT_KEYS, INVALID, OBJECT, RECEIPT_ROWS, SCOPES, UNKNOWN, CaseKey, Fault, Identity, Instant,
    Interval, Job, Obligation, attempt_number, bounds_of, canonical, claim, claim_of, ends_of, instant, is_placeholder, one, order_free, read_job,
    read_scope, receipt_jobs, span_of, stated_points, status_of, text_or_none, usable,
)

DIMENSIONS: tuple[str, ...] = ("head_sha", "base_sha", "policy_version", "runner_profile", *INPUT_KEYS)
# What a prior exclusion may explain; a completed or contradictory result always outranks it.
_EXCLUDABLE = frozenset({"no_evidence", "skipped", "not_run", "excluded_without_rule"})
_RAN = frozenset({"passed", "failed"})
_NOT_EXECUTED = frozenset({"skipped", "not_run", "not_applicable", "quarantined"})
_RECEIPT_CHECKS = ("ok", "harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync")
# An outcome no reader can settle, as opposed to one that is only absent.
_UNSETTLED = frozenset({"conflicting_evidence", "result_unrecognized"})
_DISPUTED = frozenset({"conflicting_evidence", "relisted_conflict"})
# A Change without a number is a local one, which its branch names.
_SUBJECT_KEYS = {"repository": ("repository", "repo"), "change": ("change", "pr_number"), "branch": ("branch",)}
OTHER_CHANGE = "other_change"
# Why an independent job may be the work of any scope.
UNSCOPED = "scope_unverified"
NUMBERED, BRANCHED, BRANCH_OWED = "numbered", "branched", "branch_owed"
# Why a case is open when its report simply says nothing of it; any other reason is something that was reported.
_SILENT = frozenset({"case_not_reported", "case_evidence_missing"})
# What was reported against a case, worst first: it is told apart even where the result itself is disputed.
_ADVERSE = ("failed", "quarantined", "skipped", "not_run", "cancelled")
# Why a case of an unbound result is open: by what was reported of that very case, never of its job or another case.
_UNBOUND = ("unbound_failure", "unbound_result", "case_unbound")
_UNBOUND_CASE = {"failed": "unbound_failure", None: "case_unbound"}
# An attempt number that is not known: such work is never shown to have been superseded.
UNPLACED = 10**9


def read_dimension_claim(raw: Mapping[str, Any], name: str, scope: Optional[str]) -> Optional[str]:
    """What one record says of a dimension: ``None`` when nothing, `UNKNOWN` for a null or a placeholder at any level
    of it, `INVALID` when it is unusable. Each input is a fingerprint of its own: one value for all of them is none of
    them."""
    value: Any = raw
    for key in ("inputs", name) if name in INPUT_KEYS else (name,):
        if not isinstance(value, OBJECT):
            return INVALID
        if key not in value:
            return None
        value = value[key]
        if value is None or is_placeholder(value):
            return UNKNOWN
    if name == "runner_profile" and isinstance(value, OBJECT):
        if scope not in value:
            return None
        value = value[scope]
    if value is None or is_placeholder(value):
        return UNKNOWN
    return (full_sha_or_none(value) if name.endswith("_sha") else text_or_none(value)) or INVALID


def dimension(raw: Mapping[str, Any], name: str, scope: Optional[str]) -> Optional[str]:
    """One binding value of a side; ``None`` when absent, malformed or a placeholder."""
    return usable(read_dimension_claim(raw, name, scope))


Expected = Callable[[str, Optional[str]], Optional[str]]  # the binding value of the side for a dimension and scope


def expected(side: Mapping[str, Any]) -> Expected:
    """The `dimension` values of ``side``, each read once: every record of it is compared with them."""
    known: dict[tuple[str, Optional[str]], Optional[str]] = {}

    def value(name: str, scope: Optional[str]) -> Optional[str]:
        if (name, scope) not in known:
            known[name, scope] = dimension(side, name, scope)
        return known[name, scope]
    return value


def dimension_difference(left: Optional[str], right: Optional[str], missing: str, mismatch: str) -> Optional[str]:
    """Why two binding values are not shown to be the same: ``missing`` when either is unknown."""
    if left is None or right is None:
        return missing
    return mismatch if left != right else None


def dimension_differences(left: Mapping[str, Any], right: Mapping[str, Any],
                          pairs: Iterable[tuple[str, Optional[str]]], suffix: str) -> list[str]:
    """A reason per ``(dimension, scope)`` the two contexts do not share: ``_unverified`` when either lacks it."""
    found = (dimension_difference(dimension(left, name, scope), dimension(right, name, scope), f"{name}_unverified",
                                  f"{name}_{suffix}") for name, scope in pairs)
    return [reason for reason in found if reason is not None]


class Source(NamedTuple):
    """What identifies the round of work a record lists, independent of how often or by whom it is referenced."""

    run: Optional[tuple[str, int]]  # run id and attempt number, both usable
    receipts: frozenset[str]
    round: Optional[int] = None  # the run attempt its records state, whether or not they also name the run
    named: bool = True  # False when only shared jobs show that its records belong to one run
    torn: bool = False  # its keys are unusable or contradict each other, so it is not known which round it lists


class OwnTime(NamedTuple):
    """Every start and end stated of one job, by the records that may supply facts (``confirmed``) or by the others."""

    starts: frozenset[Instant]
    ends: frozenset[Instant]
    confirmed: bool


Result = tuple[str, Optional[str]]  # status and reason


@dataclasses.dataclass(frozen=True)
class Attempt:
    """One attempt record, or one round of a run once `reconcile.coalesce` has merged what its records say of the round
    itself. A set keeps each value any record states, so a disagreement outlives later merges. ``jobs`` are the records
    of its jobs until `reconcile.settle` replaces them with one view per physical job."""

    order: str
    source: Source
    number: Optional[int]
    scope: Optional[str]
    claimed: frozenset[str]  # every scope a record of this round states
    triggers: frozenset[str]
    workflows: frozenset[str]
    targets: frozenset[str]  # the target modes its receipts state, and which name of the Change they give or owe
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
    unstated: frozenset[str]  # the reasons that only say a fact is missing here: another record may supply it
    history: bool
    elsewhere: bool  # every record of it states another context than the selected one
    attributed: bool
    partial: bool  # some of its job records are unreadable
    donor: bool  # False when a record says that part of its own context is unknown: it lends no other one a fact
    notes: tuple[str, ...] = ()
    references: int = 1
    uids: frozenset[str] = frozenset()  # every job id its records list
    borrowed: frozenset[str] = frozenset()  # those of jobs that another attempt ran and lists itself
    own_times: tuple["OwnTime", ...] = ()  # of each job it ran itself
    lane: Optional[str] = None  # its scope, else the one scope of its run when it states none
    place: int = UNPLACED  # its number, or the one the run's own attempt order gives it
    explained: bool = False  # a job of its run that no later one had replaced by then failed
    asides: tuple[Job, ...] = ()  # what records made for another scope show of its jobs: never credit
    unlisted: tuple[Job, ...] = ()  # the jobs it ran that only later attempts list; ``restated`` if one of those reports it

    @property
    def credited(self) -> bool:
        return not self.reasons

    @property
    def foreign(self) -> bool:
        return OTHER_CHANGE in self.reasons

    @property
    def trigger(self) -> Optional[str]:
        return usable(one(self.triggers)[0])

    @property
    def span(self) -> Optional[Interval]:
        return span_of(self.start, self.end)

    @property
    def bad_time(self) -> bool:
        return self.start.bad or self.end.bad

    @property
    def own(self) -> tuple[Job, ...]:
        """The jobs it ran itself, whichever attempt lists them. One it only lists again is a reference to the attempt
        that ran it: it says nothing of this one."""
        return (*(job for job in self.jobs if not job.reused), *self.unlisted)

    @property
    def work(self) -> tuple[Job, ...]:
        """The jobs it ran for its own scope. Another one beside them has a result, an event and a head of its own."""
        return tuple(job for job in self.own if not job.apart)

    @property
    def answerable(self) -> tuple[Job, ...]:
        """Every job this attempt is asked about: those it ran, and those no supplied attempt ran."""
        return (*(job for job in (*self.jobs, *self.asides) if not (job.reused and job.ran_by)), *self.unlisted)

    @property
    def status(self) -> str:
        status, reason = self.stated
        return status if status != "unknown" or reason in _UNSETTLED else derived_status(self.work)

    @property
    def ran(self) -> bool:
        return any(job.executed for job in self.work)

    @property
    def went_ahead(self) -> bool:
        """Did it start work or report a result, without being cancelled? What it then leaves open is no interruption."""
        idle = self.stated[0] in _NOT_EXECUTED or self.stated == ("unknown", None)
        return self.stated[0] != "cancelled" and not (idle and not any(
            (*self.bounds, self.completed_at, *(times for own in self.own_times for times in (own.starts, own.ends)))))


def doubt(attempt: Attempt) -> Optional[str]:
    """Why the attempt's own result cannot be relied on although it is bound, or ``None``."""
    if attempt.stated[1] in _UNSETTLED:
        return attempt.stated[1]
    if attempt.stated[0] in _NOT_EXECUTED and attempt.ran:
        return "execution_conflict"
    if attempt.status == "failed" and not attempt.explained:
        return "unattributed_failure"
    return None


def _own_jobs(raw: Mapping[str, Any], scope: Optional[str]) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    """The job records made for the attempt's own scope, and those beside it that were made for another one."""
    rows = [(job, _is_apart(raw, job, scope)) for job in listed_jobs(raw)]
    return [job for job, apart in rows if not apart] + receipt_jobs(_object(raw.get("receipt"))), [job for job, apart in rows if apart]


# A receipt that measured no base says so with a null, which is no statement about the run.
_BASES = ("base_sha", "journey_base_sha")


def _receipt(raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """The attempt's receipt without the nulls that only say what does not apply to it: a base it did not measure, and the
    name of the Change that its own target mode does not use."""
    receipt = _object(raw.get("receipt"))
    unused = {"local": "pr_number", "pr": "branch"}.get(str(receipt.get("target_mode")))
    return {key: value for key, value in receipt.items() if value is not None or key not in (*_BASES, unused)}


def _claims_on(holders: Sequence[Mapping[str, Any]], name: str, scope: Optional[str]) -> list[Optional[str]]:
    """What each holder says of a dimension; the base its journeys were measured against is a claim about its base."""
    key = "inputs" if name in INPUT_KEYS else name
    found = [read_dimension_claim(holder, name, scope) if key in holder else None for holder in holders]
    if name == "base_sha":
        found += [read_dimension_claim({name: holder[_BASES[1]]}, name, scope) for holder in holders if _BASES[1] in holder]
    return found


class _Binding(NamedTuple):
    reasons: tuple[str, ...]
    unstated: frozenset[str]
    history: bool
    known_head: bool  # one usable head is stated, and nothing contradicts it
    explicit: bool  # some dimension is said to be unknown
    elsewhere: bool  # it all ran in another context than the side's


def _bind(raw: Mapping[str, Any], side: Expected, scope: Optional[str]) -> _Binding:
    """The attempt's recorded context against the side's. Every record of it must agree; the side's own value stands
    in only where the attempt says ``context: "side"`` and no record says otherwise. A job made for another scope can
    contradict the context, but it supplies none; its runner is its own affair."""
    reasons, unstated, known_head, explicit, partly = [], set(), False, False, False
    whole, (jobs, asides) = [raw, _receipt(raw)], _own_jobs(raw, scope)
    for name in DIMENSIONS:
        outer, inner = _claims_on(whole, name, scope), _claims_on(jobs, name, scope)
        stated, others = [*outer, *inner], [] if name == "runner_profile" else _claims_on(asides, name, scope)
        wanted = side(name, scope)
        value, clash = one(v for v in stated if v != UNKNOWN)
        clash = clash or value is not None and one(v for v in (*stated, *others) if v != UNKNOWN)[1]
        silent = UNKNOWN in stated or ("inputs" if name in INPUT_KEYS else name) in raw
        explicit = explicit or UNKNOWN in stated
        value = None if clash or UNKNOWN in stated else value
        if value is None and not silent and not clash and raw.get("context") == "side":
            value = wanted
        why = f"{name}_invalid" if value == INVALID else dimension_difference(
            value, wanted, f"{name}_unverified", f"{name}_mismatch")
        some = why == f"{name}_mismatch" and len({*inner}) > 1 and {*outer} == {None}
        if some and name == "head_sha":  # the past of one job is no past of those beside it
            value, clash, why = None, True, "head_sha_unverified"
        known_head = known_head or name == "head_sha" and usable(value) is not None
        reasons += [code for code in ("mixed_executions" if clash else None, why) if code is not None]
        partly = partly or some
        if value is None and not clash:
            unstated.add(f"{name}_unverified")
    history, elsewhere = "head_sha_mismatch" in reasons, any(r.endswith("_mismatch") for r in reasons)
    if history:  # an earlier head is history with its own base: spend, never credit
        reasons = ["earlier_head", *(r for r in reasons if r not in ("head_sha_mismatch", "base_sha_mismatch"))]
    return _Binding(tuple(reasons), frozenset(unstated), history, known_head, explicit, elsewhere and not partly)


def _aside_context(raw: Mapping[str, Any], job: Mapping[str, Any], side: Expected, scope: Optional[str]) -> frozenset[str]:
    """Why a job made for ``scope``, beside an attempt of another one, is not bound to the side: by what it states, else
    by what the wrapper does. The receipt beside it says nothing of it."""
    found = set()
    for name in DIMENSIONS:
        stated = [value for value in _claims_on([job], name, scope) if value is not None] or [
            value for value in _claims_on([raw], name, scope) if value is not None]
        wanted = side(name, scope)
        if not stated and raw.get("context") == "side":
            stated = [] if wanted is None else [wanted]
        value = None if UNKNOWN in stated else one(stated)[0]
        why = f"{name}_invalid" if value == INVALID else dimension_difference(value, wanted, f"{name}_unverified", f"{name}_mismatch")
        found |= {why} if why is not None else set()
    past = "head_sha_mismatch" in found
    return frozenset(found - {"head_sha_mismatch", "base_sha_mismatch"} | {"earlier_head"} if past else found)


def _stray(job: Mapping[str, Any], side: Expected, subject: Mapping[str, str], scope: Optional[str]) -> frozenset[str]:
    """What a reference to earlier work states of that work which is not the side's. What it leaves out says nothing."""
    found = {OTHER_CHANGE} if _contradicts(job, subject) else set()
    odd = [name for name, value in _subject_claims(job, subject) if value in (INVALID, UNKNOWN)]
    for name in DIMENSIONS:
        for value in {*_claims_on([job], name, scope)} - {None, side(name, scope)}:
            found.add(f"{name}_mismatch" if usable(value) is not None else f"{name}_unverified")
    return frozenset(found | {f"{name}_unverified" for name in odd})


def headless(job: Job) -> bool:
    """Is it not known which head this job, made for another scope than its attempt, tested?"""
    return bool(job.context & {"head_sha_unverified", "head_sha_invalid"})


def event_of(attempt: Attempt, job: Job) -> Optional[str]:
    """The event that ``job`` ran for: its own where it is independent of its attempt and states one."""
    return usable(job.trigger) if job.apart and job.trigger is not None else attempt.trigger


def _subject_claims(raw: Mapping[str, Any], subject: Mapping[str, str]) -> list[tuple[str, str]]:
    """``(name, value)`` of every Repository or Change a record names; a branch counts only where it names the Change."""
    found = [(name, claim_of(raw, key)) for name, keys in _SUBJECT_KEYS.items() if name in subject for key in keys]
    return [(name, value) for name, value in found if value is not None]


def _contradicts(raw: Mapping[str, Any], subject: Mapping[str, str]) -> bool:
    return any(usable(value) not in (None, subject[name]) for name, value in _subject_claims(raw, subject))


def _targets(receipt: Mapping[str, Any], subject: Mapping[str, str]) -> frozenset[str]:
    """Whose work a Mechanical Verification receipt says it is, judged once every record of it is known."""
    mode = receipt.get("target_mode")
    numbered, branched = (usable(claim(receipt.get(key))) is not None for key in ("pr_number", "branch"))
    checks = ((mode is not None, mode if mode in ("pr", "local") else INVALID), (numbered, NUMBERED), (branched, BRANCHED), (mode == "local" and "branch" in subject, BRANCH_OWED))
    return frozenset(target for stated, target in checks if stated)


def _subject(raw: Mapping[str, Any], subject: Mapping[str, str]) -> tuple[bool, list[str], bool]:
    """``(foreign, reasons, explicit)``: does every record in the attempt belong to the selected Repository and Change?
    One that is unusable or said to be unknown is an open question, never another Change's work."""
    records = [raw, _receipt(raw), *_raw_jobs(raw)]
    jobs = [_contradicts(job, subject) for job in records[2:]]
    foreign = any(_contradicts(record, subject) for record in records[:2]) or bool(jobs) and all(jobs)
    odd = {("change" if name == "branch" else name, value) for record in records
           for name, value in _subject_claims(record, subject) if value in (INVALID, UNKNOWN)}
    checks = ((foreign, OTHER_CHANGE), (not foreign and any(jobs), "mixed_executions"))
    return foreign, [reason for bad, reason in checks if bad] + sorted(
        f"{name}_{'invalid' if value == INVALID else 'unverified'}" for name, value in odd), UNKNOWN in {v for _, v in odd}


def merged_result(rows: Sequence[Result]) -> Result:
    """The one status several records agree on. A blank is filled in; a contradiction, or a statement no reader
    understands beside one that is, proves nothing."""
    unsettled = {reason for status, reason in rows if status == "unknown" and reason in _UNSETTLED}
    known = {status for status, _ in rows if status != "unknown"}
    if "conflicting_evidence" in unsettled or len(known) + len(unsettled) > 1:
        return "unknown", "conflicting_evidence"
    if known:
        return next(iter(known)), None
    return "unknown", next((reason for _, reason in rows if reason in unsettled or not unsettled and reason), None)


def _object(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, OBJECT) else {}


def _stated_result(raw: Mapping[str, Any]) -> Result:
    """The outcome the attempt and its receipt state, with an unusable statement kept apart from none."""
    receipt = _object(raw.get("receipt"))
    whole = {"outcome": receipt.get("status"), **{key: receipt.get(key) for key in ("conclusion", "ok", "exit_code")}}
    outer = merged_result([status_of(raw), status_of(whole)])
    nested = _nested_result(receipt.get("mechanical_checks"))
    status, reason = outer if outer[0] == "failed" else merged_result([outer, nested])
    return status, reason if reason in _UNSETTLED else None


def _nested_result(checks: Any) -> Result:
    """What the Mechanical Checks inside a receipt take away from it. Their pass is no pass of the whole receipt."""
    if checks is None:
        return "unknown", None
    if not isinstance(checks, OBJECT):
        return "unknown", "result_unrecognized"
    status, reason = status_of({"outcome": checks.get("status")})
    flags = [checks[flag] for flag in _RECEIPT_CHECKS if checks.get(flag) is not None]
    if status == "failed" or False in [flag for flag in flags if isinstance(flag, bool)]:
        return "failed", None
    if not all(isinstance(flag, bool) for flag in flags):
        return "unknown", "result_unrecognized"
    return ("unknown", None) if status == "passed" else (status, reason)


def derived_status(jobs: Sequence[Job]) -> str:
    found = {job.status for job in jobs} - {"skipped", "not_applicable"}
    worst = next((w for w in ("failed", "cancelled", "unknown", "not_run", "quarantined") if w in found), None)
    return worst or ("passed" if found else "unknown")


def refers_back(raw: Mapping[str, Any], job: Mapping[str, Any]) -> bool:
    """Does the job itself state an earlier round of the run than the attempt that lists it?"""
    now, then = attempt_number(raw.get("run_attempt")), attempt_number(job.get("run_attempt"))
    return now is not None and then is not None and then < now


def _source(raw: Mapping[str, Any], number: Optional[int]) -> tuple[Source, list[str]]:
    """``(identity, reasons)``: a run counts only with a usable attempt number, and an unusable key joins nothing. The
    run its own jobs name (as forge job records do) must be the attempt's. A job may have run in an earlier round of it,
    never in a later one."""
    jobs = _raw_jobs(raw)
    named = [(claim(job.get("run_id")), refers_back(raw, job)) for job in jobs]
    run, run_clash = one((claim(raw.get("run_id")), *(value for value, back in named if usable(value) is not None or not back)))
    stated = [job["run_attempt"] for job in jobs if job.get("run_attempt") is not None]
    rounds = [value for value in map(attempt_number, stated) if value is not None]
    if raw.get("run_attempt") is not None:
        order = attempt_number(raw["run_attempt"])
    else:  # the newest round of jobs that all state theirs; with a silent one among them only the attempt itself can tell
        order = max(rounds, default=None) if stated and len(stated) == len(jobs) else number
    receipt = claim(raw.get("receipt_id"))
    known = None if order is None or run_clash else usable(run)
    given = raw.get("run_attempt") is not None or bool(stated)
    invalid = bool({INVALID, UNKNOWN} & {run, receipt}) or given and order is None or len(rounds) != len(stated)
    found = Source(None if known is None or order is None else (known, order), frozenset(r for r in [usable(receipt)] if r),
                   order if given else None, torn=invalid or run_clash)
    checks = ((found.run is None and not found.receipts, "execution_unidentified"), (invalid, "execution_invalid"),
              (run_clash or order is not None and max(rounds, default=0) > order, "mixed_executions"))
    return found, [reason for bad, reason in checks if bad]


def _scope(raw: Mapping[str, Any]) -> tuple[Optional[str], list[str], tuple[str, ...]]:
    """``(scope, reasons, notes)``. A Mechanical Verification receipt is local whatever it was collected for."""
    stated = read_scope(raw.get("scope"))
    claims = {read_scope(job["scope"]) for job in _raw_jobs(raw) if "scope" in job}
    if stated is None and "scope" not in raw and len(claims) == 1:
        stated = next(iter(claims))
    if isinstance(raw.get("receipt"), OBJECT):
        return "handoff", [], () if stated in (None, "handoff") else ("local_evidence_only",)
    checks = ((None in {stated, *claims}, "unresolved_scope"), (bool(claims - {stated}), "mixed_executions"))
    return stated, [reason for bad, reason in checks if bad], ()


def listed_jobs(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    listed = raw.get("jobs")
    return [job for job in listed if isinstance(job, OBJECT)] if isinstance(listed, list) else []


def _raw_jobs(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    receipt = raw.get("receipt")
    return listed_jobs(raw) + (receipt_jobs(receipt) if isinstance(receipt, OBJECT) else [])


def _job_scope(raw: Mapping[str, Any], job: Mapping[str, Any], scope: Optional[str]) -> Optional[str]:
    """The scope a listed job was made for: its own, else the one its attempt states. A receipt makes only its hooks
    local."""
    if "scope" in job:
        return read_scope(job["scope"])
    return read_scope(raw["scope"]) if "scope" in raw else scope


def _is_apart(raw: Mapping[str, Any], job: Mapping[str, Any], scope: Optional[str]) -> bool:
    """Is a listed job independent of its attempt? Beside a receipt, so is one whose scope is said to be unknown."""
    made_for = _job_scope(raw, job, scope)
    return made_for != scope and (made_for is not None or isinstance(raw.get("receipt"), OBJECT))


def _read_jobs(raw: Mapping[str, Any], side: Expected, subject: Mapping[str, str], scope: Optional[str], index: int,
               references: frozenset[int]) -> tuple[Job, ...]:
    def bound(position: int, row: Mapping[str, Any]) -> Job:
        made_for = _job_scope(raw, row, scope)
        job, apart = read_job(row, made_for, (index, position)), _is_apart(raw, row, scope)
        if position in references:
            return dataclasses.replace(job, apart=apart, stray=_stray(row, side, subject, made_for))
        if not apart:
            return job
        unknown = frozenset() if made_for is not None else frozenset([UNSCOPED])
        return dataclasses.replace(job, apart=True, context=_aside_context(raw, row, side, made_for) | unknown)

    return (*(bound(position, job) for position, job in enumerate(listed_jobs(raw))),
            *(read_job(job, "handoff") for job in receipt_jobs(_object(raw.get("receipt")))))


def _partial(raw: Mapping[str, Any]) -> bool:
    """Were any job records supplied that cannot be read?"""
    receipt = raw.get("receipt")
    listed = [raw.get("jobs")]
    if isinstance(receipt, OBJECT):
        listed += [receipt.get(key) for key in RECEIPT_ROWS]
        names = receipt.get("not_run_hooks")
        listed.append([{} if text_or_none(n) else None for n in names] if isinstance(names, list) else names)
    elif receipt is not None:
        return True
    return any(rows is not None and not (isinstance(rows, list) and all(isinstance(row, OBJECT) for row in rows))
               for rows in listed)


def _claims(raw: Mapping[str, Any], scope: Optional[str], key: str) -> frozenset[str]:
    """Every value the attempt, its receipt and its own jobs state under ``key``, an unusable one as `INVALID`."""
    holders = (raw, _receipt(raw), *_own_jobs(raw, scope)[0])
    return frozenset(value for value in (claim_of(holder, key) for holder in holders) if value is not None)


def read_attempt(record: Mapping[str, Any], side: Expected, subject: Mapping[str, str], index: int = 0,
                 references: frozenset[int] = frozenset()) -> Attempt:
    """One attempt record bound to its own recorded context, not yet settled with others of the same execution. The jobs
    at the positions ``references`` ran in an earlier attempt: they are listed, but bind nothing here."""
    listed = listed_jobs(record)
    raw = {**record, "jobs": [job for at, job in enumerate(listed) if at not in references]} if references else record
    number, (scope, scope_reasons, notes) = attempt_number(raw.get("attempt")), _scope(raw)
    source, own_reasons = _source(record, number)
    bound, (foreign, subject_reasons, explicit) = _bind(raw, side, scope), _subject(raw, subject)
    (start, end), (starts, ends), completed = ends_of(raw), bounds_of(raw), instant(raw, "completed_ms", "completed_at")
    cancel, runner, partial = raw.get("cancel_reason"), claim(raw.get("runner_id")), _partial(record)
    triggers, workflows = _claims(raw, scope, "trigger"), _claims(raw, scope, "workflow")
    jobs = _read_jobs(record, side, subject, scope, index, references)
    reasons = [*([] if number else ["attempt_unresolved"]), *scope_reasons, *own_reasons, *subject_reasons, *bound.reasons]
    flags = ((partial, "job_unreadable"), (runner is not None and usable(runner) is None, "allocation_unresolved"))
    return Attempt(
        order=canonical(order_free(record)), source=source, number=number, scope=scope, claimed=frozenset([scope] if scope else []),
        triggers=triggers, workflows=workflows, targets=_targets(_object(raw.get("receipt")), subject), stated=_stated_result(raw),
        cancel_reason=cancel if cancel in CANCEL_REASONS else None, jobs=jobs, runner=usable(runner), start=start, end=end,
        triggered=instant(raw, "triggered_ms", "created_at"),
        completed=completed if completed.ms is not None or completed.bad else end,
        bounds=(starts, ends), completed_at=stated_points(raw, "completed_ms", "completed_at"),
        triggers_at=stated_points(raw, "triggered_ms", "created_at"),
        reasons=tuple(dict.fromkeys(reasons)), unstated=bound.unstated | {r for r in subject_reasons if r.endswith("_unverified")},
        history=bound.history, elsewhere=bound.elsewhere,
        attributed=not foreign and bound.known_head and not subject_reasons, partial=partial,
        donor=not (bound.explicit or explicit or UNKNOWN in triggers | workflows),
        notes=(*notes, *(note for found, note in flags if found)), uids=frozenset(job.uid for job in jobs if job.uid is not None))


def attempt_order(attempt: Attempt) -> tuple[int, int, str]:
    scope = SCOPES.index(attempt.lane) if attempt.lane is not None else len(SCOPES)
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
    if results is None:  # a quarantine is known without any report
        return tuple(("quarantined", "quarantined") if case.key in job.quarantined else ("unknown", job.case_reason) for case in ob.cases)
    return tuple(_case_result(results.get(case.key, ()), case.key in job.quarantined) for case in ob.cases)


def _worst(faults: Iterable[Fault], key: Optional[CaseKey]) -> Optional[str]:
    found = {word for of, word in faults if of == key}
    return next((word for word in _ADVERSE if word in found), None)


def _told(rows: Iterable[Result]) -> bool:
    """Does a report say anything of these cases that is no pass, if only that it cannot be read?"""
    return any(status != "passed" and reason not in _SILENT for status, reason in rows)


def _with_cases(ob: Obligation, job: Job) -> Finding:
    """A case roster is judged case by case: a green parent never discharges it, a red one never clears it."""
    rows, precision = _case_results(ob, job), "case" if job.cases is not None else "job"
    if job.status != "passed" and not any(status == "failed" for status, _ in rows):
        plain = _plain(job, precision)
        if plain.interrupted and _told(rows):  # an interruption takes back nothing that was reported
            plain = Finding("unknown", "result_incomplete", precision=precision)
        return plain._replace(cases=rows)
    for word in ("failed", "unknown", "not_run", "skipped", "quarantined"):
        reason = next((why for status, why in rows if status == word), None)
        if reason is not None:
            return Finding(word, f"case_{word}" if word != "unknown" else reason, precision=precision, cases=rows)
    return Finding("passed", None, precision=precision, cases=rows)


def _plain(job: Job, precision: Optional[str]) -> Finding:
    """What the job itself shows. One that began, ended or reported cases, or is listed by an attempt that ran to its
    end, has no known result: that is no interruption, which an earlier result could outlive, unless it was cancelled."""
    if job.status == "cancelled":
        return Finding("unknown", "cancelled", precision=precision, interrupted=True)
    if job.status == "not_run":
        return Finding("unknown", "execution_conflict", precision=precision) if job.executed else Finding(
            "not_run", job.reason or "not_run", precision=precision, interrupted=True)
    if job.reason == "result_not_reported":
        begun, over = bool(job.starts) or job.start.bad, bool(job.ends) or job.end.bad or job.cases is not None
        if over or begun and not job.halted:
            return Finding("unknown", "result_incomplete", precision=precision)
        return Finding("unknown", job.reason, precision=precision, interrupted=not job.finished)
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
    """How firmly ``job`` is the owed work, under any name its records give it, for the scope it was made for; 0 when it
    is not. An unresolved scope can be any its run is not known to exclude."""
    placed = ob.scope in job.scopes
    if not placed and (job.scopes or not job.apart and attempt.lane not in (None, ob.scope)):
        return 0
    named = max(_named(ob.identity, name) for name in job.names)
    if not named or ob.trigger and event_of(attempt, job) not in (None, ob.trigger):
        return 0
    return named if placed else min(named, LIKELY)


def _open(ob: Obligation, found: Finding, why: str) -> Finding:
    """``found`` when the execution may as well be the work of another owed check: it settles neither, but what it
    reported stays on record."""
    return found._replace(status="unknown", reason=why, cases=(("unknown", why),) * len(ob.cases), unresolved=True,
                          earlier_failure=found.earlier_failure or found.status == "failed")


def _with_rumours(ob: Obligation, job: Job, found: Finding) -> Finding:
    """``found`` when a record of the job that may supply no fact reports something adverse of it: that is no failure of
    it, but neither a pass nor an interruption that an earlier result could outlive."""
    keys = {None, *(case.key for case in ob.cases)}
    heard = {key: _worst(job.rumours, key) for key, word in job.rumours if key in keys and (ob.cases or word in _ADVERSE)}
    if not heard or found.status == "failed":
        return found
    cases = tuple(("unknown", _UNBOUND_CASE.get(heard.get(case.key), "unbound_result")) for case in ob.cases)
    return found._replace(status="unknown", reason="unbound_failure" if "failed" in heard.values() else "unbound_result",
                          cases=cases, interrupted=False)


def _observed_job(ob: Obligation, attempt: Attempt, job: Job) -> Finding:
    """What ``job`` shows for ``ob``, credit aside. Without a recorded trigger a pass cannot be told from another
    event's, and nothing can where that event has an owed check of its own."""
    found = _with_cases(ob, job) if ob.cases else _plain(job, ob.level)
    unread = "quarantine_unreadable" in job.notes
    if unread and (found.reason in _EXCLUDABLE or ob.cases and found.interrupted):
        found = found._replace(status="unknown", reason="quarantine_unreadable", interrupted=False)
    found = _with_rumours(ob, job, found)
    silent = bool(ob.trigger) and (not event_of(attempt, job) or job.untriggered)
    checks = ((silent, "trigger_unverified"), (unread, "quarantine_unreadable"))
    why = next((reason for bad, reason in checks if bad), None)
    if job.unbound or why and found.status == "passed":
        found = Finding("unknown", "carried_unbound" if job.unbound else why, precision=None if job.unbound else found.precision)
    elif why:  # what it did not pass stands, but its other cases are no clearer than a pass would be
        found = found._replace(cases=tuple(("unknown", why) if status == "passed" else (status, reason) for status, reason in found.cases))
    proven, adverse = (tuple(_worst(faults, case.key) for case in ob.cases) for faults in (job.faults, job.faults | job.rumours))
    shown = [status for status, _ in found.cases] or ["unknown"] * len(adverse)
    hidden = any(word == "failed" != now for word, now in zip(proven, shown, strict=True))
    found = found._replace(attempt=job.number, ran=job.place, work=frozenset([job.execution]), adverse=adverse,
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
    does any other result that is no pass, unless it is known to come from another context. Where the records of one
    round disagree on that, not even a pass or an interruption is told apart from what the other records lent it."""
    disputed = any(reason == "earlier_head" or reason.endswith("_mismatch") for reason in attempt.reasons)
    completed = not found.interrupted and found.status != "passed"
    if found.status == "failed" or completed and found.earlier_failure:
        why = "unbound_failure"
    elif not attempt.elsewhere and (disputed or completed):
        why = "unbound_result"
    else:
        return None
    return Finding("unknown", why, found.attempt, ran=found.ran, work=found.work, adverse=found.adverse, earlier_failure=found.earlier_failure,
                   cases=tuple(("unknown", _UNBOUND_CASE.get(word, "unbound_result")) for word in found.adverse))


Listed = tuple[Attempt, Job, int]  # an attempt, its view of one physical job, and how firmly that is the owed work


def _of_work(ob: Obligation, rows: Sequence[Listed]) -> Optional[Finding]:
    """What one physical job shows: by the attempt that ran it alone, or by every one that lists it when that attempt
    was not supplied. What the attempt it comes from left open stays open."""
    bound, unsettled = [], []
    for attempt, job, firm in rows:
        found = _observed_job(ob, attempt, job)
        if attempt.credited and attempt.scope == ob.scope and firm == SURE and not job.apart:
            bound.append(found._replace(doubt=doubt(attempt)))
        else:
            unsettled.append(_unbound(found, attempt))
    adverse = sorted((f for f in unsettled if f is not None), key=lambda f: str(f.reason))
    if not bound or adverse and bound[0].status != "failed" and bound[0].reason not in _DISPUTED:
        return adverse[0] if adverse else None
    return bound[0]


def _of_round(ob: Obligation, works: Sequence[Sequence[Listed]]) -> list[Finding]:
    """What the jobs one round ran show."""
    certain = [rows for rows in works if any(firm == SURE for _, _, firm in rows)]
    if len(certain) < 2:
        return [f for f in (_of_work(ob, rows) for rows in works) if f is not None]
    attempt = certain[0][0][0]
    found: Optional[Finding] = _ambiguous(ob, [_observed_job(ob, *rows[0][:2]) for rows in certain])
    if found is not None and not (attempt.credited and attempt.scope == ob.scope):
        found = _unbound(found, attempt)
    rest = [_of_work(ob, rows) for rows in works if rows not in certain]
    return [f for f in (found, *rest) if f is not None]


def _standing(ob: Obligation, attempts: Sequence[Attempt]) -> list[Finding]:
    """What every execution that is, or may be, the owed work shows, grouped by the round that ran it. A past head is
    that of the attempt's own work: a job beside it answers for its own."""
    rounds: dict[tuple[str, int], dict[str, list[Listed]]] = {}
    for attempt in attempts:
        for job in () if attempt.foreign else attempt.answerable:
            firm = 0 if attempt.history and not job.apart or "earlier_head" in job.context else answers(ob, attempt, job)
            if firm:
                rounds.setdefault((job.ran_by, job.place), {}).setdefault(job.execution, []).append((attempt, job, firm))
    return [found for works in rounds.values() for found in _of_round(ob, list(works.values()))]


def _refers(ob: Obligation, attempts: Iterable[Attempt]) -> bool:
    """Does an attempt that earns credit list the owed work again, although the one that ran it proves nothing?"""
    return any(job.reused and answers(ob, a, job) == SURE for a in attempts if a.credited for job in a.jobs)


def reported_by(ob: Obligation, attempt: Attempt) -> list[Finding]:
    """What ``attempt`` itself reports for ``ob``, credit aside: its own work, whichever attempt lists it, and what only
    it states of work it lists again. A job that may be the owed one or not is told apart from one that is."""
    alone = [job for job in (*attempt.jobs, *attempt.asides) if not job.reused or not job.restated and not (attempt.credited and job.ran_by)]
    alone += [job for job in attempt.unlisted if not job.restated]
    rows = sorted(((answers(ob, attempt, job), job) for job in alone), key=lambda row: -row[0])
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
    never ran, with no time of its own to contradict that, left nothing out. A job that is only named or only listed
    again is no such record. A failure or dispute that no job of an attempt without credit explains is lost work too."""
    if attempt.partial:
        return True
    if any(job.reason != "result_not_reported" or job.starts or job.ends or job.bad_time or job.cases is not None
           for job in attempt.work):
        return not attempt.credited and doubt(attempt) is not None
    return attempt.went_ahead


def _unread(ob: Obligation, attempts: Iterable[Attempt], after: int) -> Optional[Finding]:
    """The last attempt past the round ``after`` whose lost job records may hold a newer result of ``ob``, if any."""
    lost = [a for a in attempts if a.place > after and a.lane in (None, ob.scope) and not (a.foreign or a.history or a.elsewhere)
            and (not ob.trigger or a.trigger in (None, ob.trigger)) and _lost(a)]
    if not lost:
        return None
    last = max(lost, key=attempt_order)
    return Finding("unknown", "job_unreadable" if last.partial else "result_not_reported", last.number, ran=last.place)


def judge(ob: Obligation, attempts: Sequence[Attempt], rule: Optional[str] = None) -> Finding:
    """The standing of ``ob`` over ``attempts``; ``rule`` is its verified prior exclusion, if any."""
    if ob.problem is not None:
        return Finding("unknown", ob.problem)
    found = _standing(ob, attempts)
    result = _governing(found) if found else Finding("unknown", "no_evidence")
    if result.status != "failed":
        result = _unread(ob, attempts, result.ran) or result
    if rule is not None and _excluded(result, found):
        return Finding("not_applicable", None, result.attempt, None, rule, ran=result.ran)
    if result.reason == "no_evidence" and _refers(ob, attempts):
        result = result._replace(reason="carried_unbound")
    return result if result.cases or not ob.cases else result._replace(
        cases=tuple((result.status, result.reason) for _ in ob.cases))
