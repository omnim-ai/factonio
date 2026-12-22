"""Attributable evidence: binds each attempt to its own recorded context, coalesces repeated references to one physical
execution and judges every obligation from the governing completed observation, never from the best attempt.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Iterable, Mapping, NamedTuple, Optional, Sequence, TypeVar

from ...foundation.validators import full_sha_or_none
from .records import (
    CANCEL_REASONS, INPUT_KEYS, INVALID, RECEIPT_ROWS, SCOPES, Identity, Instant, Interval, Job, Obligation, canonical,
    identifier, instant, interval, order_free, read_job, read_scope, receipt_jobs, status_of, text_or_none, usable,
)

T = TypeVar("T")

DIMENSIONS: tuple[str, ...] = ("head_sha", "base_sha", "policy_version", "runner_profile", *INPUT_KEYS)
_PLACEHOLDERS = frozenset({"unknown", "none", "null", "n/a", "tbd"})
# Observations that never completed: an earlier completed one still governs.
_INCOMPLETE = frozenset({"cancelled", "not_run", "result_not_reported"})
# What a prior exclusion may explain; a completed or contradictory result always outranks it.
_EXCLUDABLE = frozenset({"no_evidence", "skipped", "not_run", "excluded_without_rule"})
# Facts a job record may state itself; one that contradicts its attempt makes the attempt mixed evidence.
_JOB_FACTS = ("head_sha", "base_sha", "policy_version", "runner_profile", "scope", "trigger", "run_id", "run_attempt")
_RAN = frozenset({"passed", "failed"})
_NOT_EXECUTED = frozenset({"skipped", "not_run", "not_applicable", "quarantined"})
_RECEIPT_CHECKS = ("ok", "harness_valid", "doctor_ok", "hooks_ok", "read_only_probes_ok", "formal_specs_in_sync")
# An outcome no reader can settle, as opposed to one that is only absent.
_UNSETTLED = frozenset({"conflicting_evidence", "result_unrecognized"})


def dimension(raw: Mapping[str, Any], name: str, scope: Optional[str]) -> Optional[str]:
    """One binding value of a side or attempt; ``None`` when absent, malformed or a placeholder."""
    holder = raw.get("inputs") if name in INPUT_KEYS else raw
    value = holder.get(name) if isinstance(holder, Mapping) else None
    if name.endswith("_sha"):
        return full_sha_or_none(value)
    if name == "runner_profile" and isinstance(value, Mapping):
        value = value.get(scope)
    text = text_or_none(value)
    return None if text is None or text.strip().lower() in _PLACEHOLDERS else text


def dimension_differences(left: Mapping[str, Any], right: Mapping[str, Any],
                          pairs: Iterable[tuple[str, Optional[str]]], suffix: str) -> list[str]:
    """A reason per ``(dimension, scope)`` the two contexts do not share: ``_unverified`` when either lacks it."""
    reasons = []
    for name, scope in pairs:
        one, two = dimension(left, name, scope), dimension(right, name, scope)
        if one is None or two is None:
            reasons.append(f"{name}_unverified")
        elif one != two:
            reasons.append(f"{name}_{suffix}")
    return reasons


class Execution(NamedTuple):
    """What identifies one physical execution, independent of how often or by whom it is referenced."""

    run: Optional[tuple[str, int]]  # run id and attempt number, both usable
    receipt: Optional[str]


Result = tuple[str, Optional[str]]  # status and reason


@dataclasses.dataclass(frozen=True)
class Attempt:
    order: str
    execution: Execution
    number: Optional[int]
    scope: Optional[str]
    claimed: frozenset[str]  # every scope a record of this execution states
    trigger: Optional[str]
    stated: Result  # its own outcome, before its jobs are considered
    cancel_reason: Optional[str]
    jobs: tuple[Job, ...]
    runner: Optional[str]
    span: Optional[Interval]
    triggered: Instant
    completed: Instant
    reasons: tuple[str, ...]
    history: bool
    attributed: bool
    partial: bool  # some of its job records are unreadable
    notes: tuple[str, ...] = ()
    references: int = 1
    carried: frozenset[str] = frozenset()  # jobs an earlier attempt of the same run already ran

    @property
    def credited(self) -> bool:
        return not self.reasons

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


def doubt(attempt: Attempt) -> Optional[str]:
    """Why the attempt's own result cannot be relied on although it is bound, or ``None``."""
    if attempt.stated[1] in _UNSETTLED:
        return attempt.stated[1]
    if attempt.stated[0] in _NOT_EXECUTED and attempt.ran:
        return "execution_conflict"
    if attempt.status == "failed" and all(job.status != "failed" for job in attempt.jobs):
        return "unattributed_failure"
    return next((note for job in attempt.jobs for note in job.notes if note == "quarantine_unreadable"), None)


