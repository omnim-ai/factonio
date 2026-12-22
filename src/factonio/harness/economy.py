"""Verification economics (Pure Core, zero I/O): did this Change get cheaper for the same protection?

`evaluate_economy` replays one frozen v1 input into one advisory report: what the prior inventory owed, what
attributable evidence shows, what it cost, and why a comparison is or is not valid. It is report-only: nothing reads
it to pass, fail, select, retry, approve or land anything. The same input always gives the same report. Imported data
is evidence as supplied, not an attestation that it is complete.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Mapping
from typing import Any, Iterable, NamedTuple, Optional, Sequence

from ..foundation.validators import full_sha_or_none
from .economy_parts.accounting import (
    METRICS, UNAVAILABLE, VIEWS, Allocation, Cost, Plan, allocate, attempt_costs, compare, delivery, executed_work, job_label,
    limit_row, observed_scopes, public_contributors, public_receipt, public_waits, recurring, representative, retry_delays,
)
from .economy_parts.evidence import (
    EXECUTION_CONFLICT, SURE, UNPLACED, Attempt, Finding, answers, doubt, excusable, judge, ran_unsaid, reported_by,
)
from .economy_parts.intake import dimension, enclosing, fact_faults, input_faults, side_faults
from .economy_parts.reconcile import disordered, read_side, settle
from .economy_parts.records import (
    CONTRADICTED, INPUT_KEYS, LEVELS, SCHEMA_VERSION, SCOPES, SIDES, WITHHELD, EconomyInputError as EconomyInputError, Job, Names,
    Obligation, Private, canonical, group_obligations_by_job, is_placeholder, label_names, opaque, nested, public_name, public_shard,
    read_obligations, require, require_shallow, shown_ms, shown_name, text_claim, text_or_none, unusable_row, usable, usable_rows,
)

_REPOSITORY_RE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+){1,8}")
_NUMBER_RE = re.compile(r"[0-9]+")
_CHANGE_KEYS = ("branch", "change", "pr_number")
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
    "case_failed_quarantined": "it failed and is also quarantined; the failure stands",
    "case_status_unsupported": "the report gives this case a status that is not understood",
    "case_totals_conflict": "its suite's own totals say more cases failed or did not run than it lists, so no pass in it counts",
    "case_rerun": "the report records an earlier failure of this case beside its last result, so it is no clean pass",
    "quarantine_unreadable": "a quarantine list has unusable entries, so a listed case may read as a pass",
    "superseded_result": "an earlier attempt reported success although this did not pass; that first result stays on record",
    "conflicting_evidence": "records of the same work disagree",
    "ambiguous_evidence": "more than one job answers this check",
    "unbound_failure": "a failure was reported that is not bound to this head and context",
    "case_unbound": "its latest report is not settled, so what that says of this case is not relied on",
    "stage_unverified": "the run does not say which stage it ran for, so it cannot answer for the stage newly asked for",
    "unbound_result": "a result that is no pass was reported, although its place or context is not settled",
    "attempt_unresolved": "it has no usable attempt number",
    "run_unnumbered": "with several attempts on a side, each of them and each job it lists must state a numeric run_id and run_attempt",
    "origin_unresolved": "it lists a job of a later, unclear or unsupplied round, so whose work that is is not known",
    "conflicting_records": "records of this one round state different contexts, so it is evidence for none of them",
    "evidence_unsound": "an attempt mixes contexts, lacks a required identity or makes an unusable claim, so nothing here can be compared",
    "excluded_without_rule": "it was reported as not applicable without a verified prior rule",
    "exclusion_unverified": "an exclusion rule does not match the policy version, comparison base or recorded facts",
    "result_not_reported": "a record exists without a usable result",
    "result_incomplete": "it began, ended or reported cases, but no usable result of its own was recorded",
    "result_unrecognized": "its outcome was supplied but is not understood",
    "execution_conflict": "it is reported as not executed although its jobs ran",
    "trigger_unverified": "the run does not say which event triggered it, so it cannot answer for this one",
    "trigger_conflict": "records of this one side or run claim different triggers",
    "workflow_conflict": "records of this one side or run claim different workflows",
    "obligation_repeated": "another obligation can be answered by the same execution, which cannot prove both",
    "job_renamed": "one job id is given to jobs of different names, so which of them it was is not known",
    "optional_result": "only an optional hook reported it, which proves no required check",
    "runner_id_invalid": "a job or session names its runner by a null, placeholder or malformed id, so whose time it was is not known",
    "job_identity_invalid": "a job or hook has no usable name, or states an id, shard or target that is not usable",
    "relisted_conflict": "attempts of one run state different facts about this one job",
    "partial_rerun": "a later round of the same run passed too, so no single feedback time covers the plan",
    "unresolved_scope": "its scope is not resolved",
    "unresolved_trigger": "its trigger is not usable",
    "unresolved_identity": "it names no usable job, shard, target or command",
    "unresolved_precision": "its precision does not agree with its target or case roster",
    "unresolved_source": "it names no usable source, so the inventory is incomplete",
    "unresolved_stage": "it names no usable stage, so the inventory is incomplete",
    "required_unknown": "whether it is required is not known, so it is treated as owed",
    "condition_unresolved": "its trigger condition is not resolved; that is not an exemption",
    "command_precision": "only a command result is shown; no individual case was observed",
    "inventory_incomplete": "the prior inventory is incomplete or has unusable entries",
    "head_inventory_unreadable": "the head inventory has unusable entries, so what it adds or drops is not known",
    "inventory_changed": "the head inventory differs from the prior one, which stays owed",
    "policy_fingerprint_changed": "the policy does not match its recorded fingerprint",
    "invalid_limit": "an advisory limit is not usable",
    "coverage_contradicted": "it holds work of a source its coverage says has none",
    "coverage_unstated": "whether local or CI work is missing from this evidence is not stated",
    "attempts_missing": "its attempt numbers have a hole, so earlier work is missing from this evidence",
    "attempt_unreadable": "an attempt record is not usable",
    "job_unreadable": "some of its job records are not usable, so its results and cost are incomplete",
    "child_unresolved": "a child job is not covered by the parent it names, so its runner time is unknown",
    "allocation_unresolved": "a runner, parent or job id is unusable or disputed, so runner time is unknown",
    "detail_unreadable": "a wait or batch of one job is not usable, so it is not shown",
    "conflicting_detail": "records of one job disagree on a wait or batch, which is not shown",
    "execution_invalid": "its run, run attempt or receipt id is not usable",
    "execution_unidentified": "it names neither a run nor a receipt",
    "mixed_executions": "its parts belong to different runs, scopes, events, heads or subjects, so none of them is used",
    "shared_job": "another round or run also claims to have run one of its job ids, so it is evidence for neither",
    "shared_receipt": "another run claims its receipt, so it is evidence for neither",
    "order_conflict": "attempt numbers contradict the run's own order or its times, so neither first nor last is known",
    "receipt_target_unverified": "its receipt does not say which Change it verified",
    "unattributed_failure": "the attempt failed although no listed job did",
    "earlier_head": "it tested an earlier head: history only",
    "other_change": "it belongs to another Repository or Change and is ignored",
    "shared_execution": "both sides claim this execution, so it is evidence for neither",
    "repeated_reference": "several records reference this one execution; it counts once",
    "scope_conflict": "records of this one side or run claim different scopes",
    "invalid_measurement": "a supplied time is not usable",
    "repository_conflict": "it is stated to be more than one Repository",
    "change_conflict": "it is stated to be more than one Change",
    "branch_conflict": "it is stated to be more than one branch",
    "run_id_conflict": "it is stated to be of more than one run",
    "run_attempt_conflict": "it is stated to be more than one round of its run",
    "head_sha_conflict": "it is stated to have more than one head",
    "base_sha_conflict": "it is stated to have more than one base",
    "baseline_missing": "no baseline was supplied",
    "baseline_not_base": "the baseline did not test the proposal's effective base",
    "baseline_protection_failed": "the baseline did not pass its owed checks",
    "baseline_protection_insufficient_evidence": "the baseline lacks evidence for its owed checks",
    "protection_failed": "an owed check failed",
    "protection_insufficient_evidence": "owed protection is not shown",
    "owed_work_changed": "the two sides did not owe or run the same checks, so less work is not a saving",
    "run_not_passed": "its last run did not pass, so its cost is not an efficiency result",
    "delivery_context_mixed": "some delivery work ran in a different or unverified context",
    "no_complete_run": "no single clean round ran the whole owed plan",
    "plan_repeated": "several runs of one round did the same owed work, so none of them alone stands for the plan",
    "runner_time_unknown": "runner time is not fully measured",
    "feedback_unknown": "the trigger or the final result has no usable time",
    "mixed_timelines": "its times are not on one timeline",
    "work_unobserved": "some of its work is known to be missing from this evidence",
}


Adverse = Sequence[tuple[Obligation, Finding]]  # one result, for each owed check it answers or may answer


class _Side(NamedTuple):
    raw: Mapping[str, Any]
    attempts: tuple[Attempt, ...]
    unreadable: int
    findings: Mapping[str, Finding]
    allocation: Allocation
    plan: Optional[Plan]  # the works that stand for one complete run of the owed plan
    adverse: Mapping[str, Sequence[Adverse]]  # by attempt (its ``order``), what it answered owed checks with that is no pass
    faults: Sequence[str]  # what is unusable in the context the side itself states


class _Policy(NamedTuple):
    version: Optional[str]
    fingerprint: str
    obligations: Sequence[Obligation]
    rules: Sequence[Any]
    limits: Sequence[Any]
    changes: Sequence[dict[str, Any]]
    problems: Sequence[str]  # why it, or the subject it is applied to, settles nothing
    head_problems: Sequence[str]
    private: Private  # every branch the input names


def _difference(left: Optional[str], right: Optional[str], missing: str, mismatch: str) -> Optional[str]:
    """Why two binding values are not shown to be the same: ``missing`` when either is unknown."""
    if left is None or right is None:
        return missing
    return mismatch if left != right else None


def _differences(left: Mapping[str, Any], right: Mapping[str, Any],
                          pairs: Iterable[tuple[str, Optional[str]]], suffix: str) -> list[str]:
    """A reason per ``(dimension, scope)`` the two contexts do not share: ``_unverified`` when either lacks it."""
    found = (_difference(dimension(left, name, scope), dimension(right, name, scope), f"{name}_unverified",
                                  f"{name}_{suffix}") for name, scope in pairs)
    return [reason for reason in found if reason is not None]


def _message(code: str) -> str:
    side, _, rest = code.partition("_")
    if code not in _TEXT and side in SIDES and rest in _TEXT:
        return f"{side}: {_TEXT[rest]}"
    if code not in _TEXT and code.endswith("_unverified"):
        return f"{code.removesuffix('_unverified').replace('_', ' ')} is not recorded, so it cannot be matched"
    if code not in _TEXT and code.endswith("_invalid"):
        return f"{code.removesuffix('_invalid').replace('_', ' ')} was supplied but is not usable"
    return _TEXT.get(code, code.replace("_", " "))


def _gap(code: str, side: Optional[str] = None, **where: Any) -> dict[str, Any]:
    named = next((key for key in ("case", "obligation", "attempt") if where.get(key) is not None), None)
    subject = None if named is None else str(where[named])
    prefix = " ".join(part for part in (side, "attempt" if "attempt" in where and named in (None, "attempt") else None,
                                        subject) if part)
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
    _list(side, "attempts", f"{name}.attempts")
    return side


def _envelope(document: Any) -> tuple[Mapping[str, Any], dict[str, str], dict[str, Mapping[str, Any]]]:
    """``(document, subject, sides)`` of a supported v1 envelope, else `EconomyInputError`."""
    require_shallow(document)
    doc = _mapping(document, "the input")
    version = doc.get("schema_version")
    require(type(version) is int and version == SCHEMA_VERSION, f"schema_version must be {SCHEMA_VERSION}")
    repository, change = doc.get("repository"), doc.get("change")
    # a name that only stands for none, or shows nothing, can be read: it is a gap of the evidence, not of the format
    require(isinstance(repository, str) and (_REPOSITORY_RE.fullmatch(repository) is not None or bool(repository.strip()) and usable(text_claim(repository)) is None),
            "repository must be owner/name")
    require(type(change) is int and change > 0 or isinstance(change, str) and bool(change.strip()),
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
    named = {} if _NUMBER_RE.fullmatch(str(change)) else {"branch": str(change)}
    return doc, {"repository": str(repository), "change": str(change), **named}, sides


def _inventory_change(prior: Obligation, head: Optional[Obligation]) -> str:
    if head is None:
        return "removed"
    weaker = (head.level is None or prior.level is not None and LEVELS.index(head.level) < LEVELS.index(prior.level)
              or not {c.key for c in prior.cases} <= {c.key for c in head.cases})
    if weaker:
        return "precision_reduced"
    return "requirement_reduced" if prior.owed and not head.owed else "changed"


def _by_cases(raw: Any) -> Any:
    """An obligation with its cases in one order: no other list of a policy may be reordered without changing it."""
    cases = raw.get("cases") if isinstance(raw, Mapping) else None
    return {**raw, "cases": sorted(cases, key=canonical)} if isinstance(cases, list) else raw


def _changes(prior: Mapping[str, Any], head: Mapping[str, Any], known: Sequence[Obligation]) -> list[dict[str, Any]]:
    """Every difference between the prior inventory and the one the head declares."""
    if head is prior:  # it declares none
        return []
    after = {ob.raw_id: ob for ob in read_obligations(head, {})}
    rows = []
    for ob in known:
        if ob.change is not None:
            rows.append({"obligation": ob.label, "change": ob.change})
        elif canonical(_by_cases(prior[ob.raw_id])) != canonical(_by_cases(head.get(ob.raw_id))):
            rows.append({"obligation": ob.label, "change": _inventory_change(ob, after.get(ob.raw_id))})
    return rows


def _branches(subject: Mapping[str, str], document: Mapping[str, Any]) -> Private:
    """Every branch name the input states, for the Change itself or anywhere in a record: a Change that is no number is
    named by its branch, whichever Change it is."""
    named: list[Optional[str]] = [subject.get("branch")]
    level: list[Any] = [document]
    while level:
        level = [node for node in level if isinstance(node, (dict, list, Mapping))]
        named += [text_or_none(node[key]) for node in level if not isinstance(node, list) for key in _CHANGE_KEYS if key in node]
        level = nested(level)
    return Private(name for name in named if name is not None and not is_placeholder(name) and not _NUMBER_RE.fullmatch(name))


def _read_policy(raw: Mapping[str, Any], proposed: Mapping[str, Any], private: Private, unusable: Sequence[str]) -> _Policy:
    listed = raw["obligations"]
    prior = usable_rows(listed)
    declared = proposed.get("inventory")
    require(declared is None or isinstance(declared, list), "proposed.inventory must be a list")
    head = prior if declared is None else usable_rows(declared)
    obligations = read_obligations(prior, head, private)
    frozen = {"version": raw.get("version"), "obligations": sorted(map(_by_cases, listed), key=canonical),
              "rules": sorted(raw["rules"], key=canonical)}
    fingerprint = hashlib.sha256(canonical(frozen).encode("utf-8")).hexdigest()
    version = usable(text_claim(raw.get("version")))
    changes = _changes(prior, head, obligations)
    rows = {code for row in (*prior.values(), *head.values()) for code in unusable_row(row)}
    checks = ((version is None, "policy_version_unverified"),
              (raw.get("complete") is not None and raw["complete"] is not True or len(prior) != len(listed), "inventory_incomplete"),
              (raw.get("fingerprint") not in (None, fingerprint), "policy_fingerprint_changed"))
    return _Policy(version, fingerprint, obligations, raw["rules"], raw.get("limits") or [], changes,
                   [*unusable, *(code for bad, code in checks if bad), *sorted(rows)],
                   ["head_inventory_unreadable"] if declared is not None and len(head) != len(declared) else [], private)


def _rule_holds(rule: Mapping[str, Any], policy: _Policy, base: Optional[str], facts: Any) -> Optional[bool]:
    """Does this exclusion apply? ``None`` when it cannot be shown to be a prior rule on recorded facts."""
    when = rule.get("when")
    prior = (policy.version is not None and rule.get("version") == policy.version and base is not None
             and full_sha_or_none(rule.get("base_sha")) == base and usable(text_claim(rule.get("id"))) is not None)
    if not prior or not isinstance(when, Mapping) or not when or not isinstance(facts, Mapping):
        return None
    if any(facts.get(key) is None or is_placeholder(facts[key]) for key in when):
        return None
    return all(canonical(facts[key]) == canonical(value) for key, value in when.items())


def _events(attempts: Sequence[Attempt], scope: Optional[str] = None) -> frozenset[str]:
    """The events the attempts of the selected head ran on, those of ``scope`` where it has any: no earlier head and no
    attempt without credit vouches for one that they do not name."""
    current = [a for a in attempts if a.trigger is not None and not (a.foreign or a.history)]
    known = [(a.scope, a.trigger) for a in ([a for a in current if a.credited] or current) if a.trigger is not None]
    return frozenset({trigger for of, trigger in known if of == scope} or {trigger for _, trigger in known})


def _exclusions(policy: _Policy, side: Mapping[str, Any], attempts: Sequence[Attempt],
                base: Optional[str]) -> tuple[dict[str, str], frozenset[str]]:
    """``(verified rule reference by obligation id, obligation ids with an unverifiable rule)`` on one side."""
    held: dict[str, str] = {}
    unverified, scopes = set(), {ob.raw_id: ob.scope for ob in policy.obligations}
    for rule in sorted((r for r in policy.rules if isinstance(r, Mapping)), key=canonical):
        target = rule.get("obligation")
        if not isinstance(target, str):
            continue
        holds = None if fact_faults(side, _events(attempts, scopes.get(target))) else _rule_holds(rule, policy, base, side.get("facts"))
        if holds is None:
            unverified.add(target)
        elif holds:
            held.setdefault(target, shown_name(rule["id"], policy.private) or WITHHELD)
    return held, frozenset(unverified - held.keys())


def _overlap(one: Obligation, two: Obligation) -> bool:
    """Can one execution answer both? A part one of them leaves open matches any; only separate cases of one stage are
    apart, as no record says which stage a run was for."""
    parts = ((one.trigger, two.trigger), (one.identity[0], two.identity[0]))
    apart = one.stage == two.stage and one.cases and two.cases and not {c.key for c in one.cases} & {c.key for c in two.cases}
    return one.origin != two.origin and not apart and all(a is None or b is None or a == b for a, b in parts)


def _ambiguous(obligations: Sequence[Obligation]) -> frozenset[str]:
    """Obligations another one overlaps: one execution cannot discharge two of them."""
    groups = group_obligations_by_job(obligations).values()
    return frozenset(ob.raw_id for group in groups for ob in group if any(_overlap(ob, other) for other in group))


def _judge_side(policy: _Policy, side: Mapping[str, Any], attempts: Sequence[Attempt], base: Optional[str],
                added: bool) -> dict[str, Finding]:
    held, unverified = _exclusions(policy, side, attempts, base)
    repeated = _ambiguous([ob for ob in policy.obligations if added or ob.change is None])
    version_ok = policy.version is not None and dimension(side, "policy_version", None) == policy.version
    usable = [a for a in attempts if version_ok]
    found = {}
    for ob in policy.obligations:
        finding = judge(ob, usable, None if ob.ruled_by is None else held.get(ob.ruled_by))
        if ob.raw_id in repeated and finding.status == "passed":
            finding = Finding("unknown", "obligation_repeated", finding.attempt, ran=finding.ran, work=finding.work)
        elif finding.reason == "no_evidence" and not version_ok:
            finding = finding._replace(reason="policy_version_mismatch")
        elif finding.reason == "no_evidence" and ob.ruled_by in unverified:
            finding = finding._replace(reason="exclusion_unverified")
        found[ob.raw_id] = finding
    return found


def _read_sides(raw: Mapping[str, Mapping[str, Any]], document: Mapping[str, Any], subject: Mapping[str, str], policy: _Policy) -> dict[str, _Side]:
    """Each side in four steps: index what its records state, settle every physical job once, judge what is owed, and
    allocate the runner time that both views and every attempt row then share."""
    read, unreadable, faults, names = {}, {}, {}, label_names(policy.obligations)
    for name, side in raw.items():
        rows = [a if isinstance(a, Mapping) else {} for a in side["attempts"]]  # an unreadable one is still one of unknown place
        unreadable[name] = sum(not isinstance(a, Mapping) for a in side["attempts"])
        faults[name] = side_faults(side, subject)
        around = [side, document] if name == "proposed" else [side]  # the input states the context of what it proposes
        read[name] = read_side(rows, side, subject, enclosing(around, subject, [*faults[name], *policy.problems]))
    base = dimension(raw["proposed"], "base_sha", None)
    out = {}
    for name, side in raw.items():
        attempts = settle(read[name], read.get(next(s for s in SIDES if s != name), []))
        findings = _judge_side(policy, side, attempts, base, name == "proposed")
        found = _Side(side, attempts, unreadable[name], findings, allocate(attempts, names), None,
                      {a.order: _adverse(policy, name, findings, a) for a in attempts}, [*faults[name], *fact_faults(side, _events(attempts))])
        owed = [ob for ob in policy.obligations if ob.change is None and _work(ob, found)]
        out[name] = found._replace(plan=representative(owed, findings, attempts, found.allocation))
    return out


def _latest(attempts: Sequence[Attempt]) -> list[Attempt]:
    """The last attempt number of each scope that completed any work of its own: its results govern what the scope shows."""
    current = [a for a in attempts if a.credited and (a.ran or a.status not in ("cancelled", "not_run"))]
    last = {a.scope: a.place for a in current}
    return [a for a in current if a.place >= last.get(a.scope, 0)]


def _doubts(side: _Side, relied_on: Iterable[Obligation]) -> list[str]:
    """What is unsettled in the last attempts, in any earlier one a result still rests on and in any one after that: no
    later attempt settles what it did not run itself. Work that is said not to have run although it did stays open."""
    found = [(ob, side.findings[ob.raw_id]) for ob in relied_on]
    after = [a for a in side.attempts if a.credited and any(
        ob.scope == a.scope and f.work and f.ran < a.place and (a.trigger is None or ob.trigger in (None, a.trigger)) for ob, f in found)]
    denied = [EXECUTION_CONFLICT for a in _local_attempts(side) if ran_unsaid(a)]
    return [why for why in (*map(doubt, _latest(side.attempts)), *(f.doubt for _, f in found), *map(doubt, after), *denied) if why is not None]


def _unsound(side: _Side) -> bool:
    """Does the side or any attempt fail the evidence contract itself? No other attempt makes up for that."""
    return bool(side.faults) or any(a.unsound for a in side.attempts)


def _protection(policy: _Policy, side: _Side, added: bool) -> str:
    """Nothing is concluded from unsound evidence or by an unusable policy. Else failed work stays failed; anything owed
    and not shown is insufficient; an empty plan proves nothing."""
    if _unsound(side) or policy.problems:
        return "insufficient_evidence"
    found = [ob for ob in policy.obligations if ob.owed and (added or ob.change is None)]
    owed = [side.findings[ob.raw_id].status for ob in found]
    if "failed" in owed:
        return "failed"
    open_ends = (added and policy.head_problems) or _doubts(side, found)
    if open_ends or "passed" not in owed or not set(owed) <= _SETTLED:
        return "insufficient_evidence"
    return "intact"


def _work(ob: Obligation, side: _Side) -> bool:
    """Is ``ob`` part of the owed work of this side, that is not excluded?"""
    return ob.owed and side.findings[ob.raw_id].status != "not_applicable"


def _work_changed(policy: _Policy, before: _Side, after: _Side, view: str) -> bool:
    """Did the sides owe different checks, or run different optional ones in the very work ``view`` measures?"""
    prior = [ob for ob in policy.obligations if ob.change is None]
    if any(_work(ob, before) != _work(ob, after) for ob in prior):
        return True
    if view == "recurring" and (before.plan is None or after.plan is None):
        return False

    def ran(side: _Side, ob: Obligation) -> bool:
        found = side.findings[ob.raw_id]
        measured = view == "delivery" or side.plan is not None and found.work <= side.plan.works
        return measured and found.status in ("passed", "failed")

    if view == "recurring" and _executed(before) != _executed(after):
        return True
    return any(ran(before, ob) != ran(after, ob) for ob in prior if not ob.owed)


def _executed(side: _Side) -> Counter[str]:
    return Counter() if side.plan is None else executed_work(side.plan, side.allocation)


def _drift(policy: _Policy, sides: Mapping[str, _Side], view: str) -> list[str]:
    """Why the two sides are not measurements of the same plan, whatever their results."""
    codes = [*policy.problems, *policy.head_problems, *(["inventory_changed"] if policy.changes else [])]
    if "baseline" not in sides:
        return ["baseline_missing", *codes]
    before, after = sides["baseline"], sides["proposed"]
    tested, base = dimension(before.raw, "head_sha", None), dimension(after.raw, "base_sha", None)
    moved = _difference(tested, base, "base_sha_unverified", "baseline_not_base")
    codes += [] if moved is None else [moved]
    if _work_changed(policy, before, after, view):
        codes.append("owed_work_changed")
    return codes


def _runner_drift(policy: _Policy, sides: Mapping[str, _Side], view: str) -> list[str]:
    """Runner profiles must match in every scope whose work the view bills: owed ones, and in delivery any observed."""
    if "baseline" not in sides:
        return []
    billed = {ob.scope for side in sides.values() for ob in policy.obligations if _work(ob, side)}
    if view == "delivery":
        billed |= {scope for side in sides.values() for scope in observed_scopes([a for a in _local_attempts(side) if a.attributed])}
    pairs = [("runner_profile", scope) for scope in SCOPES if scope in billed]
    found = _differences(sides["baseline"].raw, sides["proposed"].raw, pairs, "changed")
    return list(dict.fromkeys(found))


def _context_drift(sides: Mapping[str, _Side]) -> list[str]:
    """What the two sides state of the policy and inputs they ran with that is not the same, for both views alike."""
    pairs = [(name, None) for name in ("policy_version", *INPUT_KEYS)]
    return _differences(sides["baseline"].raw, sides["proposed"].raw, pairs, "changed") if "baseline" in sides else []


def _view_drift(policy: _Policy, sides: Mapping[str, _Side], view: str, context: Sequence[str]) -> list[str]:
    """Every reason, results of the proposal aside, why ``view`` cannot be compared."""
    codes = [*_drift(policy, sides, view), *context, *_runner_drift(policy, sides, view)]
    scopes = {ob.scope for ob in policy.obligations if ob.owed} if view == "recurring" else {*SCOPES}
    unclean = [name for name in SIDES if name in sides and (view == "delivery" and any(a.status != "passed" for a in _latest(sides[name].attempts)) or any(
        _left_open(policy, sides[name], scope) for scope in SCOPES if scope in scopes))]
    if view == "recurring":
        return codes + [f"{name}_run_not_passed" for name in unclean]
    return codes + _mixed_delivery(sides) + [f"{name}_run_not_passed" for name in unclean]


def _local_attempts(side: _Side) -> list[Attempt]:
    return [a for a in side.attempts if not a.foreign]


def _numbering(attempts: Iterable[Attempt]) -> dict[str, set[int]]:
    """The attempt numbers seen per scope and per run. A hole (2 without 1) shows work this evidence leaves out."""
    series: dict[str, set[int]] = {}
    for attempt in attempts:
        if attempt.number is not None and attempt.scope is not None:
            series.setdefault(f"scope:{attempt.scope}", set()).add(attempt.number)
        if attempt.source.run is not None and attempt.source.round is not None:
            series.setdefault(f"run:{attempt.source.run}", set()).add(attempt.source.round)
    return series


def _attempts_missing(side: _Side) -> bool:
    return any(len(numbers) != max(numbers) for numbers in _numbering(_local_attempts(side)).values())


def _delivery(side: _Side) -> Cost:
    """Every distinct observed attempt of this Change, earlier heads and failed or cancelled work included."""
    mine = _local_attempts(side)
    covered = _COVERED.issuperset(_coverage(side).values())
    whole = covered and not side.unreadable and not _attempts_missing(side) and all(a.attributed for a in mine)
    return delivery([a for a in mine if a.attributed], side.allocation, complete=whole)


def _mixed_delivery(sides: Mapping[str, _Side]) -> list[str]:
    odd = any(reason != "earlier_head" for side in sides.values() for a in _local_attempts(side) for reason in a.reasons)
    return ["delivery_context_mixed"] if odd else []


def _views(sides: Mapping[str, _Side], drift: Mapping[str, Sequence[str]], blockers: Sequence[str]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    views, contributors = {}, []
    for view in VIEWS:
        costs = dict.fromkeys(SIDES, UNAVAILABLE)
        for name, side in sides.items():
            costs[name] = recurring(side.plan, side.allocation) if view == "recurring" else _delivery(side)
        rows = {metric: compare(costs, metric, [*drift[view], *blockers]) for metric in METRICS}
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


def _obligation_row(ob: Obligation, sides: Mapping[str, _Side], private: Private) -> dict[str, Any]:
    found = {name: sides[name].findings[ob.raw_id] if name in sides else None for name in SIDES}
    evidence = {name: _finding_row(ob, found[name]) for name in SIDES}
    trigger, stage, workflow, job, target = (shown_name(value, private) for value in (ob.trigger, ob.stage, *ob.identity[:2], ob.identity[3]))
    return {"id": ob.label, "source": ob.source, "trigger": trigger, "stage": stage, "scope": ob.scope,
            "required": ob.required, "level": ob.level, "workflow": workflow, "job": job, "shard": public_shard(ob.identity[2], private), "target": target,
            "change": ob.change,
            **{name: evidence[name]["status"] for name in SIDES}, "evidence": evidence, "cases": _case_rows(ob, found)}


def _obligation_gaps(ob: Obligation, name: str, finding: Finding) -> Iterable[dict[str, Any]]:
    if finding.status not in _SETTLED:
        yield _gap(finding.reason or finding.status, name, obligation=ob.label)
        for case, (status, reason) in zip(ob.cases, finding.cases, strict=False):
            if status != "passed":
                yield _gap(reason or status, name, obligation=ob.label, case=case.label)
    elif finding.precision == "command":
        yield _gap("command_precision", name, obligation=ob.label)


def _due(policy: _Policy, name: str) -> list[Obligation]:
    return [ob for ob in policy.obligations if ob.owed and ob.problem is None and (ob.change is None or name == "proposed")]


def _adverse(policy: _Policy, name: str, findings: Mapping[str, Finding], attempt: Attempt) -> list[Adverse]:
    """What this one attempt answered owed checks with that is no pass, whatever its own outcome, a later rerun or a
    later exclusion says; an exclusion covers only work this attempt left out. Work of which it is open whether it
    answers one check or another is one result, not one of each."""
    found = [(ob, f) for ob in _due(policy, name) for f in reported_by(ob, attempt)]
    settled = {key for _, f in found if not f.unresolved for key in f.work}
    rows: list[Adverse] = [[(ob, f)] for ob, f in found if not f.unresolved and f.status != "passed"
                           and not (findings[ob.raw_id].status == "not_applicable" and excusable(f))]
    shared: dict[str, list[tuple[Obligation, Finding]]] = {}
    for ob, f in found:
        if f.unresolved and not f.work & settled:
            shared.setdefault(canonical(sorted(f.work)), []).append((ob, f))
    return [*rows, *shared.values()]


def _outlived(policy: _Policy, name: str, side: _Side, attempt: Attempt) -> list[str]:
    """What the attempt left as it was: checks that work up to its round did not settle, whether it lists that again or
    not."""
    standing = [side.findings[ob.raw_id] for ob in _due(policy, name) if ob.scope == attempt.scope]
    return [now.status for now in standing if (now.work or now.ran) and now.ran <= attempt.place and now.status not in _SETTLED]


def _notes(side: _Side, attempt: Attempt) -> list[str]:
    why = doubt(attempt) if attempt.credited else None
    checks = ((why is not None, str(why)), (attempt.bad_time or attempt.triggered.bad or attempt.completed.bad
               or any(job.bad_time for job in attempt.own), "invalid_measurement"),
              (not all(job.allocated for job in attempt.own), "allocation_unresolved"),
              (any(job.execution in side.allocation.loose for job in attempt.own), "child_unresolved"), (ran_unsaid(attempt), EXECUTION_CONFLICT))
    return [*attempt.reasons, *attempt.notes, *(note for job in attempt.own for note in job.notes),
            *(code for found, code in checks if found)]


def _attempt_gaps(policy: _Policy, name: str, side: _Side) -> Iterable[dict[str, Any]]:
    yield from (_gap(code, name) for code in side.faults)
    for attempt in side.attempts:
        yield from (_gap(code, name, attempt=attempt.number, scope=attempt.scope) for code in _notes(side, attempt))
        for ob, *others in side.adverse[attempt.order] if attempt.status == "passed" else []:
            if not others and side.findings[ob[0].raw_id].ran > attempt.place:
                yield _gap("superseded_result", name, obligation=ob[0].label, attempt=attempt.number)
    yield from (_gap("attempt_unreadable", name) for _ in range(min(side.unreadable, 1)))
    if _attempts_missing(side):
        yield _gap("attempts_missing", name)
    stated = _stated_coverage(side.raw)
    if "unknown" in stated.values():
        yield _gap("coverage_unstated", name)
    if stated != _coverage(side):
        yield _gap("coverage_contradicted", name)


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
        rows += _attempt_gaps(policy, name, side)
    distinct = {canonical(row): row for row in rows}
    return [distinct[key] for key in sorted(distinct, key=lambda k: (distinct[k]["side"] != "proposed", k))]


def _open_cases(ob: Obligation, finding: Finding) -> list[dict[str, Any]]:
    """The cases of ``ob`` that did not pass. One whose result is disputed shows the worst that was reported of it,
    beside the reason why that settles nothing."""
    known = finding.cases or tuple((finding.status, finding.reason) for _ in ob.cases)
    rows = [(case.label, worst if status == "unknown" and worst else status, reason)
            for case, (status, reason), worst in zip(ob.cases, known, finding.adverse or (None,) * len(known), strict=True)]
    return [{"case": label, "status": status, "reason": reason} for label, status, reason in rows if status != "passed"]


def _public_finding(result: Adverse) -> dict[str, Any]:
    """One adverse result an attempt reported, under every owed check it may answer (``a+b``)."""
    cases = {canonical(row): row for ob, finding in result for row in _open_cases(ob, finding)}
    return {"obligation": "+".join(ob.label for ob, _ in result), "status": result[0][1].status, "reason": result[0][1].reason,
            "cases": list(cases.values())}


def _job_row(attempt: Attempt, job: Job, names: Names, private: Private) -> dict[str, Any]:
    """One job an attempt lists; ``reused_from`` marks one that an earlier attempt ran and is charged for."""
    return {"job": job_label(attempt, job, names), "shard": public_shard(job.identity[2], private), "outcome": job.status,
            "child": job.parent is not None, "span_ms": None if job.span is None else shown_ms(job.span.end - job.span.start),
            **({"reused_from": job.number} if job.reused else {}), **public_waits(job)}


def _attempt_rows(policy: _Policy, name: str, side: _Side, names: Names) -> list[dict[str, Any]]:
    """Every distinct attempt in order, uncredited ones included with the reason."""
    rows: list[dict[str, Any]] = []
    delays, costs = retry_delays(side.attempts), attempt_costs(side.attempts, side.allocation)
    for position, (attempt, (runner, elapsed)) in enumerate(zip(side.attempts, costs, strict=True), 1):
        rows.append({
            "side": name, "attempt": attempt.number, "scope": attempt.scope,
            "receipt": public_receipt(attempt, position, policy.private), "outcome": attempt.status,
            "cancel_reason": attempt.cancel_reason or ("unstated" if attempt.status == "cancelled" else None),
            "credited": attempt.credited, "history_only": attempt.history, "reasons": list(attempt.reasons),
            "references": attempt.references, "runner_ms": shown_ms(runner), "elapsed_ms": shown_ms(elapsed),
            "retry_delay_ms": shown_ms(delays.get(position - 1)),
            "findings": [_public_finding(result) for result in side.adverse[attempt.order]],
            "jobs": [_job_row(attempt, job, names, policy.private) for job in attempt.jobs]})
    return rows


def _verdict(job: Job) -> str:
    """What a job leaves behind. A failure that something else said of the very same job disputes is unsettled, not gone."""
    return "unknown" if job.status != "failed" and (_red(job) or job.reason == "conflicting_evidence") else job.status


def _red(job: Job) -> bool:
    """Does any record of the job report a failure, of it or of a case, be it flaky, quarantined or without a name? So do
    suite totals that no case explains."""
    return any(word == "failed" for _, word in job.faults) or any(CONTRADICTED in words for words in (job.cases or {}).values())


def _first_failed(policy: _Policy, attempt: Attempt) -> bool:
    """Did anything the policy does not call optional fail in this attempt at first, owed or not?"""
    return any(word == "failed" for job in attempt.own if not _optional(policy, attempt, job) for _, word in job.faults)


def _optional(policy: _Policy, attempt: Attempt, job: Job) -> bool:
    """Only the prior policy excuses a job: what the head declares rewrites the history of neither side."""
    return any(ob.required is False and ob.change is None and answers(ob, attempt, job) == SURE for ob in policy.obligations)


def _left_open(policy: _Policy, side: _Side, scope: str) -> Optional[str]:
    """``failed`` or ``unknown`` when that is the last result of some job of ``scope`` that the policy does not call
    optional. A green parent does not hide it, nor does a pass of the same round, and only a completed rerun of that job
    settles it."""
    last: dict[str, tuple[Attempt, Job]] = {}
    order = ("passed", "unknown", "failed")
    done = [(a, job) for a in side.attempts if a.credited and a.scope == scope for job in a.own
            if job.status in ("passed", "failed") or _verdict(job) == "unknown" and (_red(job) or job.reason == "conflicting_evidence")]
    for a, job in sorted(done, key=lambda row: (row[0].place, order.index(_verdict(row[1])))):
        last[canonical([a.values.get("workflow"), a.trigger, job.identity[1:]])] = (a, job)
    found = {_verdict(job) for a, job in last.values() if not _optional(policy, a, job)}
    return next((word for word in ("failed", "unknown") if word in found), None)


def _rounds(policy: _Policy, name: str, side: _Side, scope: str) -> dict[int, tuple[list[str], list[str]]]:
    """What came first and what came last in each round of one scope. An attempt that is not known to be this Change's
    stays a round of its own, but what it reported is no result of this Change."""
    rounds: dict[int, tuple[list[str], list[str]]] = {}
    for a in (a for a in _local_attempts(side) if a.scope == scope):
        early, late = rounds.setdefault(a.place, ([], []))
        found = [finding for result in side.adverse[a.order] for _, finding in result]
        late += [a.status, *(f.status for f in found), *_outlived(policy, name, side, a)] if a.attributed else ["unknown"]
        early += [a.status, *("failed" if f.earlier_failure else f.status for f in found)] if a.attributed else ["unknown"]
        early += ["failed"] if a.attributed and _first_failed(policy, a) else []
    left = _left_open(policy, side, scope)
    if rounds and left is not None:
        rounds[max(rounds)][1].append(left)
    return rounds


def _history(policy: _Policy, name: str, side: _Side) -> list[dict[str, Any]]:
    """First outcome and reruns per scope: neither recovery, nor a green parent, nor a retry inside a report rewrites
    them. A round is a failure when anything in it first failed. ``attempts`` counts what was supplied; ``retries`` also
    counts what the numbering shows is missing, and a missing beginning leaves the first outcome unknown."""
    rows = []
    for scope in SCOPES:
        mine = [a for a in _local_attempts(side) if a.scope == scope]
        rounds = _rounds(policy, name, side, scope)
        if not rounds:
            continue
        begun, ended = ([min(rounds[place][at], key=_WORST.index) for place in sorted(rounds)] for at in (0, 1))
        numbering = _numbering(mine)
        lost = {key: max(numbers) - len(numbers) for key, numbers in numbering.items()}
        missing = max(lost.pop(f"scope:{scope}", 0), sum(lost.values()))
        cut = any(1 not in numbers for key, numbers in numbering.items() if key.startswith("run:"))
        first = "unknown" if min(rounds) > 1 or cut else begun[0]
        unordered = disordered(mine) or UNPLACED in rounds
        rows.append({"side": name, "scope": scope, "first_outcome": "unknown" if unordered else first,
                     "final_outcome": "unknown" if unordered else ended[-1],
                     "attempts": len(begun), "retries": len(begun) - 1 + missing, "failed": begun.count("failed"),
                     "cancelled": begun.count("cancelled")})
    return rows


def _open_checks(policy: _Policy, side: _Side, failed: bool) -> list[str]:
    """The public labels of the owed checks (or their cases) that decide the verdict."""
    out = []
    for ob in policy.obligations:
        finding = side.findings[ob.raw_id]
        if not ob.owed or finding.status in _SETTLED or (finding.status == "failed") != failed:
            continue
        cases = [case.label for case, (status, _) in zip(ob.cases, finding.cases, strict=False)
                 if (status == "failed" if failed else status != "passed")]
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
        if labels and not any(map(_unsound, sides.values())):
            return (f"Owed protection is not shown for: {labels}. No saving is claimed.",
                    "Supply a passing result for each of these at the owed scope and precision.")
        doubts = _doubts(side, (ob for ob in policy.obligations if ob.owed))
        unsound = [f"{name}_evidence_unsound" for name in SIDES if name in sides and _unsound(sides[name])]
        why = [*unsound, *doubts, *policy.problems, *policy.head_problems, "no_evidence"][0]
        return (f"Owed protection is not shown: {_message(why)}. No saving is claimed.",
                "Complete the prior inventory and its evidence, then replay.")
    moved = _movement(views)
    blocked = [row["reason"] for view in VIEWS for row in views[view].values() if not row["valid"]]
    if not blocked:
        return f"Owed protection is intact: {moved}.", "Weigh runner time and feedback separately; nothing is gated."
    lead = f"Owed protection is intact: {moved}; other" if moved else "Owed protection is intact, but"
    return (f"{lead} costs are not comparable: {blocked[0]}.",
            "Supply the missing measurement or an equivalent baseline to compare cost.")


def _comparison(subject: Mapping[str, str], doc: Mapping[str, Any], sides: Mapping[str, _Side],
                policy: _Policy) -> dict[str, Any]:
    proposed, provenance = sides["proposed"].raw, doc.get("provenance")
    kind = provenance.get("kind") if isinstance(provenance, Mapping) else None
    profile = proposed.get("runner_profile")
    profiles = profile if isinstance(profile, Mapping) else dict.fromkeys(SCOPES, profile)
    return {
        "frozen": True, "provenance": kind if kind in ("observed", "synthetic") else "unstated",
        "repository": subject["repository"] if not any(code.startswith("repository_") for code in policy.problems) and public_name(subject["repository"].replace("/", ".")) and subject["repository"] not in policy.private else WITHHELD,
        "change": WITHHELD if any(code.startswith("change_") for code in policy.problems) else opaque("branch", subject["branch"]) if "branch" in subject else subject["change"], "workstream": shown_name(doc.get("workstream"), policy.private), "unit": shown_name(doc.get("unit"), policy.private),
        "head_sha": dimension(proposed, "head_sha", None), "base_sha": dimension(proposed, "base_sha", None),
        "policy_version": shown_name(policy.version, policy.private), "policy_fingerprint": policy.fingerprint,
        "runner_profiles": {scope: shown_name(text_or_none(profiles.get(scope)), policy.private) for scope in SCOPES
                            if any(ob.scope == scope for ob in policy.obligations)},
        "coverage": {name: _coverage(sides[name]) if name in sides else None for name in SIDES},
    }


def _coverage(side: _Side) -> dict[str, str]:
    """What the side states about each source, except that work of a source it says has none, or that may be of it, leaves
    it unknown."""
    seen = {"local" if scope == "handoff" else "ci" for scope in observed_scopes(_local_attempts(side))}
    return {key: "unknown" if value == "none" and key in seen else value
            for key, value in _stated_coverage(side.raw).items()}


def _stated_coverage(side: Mapping[str, Any]) -> dict[str, str]:
    stated = side.get("coverage")
    known = stated if isinstance(stated, Mapping) else {}
    return {key: known[key] if known.get(key) in ("complete", "none", "partial") else "unknown" for key in ("local", "ci")}


def evaluate_economy(document: Any) -> dict[str, Any]:
    """The v1 report of one frozen v1 input; `EconomyInputError` when the envelope itself is not usable."""
    doc, subject, raw = _envelope(document)
    policy = _read_policy(doc["policy"], raw["proposed"], _branches(subject, doc), input_faults(doc, subject, raw["proposed"]))
    sides = _read_sides(raw, doc, subject, policy)
    protection = _protection(policy, sides["proposed"], True)
    before = _protection(policy, sides["baseline"], False) if "baseline" in sides else "intact"
    unsound = [name for name in SIDES if name in sides and _unsound(sides[name])]
    protection = "insufficient_evidence" if unsound else protection
    context, names = _context_drift(sides), label_names(policy.obligations)
    drift = {view: _view_drift(policy, sides, view, context) for view in VIEWS}
    base_codes = [] if before == "intact" else [f"baseline_protection_{before}"]
    blockers = base_codes + ([] if protection == "intact" else [f"protection_{protection}"])
    views, contributors = _views(sides, drift, blockers)
    usable = {view: not base_codes and not [c for c in drift[view] if c != "proposed_run_not_passed"] for view in VIEWS}
    limits = [limit_row(row, views, usable) for row in sorted(policy.limits, key=canonical)]
    cause, action = _story(policy, sides, protection, views)
    return {
        "schema_version": SCHEMA_VERSION, "report_only": True, "protection": protection, "cause": cause,
        "next_action": action, "comparison": _comparison(subject, doc, sides, policy), **views,
        "obligations": [_obligation_row(ob, sides, policy.private) for ob in policy.obligations],
        "inventory_changes": list(policy.changes),
        "attempts": [row for name in SIDES if name in sides for row in _attempt_rows(policy, name, sides[name], names)],
        "history": [row for name in SIDES if name in sides for row in _history(policy, name, sides[name])],
        "contributors": contributors, "limits": [row for row in limits if row is not None],
        "gaps": _gaps(policy, sides, list(dict.fromkeys(c for view in VIEWS for c in drift[view])), limits.count(None)),
    }
