"""Attributable evidence: reads each attempt with its own recorded context and judges every obligation from the governing
completed observation, never from the best attempt. `reconcile` settles the records of one execution first.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Iterable, Mapping, NamedTuple, Optional, Sequence

from ...foundation.validators import full_sha_or_none
from .records import (
    CANCEL_REASONS, CONTRADICTED, FLAKY, INPUT_KEYS, INVALID, RECEIPT_ROWS, SCOPES, Identity, Instant, Interval, Job, Obligation, canonical,
    ends_of, identifier, instant, one, order_free, read_job, read_scope, receipt_jobs, span_of, status_of, text_or_none,
    usable,
)

DIMENSIONS: tuple[str, ...] = ("head_sha", "base_sha", "policy_version", "runner_profile", *INPUT_KEYS)
_PLACEHOLDERS = frozenset({"unknown", "none", "null", "n/a", "tbd"})
# Observations that never completed: an earlier completed one still governs.
_INCOMPLETE = frozenset({"cancelled", "not_run", "result_not_reported"})
# What a prior exclusion may explain; a completed or contradictory result always outranks it.
_EXCLUDABLE = frozenset({"no_evidence", "skipped", "not_run", "excluded_without_rule"})
_RAN = frozenset({"passed", "failed"})
_NOT_EXECUTED = frozenset({"skipped", "not_run", "not_applicable", "quarantined"})
_RECEIPT_CHECKS = ("ok", "harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync")
# An outcome no reader can settle, as opposed to one that is only absent.
_UNSETTLED = frozenset({"conflicting_evidence", "result_unrecognized"})
# A Change without a number is a local one, which its branch names.
_SUBJECT_KEYS = {"repository": ("repository", "repo"), "change": ("change", "pr_number"), "branch": ("branch",)}
NUMBERED, BRANCHED, BRANCH_OWED = "numbered", "branched", "branch_owed"
# Why a case is open when its report simply says nothing of it; any other reason is something that was reported.
_SILENT = frozenset({"case_not_reported", "case_evidence_missing"})
# An attempt number that is not known: such work is never shown to have been superseded.
UNPLACED = 10**9


def read_dimension_claim(raw: Mapping[str, Any], name: str, scope: Optional[str]) -> Optional[str]:
    """What one record says of a dimension: ``None`` when nothing or a placeholder, `INVALID` when it is unusable."""
    holder = raw.get("inputs") if name in INPUT_KEYS else raw
    value = holder.get(name) if isinstance(holder, Mapping) else holder
    if name == "runner_profile" and isinstance(value, Mapping):
        value = value.get(scope)
    if value is None or _placeholder(value):
        return None
    return (full_sha_or_none(value) if name.endswith("_sha") else text_or_none(value)) or INVALID


def dimension(raw: Mapping[str, Any], name: str, scope: Optional[str]) -> Optional[str]:
    """One binding value of a side; ``None`` when absent, malformed or a placeholder."""
    return usable(read_dimension_claim(raw, name, scope))


def _placeholder(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in _PLACEHOLDERS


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


class Execution(NamedTuple):
    """What identifies one physical execution, independent of how often or by whom it is referenced."""

    run: Optional[tuple[str, int]]  # run id and attempt number, both usable
    receipts: frozenset[str]


Result = tuple[str, Optional[str]]  # status and reason


@dataclasses.dataclass(frozen=True)
class Attempt:
    """One attempt record, or one physical execution once `reconcile.coalesce` has merged every record of it. A set
    keeps each value any record states, so a disagreement outlives later merges."""

    order: str
    execution: Execution
    number: Optional[int]
    scope: Optional[str]
    claimed: frozenset[str]  # every scope a record of this execution states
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
    reasons: tuple[str, ...]
    unstated: frozenset[str]  # the reasons that only say a fact is missing here: another record may supply it
    history: bool
    elsewhere: bool  # every record of it states another context than the selected one
    attributed: bool
    partial: bool  # some of its job records are unreadable
    notes: tuple[str, ...] = ()
    references: int = 1
    place: int = UNPLACED  # its number, or the one the run's own attempt order gives it

    @property
    def credited(self) -> bool:
        return not self.reasons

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
    def status(self) -> str:
        status, reason = self.stated
        return status if status != "unknown" or reason in _UNSETTLED else _derived_status(self.jobs)

    @property
    def uids(self) -> frozenset[str]:
        return frozenset(job.uid for job in self.jobs if job.uid is not None)

    @property
    def ran(self) -> bool:
        return any(job.status in _RAN for job in self.jobs)

    @property
    def relisted(self) -> bool:
        """Does it only list work of earlier attempts?"""
        return bool(self.jobs) and all(job.earlier for job in self.jobs)


def doubt(attempt: Attempt) -> Optional[str]:
    """Why the attempt's own result cannot be relied on although it is bound, or ``None``."""
    if attempt.stated[1] in _UNSETTLED:
        return attempt.stated[1]
    if attempt.stated[0] in _NOT_EXECUTED and attempt.ran:
        return "execution_conflict"
    if attempt.status == "failed" and all(job.status != "failed" for job in attempt.jobs):
        return "unattributed_failure"
    return None