def _own_context(raw: Mapping[str, Any], side: Mapping[str, Any]) -> dict[str, Any]:
    """The attempt's recorded context: its own fields, then the side's only where it says ``context: "side"``."""
    keys = ("head_sha", "base_sha", "policy_version", "runner_profile", "inputs")
    own = {key: raw[key] for key in keys if key in raw}
    receipt = raw.get("receipt")
    if isinstance(receipt, Mapping) and receipt.get("head_sha") is not None:
        same = own.setdefault("head_sha", receipt["head_sha"]) == receipt["head_sha"]
        own["head_sha"] = receipt["head_sha"] if same else None
    return {**({key: side.get(key) for key in keys} if raw.get("context") == "side" else {}), **own}


def _contradicts(raw: Mapping[str, Any], subject: Mapping[str, str]) -> bool:
    return any(raw.get(key) is not None and str(raw[key]) != subject[key] for key in subject)


def _receipt_target(receipt: Any, subject: Mapping[str, str]) -> tuple[bool, bool]:
    """``(foreign, unverified)``: whose work a Mechanical Verification receipt itself says it is."""
    if not isinstance(receipt, Mapping):
        return False, False
    mode, number = receipt.get("target_mode"), receipt.get("pr_number")
    foreign = _contradicts({"repository": receipt.get("repo"), "change": number}, subject)
    return foreign, mode not in (None, "pr", "local") or (mode == "pr" and number is None)


def _subject(raw: Mapping[str, Any], subject: Mapping[str, str]) -> tuple[bool, list[str]]:
    """``(foreign, reasons)``: does every record in the attempt belong to the selected Repository and Change?"""
    elsewhere, unverified = _receipt_target(raw.get("receipt"), subject)
    jobs = [_contradicts(job, subject) for job in _raw_jobs(raw)]
    foreign = _contradicts(raw, subject) or elsewhere or bool(jobs) and all(jobs)
    checks = ((foreign, "other_change"), (not foreign and any(jobs), "mixed_executions"),
              (unverified, "receipt_target_unverified"))
    return foreign, [reason for bad, reason in checks if bad]


def _merged_result(rows: Sequence[Result], fallback: Optional[str], conflict: bool = False) -> Result:
    """The one status several records agree on; a blank is filled in and a contradiction proves nothing."""
    status, clash = _one(None if status == "unknown" else status for status, _ in rows)
    if conflict or clash or any(reason == "conflicting_evidence" for _, reason in rows):
        return "unknown", "conflicting_evidence"
    return (status, None) if status else ("unknown", fallback)


