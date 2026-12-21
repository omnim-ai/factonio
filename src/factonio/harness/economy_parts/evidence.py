"""Attributable evidence: binds each attempt to its own recorded context, coalesces repeated references to one physical
execution and judges every obligation from the governing completed observation, never from the best attempt.
"""

from __future__ import annotations

import dataclasses
from typing import Any, Iterable, Mapping, NamedTuple, Optional, Sequence

from ...foundation.validators import full_sha_or_none
from .records import (
    CANCEL_REASONS, INPUT_KEYS, SCOPES, CaseResults, Identity, Instant, Interval, Job, Obligation, canonical, instant,
    interval, order_free, read_job, read_scope, receipt_jobs, status_of, text_or_none,
)

DIMENSIONS: tuple[str, ...] = ("head_sha", "base_sha", "policy_version", "runner_profile", *INPUT_KEYS)
_PLACEHOLDERS = frozenset({"unknown", "none", "null", "n/a", "tbd"})
# Observations that never completed: an earlier completed one still governs.
_INCOMPLETE = frozenset({"cancelled", "not_run", "result_not_reported"})
# What a prior exclusion may explain; a completed or contradictory result always outranks it.
_EXCLUDABLE = frozenset({"no_evidence", "skipped", "not_run", "excluded_without_rule"})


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


class Execution(NamedTuple):
    """What identifies one physical execution, independent of how often or by whom it is referenced."""

    run: Optional[tuple[str, Optional[int]]]  # run id and attempt number
    receipt: Optional[str]
    jobs: Optional[str]


@dataclasses.dataclass(frozen=True)
class Attempt:
    order: str
    execution: Execution
    number: Optional[int]
    scope: Optional[str]
    trigger: Optional[str]
    status: str
    status_reason: Optional[str]
    cancel_reason: Optional[str]
    jobs: tuple[Job, ...]
    runner: Optional[str]
    span: Optional[Interval]
    triggered: Instant
    completed: Instant
    reasons: tuple[str, ...]
    history: bool
    attributed: bool
    notes: tuple[str, ...] = ()
    references: int = 1

    @property
    def credited(self) -> bool:
        return not self.reasons


def _own_context(raw: Mapping[str, Any], side: Mapping[str, Any]) -> dict[str, Any]:
    """The attempt's recorded context: its own fields, then the side's only where it says ``context: "side"``."""
    keys = ("head_sha", "base_sha", "policy_version", "runner_profile", "inputs")
    own = {key: raw[key] for key in keys if key in raw}
    receipt = raw.get("receipt")
    if isinstance(receipt, Mapping) and receipt.get("head_sha") is not None:
        same = own.setdefault("head_sha", receipt["head_sha"]) == receipt["head_sha"]
        own["head_sha"] = receipt["head_sha"] if same else None
    return {**({key: side.get(key) for key in keys} if raw.get("context") == "side" else {}), **own}


def _binding(own: Mapping[str, Any], side: Mapping[str, Any], scope: Optional[str]) -> list[str]:
    reasons = []
    for name in DIMENSIONS:
        want, got = dimension(side, name, scope), dimension(own, name, scope)
        if want is None or got is None:
            reasons.append(f"{name}_unverified")
        elif want != got:
            reasons.append(f"{name}_mismatch")
    return reasons


def _foreign(raw: Mapping[str, Any], subject: Mapping[str, str]) -> bool:
    return any(raw.get(key) is not None and str(raw[key]) != subject[key] for key in subject)


def _execution(raw: Mapping[str, Any], number: Optional[int], jobs: Sequence[Job]) -> Execution:
    run = raw.get("run_id")
    run_text = str(run) if type(run) is int else text_or_none(run)
    keyed = [(job.uid, job.identity, job.span) for job in jobs]
    whole = bool(keyed) and all(uid is not None and span is not None for uid, _, span in keyed)
    return Execution(None if run_text is None else (run_text, _attempt_number(raw.get("run_attempt", number))),
                     text_or_none(raw.get("receipt_id")), canonical(sorted(map(canonical, keyed))) if whole else None)


def _derived_status(raw: Mapping[str, Any], jobs: Sequence[Job]) -> tuple[str, Optional[str]]:
    status, reason = status_of(raw)
    if reason == "conflicting_evidence" or status != "unknown":
        return status, reason
    found = {job.status for job in jobs} - {"skipped", "not_applicable"}
    for word in ("failed", "cancelled", "unknown", "not_run", "quarantined"):
        if word in found:
            return word, None
    return ("passed", None) if found else ("unknown", "result_not_reported")


def _attempt_number(value: Any) -> Optional[int]:
    return value if type(value) is int and 0 < value < 10**9 else None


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