def _holders(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Every record that may state a binding fact of the attempt: itself, its receipt, the base that receipt measured
    its journeys against, and each job."""
    receipt = _object(raw.get("receipt"))
    return [raw, receipt, {"base_sha": receipt.get("journey_base_sha")}, *_raw_jobs(raw)]


def _silenced(raw: Mapping[str, Any], name: str) -> bool:
    """Does the attempt say its own value is not known, instead of leaving it to the side?"""
    key = "inputs" if name in INPUT_KEYS else name
    return key in raw or any(_placeholder(_object(h.get("inputs")).get(name) if name in INPUT_KEYS else h.get(name))
                             for h in _holders(raw))


class _Binding(NamedTuple):
    reasons: tuple[str, ...]
    unstated: frozenset[str]
    history: bool
    known_head: bool  # some head is stated, even if it is unusable or disputed


def _bind(raw: Mapping[str, Any], side: Mapping[str, Any], scope: Optional[str]) -> _Binding:
    """The attempt's recorded context against the side's. Every record of it must agree; the side's own value stands
    in only where the attempt says ``context: "side"`` and no record says otherwise."""
    reasons, unstated, known_head = [], set(), False
    for name in DIMENSIONS:
        value, clash = one(read_dimension_claim(holder, name, scope) for holder in _holders(raw))
        if value is None and not clash and raw.get("context") == "side" and not _silenced(raw, name):
            value = dimension(side, name, scope)
        why = f"{name}_invalid" if value == INVALID else dimension_difference(
            value, dimension(side, name, scope), f"{name}_unverified", f"{name}_mismatch")
        reasons += [code for code in ("mixed_executions" if clash else None, why) if code is not None]
        if value is None and not clash:
            unstated.add(f"{name}_unverified")
        known_head = known_head or name == "head_sha" and (clash or value is not None)
    history = "head_sha_mismatch" in reasons
    if history:  # an earlier head is history with its own base: spend, never credit
        reasons = ["earlier_head", *(r for r in reasons if r not in ("head_sha_mismatch", "base_sha_mismatch"))]
    return _Binding(tuple(reasons), frozenset(unstated), history, known_head)


def _contradicts(raw: Mapping[str, Any], subject: Mapping[str, str]) -> bool:
    return any(raw.get(key) is not None and str(raw[key]) != subject[name]
               for name, keys in _SUBJECT_KEYS.items() if name in subject for key in keys)


def _targets(receipt: Mapping[str, Any], subject: Mapping[str, str]) -> frozenset[str]:
    """Whose work a Mechanical Verification receipt says it is, judged once every record of it is known."""
    mode = receipt.get("target_mode")
    checks = ((mode is not None, mode if mode in ("pr", "local") else INVALID), (receipt.get("pr_number") is not None, NUMBERED),
              (receipt.get("branch") is not None, BRANCHED), (mode == "local" and "branch" in subject, BRANCH_OWED))
    return frozenset(target for stated, target in checks if stated)


def _subject(raw: Mapping[str, Any], subject: Mapping[str, str]) -> tuple[bool, list[str]]:
    """``(foreign, reasons)``: does every record in the attempt belong to the selected Repository and Change?"""
    jobs = [_contradicts(job, subject) for job in _raw_jobs(raw)]
    foreign = _contradicts(raw, subject) or _contradicts(_object(raw.get("receipt")), subject) or bool(jobs) and all(jobs)
    checks = ((foreign, "other_change"), (not foreign and any(jobs), "mixed_executions"))
    return foreign, [reason for bad, reason in checks if bad]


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
    return value if isinstance(value, Mapping) else {}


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
    if not isinstance(checks, Mapping):
        return "unknown", "result_unrecognized"
    status, reason = status_of({"outcome": checks.get("status")})
    flags = [checks[flag] for flag in _RECEIPT_CHECKS if checks.get(flag) is not None]
    if status == "failed" or False in [flag for flag in flags if isinstance(flag, bool)]:
        return "failed", None
    if not all(isinstance(flag, bool) for flag in flags):
        return "unknown", "result_unrecognized"
    return ("unknown", None) if status == "passed" else (status, reason)


def _derived_status(jobs: Sequence[Job]) -> str:
    found = {job.status for job in jobs} - {"skipped", "not_applicable"}
    worst = next((w for w in ("failed", "cancelled", "unknown", "not_run", "quarantined") if w in found), None)
    return worst or ("passed" if found else "unknown")


def _attempt_number(value: Any) -> Optional[int]:
    return value if type(value) is int and 0 < value < 10**9 else None


def _execution(raw: Mapping[str, Any], number: Optional[int]) -> tuple[Execution, list[str]]:
    """``(identity, reasons)``: a run counts only with a usable attempt number, and an unusable key joins nothing. The
    run its own jobs name (as forge job records do) must be the attempt's."""
    jobs = _raw_jobs(raw)
    run, run_clash = one(identifier(holder.get("run_id")) for holder in (raw, *jobs))
    ordinal, order_clash = one(holder.get("run_attempt") for holder in (raw, *jobs))
    receipt, order = identifier(raw.get("receipt_id")), number if ordinal is None else _attempt_number(ordinal)
    known = None if run is None or order is None or order_clash else usable(run)
    found = Execution(None if known is None or order is None else (known, order),
                      frozenset([receipt] if receipt is not None and receipt != INVALID else []))
    checks = ((found.run is None and not found.receipts, "execution_unidentified"),
              (INVALID in (run, receipt) or (ordinal is not None and order is None), "execution_invalid"),
              (run_clash or order_clash, "mixed_executions"))
    return found, [reason for bad, reason in checks if bad]


def _scope(raw: Mapping[str, Any]) -> tuple[Optional[str], list[str], tuple[str, ...]]:
    """``(scope, reasons, notes)``. A Mechanical Verification receipt is local whatever it was collected for."""
    stated = read_scope(raw.get("scope"))
    claims = {read_scope(job["scope"]) for job in _raw_jobs(raw) if job.get("scope") is not None}
    if stated is None and raw.get("scope") is None and len(claims) == 1:
        stated = next(iter(claims))
    if isinstance(raw.get("receipt"), Mapping):
        return "handoff", [], () if stated in (None, "handoff") else ("local_evidence_only",)
    checks = ((stated is None, "unresolved_scope"), (bool(claims - {stated}), "mixed_executions"))
    return stated, [reason for bad, reason in checks if bad], ()


def _listed_jobs(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    listed = raw.get("jobs")
    return [job for job in listed if isinstance(job, Mapping)] if isinstance(listed, list) else []


def _raw_jobs(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    receipt = raw.get("receipt")
    return _listed_jobs(raw) + (receipt_jobs(receipt) if isinstance(receipt, Mapping) else [])


def _read_jobs(raw: Mapping[str, Any], scope: Optional[str]) -> tuple[Job, ...]:
    """Every job with the scope it was made for: its own, else the one its attempt states. Only its hooks are local
    because of a receipt."""
    stated = scope if raw.get("scope") is None else read_scope(raw["scope"])
    own = [read_job(job, stated if job.get("scope") is None else read_scope(job["scope"])) for job in _listed_jobs(raw)]
    return (*own, *(read_job(job, "handoff") for job in receipt_jobs(_object(raw.get("receipt")))))


def _partial(raw: Mapping[str, Any]) -> bool:
    """Were any job records supplied that cannot be read?"""
    receipt = raw.get("receipt")
    listed = [raw.get("jobs")]
    if isinstance(receipt, Mapping):
        listed += [receipt.get(key) for key in RECEIPT_ROWS]
        names = receipt.get("not_run_hooks")
        listed.append([{} if text_or_none(n) else None for n in names] if isinstance(names, list) else names)
    elif receipt is not None:
        return True
    return any(rows is not None and not (isinstance(rows, list) and all(isinstance(row, Mapping) for row in rows))
               for rows in listed)


def _claims(raw: Mapping[str, Any], key: str) -> frozenset[str]:
    """Every value the attempt, its receipt and its jobs state under ``key``, an unusable one as `INVALID`."""
    return frozenset(value for value in (identifier(holder.get(key)) for holder in _holders(raw)) if value is not None)


def read_attempt(raw: Mapping[str, Any], side: Mapping[str, Any], subject: Mapping[str, str]) -> Attempt:
    """One attempt record bound to its own recorded context, not yet settled with others of the same execution."""
    number, (scope, scope_reasons, notes) = _attempt_number(raw.get("attempt")), _scope(raw)
    execution, own_reasons = _execution(raw, number)
    bound, (foreign, subject_reasons) = _bind(raw, side, scope), _subject(raw, subject)
    (start, end), completed = ends_of(raw), instant(raw, "completed_ms", "completed_at")
    cancel, runner, partial = raw.get("cancel_reason"), identifier(raw.get("runner_id")), _partial(raw)
    reasons = [*([] if number else ["attempt_unresolved"]), *scope_reasons, *own_reasons, *subject_reasons, *bound.reasons]
    flags = ((partial, "job_unreadable"), (runner == INVALID, "allocation_unresolved"))
    return Attempt(
        canonical(order_free(raw)), execution, number, scope, frozenset([scope] if scope else []), _claims(raw, "trigger"),
        _claims(raw, "workflow"), _targets(_object(raw.get("receipt")), subject), _stated_result(raw),
        cancel if cancel in CANCEL_REASONS else None, _read_jobs(raw, scope), usable(runner),
        start, end, instant(raw, "triggered_ms", "created_at"),
        completed if completed.ms is not None or completed.bad else end, tuple(dict.fromkeys(reasons)), bound.unstated,
        bound.history, any(reason.endswith("_mismatch") for reason in reasons), not foreign and bound.known_head, partial, (*notes, *(note for found, note in flags if found)))


def attempt_order(attempt: Attempt) -> tuple[int, int, str]:
    scope = SCOPES.index(attempt.scope) if attempt.scope is not None else len(SCOPES)
    return attempt.place, scope, attempt.order


class Finding(NamedTuple):
    """How one obligation stands on one side, with a status and reason per declared case."""

    status: str
    reason: Optional[str]
    attempt: Optional[int] = None
    precision: Optional[str] = None
    rule: Optional[str] = None
    cases: tuple[Result, ...] = ()
    doubt: Optional[str] = None  # why the attempt it comes from cannot be relied on
    earlier_failure: bool = False  # some record of the job also states a failure of it or of a required case
    reported: bool = False  # its report lists some case, required or not
    ran: int = 0  # the round that did the work, which a later listing of it does not change
    work: frozenset[str] = frozenset()  # what identifies that work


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


def _with_cases(ob: Obligation, job: Job, number: Optional[int]) -> Finding:
    """A case roster is judged case by case: a green parent never discharges it, a red one never clears it."""
    rows = _case_results(ob, job)
    failed_before = any(case.key in job.faults and status != "failed" for case, (status, _) in zip(ob.cases, rows, strict=True))
    return _by_case(job, number, rows)._replace(earlier_failure=failed_before, reported=bool(job.cases))


def _told(rows: Iterable[Result]) -> bool:
    """Does a report say anything of these cases that is no pass, if only that it cannot be read?"""
    return any(status != "passed" and reason not in _SILENT for status, reason in rows)


def _by_case(job: Job, number: Optional[int], rows: tuple[Result, ...]) -> Finding:
    precision = "case" if job.cases is not None else "job"
    if job.status != "passed" and not any(status == "failed" for status, _ in rows):
        plain = _plain(job, number, precision)
        if plain.reason in _INCOMPLETE and _told(rows):  # an interruption takes back nothing that was reported
            plain = Finding("unknown", "result_incomplete", number, precision)
        return plain._replace(cases=rows)
    for word in ("failed", "unknown", "not_run", "skipped", "quarantined"):
        reason = next((why for status, why in rows if status == word), None)
        if reason is not None:
            return Finding(word, f"case_{word}" if word != "unknown" else reason, number, precision, None, rows)
    return Finding("passed", None, number, precision, None, rows)


def _plain(job: Job, number: Optional[int], precision: Optional[str]) -> Finding:
    """What the job itself shows. One that ran to an end or reported cases completed: without a usable result it is
    unknown, never an interruption an earlier result could outlive."""
    if job.status == "cancelled":
        return Finding("unknown", "cancelled", number, precision)
    if job.status == "not_run" and job.cases:
        return Finding("unknown", "execution_conflict", number, precision)
    if job.reason == "result_not_reported" and (job.end.ms is not None or job.cases is not None):
        return Finding("unknown", "result_incomplete", number, precision)
    if job.status == "not_applicable":
        return Finding("unknown", "excluded_without_rule", number, precision)
    return Finding(job.status, job.reason or (None if job.status == "passed" else job.status), number, precision)


def answers(ob: Obligation, job: Job) -> bool:
    """Was the job made for the scope of ``ob``, and is it the owed work under any name its records give it?"""
    return ob.scope in job.scopes and any(matches(ob.identity, name) for name in job.names)


def observed(ob: Obligation, attempt: Attempt) -> Optional[Finding]:
    """What ``attempt`` shows for ``ob``, credit aside: exactly one job of the same whole identity, else nothing or an
    ambiguity. Without a recorded trigger a pass cannot be told from another event's."""
    jobs = [job for job in attempt.jobs if answers(ob, job)]
    if not jobs or (ob.trigger and attempt.trigger and ob.trigger != attempt.trigger):
        return None
    ran = max(attempt.place if job.origin is None else job.origin for job in jobs)
    if len(jobs) > 1:
        return Finding("unknown", "ambiguous_evidence", attempt.number, ran=ran, work=frozenset([attempt.order]))
    return _observed_job(ob, attempt, jobs[0])._replace(ran=ran, work=jobs[0].marks or frozenset([attempt.order]))


def _observed_job(ob: Obligation, attempt: Attempt, job: Job) -> Finding:
    if job.unbound:
        return Finding("unknown", "carried_unbound", attempt.number)
    found = _with_cases(ob, job, attempt.number) if ob.cases else _plain(job, attempt.number, ob.level)
    if None in job.faults and found.status != "failed":
        found = found._replace(earlier_failure=True)
    unread = "quarantine_unreadable" in job.notes
    if unread and ob.cases and found.reason in _INCOMPLETE:
        return found._replace(status="unknown", reason="quarantine_unreadable")
    checks = ((ob.trigger and not attempt.trigger, "trigger_unverified"), (unread, "quarantine_unreadable"))
    why = next((reason for bad, reason in checks if bad), None)
    return Finding("unknown", why, attempt.number, found.precision) if why and found.status == "passed" else found


def _judge(ob: Obligation, attempt: Attempt) -> Optional[Finding]:
    found = observed(ob, attempt)
    if found is None or attempt.credited and attempt.scope == ob.scope:
        return found if found is None else found._replace(doubt=doubt(attempt))
    # A result that is not bound to this head and context earns nothing, but its failure still raises a doubt. So does
    # any other result that is no pass, unless it is known to come from another context. Where the records of one
    # execution disagree on that, not even a pass or an interruption is told apart from what the other records lent it.
    disputed = any(reason == "earlier_head" or reason.endswith("_mismatch") for reason in attempt.reasons)
    completed = found.reason not in _INCOMPLETE and found.status != "passed"
    open_result = not attempt.elsewhere and (disputed or completed)
    why = "unbound_failure" if found.status == "failed" else "unbound_result" if open_result else None
    return None if why is None else Finding("unknown", why, attempt.number, ran=found.ran, work=found.work)


def matches(owed: Identity, ran: Identity) -> bool:
    """Job, shard and target must be equal, absent included: a part never proves the whole. A workflow is compared
    when the policy names one."""
    return owed[1:] == ran[1:] and (owed[0] is None or owed[0] == ran[0])


def _governing(found: Sequence[Finding]) -> Finding:
    """The latest completed observation, by the round that did the work and as its last listing shows it; distinct
    executions of the same round must agree."""
    done = [f for f in found if f.reason not in _INCOMPLETE] or list(found)
    latest = max(f.ran for f in done)
    last = list({f.work: f for f in done if f.ran == latest}.values())
    if len({(f.status, f.cases) for f in last}) > 1:
        return Finding("unknown", "conflicting_evidence", max((f.attempt for f in last if f.attempt), default=None), ran=latest)
    return last[0]._replace(doubt=next((f.doubt for f in last if f.doubt is not None), None))


def excusable(found: Finding) -> bool:
    """May a verified prior exclusion explain this? Never once a case was reported: that job did run."""
    return found.reason in _EXCLUDABLE and not found.reported and not _told(found.cases)


def _excluded(result: Finding, found: Sequence[Finding]) -> bool:
    """An exclusion explains work left out; it never settles a completed result that was not a clean pass."""
    return excusable(result) and all(
        f.status == "passed" and not f.earlier_failure or f.reason in _INCOMPLETE or excusable(f) for f in found)


def judge(ob: Obligation, attempts: Iterable[Attempt], rule: Optional[str] = None) -> Finding:
    """The standing of ``ob`` over ``attempts`` of its own scope; ``rule`` is its verified prior exclusion, if any."""
    if ob.problem is not None:
        return Finding("unknown", ob.problem)
    candidates = [a for a in attempts if ob.scope in a.claimed and a.attributed and not a.history]
    found = [f for f in (_judge(ob, a) for a in candidates) if f is not None]
    result = _governing(found) if found else Finding("unknown", "no_evidence")
    if rule is not None and _excluded(result, found):
        return Finding("not_applicable", None, result.attempt, None, rule, ran=result.ran)
    return result if result.cases or not ob.cases else result._replace(
        cases=tuple((result.status, result.reason) for _ in ob.cases))