def _object(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _stated_result(raw: Mapping[str, Any]) -> Result:
    """The outcome the attempt and its receipt state, with an unusable statement kept apart from none."""
    receipt = _object(raw.get("receipt"))
    nested = _object(receipt.get("mechanical_checks"))
    failed = nested.get("status") == "fail" or any(nested.get(flag) is False for flag in _RECEIPT_CHECKS)
    outcome = {key: raw.get(key) for key in ("outcome", "conclusion", "ok", "exit_code")}
    whole = {"outcome": receipt.get("status"), "ok": receipt.get("ok")}
    given = [value for row in (outcome, whole) for value in row.values() if value is not None]
    return _merged_result([status_of(outcome), status_of(whole), ("failed" if failed else "unknown", None)],
                          "result_unrecognized" if given else None)


def _derived_status(jobs: Sequence[Job]) -> str:
    found = {job.status for job in jobs} - {"skipped", "not_applicable"}
    worst = next((w for w in ("failed", "cancelled", "unknown", "not_run", "quarantined") if w in found), None)
    return worst or ("passed" if found else "unknown")


def _attempt_number(value: Any) -> Optional[int]:
    return value if type(value) is int and 0 < value < 10**9 else None


def _execution(raw: Mapping[str, Any], number: Optional[int]) -> tuple[Execution, bool]:
    """``(identity, invalid)``: a run counts only with a usable attempt number, and an unusable key joins nothing."""
    run, receipt, ordinal = identifier(raw.get("run_id")), identifier(raw.get("receipt_id")), raw.get("run_attempt")
    order = number if ordinal is None else _attempt_number(ordinal)
    invalid = INVALID in (run, receipt) or (ordinal is not None and order is None)
    known = usable(run)
    return Execution(None if known is None or order is None else (known, order), usable(receipt)), invalid


def _scope(raw: Mapping[str, Any]) -> tuple[Optional[str], tuple[str, ...]]:
    """A Mechanical Verification receipt is local whatever it was collected for."""
    stated = read_scope(raw.get("scope"))
    if isinstance(raw.get("receipt"), Mapping):
        return "handoff", () if stated in (None, "handoff") else ("local_evidence_only",)
    return stated, ()


def _raw_jobs(raw: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    listed, receipt = raw.get("jobs"), raw.get("receipt")
    own = [job for job in listed if isinstance(job, Mapping)] if isinstance(listed, list) else []
    return own + (receipt_jobs(receipt) if isinstance(receipt, Mapping) else [])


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


def _with_job_facts(raw: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """``(raw, mixed)``: the facts its own jobs state (as forge job records do) filled in; jobs that state another
    run, head or context than the attempt's are ``mixed`` evidence."""
    out, mixed = dict(raw), False
    for key in _JOB_FACTS:
        stated, clash = _one([raw.get(key), *(job.get(key) for job in _raw_jobs(raw))])
        mixed = mixed or clash
        if stated is not None:
            out[key] = stated
    return out, mixed


def _own_reasons(number: Optional[int], scope: Optional[str], execution: Execution, invalid: bool,
                 mixed: bool) -> list[str]:
    checks = ((number is None, "attempt_unresolved"), (scope is None, "unresolved_scope"),
              (execution.run is None and execution.receipt is None, "execution_unidentified"),
              (invalid, "execution_invalid"), (mixed, "mixed_executions"))
    return [reason for bad, reason in checks if bad]


def read_attempt(source: Mapping[str, Any], side: Mapping[str, Any], subject: Mapping[str, str]) -> Attempt:
    raw, mixed = _with_job_facts(source)
    number, (scope, notes) = _attempt_number(raw.get("attempt")), _scope(raw)
    jobs = _merge_jobs([read_job(job, identifier(raw.get("workflow"))) for job in _raw_jobs(raw)])
    own, (foreign, subject_reasons) = _own_context(raw, side), _subject(raw, subject)
    execution, invalid = _execution(raw, number)
    binding = dimension_differences(own, side, [(name, scope) for name in DIMENSIONS], "mismatch")
    history = "head_sha_mismatch" in binding
    if history:  # an earlier head is history with its own base: spend, never credit
        binding = ["earlier_head", *(r for r in binding if r not in ("head_sha_mismatch", "base_sha_mismatch"))]
    span, bad = interval(raw)
    cancel, runner, partial = raw.get("cancel_reason"), identifier(raw.get("runner_id")), _partial(raw)
    flags = ((bad, "invalid_measurement"), (partial, "job_unreadable"), (runner == INVALID, "allocation_unresolved"))
    return Attempt(
        canonical(order_free(raw)), execution, number, scope, frozenset([scope] if scope else []), text_or_none(raw.get("trigger")),
        _stated_result(raw), cancel if cancel in CANCEL_REASONS else None, jobs, usable(runner), span,
        instant(raw, "triggered_ms", "created_at"), _completed(raw),
        tuple(dict.fromkeys([*_own_reasons(number, scope, execution, invalid, mixed), *subject_reasons, *binding])),
        history, not foreign and dimension(own, "head_sha", scope) is not None, partial,
        (*notes, *(note for found, note in flags if found)))


def _completed(raw: Mapping[str, Any]) -> Instant:
    explicit = instant(raw, "completed_ms", "completed_at")
    return explicit if explicit.ms is not None or explicit.bad else instant(raw, "end_ms", "completed_at")


def _one(values: Iterable[Optional[T]]) -> tuple[Optional[T], bool]:
    """``(the only known value, conflict)`` of a repeated field."""
    known = {canonical(v): v for v in values if v is not None}
    return (next(iter(known.values())), False) if len(known) == 1 else (None, len(known) > 1)


def _same_instant(points: Sequence[Instant]) -> Instant:
    value, clash = _one(p if p.ms is not None else None for p in points)
    return Instant(None, False, True) if clash or any(p.bad for p in points) else value or Instant(None)


def _case_items(job: Job) -> Optional[list[Any]]:
    return None if job.cases is None else sorted([*key, *outcomes] for key, outcomes in job.cases.items())


def _same_job(group: Sequence[Job]) -> Job:
    """One job from repeated records: a blank is filled in, a contradiction proves nothing about the result or cost."""
    if len(group) == 1:
        return group[0]
    cases, case_clash = _one(_case_items(j) for j in group)
    status, reason = _merged_result([(j.status, j.reason) for j in group], group[0].reason,
                                    case_clash or len({j.identity for j in group}) > 1)
    span, span_clash = _one(j.span for j in group)
    parent, parent_clash = _one(j.parent for j in group)
    runner, runner_clash = _one(j.runner for j in group)
    batch, batch_clash = _one(j.batch for j in group)
    waits = {key: _one(j.waits.get(key) for j in group) for key in sorted({k for j in group for k in j.waits})}
    disputed = batch_clash or any(clash for _, clash in waits.values())
    return dataclasses.replace(
        group[0], status=status, reason=reason, span=span, end=_same_instant([j.end for j in group]),
        bad_time=span_clash or any(j.bad_time for j in group),
        allocated=not (parent_clash or runner_clash) and all(j.allocated for j in group),
        cases=None if cases is None else next(j.cases for j in group if j.cases is not None),
        case_reason=None if cases is not None else "conflicting_evidence" if case_clash else group[0].case_reason,
        quarantined=frozenset().union(*(j.quarantined for j in group)),
        waits={key: value for key, (value, _) in waits.items() if value is not None}, batch=batch, parent=parent,
        runner=runner, notes=tuple(sorted({n for j in group for n in j.notes}
                                          | ({"conflicting_detail"} if disputed else set()))))


def _job_order(job: Job) -> str:
    """A total order over every field, so records that tie on identity never fall back to input order."""
    return canonical([job.identity, job.uid, job.span, job.status, job.reason, job.case_reason, job.end, job.runner,
                      job.parent, job.batch, job.waits, _case_items(job), sorted(job.quarantined), job.notes,
                      job.allocated, job.bad_time])


def _merge_jobs(jobs: Sequence[Job]) -> tuple[Job, ...]:
    groups: dict[str, list[Job]] = {}
    for job in sorted(jobs, key=_job_order):
        groups.setdefault(canonical(job.uid if job.uid is not None else job.identity), []).append(job)
    return tuple(sorted((_same_job(group) for group in groups.values()), key=_job_order))


def _shared_reasons(group: Sequence[Attempt]) -> tuple[str, ...]:
    """Every contradiction any reference shows, plus what no reference could verify."""
    everywhere = set.intersection(*(set(a.reasons) for a in group))
    return tuple(sorted({r for a in group for r in a.reasons if r in everywhere or not r.endswith("_unverified")}))


def _common_scope(claimed: frozenset[str]) -> Optional[str]:
    """Local work stays local however it is linked; any other disagreement leaves the scope unresolved."""
    return "handoff" if "handoff" in claimed else next(iter(claimed)) if len(claimed) == 1 else None


def _same_attempt(group: Sequence[Attempt]) -> Attempt:
    if len(group) == 1:
        return group[0]
    claimed = frozenset().union(*(a.claimed for a in group))
    scope = _common_scope(claimed)
    trigger, trigger_clash = _one(a.trigger for a in group)
    runner, runner_clash = _one(a.runner for a in group)
    checks = ((trigger_clash, "trigger_conflict"), (scope is None and len(claimed) > 1, "scope_conflict"))
    notes = ((True, "repeated_reference"), (scope is not None and len(claimed) > 1, "scope_conflict"),
             (runner_clash, "allocation_unresolved"))
    return dataclasses.replace(
        group[0], number=min((a.number for a in group if a.number is not None), default=None),
        execution=Execution(next((a.execution.run for a in group if a.execution.run is not None), None),
                            next((a.execution.receipt for a in group if a.execution.receipt is not None), None)),
        scope=scope, claimed=claimed, trigger=trigger,
        stated=_merged_result([a.stated for a in group], next((a.stated[1] for a in group if a.stated[1]), None)),
        cancel_reason=_one(a.cancel_reason for a in group)[0], jobs=_merge_jobs([job for a in group for job in a.jobs]),
        runner=runner, span=_one(a.span for a in group)[0], triggered=_same_instant([a.triggered for a in group]),
        completed=_same_instant([a.completed for a in group]),
        reasons=tuple(sorted({*_shared_reasons(group), *(reason for bad, reason in checks if bad)})),
        history=any(a.history for a in group), attributed=any(a.attributed for a in group),
        partial=any(a.partial for a in group), references=sum(a.references for a in group),
        notes=tuple(sorted({n for a in group for n in a.notes} | {note for found, note in notes if found})))


def attempt_order(attempt: Attempt) -> tuple[int, int, str]:
    scope = SCOPES.index(attempt.scope) if attempt.scope is not None else len(SCOPES)
    return attempt.number or 0, scope, attempt.order


def _links(attempts: Iterable[Attempt]) -> frozenset[tuple[str, str]]:
    """The source identities ``attempts`` name: a receipt or a provider job id, whatever the wrapper says."""
    found = {("job", uid) for a in attempts for uid in a.uids}
    return frozenset(found | {("receipt", a.execution.receipt) for a in attempts if a.execution.receipt is not None})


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


def coalesce(attempts: Iterable[Attempt]) -> tuple[Attempt, ...]:
    """One attempt per physical execution, however many wrappers reference it, in a stable order. A record without a
    run joins the one run it shares a receipt or job with; one that spans several runs proves nothing."""
    ordered = sorted(attempts, key=lambda a: a.order)
    runs: dict[tuple[str, int], list[Attempt]] = {}
    for attempt in ordered:
        if attempt.execution.run is not None:
            runs.setdefault(attempt.execution.run, []).append(attempt)
    links, spanning = {run: _links(group) for run, group in runs.items()}, []
    for cluster in _clusters(a for a in ordered if a.execution.run is None):
        homes = [run for run, known in links.items() if known & _links(cluster)]
        if len(homes) == 1:
            runs[homes[0]] += cluster
        else:
            spanning.append(_flagged(_same_attempt(cluster), *(["mixed_executions"] if homes else [])))
    return _reconciled([*(_same_attempt(sorted(group, key=lambda a: a.order)) for group in runs.values()), *spanning])


def _flagged(attempt: Attempt, *reasons: str) -> Attempt:
    return dataclasses.replace(attempt, reasons=tuple(sorted({*attempt.reasons, *reasons}))) if reasons else attempt


def job_facts(job: Job) -> str:
    return canonical([job.identity[1:], job.span, job.status])


def _reused_jobs(attempts: Sequence[Attempt]) -> frozenset[str]:
    """Job ids several distinct executions claim, unless one run lists again, unchanged, what it already ran."""
    seen: dict[str, set[str]] = {}
    for attempt in attempts:
        run = attempt.execution.run[0] if attempt.execution.run is not None else attempt.order
        for job in attempt.jobs:
            if job.uid is not None:
                seen.setdefault(job.uid, set()).add(canonical([run, job_facts(job)]))
    return frozenset(uid for uid, facts in seen.items() if len(facts) > 1)


def disordered(attempts: Iterable[Attempt]) -> bool:
    """Do the attempt numbers of one scope contradict a run's own attempt order, or the time they started?"""
    mine = [a for a in attempts if a.number is not None]
    lines: dict[str, list[tuple[float, float]]] = {}
    for a in mine:
        number = float(a.number or 0)
        if a.execution.run is not None:
            lines.setdefault(canonical(["run", a.execution.run[0]]), []).append((number, a.execution.run[1]))
        ends = [a.completed, *(job.end for job in a.jobs)]
        point = a.triggered if a.triggered.ms is not None else max((e for e in ends if e.ms is not None), default=a.completed)
        kind = "start" if point is a.triggered else "end"
        if point.ms is not None:
            lines.setdefault(canonical([kind, point.utc]), []).append((number, point.ms))
    return any(b[1] < a[1] or (b[0] == a[0] and key.startswith('["run"'))
               for key, line in lines.items() for a, b in zip(sorted(line), sorted(line)[1:], strict=False))


def _run_conflicts(peers: Sequence[Attempt]) -> list[str]:
    """What the separate attempts of one run disagree on, although a run has one scope and one trigger."""
    checks = ((frozenset().union(*(a.claimed for a in peers)), "scope_conflict"),
              ({a.trigger for a in peers} - {None}, "trigger_conflict"))
    return [reason for found, reason in checks if len(peers) > 1 and len(found) > 1]


def _carried(peers: Sequence[Attempt], attempt: Attempt) -> frozenset[str]:
    """The jobs that attempts of the same run before ``attempt`` already ran."""
    run = attempt.execution.run
    return frozenset(job_facts(job) for a in peers if run and a.execution.run and a.execution.run[1] < run[1]
                     for job in a.jobs)


def _reconciled(attempts: Sequence[Attempt]) -> tuple[Attempt, ...]:
    """Distinct executions checked against each other: a contradiction withdraws credit, never picks a winner."""
    sound = [a for a in attempts if not {"mixed_executions", "other_change"} & {*a.reasons}]
    runs: dict[str, list[Attempt]] = {}
    for a in sound:
        if a.execution.run is not None:
            runs.setdefault(a.execution.run[0], []).append(a)
    reused, conflicts = _reused_jobs(sound), {run: _run_conflicts(peers) for run, peers in runs.items()}
    swapped = {scope for scope in SCOPES if disordered(a for a in sound if a.scope == scope and not a.history)}
    out = [a for a in attempts if {"mixed_executions", "other_change"} & {*a.reasons}]
    for a in sound:
        run = a.execution.run[0] if a.execution.run is not None else ""
        checks = ((reused & a.uids, "shared_job"), (a.scope in swapped and not a.history, "order_conflict"))
        out.append(dataclasses.replace(_flagged(a, *conflicts.get(run, []), *(why for bad, why in checks if bad)),
                                       carried=_carried(runs.get(run, []), a)))
    return tuple(sorted(out, key=attempt_order))


def refuse_shared(attempts: Sequence[Attempt], others: Sequence[Attempt]) -> tuple[Attempt, ...]:
    """An execution both sides claim, whole or by one job, is evidence for neither."""
    runs, uids = {b.execution.run for b in others} - {None}, frozenset().union(*(b.uids for b in others))
    receipts = {(b.execution.run is None, b.execution.receipt) for b in others if b.execution.receipt is not None}

    def shared(a: Attempt) -> bool:
        run, receipt = a.execution
        return run in runs or bool(a.uids & uids) or (True, receipt) in receipts or (
            run is None and (False, receipt) in receipts)
    return tuple(_flagged(a, "shared_execution") if shared(a) else a for a in attempts)


class Finding(NamedTuple):
    """How one obligation stands on one side, with a status and reason per declared case."""

    status: str
    reason: Optional[str]
    attempt: Optional[int] = None
    precision: Optional[str] = None
    rule: Optional[str] = None
    cases: tuple[Result, ...] = ()


def _case_result(outcomes: tuple[str, ...], quarantined: bool) -> Result:
    """One required case: quarantine is a fact beside its outcome, so it never hides a recorded failure."""
    if len(outcomes) > 1:
        return "unknown", "ambiguous_case"
    if quarantined:
        return ("failed", "case_failed_quarantined") if outcomes == ("failed",) else ("quarantined", "quarantined")
    if not outcomes:
        return "unknown", "case_not_reported"
    return outcomes[0], {"passed": None, "unknown": "case_status_unsupported"}.get(outcomes[0], outcomes[0])


def _case_results(ob: Obligation, job: Job) -> tuple[Result, ...]:
    results = job.cases
    if results is None:
        return tuple(("unknown", job.case_reason) for _ in ob.cases)
    return tuple(_case_result(results.get(case.key, ()), case.key in job.quarantined) for case in ob.cases)


def _with_cases(ob: Obligation, job: Job, number: Optional[int]) -> Finding:
    """A case roster is judged case by case: a green parent never discharges it, a red one never clears it."""
    rows = _case_results(ob, job)
    precision = "case" if job.cases is not None else "job"
    if job.status != "passed" and not any(status == "failed" for status, _ in rows):
        return _plain(job, number, precision)._replace(cases=rows)
    for word in ("failed", "unknown", "not_run", "skipped", "quarantined"):
        reason = next((why for status, why in rows if status == word), None)
        if reason is not None:
            return Finding(word, f"case_{word}" if word != "unknown" else reason, number, precision, None, rows)
    return Finding("passed", None, number, precision, None, rows)


def _plain(job: Job, number: Optional[int], precision: Optional[str]) -> Finding:
    if job.status == "cancelled":
        return Finding("unknown", "cancelled", number, precision)
    if job.status == "not_applicable":
        return Finding("unknown", "excluded_without_rule", number, precision)
    return Finding(job.status, job.reason or (None if job.status == "passed" else job.status), number, precision)


def observed(ob: Obligation, attempt: Attempt) -> Optional[Finding]:
    """What ``attempt`` shows for ``ob``, credit aside: exactly one job of the same whole identity, else nothing or an
    ambiguity. Without a recorded trigger a pass cannot be told from another event's."""
    jobs = [job for job in attempt.jobs if matches(ob.identity, job.identity)]
    if not jobs or (ob.trigger and attempt.trigger and ob.trigger != attempt.trigger):
        return None
    if len(jobs) > 1:
        return Finding("unknown", "ambiguous_evidence", attempt.number)
    found = _with_cases(ob, jobs[0], attempt.number) if ob.cases else _plain(jobs[0], attempt.number, ob.level)
    if found.status == "passed" and ob.trigger and not attempt.trigger:
        return Finding("unknown", "trigger_unverified", attempt.number, found.precision)
    return found


def _judge(ob: Obligation, attempt: Attempt) -> Optional[Finding]:
    found = observed(ob, attempt)
    if found is None or attempt.credited and attempt.scope == ob.scope:
        return found
    # A result that is not bound to this head and context earns nothing, but its failure still raises a doubt.
    return Finding("unknown", "unbound_failure", attempt.number) if found.status == "failed" else None


def matches(owed: Identity, ran: Identity) -> bool:
    """Job, shard and target must be equal, absent included: a part never proves the whole. A workflow is compared
    when the policy names one."""
    return owed[1:] == ran[1:] and (owed[0] is None or owed[0] == ran[0])


def _governing(found: Sequence[Finding]) -> Finding:
    """The latest completed observation; distinct executions of the same attempt number must agree."""
    done = [f for f in found if f.reason not in _INCOMPLETE] or list(found)
    latest = max(f.attempt or 0 for f in done)
    last = [f for f in done if (f.attempt or 0) == latest]
    if len({(f.status, f.cases) for f in last}) > 1:
        return Finding("unknown", "conflicting_evidence", latest or None)
    return last[0]


def judge(ob: Obligation, attempts: Iterable[Attempt], rule: Optional[str] = None) -> Finding:
    """The standing of ``ob`` over ``attempts`` of its own scope; ``rule`` is its verified prior exclusion, if any."""
    if ob.problem is not None:
        return Finding("unknown", ob.problem)
    candidates = [a for a in attempts if ob.scope in a.claimed and a.attributed and not a.history]
    found = [f for f in (_judge(ob, a) for a in candidates) if f is not None]
    result = _governing(found) if found else Finding("unknown", "no_evidence")
    reported = any(status != "unknown" for status, _ in result.cases)  # a job that reported its cases did run
    if rule is not None and result.reason in _EXCLUDABLE and not reported:
        return Finding("not_applicable", None, result.attempt, None, rule)
    return result if result.cases or not ob.cases else result._replace(
        cases=tuple((result.status, result.reason) for _ in ob.cases))