def _with_job_facts(raw: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """``(raw, mixed)``: the run and head its own jobs state (as forge job records do) filled in; jobs of another run
    or head than the attempt's are ``mixed`` evidence."""
    out, mixed = dict(raw), False
    for key in ("head_sha", "run_id", "run_attempt"):
        stated, clash = _one([raw.get(key), *(job.get(key) for job in _raw_jobs(raw))])
        mixed = mixed or clash
        if stated is not None:
            out[key] = stated
    return out, mixed


def _own_reasons(number: Optional[int], scope: Optional[str], execution: Execution, foreign: bool,
                 mixed: bool) -> list[str]:
    checks = ((number is None, "attempt_unresolved"), (scope is None, "unresolved_scope"),
              (execution.run is None and execution.receipt is None, "execution_unidentified"),
              (foreign, "other_change"), (mixed, "mixed_executions"))
    return [reason for bad, reason in checks if bad]


def read_attempt(source: Mapping[str, Any], side: Mapping[str, Any], subject: Mapping[str, str]) -> Attempt:
    raw, mixed = _with_job_facts(source)
    number, (scope, notes) = _attempt_number(raw.get("attempt")), _scope(raw)
    jobs = _merge_jobs([read_job(job, text_or_none(raw.get("workflow"))) for job in _raw_jobs(raw)])
    own, foreign = _own_context(raw, side), _foreign(raw, subject)
    execution = _execution(raw, number, jobs)
    binding = _binding(own, side, scope)
    history = "head_sha_mismatch" in binding
    if history:  # an earlier head is history with its own base: spend, never credit
        binding = ["earlier_head", *(r for r in binding if r not in ("head_sha_mismatch", "base_sha_mismatch"))]
    span, bad = interval(raw)
    status, why = _derived_status(raw, jobs)
    cancel = raw.get("cancel_reason")
    return Attempt(canonical(order_free(raw)), execution, number, scope, text_or_none(raw.get("trigger")), status, why,
                   cancel if cancel in CANCEL_REASONS else None, jobs, text_or_none(raw.get("runner_id")), span,
                   instant(raw, "triggered_ms", "created_at"), _completed(raw), tuple(
                       [*_own_reasons(number, scope, execution, foreign, mixed), *binding]), history,
                   not foreign and dimension(own, "head_sha", scope) is not None,
                   (*notes, *(("invalid_measurement",) if bad else ())))


def _completed(raw: Mapping[str, Any]) -> Instant:
    explicit = instant(raw, "completed_ms", "completed_at")
    return explicit if explicit.ms is not None or explicit.bad else instant(raw, "end_ms", "completed_at")


def _one(values: Iterable[Any]) -> tuple[Any, bool]:
    """``(the only known value, conflict)`` of a repeated field."""
    known = {canonical(v): v for v in values if v is not None}
    return (next(iter(known.values())), False) if len(known) == 1 else (None, len(known) > 1)


def _same_job(group: Sequence[Job]) -> Job:
    """One job from repeated records: a blank is filled in, a contradiction proves nothing about the result or cost."""
    if len(group) == 1:
        return group[0]
    first = group[0]
    status, clash = _one(None if j.status == "unknown" else j.status for j in group)
    cases, case_clash = _one(None if j.cases is None else sorted(map(list, j.cases.items())) for j in group)
    span, span_clash = _one(j.span for j in group)
    conflict = (clash or case_clash or len({j.identity for j in group}) > 1
                or any(j.reason == "conflicting_evidence" for j in group))
    reason = "conflicting_evidence" if conflict else None if status else first.reason
    return dataclasses.replace(
        first, status="unknown" if conflict or status is None else status, reason=reason, span=span,
        bad_time=span_clash or any(j.bad_time for j in group),
        cases=None if cases is None else next(j.cases for j in group if j.cases is not None),
        case_reason=None if cases is not None else "conflicting_evidence" if case_clash else first.case_reason,
        waits={k: v for j in reversed(group) for k, v in j.waits.items()},
        parent=_one(j.parent for j in group)[0], runner=_one(j.runner for j in group)[0])


def _job_order(job: Job) -> str:
    return canonical([job.identity, job.uid, job.span, job.status])


def _merge_jobs(jobs: Sequence[Job]) -> tuple[Job, ...]:
    groups: dict[str, list[Job]] = {}
    for job in sorted(jobs, key=_job_order):
        groups.setdefault(canonical(job.uid if job.uid is not None else job.identity), []).append(job)
    return tuple(sorted((_same_job(group) for group in groups.values()), key=_job_order))


def _same_execution(a: Execution, b: Execution) -> bool:
    if a.run is not None and b.run is not None:
        return a.run == b.run
    return any(x is not None and x == y for x, y in ((a.receipt, b.receipt), (a.jobs, b.jobs)))


def _same_instant(points: Sequence[Instant]) -> Instant:
    value, clash = _one(p if p.ms is not None else None for p in points)
    return Instant(None, False, True) if clash or any(p.bad for p in points) else value or Instant(None)


def _shared_reasons(group: Sequence[Attempt]) -> tuple[str, ...]:
    """Every contradiction any reference shows, plus what no reference could verify."""
    everywhere = set.intersection(*(set(a.reasons) for a in group))
    found = {r for a in group for r in a.reasons if r in everywhere or not r.endswith("_unverified")}
    return tuple(sorted(found))


def _same_attempt(group: Sequence[Attempt]) -> Attempt:
    if len(group) == 1:
        return group[0]
    first = group[0]
    status, clash = _one(None if a.status == "unknown" else a.status for a in group)
    scopes = {a.scope for a in group if a.scope is not None}
    notes = {n for a in group for n in a.notes} | {"repeated_reference"}
    return dataclasses.replace(
        first, number=min((a.number for a in group if a.number is not None), default=None),
        execution=Execution(*(next((e for e in values if e is not None), None)
                              for values in zip(*(a.execution for a in group), strict=True))),
        scope=min(scopes, key=SCOPES.index, default=None), trigger=_one(a.trigger for a in group)[0],
        status="unknown" if clash or status is None else status,
        status_reason="conflicting_evidence" if clash else None if status else first.status_reason,
        jobs=_merge_jobs([job for a in group for job in a.jobs]), runner=_one(a.runner for a in group)[0],
        span=_one(a.span for a in group)[0], triggered=_same_instant([a.triggered for a in group]),
        completed=_same_instant([a.completed for a in group]), reasons=_shared_reasons(group),
        history=any(a.history for a in group), attributed=any(a.attributed for a in group),
        references=sum(a.references for a in group),
        notes=tuple(sorted(notes | ({"scope_conflict"} if len(scopes) > 1 else set()))))


def attempt_order(attempt: Attempt) -> tuple[int, int, str]:
    scope = SCOPES.index(attempt.scope) if attempt.scope is not None else len(SCOPES)
    return attempt.number or 0, scope, attempt.order


def coalesce(attempts: Iterable[Attempt]) -> tuple[Attempt, ...]:
    """One attempt per physical execution, however many wrappers reference it, in a stable order."""
    groups: list[list[Attempt]] = []
    for attempt in sorted(attempts, key=lambda a: a.order):
        home = next((g for g in groups if any(_same_execution(a.execution, attempt.execution) for a in g)), None)
        if home is None:
            groups.append([attempt])
        else:
            home.append(attempt)
    return tuple(sorted((_same_attempt(group) for group in groups), key=attempt_order))


def refuse_shared(attempts: Sequence[Attempt], others: Sequence[Attempt]) -> tuple[Attempt, ...]:
    """An execution both sides claim is evidence for neither."""
    return tuple(dataclasses.replace(a, reasons=tuple(sorted({*a.reasons, "shared_execution"})))
                 if any(_same_execution(a.execution, b.execution) for b in others) else a for a in attempts)


class Finding(NamedTuple):
    """How one obligation stands on one side, with a status and reason per declared case."""

    status: str
    reason: Optional[str]
    attempt: Optional[int] = None
    precision: Optional[str] = None
    rule: Optional[str] = None
    cases: tuple[tuple[str, Optional[str]], ...] = ()


def _case_result(outcomes: tuple[str, ...]) -> tuple[str, Optional[str]]:
    if not outcomes:
        return "unknown", "case_not_reported"
    if len(outcomes) > 1:
        return "unknown", "ambiguous_case"
    return outcomes[0], None if outcomes[0] == "passed" else outcomes[0]


def _case_results(ob: Obligation, job: Job) -> tuple[tuple[str, Optional[str]], ...]:
    results: Optional[CaseResults] = job.cases
    if results is None:
        return tuple(("unknown", job.case_reason) for _ in ob.cases)
    return tuple(_case_result(results.get(case.key, ())) for case in ob.cases)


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


def _judge(ob: Obligation, attempt: Attempt) -> Optional[Finding]:
    """What ``attempt`` shows for ``ob``: exactly one job of the same whole identity, else nothing or an ambiguity."""
    jobs = [job for job in attempt.jobs if matches(ob.identity, job.identity)]
    if not jobs or (ob.trigger and attempt.trigger and ob.trigger != attempt.trigger):
        return None
    if len(jobs) > 1:
        found = Finding("unknown", "ambiguous_evidence", attempt.number)
    else:
        job = jobs[0]
        found = _with_cases(ob, job, attempt.number) if ob.cases else _plain(job, attempt.number, ob.level)
    if attempt.credited:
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
    candidates = [a for a in attempts if a.scope == ob.scope and a.attributed and not a.history]
    found = [f for f in (_judge(ob, a) for a in candidates) if f is not None]
    result = _governing(found) if found else Finding("unknown", "no_evidence")
    if rule is not None and (result.reason in _EXCLUDABLE or result.status in _EXCLUDABLE):
        return Finding("not_applicable", None, result.attempt, None, rule)
    return result if result.cases or not ob.cases else result._replace(
        cases=tuple((result.status, result.reason) for _ in ob.cases))
