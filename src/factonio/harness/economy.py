"""Verification economics (Pure Core, zero I/O): did this Change get cheaper for the same protection?

`evaluate_economy` replays one frozen v1 input into one advisory report: what the prior inventory owed, what
attributable evidence shows, what it cost, and why a comparison is or is not valid. It is report-only: nothing reads
it to pass, fail, select, retry, approve or land anything. The same input always gives the same report. Imported data
is evidence as supplied, not an attestation that it is complete.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable, Mapping, NamedTuple, Optional, Sequence

from ..foundation.validators import full_sha_or_none
from .economy_parts.accounting import (
    METRICS, UNAVAILABLE, VIEWS, Cost, compare, job_label, limit_row, measure, public_contributors, public_receipt,
    public_waits, representative, window,
)
from .economy_parts.evidence import Attempt, Finding, coalesce, dimension, judge, read_attempt, refuse_shared
from .economy_parts.records import (
    INPUT_KEYS, LEVELS, SCHEMA_VERSION, SCOPES, SIDES, WITHHELD, EconomyInputError as EconomyInputError, Obligation,
    canonical, order_free, public_name, public_shard, read_obligations, require, shown_ms, text_or_none, usable_rows,
)

_REPOSITORY_RE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){1,8}")
_COVERED = frozenset({"complete", "none"})
_SETTLED = frozenset({"passed", "not_applicable"})
_WORST = ("failed", "cancelled", "unknown", "not_run", "quarantined", "skipped", "not_applicable", "passed")

# Generated explanations of every reason code; a code without one reads as its own words.
_TEXT = {
    "no_evidence": "no attributable result was supplied for this scope",
    "case_not_reported": "the report does not list this required case; whether it ran is unknown",
    "case_evidence_missing": "no case report was supplied, so a passing parent proves no case",
    "case_evidence_invalid": "the case report could not be read",
    "ambiguous_case": "the report lists this case more than once",
    "case_failed": "a required case failed",
    "case_skipped": "a required case was skipped",
    "case_quarantined": "a required case is quarantined",
    "conflicting_evidence": "records of the same work disagree",
    "ambiguous_evidence": "more than one job answers this check",
    "unbound_failure": "a failure was reported that is not bound to this head and context",
    "excluded_without_rule": "it was reported as not applicable without a verified prior rule",
    "exclusion_unverified": "an exclusion rule does not match the policy version, comparison base or recorded facts",
    "result_not_reported": "a record exists without a usable result",
    "unresolved_scope": "its scope is not resolved",
    "unresolved_identity": "it names no job, target or command",
    "unresolved_precision": "its precision and case roster do not agree",
    "required_unknown": "whether it is required is not known, so it is treated as owed",
    "condition_unresolved": "its trigger condition is not resolved; that is not an exemption",
    "command_precision": "only a command result is shown; no individual case was observed",
    "inventory_incomplete": "the prior inventory is incomplete or has unusable entries",
    "inventory_changed": "the head inventory differs from the prior one, which stays owed",
    "policy_fingerprint_changed": "the policy does not match its recorded fingerprint",
    "invalid_limit": "an advisory limit is not usable",
    "coverage_unstated": "whether local or CI work is missing from this evidence is not stated",
    "attempts_missing": "its attempt numbers have a hole, so earlier work is missing from this evidence",
    "attempt_unreadable": "an attempt record is not usable",
    "unattributed_failure": "the attempt failed although no listed job did",
    "earlier_head": "it tested an earlier head: history only",
    "other_change": "it belongs to another Repository or Change and is ignored",
    "shared_execution": "both sides claim this execution, so it is evidence for neither",
    "repeated_reference": "several records reference this one execution; it counts once",
    "scope_conflict": "its records claim different scopes; only the narrowest is credited",
    "local_evidence_only": "a local receipt stays local whatever it was collected for",
    "invalid_measurement": "a supplied time is not usable",
    "baseline_missing": "no baseline was supplied",
    "baseline_not_base": "the baseline did not test the proposal's effective base",
    "baseline_protection_failed": "the baseline did not pass its owed checks",
    "baseline_protection_insufficient_evidence": "the baseline lacks evidence for its owed checks",
    "protection_failed": "an owed check failed",
    "protection_insufficient_evidence": "owed protection is not shown",
    "delivery_context_mixed": "some delivery work ran in a different or unverified context",
    "no_complete_run": "no single clean run covers the whole owed plan",
    "runner_time_unknown": "runner time is not fully measured",
    "feedback_unknown": "the trigger or the final result has no usable time",
    "mixed_timelines": "its times are not on one timeline",
    "work_unobserved": "some of its work is known to be missing from this evidence",
}


class _Side(NamedTuple):
    raw: Mapping[str, Any]
    attempts: tuple[Attempt, ...]
    unreadable: int
    findings: Mapping[str, Finding]


class _Policy(NamedTuple):
    version: Optional[str]
    fingerprint: str
    obligations: Sequence[Obligation]
    rules: Sequence[Any]
    limits: Sequence[Any]
    changes: Sequence[dict[str, Any]]
    problems: Sequence[str]


def _message(code: str) -> str:
    side, _, rest = code.partition("_")
    if code not in _TEXT and side in SIDES and rest in _TEXT:
        return f"{side}: {_TEXT[rest]}"
    if code not in _TEXT and code.endswith("_unverified"):
        return f"{code.removesuffix('_unverified').replace('_', ' ')} is not recorded, so it cannot be matched"
    return _TEXT.get(code, code.replace("_", " "))


def _gap(code: str, side: Optional[str] = None, **where: Any) -> dict[str, Any]:
    subject = next((str(where[key]) for key in ("case", "obligation", "attempt") if where.get(key) is not None), None)
    prefix = " ".join(part for part in (side, "attempt" if "attempt" in where else None, subject) if part)
    return {"code": code, "side": side, "obligation": None, "case": None, "attempt": None, **where,
            "message": f"{prefix}: {_message(code)}." if prefix else f"{_message(code)}."}


def _list(raw: Mapping[str, Any], key: str, what: str) -> list[Any]:
    value = raw.get(key)
    require(isinstance(value, list), f"{what} must be a list")
    return list(value or [])


def _mapping(value: Any, what: str) -> Mapping[str, Any]:
    require(isinstance(value, Mapping), f"{what} must be an object")
    return value


def _check_side(raw: Any, name: str) -> Mapping[str, Any]:
    side = _mapping(raw, name)
    for key in ("head_sha", "base_sha"):
        require(side.get(key) is None or full_sha_or_none(side[key]) is not None,
                f"{name}.{key} must be a full commit SHA or null")
    _list(side, "attempts", f"{name}.attempts")
    return side


def _envelope(document: Any) -> tuple[Mapping[str, Any], dict[str, str], dict[str, Mapping[str, Any]]]:
    """``(document, subject, sides)`` of a supported v1 envelope, else `EconomyInputError`."""
    doc = _mapping(document, "the input")
    version = doc.get("schema_version")
    require(type(version) is int and version == SCHEMA_VERSION, f"schema_version must be {SCHEMA_VERSION}")
    repository, change = doc.get("repository"), doc.get("change")
    require(isinstance(repository, str) and _REPOSITORY_RE.fullmatch(repository) is not None,
            "repository must be owner/name")
    require(type(change) is int and change > 0 or text_or_none(change) is not None,
            "change must be a positive number or a non-empty string")
    for key in ("workstream", "unit"):
        require(doc.get(key) is None or text_or_none(doc[key]) is not None, f"{key} must be a non-empty string")
    policy = _mapping(doc.get("policy"), "policy")
    for key in ("obligations", "rules"):
        _list(policy, key, f"policy.{key}")
    require(policy.get("limits") is None or isinstance(policy["limits"], list), "policy.limits must be a list")
    sides = {"proposed": _check_side(doc.get("proposed"), "proposed")}
    if doc.get("baseline") is not None:
        sides["baseline"] = _check_side(doc["baseline"], "baseline")
    return doc, {"repository": str(repository), "change": str(change)}, sides


def _inventory_change(prior: Obligation, head: Optional[Obligation]) -> str:
    if head is None:
        return "removed"
    weaker = (head.level is None or prior.level is not None and LEVELS.index(head.level) < LEVELS.index(prior.level)
              or not {c.key for c in prior.cases} <= {c.key for c in head.cases})
    if weaker:
        return "precision_reduced"
    return "requirement_reduced" if prior.owed and not head.owed else "changed"


def _changes(prior: Mapping[str, Any], head: Mapping[str, Any], known: Sequence[Obligation]) -> list[dict[str, Any]]:
    """Every difference between the prior inventory and the one the head declares."""
    after = {ob.raw_id: ob for ob in read_obligations(head, {})}
    rows = []
    for ob in known:
        if ob.change is not None:
            rows.append({"obligation": ob.label, "change": ob.change})
        elif canonical(order_free(prior[ob.raw_id])) != canonical(order_free(head.get(ob.raw_id))):
            rows.append({"obligation": ob.label, "change": _inventory_change(ob, after.get(ob.raw_id))})
    return rows


def _read_policy(raw: Mapping[str, Any], proposed: Mapping[str, Any]) -> _Policy:
    listed = raw["obligations"]
    prior = usable_rows(listed)
    declared = proposed.get("inventory")
    require(declared is None or isinstance(declared, list), "proposed.inventory must be a list")
    head = prior if declared is None else usable_rows(declared)
    obligations = read_obligations(prior, head)
    frozen = order_free({key: raw.get(key) for key in ("version", "obligations", "rules")})
    fingerprint = hashlib.sha256(canonical(frozen).encode("utf-8")).hexdigest()
    version = text_or_none(raw.get("version"))
    changes = _changes(prior, head, obligations)
    checks = ((version is None, "policy_version_unverified"),
              (raw.get("complete") is False or len(prior) != len(listed), "inventory_incomplete"),
              (raw.get("fingerprint") not in (None, fingerprint), "policy_fingerprint_changed"))
    return _Policy(version, fingerprint, obligations, raw["rules"], raw.get("limits") or [], changes,
                   [code for bad, code in checks if bad])


def _rule_holds(rule: Mapping[str, Any], policy: _Policy, base: Optional[str], facts: Any) -> Optional[bool]:
    """Does this exclusion apply? ``None`` when it cannot be shown to be a prior rule on recorded facts."""
    when = rule.get("when")
    prior = (policy.version is not None and rule.get("version") == policy.version and base is not None
             and full_sha_or_none(rule.get("base_sha")) == base and text_or_none(rule.get("id")) is not None)
    if not prior or not isinstance(when, Mapping) or not when or not isinstance(facts, Mapping):
        return None
    if any(facts.get(key) is None for key in when):
        return None
    return all(canonical(facts[key]) == canonical(value) for key, value in when.items())


def _exclusions(policy: _Policy, side: Mapping[str, Any],
                base: Optional[str]) -> tuple[dict[str, str], frozenset[str]]:
    """``(verified rule reference by obligation id, obligation ids with an unverifiable rule)`` on one side."""
    held: dict[str, str] = {}
    unverified = set()
    for rule in sorted((r for r in policy.rules if isinstance(r, Mapping)), key=canonical):
        target = rule.get("obligation")
        if not isinstance(target, str):
            continue
        holds = _rule_holds(rule, policy, base, side.get("facts"))
        if holds is None:
            unverified.add(target)
        elif holds:
            held.setdefault(target, public_name(rule["id"]) or WITHHELD)
    return held, frozenset(unverified - held.keys())


def _ambiguous(obligations: Sequence[Obligation]) -> frozenset[str]:
    """Obligations another one repeats exactly: one execution cannot discharge two of them."""
    seen: dict[str, list[str]] = {}
    for ob in obligations:
        seen.setdefault(canonical([ob.scope, ob.trigger, ob.identity, [c.key for c in ob.cases]]), []).append(ob.raw_id)
    return frozenset(raw_id for ids in seen.values() if len(ids) > 1 for raw_id in ids)


def _judge_side(policy: _Policy, side: Mapping[str, Any], attempts: Sequence[Attempt],
                base: Optional[str]) -> dict[str, Finding]:
    held, unverified = _exclusions(policy, side, base)
    repeated = _ambiguous(policy.obligations)
    version_ok = policy.version is not None and dimension(side, "policy_version", None) == policy.version
    usable = [a for a in attempts if version_ok]
    found = {}
    for ob in policy.obligations:
        finding = judge(ob, usable, held.get(ob.raw_id))
        if ob.raw_id in repeated:
            finding = Finding("unknown", "obligation_repeated")
        elif finding.reason == "no_evidence" and not version_ok:
            finding = finding._replace(reason="policy_version_mismatch")
        elif finding.reason == "no_evidence" and ob.raw_id in unverified:
            finding = finding._replace(reason="exclusion_unverified")
        found[ob.raw_id] = finding
    return found


def _read_sides(raw: Mapping[str, Mapping[str, Any]], subject: Mapping[str, str], policy: _Policy) -> dict[str, _Side]:
    read, unreadable = {}, {}
    for name, side in raw.items():
        rows = [a for a in side["attempts"] if isinstance(a, Mapping)]
        unreadable[name] = len(side["attempts"]) - len(rows)
        read[name] = coalesce(read_attempt(a, side, subject) for a in rows)
    base = dimension(raw["proposed"], "base_sha", None)
    out = {}
    for name, side in raw.items():
        other = read.get(next(s for s in SIDES if s != name), ())
        attempts = refuse_shared(read[name], other)
        out[name] = _Side(side, attempts, unreadable[name], _judge_side(policy, side, attempts, base))
    return out


def _unattributed_failure(attempt: Attempt) -> bool:
    return attempt.credited and attempt.status == "failed" and all(job.status != "failed" for job in attempt.jobs)


def _latest(attempts: Sequence[Attempt]) -> list[Attempt]:
    """The last attempt number of each scope: only an unexplained failure there leaves protection open."""
    current = [a for a in attempts if a.credited and a.status not in ("cancelled", "not_run")]
    last = {a.scope: a.number for a in current}
    return [a for a in current if last[a.scope] == a.number]


def _protection(policy: _Policy, side: _Side, added: bool) -> str:
    """Failed work stays failed; anything owed and not shown is insufficient; an empty plan proves nothing."""
    owed = [side.findings[ob.raw_id].status for ob in policy.obligations if ob.owed and (added or ob.change is None)]
    if "failed" in owed:
        return "failed"
    open_ends = policy.problems or any(map(_unattributed_failure, _latest(side.attempts)))
    if open_ends or "passed" not in owed or not set(owed) <= _SETTLED:
        return "insufficient_evidence"
    return "intact"


def _drift(policy: _Policy, sides: Mapping[str, _Side]) -> list[str]:
    """Why the two sides are not measurements of the same plan, whatever their results."""
    codes = list(policy.problems) + (["inventory_changed"] if policy.changes else [])
    if "baseline" not in sides:
        return ["baseline_missing", *codes]
    before, after = sides["baseline"].raw, sides["proposed"].raw
    tested, base = dimension(before, "head_sha", None), dimension(after, "base_sha", None)
    if tested is None or base is None:
        codes.append("base_sha_unverified")
    elif tested != base:
        codes.append("baseline_not_base")
    findings = sides["proposed"].findings
    due = {ob.scope for ob in policy.obligations if ob.owed and findings[ob.raw_id].status != "not_applicable"}
    scopes = [scope for scope in SCOPES if scope in due]
    pairs = [(name, None) for name in ("policy_version", *INPUT_KEYS)] + [("runner_profile", s) for s in scopes]
    for name, scope in pairs:
        one, two = dimension(before, name, scope), dimension(after, name, scope)
        if one is None or two is None:
            codes.append(f"{name}_unverified")
        elif one != two:
            codes.append(f"{name}_changed")
    return list(dict.fromkeys(codes))


def _names(policy: _Policy) -> dict[str, str]:
    """The public label of each (scope, job, shard, target); several obligations on one job share its row."""
    found: dict[str, list[str]] = {}
    for ob in policy.obligations:
        if ob.problem is None:
            found.setdefault(canonical([ob.scope, ob.identity[1:]]), []).append(ob.label)
    return {key: "+".join(sorted(labels)) for key, labels in found.items()}


def _recurring(policy: _Policy, side: _Side, names: Mapping[str, str]) -> Cost:
    due = [ob for ob in policy.obligations
           if ob.owed and ob.change is None and side.findings[ob.raw_id].status != "not_applicable"]
    chosen = representative(due, side.attempts)
    return UNAVAILABLE if chosen is None else measure(chosen, names, whole=False)


def _local_attempts(side: _Side) -> list[Attempt]:
    return [a for a in side.attempts if "other_change" not in a.reasons]


def _attempts_missing(side: _Side) -> bool:
    """A numbering hole (attempt 2 without 1, per scope or per run) shows work this evidence leaves out."""
    series: dict[str, set[int]] = {}
    for attempt in _local_attempts(side):
        if attempt.number is not None:
            series.setdefault(f"scope:{attempt.scope}", set()).add(attempt.number)
        run = attempt.execution.run
        if run is not None and run[1] is not None:
            series.setdefault(f"run:{run[0]}", set()).add(run[1])
    return any(len(numbers) != max(numbers) for numbers in series.values())


def _delivery(side: _Side, names: Mapping[str, str]) -> Cost:
    """Every distinct observed attempt of this Change, earlier heads and failed or cancelled work included."""
    mine = _local_attempts(side)
    stated = side.raw.get("coverage")
    covered = not isinstance(stated, Mapping) or all(value in _COVERED for value in stated.values())
    whole = covered and not side.unreadable and not _attempts_missing(side) and all(a.attributed for a in mine)
    return measure([a for a in mine if a.attributed], names, whole=True, complete=whole)


def _mixed_delivery(sides: Mapping[str, _Side]) -> list[str]:
    odd = any(reason != "earlier_head" for side in sides.values() for a in _local_attempts(side) for reason in a.reasons)
    return ["delivery_context_mixed"] if odd else []


def _views(policy: _Policy, sides: Mapping[str, _Side], drift: Sequence[str], blockers: Sequence[str],
           names: Mapping[str, str]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    views, contributors = {}, []
    for view in VIEWS:
        costs = dict.fromkeys(SIDES, UNAVAILABLE)
        for name, side in sides.items():
            costs[name] = _recurring(policy, side, names) if view == "recurring" else _delivery(side, names)
        extra = _mixed_delivery(sides) if view == "delivery" else []
        rows = {metric: compare(costs, metric, [*drift, *extra, *blockers]) for metric in METRICS}
        views[view] = {metric: {**row, "reason": _message(row["reason_codes"][0]) if row["reason_codes"] else None}
                       for metric, row in rows.items()}
        contributors += [row for name in SIDES for row in public_contributors(view, name, costs[name])]
    return views, contributors


def _finding_row(ob: Obligation, finding: Optional[Finding]) -> dict[str, Any]:
    if finding is None:
        return {"status": "unknown", "reason": "baseline_missing", "attempt": None, "precision": None, "rule": None}
    return {"status": finding.status, "reason": finding.reason, "attempt": finding.attempt,
            "precision": finding.precision, "rule": finding.rule}


def _case_rows(ob: Obligation, found: Mapping[str, Optional[Finding]]) -> list[dict[str, Any]]:
    rows = []
    for index, case in enumerate(ob.cases):
        row: dict[str, Any] = {"case": case.label}
        for side in SIDES:
            finding = found[side]
            row[side] = finding.cases[index][0] if finding and finding.cases else "unknown"
            if finding and finding.status == "not_applicable":
                row[side] = "not_applicable"
        rows.append(row)
    return rows


def _obligation_row(ob: Obligation, sides: Mapping[str, _Side]) -> dict[str, Any]:
    found = {name: sides[name].findings[ob.raw_id] if name in sides else None for name in SIDES}
    evidence = {name: _finding_row(ob, found[name]) for name in SIDES}
    workflow, job, shard, target = ob.identity
    return {"id": ob.label, "source": ob.source, "trigger": _shown(ob.trigger), "stage": ob.stage, "scope": ob.scope,
            "required": ob.required, "level": ob.level, "workflow": _shown(workflow), "job": _shown(job),
            "shard": public_shard(shard), "target": _shown(target), "change": ob.change,
            **{name: evidence[name]["status"] for name in SIDES}, "evidence": evidence, "cases": _case_rows(ob, found)}


def _shown(value: Optional[str]) -> Optional[str]:
    return None if value is None else public_name(value) or WITHHELD


def _obligation_gaps(ob: Obligation, name: str, finding: Finding) -> Iterable[dict[str, Any]]:
    if finding.status not in _SETTLED:
        yield _gap(finding.reason or finding.status, name, obligation=ob.label)
        for case, (status, reason) in zip(ob.cases, finding.cases, strict=False):
            if status != "passed":
                yield _gap(reason or status, name, obligation=ob.label, case=case.label)
    elif finding.precision == "command":
        yield _gap("command_precision", name, obligation=ob.label)


def _attempt_gaps(name: str, side: _Side) -> Iterable[dict[str, Any]]:
    for attempt in side.attempts:
        notes = [*attempt.reasons, *attempt.notes, *(["unattributed_failure"] if _unattributed_failure(attempt) else []),
                 *(["invalid_measurement"] if any(job.bad_time for job in attempt.jobs) else [])]
        yield from (_gap(code, name, attempt=attempt.number, scope=attempt.scope) for code in notes)
    yield from (_gap("attempt_unreadable", name) for _ in range(min(side.unreadable, 1)))
    if _attempts_missing(side):
        yield _gap("attempts_missing", name)
    if not isinstance(side.raw.get("coverage"), Mapping):
        yield _gap("coverage_unstated", name)


def _gaps(policy: _Policy, sides: Mapping[str, _Side], drift: Sequence[str], bad_limits: int) -> list[dict[str, Any]]:
    rows = [_gap(code) for code in [*drift, *(["invalid_limit"] if bad_limits else [])]]
    for ob in policy.obligations:
        if ob.required is None:
            rows.append(_gap("required_unknown", obligation=ob.label))
        if ob.conditional:
            rows.append(_gap("condition_unresolved", obligation=ob.label))
        for name, side in sides.items():
            rows += _obligation_gaps(ob, name, side.findings[ob.raw_id])
    for name, side in sides.items():
        rows += _attempt_gaps(name, side)
    distinct = {canonical(row): row for row in rows}
    return [distinct[key] for key in sorted(distinct, key=lambda k: (distinct[k]["side"] != "proposed", k))]


def _attempt_rows(name: str, side: _Side, names: Mapping[str, str]) -> list[dict[str, Any]]:
    """Every distinct attempt in order, uncredited ones included with the reason."""
    rows: list[dict[str, Any]] = []
    ended: dict[Optional[str], float] = {}
    for position, attempt in enumerate(side.attempts, 1):
        cost, span = measure([attempt], names, whole=True), window(attempt)
        before = ended.get(attempt.scope)
        delay = None if span is None or before is None or span.start < before else span.start - before
        if span is not None:
            ended[attempt.scope] = span.end
        rows.append({
            "side": name, "attempt": attempt.number, "scope": attempt.scope,
            "receipt": public_receipt(attempt, position), "outcome": attempt.status,
            "cancel_reason": attempt.cancel_reason or ("unstated" if attempt.status == "cancelled" else None),
            "credited": attempt.credited, "history_only": attempt.history, "reasons": list(attempt.reasons),
            "references": attempt.references, "runner_ms": shown_ms(cost.runner), "elapsed_ms": shown_ms(cost.elapsed),
            "retry_delay_ms": shown_ms(delay),
            "jobs": [{"job": job_label(attempt, job, names), "shard": public_shard(job.identity[2]),
                      "outcome": job.status, "child": job.parent is not None,
                      "span_ms": None if job.span is None else shown_ms(job.span.end - job.span.start),
                      **public_waits(job)} for job in attempt.jobs]})
    return rows


def _history(name: str, side: _Side) -> list[dict[str, Any]]:
    """First outcome and reruns per scope: recovery never rewrites them."""
    rows = []
    for scope in SCOPES:
        mine = [a for a in _local_attempts(side) if a.scope == scope and a.number is not None]
        numbers = sorted({a.number for a in mine if a.number is not None})
        if numbers:
            rounds = [min((a.status for a in mine if a.number == n), key=_WORST.index) for n in numbers]
            rows.append({"side": name, "scope": scope, "first_outcome": rounds[0], "final_outcome": rounds[-1],
                         "attempts": len(rounds), "retries": len(rounds) - 1, "failed": rounds.count("failed"),
                         "cancelled": rounds.count("cancelled")})
    return rows


def _open_checks(policy: _Policy, side: _Side, failed: bool) -> list[str]:
    """The public labels of the owed checks (or their cases) that decide the verdict."""
    out = []
    for ob in policy.obligations:
        finding = side.findings[ob.raw_id]
        if not ob.owed or finding.status in _SETTLED or (finding.status == "failed") != failed:
            continue
        cases = [case.label for case, (status, _) in zip(ob.cases, finding.cases, strict=False) if status != "passed"]
        out.append(f"{ob.label} ({', '.join(cases)})" if cases else ob.label)
    return out


def _listed(labels: Sequence[str]) -> str:
    more = f" and {len(labels) - 3} more" if len(labels) > 3 else ""
    return ", ".join(labels[:3]) + more


def _movement(views: Mapping[str, Mapping[str, Any]]) -> str:
    parts = [f"{view} {'runner time' if metric == 'runner_ms' else 'feedback'} {row['delta']:+} ms"
             for view in VIEWS for metric, row in views[view].items() if row["valid"]]
    return "; ".join(parts)


def _story(policy: _Policy, sides: Mapping[str, _Side], protection: str,
           views: Mapping[str, Mapping[str, Any]]) -> tuple[str, str]:
    """``(cause, next action)``: the one thing that decides this report, and what would settle it."""
    side = sides["proposed"]
    if protection == "failed":
        labels = _listed(_open_checks(policy, side, True))
        return f"Owed checks failed: {labels}.", "Fix the failure and supply a new result for the same head and scope."
    if protection != "intact":
        labels = _listed(_open_checks(policy, side, False))
        if labels:
            return (f"Owed protection is not shown for: {labels}. No saving is claimed.",
                    "Supply a passing result for each of these at the owed scope and precision.")
        why = policy.problems[0] if policy.problems else "no_evidence"
        if any(map(_unattributed_failure, _latest(side.attempts))):
            why = "unattributed_failure"
        return (f"Owed protection is not shown: {_message(why)}. No saving is claimed.",
                "Complete the prior inventory and its evidence, then replay.")
    moved = _movement(views)
    blocked = [row["reason"] for view in VIEWS for row in views[view].values() if not row["valid"]]
    if not blocked:
        return f"Owed protection is intact: {moved}.", "Weigh runner time and feedback separately; nothing is gated."
    lead = f"Owed protection is intact: {moved}; other" if moved else "Owed protection is intact, but"
    return (f"{lead} costs are not comparable: {blocked[0]}.",
            "Supply the missing measurement or an equivalent baseline to compare cost.")


def _comparison(subject: Mapping[str, str], doc: Mapping[str, Any], raw: Mapping[str, Mapping[str, Any]],
                policy: _Policy) -> dict[str, Any]:
    proposed, provenance = raw["proposed"], doc.get("provenance")
    kind = provenance.get("kind") if isinstance(provenance, Mapping) else None
    profile = proposed.get("runner_profile")
    profiles = profile if isinstance(profile, Mapping) else dict.fromkeys(SCOPES, profile)
    return {
        "frozen": True, "provenance": kind if kind in ("observed", "synthetic") else "unstated",
        "repository": subject["repository"] if public_name(subject["repository"].replace("/", ".")) else WITHHELD,
        "change": _shown(subject["change"]), "workstream": _shown(doc.get("workstream")), "unit": _shown(doc.get("unit")),
        "head_sha": dimension(proposed, "head_sha", None), "base_sha": dimension(proposed, "base_sha", None),
        "policy_version": _shown(policy.version), "policy_fingerprint": policy.fingerprint,
        "runner_profiles": {scope: _shown(text_or_none(profiles.get(scope))) for scope in SCOPES
                            if any(ob.scope == scope for ob in policy.obligations)},
        "coverage": {name: _coverage(raw[name]) if name in raw else None for name in SIDES},
    }


def _coverage(side: Mapping[str, Any]) -> dict[str, str]:
    stated = side.get("coverage")
    known = stated if isinstance(stated, Mapping) else {}
    return {key: known[key] if known.get(key) in ("complete", "none", "partial") else "unknown" for key in ("local", "ci")}


def evaluate_economy(document: Any) -> dict[str, Any]:
    """The v1 report of one frozen v1 input; `EconomyInputError` when the envelope itself is not usable."""
    doc, subject, raw = _envelope(document)
    policy = _read_policy(doc["policy"], raw["proposed"])
    sides = _read_sides(raw, subject, policy)
    protection = _protection(policy, sides["proposed"], True)
    before = _protection(policy, sides["baseline"], False) if "baseline" in sides else "intact"
    drift, names = _drift(policy, sides), _names(policy)
    base_codes = [] if before == "intact" else [f"baseline_protection_{before}"]
    blockers = base_codes + ([] if protection == "intact" else [f"protection_{protection}"])
    views, contributors = _views(policy, sides, drift, blockers, names)
    usable = {view: not drift and not base_codes and not (view == "delivery" and _mixed_delivery(sides))
              for view in VIEWS}
    limits = [limit_row(row, views, usable) for row in sorted(policy.limits, key=canonical)]
    cause, action = _story(policy, sides, protection, views)
    return {
        "schema_version": SCHEMA_VERSION, "report_only": True, "protection": protection, "cause": cause,
        "next_action": action, "comparison": _comparison(subject, doc, raw, policy), **views,
        "obligations": [_obligation_row(ob, sides) for ob in policy.obligations],
        "inventory_changes": list(policy.changes),
        "attempts": [row for name in SIDES if name in sides for row in _attempt_rows(name, sides[name], names)],
        "history": [row for name in SIDES if name in sides for row in _history(name, sides[name])],
        "contributors": contributors, "limits": [row for row in limits if row is not None],
        "gaps": _gaps(policy, sides, drift, limits.count(None)),
    }
