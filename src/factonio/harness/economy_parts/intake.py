"""Admission of the raw attempts of one side, before any of them is filtered, grouped or added up.

Each attempt must be one context: one Repository, Change, head, scope, workflow and trigger, which its receipt, hooks and
jobs may repeat and never contradict. Whenever a side has several attempts, each of them and each job it lists must state
its provider run and round. What is missing is never worked out from another field, a time or another record. An attempt
that fails a check is kept with the reasons and is evidence for nothing. The side and the input itself may repeat that
context too, and are held to the same rules before anything inherits it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Callable, Iterable, NamedTuple, Optional, Sequence

from ...foundation.validators import full_sha_or_none
from .records import (
    INPUT_KEYS, INVALID, OBJECT, RECEIPT_ROWS, UNKNOWN, attempt_number, canonical, claim_of, is_placeholder, order_free, read_scope,
    text_claim, text_or_none, usable,
)

DIMENSIONS: tuple[str, ...] = ("head_sha", "base_sha", "policy_version", "runner_profile", *INPUT_KEYS)
MIXED = "mixed_executions"
UNNUMBERED = "run_unnumbered"
UNRESOLVED_ORIGIN = "origin_unresolved"
MAX_RUN = 2**63 - 1
_LABEL_RE = re.compile(r"run-([1-9][0-9]{0,18})")
_NOT_POSITIVE_RE = re.compile(r"\s*(?:[+-]?0*|-[0-9]+)\s*")
_SUBJECT = ("repository", "change", "branch")
_EVENT = ("trigger", "workflow")
_RUN = ("run_id", "run_attempt")

Raw = Mapping[str, Any]
Run = tuple[str, int]  # a provider run and the round of it
Expected = Callable[[str, Optional[str]], Optional[str]]  # the binding value of the side for a dimension and scope


class Intake(NamedTuple):
    """One attempt record with what it states of its context, one usable value per field."""

    raw: Raw
    order: str  # the same for two records only when they are copies of each other
    scope: Optional[str]
    values: Mapping[str, str]
    partial: Mapping[str, str]  # what only some of its rows state: it binds nothing, but no copy may contradict it
    run: Optional[str]
    round: Optional[int]
    foreign: bool
    faults: frozenset[str]
    numbered: bool  # it and every job it lists state a provider run and round
    pointers: frozenset[int]  # the positions of the listed jobs that an earlier round ran

    @property
    def mixed(self) -> bool:
        return MIXED in self.faults

    @property
    def attributable(self) -> bool:
        """Is it known to be work of this Change? One that fails any check is not: its failure and cost are nobody's."""
        return not (self.foreign or self.faults)


# --- what one record says under one key --------------------------------------------------------------------------------


def _change_claim(value: Any) -> str:
    """A positive number, or the name of a branch."""
    if type(value) is int:
        return str(value) if value > 0 else INVALID
    return INVALID if isinstance(value, str) and _NOT_POSITIVE_RE.fullmatch(value) else text_claim(value)


def _number_claim(value: Any) -> str:
    """The number of a pull request, which is never the name of a branch."""
    if type(value) is int and value > 0:
        return str(value)
    return UNKNOWN if value is None or is_placeholder(value) else INVALID


def _scope_claim(value: Any) -> str:
    return read_scope(value) or (UNKNOWN if value is None or is_placeholder(value) else INVALID)


def provider_run(value: Any) -> Optional[int]:
    return value if type(value) is int and 0 < value <= MAX_RUN else None


def _run_claim(value: Any) -> str:
    """A provider run id, or the opaque ``run-N`` label that one attempt on its own may carry instead."""
    label = _LABEL_RE.fullmatch(value) if isinstance(value, str) else None
    if provider_run(value) is not None or label is not None and int(label[1]) <= MAX_RUN:
        return str(value)
    return INVALID


def _round_claim(value: Any) -> str:
    return UNKNOWN if value is None or is_placeholder(value) else INVALID if attempt_number(value) is None else str(value)


_READERS: Mapping[str, Mapping[str, Callable[[Any], str]]] = {
    "repository": {"repository": text_claim, "repo": text_claim}, "change": {"change": _change_claim, "pr_number": _number_claim},
    "branch": {"branch": text_claim}, "trigger": {"trigger": text_claim}, "workflow": {"workflow": text_claim},
    "scope": {"scope": _scope_claim}, "run_id": {"run_id": _run_claim}, "run_attempt": {"run_attempt": _round_claim},
}


def read_dimension_claim(raw: Raw, name: str, scope: Optional[str]) -> Optional[str]:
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


def dimension(raw: Raw, name: str, scope: Optional[str]) -> Optional[str]:
    """One binding value of a side; ``None`` when absent, malformed or a placeholder."""
    return usable(read_dimension_claim(raw, name, scope))


def expected(side: Raw) -> Expected:
    """The binding values of ``side``, each read once: every record of it is compared with them."""
    known: dict[tuple[str, Optional[str]], Optional[str]] = {}

    def value(name: str, scope: Optional[str]) -> Optional[str]:
        if (name, scope) not in known:
            known[name, scope] = _told(name, _Holders([side], [], []), None).value if name in _READERS else dimension(side, name, scope)
        return known[name, scope]
    return value


def _context_claims(holder: Raw, name: str, scope: Optional[str]) -> list[str]:
    """What ``holder`` says of one field; the base its journeys were measured against is a claim about its base."""
    if name in _READERS:
        return [read(holder[key]) for key, read in _READERS[name].items() if key in holder]
    if ("inputs" if name in INPUT_KEYS else name) not in holder and "journey_base_sha" not in holder:
        return []  # by far the most common answer of a job
    found = [read_dimension_claim(holder, name, scope)]
    if name == "base_sha" and "journey_base_sha" in holder:
        found.append(read_dimension_claim({name: holder["journey_base_sha"]}, name, scope))
    return [value for value in found if value is not None]


def row_claims(row: Raw, scope: Optional[str]) -> dict[str, str]:
    """Every usable context value a listed job states itself."""
    found = ((name, usable(value)) for name in (*_SUBJECT, *_EVENT, "scope", *DIMENSIONS) for value in _context_claims(row, name, scope))
    return {name: value for name, value in found if value is not None}


# --- the parts of one record -------------------------------------------------------------------------------------------


def as_object(value: Any) -> Raw:
    return value if isinstance(value, OBJECT) else {}


def listed_jobs(raw: Raw) -> list[Raw]:
    listed = raw.get("jobs")
    return [job for job in listed if isinstance(job, OBJECT)] if isinstance(listed, list) else []


def _hooks(receipt: Raw, keys: Iterable[str]) -> list[Raw]:
    return [row for key in keys if isinstance(receipt.get(key), list) for row in receipt[key] if isinstance(row, OBJECT)]


def _receipt(raw: Raw, subject: Mapping[str, str]) -> Raw:
    """The attempt's receipt without the nulls that only say what does not apply to it: a base it did not measure, and the
    name of the Change that its own target mode does not use. Only the selected branch makes a missing number that."""
    receipt = as_object(raw.get("receipt"))
    ours = "branch" in subject and receipt.get("branch") == subject["branch"]
    unused = {"local": "pr_number" if ours else None, "pr": "branch"}.get(str(receipt.get("target_mode")))
    return {key: value for key, value in receipt.items() if value is not None or key not in ("base_sha", unused)}


def unreadable(raw: Raw) -> bool:
    """Were any job records supplied that cannot be read?"""
    receipt = raw.get("receipt")
    listed = [raw.get("jobs")]
    if isinstance(receipt, OBJECT):
        listed += [receipt.get(key) for key in RECEIPT_ROWS]
        names = receipt.get("not_run_hooks")
        listed.append([{} if usable(text_claim(n)) else None for n in names] if isinstance(names, list) else names)
    elif receipt is not None:
        return True
    return any(rows is not None and not (isinstance(rows, list) and all(isinstance(row, OBJECT) for row in rows))
               for rows in listed)


# --- one context per attempt -------------------------------------------------------------------------------------------


class _Holders(NamedTuple):
    outer: Sequence[Raw]  # the attempt and its receipt, which speak for everything in it
    rows: Sequence[Raw]  # its jobs and hook results
    declared: Sequence[Raw]  # hooks its receipt only names


class _Told(NamedTuple):
    value: Optional[str]  # what the whole attempt is bound to
    partial: Optional[str]  # what only some of its rows say
    partly: bool  # only some of its rows say anything usable
    faults: frozenset[str]


_UNTOLD = _Told(None, None, False, frozenset())


def _told(name: str, holders: _Holders, scope: Optional[str], default: Optional[str] = None) -> _Told:
    """The one value the attempt states of a field. One said by the attempt or its receipt, or by every row of it, is that
    of the attempt; ``default`` counts as said by an attempt that is silent."""
    outer = [value for holder in holders.outer for value in _context_claims(holder, name, scope)]
    rows = [_context_claims(row, name, scope) for row in holders.rows]
    if default is not None and not _context_claims(holders.outer[0], name, scope):
        outer.append(default)
    if not (outer or holders.declared or any(rows)):
        return _UNTOLD
    said = {*outer, *(value for row in rows for value in row), *(v for row in holders.declared for v in _context_claims(row, name, scope))}
    known = said - {INVALID, UNKNOWN}
    checks = ((INVALID in said, f"{name}_invalid"), (UNKNOWN in said, f"{name}_unverified"), (len(known) > 1, MIXED))
    whole = bool(outer) or bool(rows) and all(rows)
    agreed = next(iter(known)) if len(known) == 1 else None
    return _Told(agreed if whole else None, None if whole else agreed, bool(known) and not whole, frozenset(why for bad, why in checks if bad))


def _subject(holders: _Holders, subject: Mapping[str, str]) -> tuple[dict[str, str], bool, set[str]]:
    """``(values, foreign, faults)`` of the Repository and Change. An attempt that belongs to another one as a whole is
    foreign; one that is partly so is mixed."""
    told = {name: _told(name, holders, None) for name in _SUBJECT if name in subject}
    faults = {why.replace("branch_", "change_") for found in told.values() for why in found.faults}
    ours = {name: found.value == subject[name] for name, found in told.items() if found.value is not None}
    strange = any(value not in (subject[name], INVALID, UNKNOWN) for name, found in told.items() if found.partly
                  for row in (*holders.rows, *holders.declared) for value in _context_claims(row, name, None))
    if strange or "change" in ours and ours["change"] != ours.get("branch", ours["change"]):
        faults.add(MIXED)
    return {name: found.value or subject[name] for name, found in told.items()}, not all(ours.values()), faults


def _target_fault(receipt: Raw, subject: Mapping[str, str]) -> bool:
    """Does a receipt leave open which Change it verified, by the name its own target mode uses? A local one verified a
    branch, so it is of no numbered Change, whatever number it also states."""
    if "target_mode" not in receipt:
        return False
    if receipt["target_mode"] == "local":
        return "branch" not in subject or usable(text_claim(receipt.get("branch"))) is None
    return receipt["target_mode"] != "pr" or usable(_number_claim(receipt.get("pr_number"))) is None


class _Context(NamedTuple):
    scope: Optional[str]
    values: dict[str, str]
    partial: dict[str, str]
    foreign: bool
    faults: set[str]


def _context(raw: Raw, own: Sequence[Raw], side: Expected, subject: Mapping[str, str]) -> _Context:
    """Every claim any part of the attempt makes, checked before it is used. Only its ``own`` jobs are parts of it."""
    receipt = _receipt(raw, subject)
    holders = _Holders([raw, receipt], [*own, *_hooks(receipt, RECEIPT_ROWS[1:])], _hooks(receipt, RECEIPT_ROWS[:1]))
    local = isinstance(raw.get("receipt"), OBJECT)  # whatever its parts say, a receipt is of a handoff
    where = _told("scope", holders._replace(outer=[raw, receipt, {"scope": "handoff"}]) if local else holders, None)
    scope = "handoff" if local else where.value or usable(_scope_claim(raw.get("scope")))
    values, foreign, faults = _subject(holders, subject)
    if scope is not None and where.faults:  # a part whose own scope is unusable may be the work of another one
        faults.add(MIXED)
    faults |= where.faults & {MIXED} | ({"unresolved_scope"} if where.value is None and MIXED not in where.faults or where.faults - {MIXED} else set())
    if local and _target_fault(receipt, subject):
        faults.add("receipt_target_unverified")
    partial = {}
    for name in (*_EVENT, *DIMENSIONS):
        inherits = raw.get("context") == "side" and ("inputs" if name in INPUT_KEYS else name) not in raw
        told = _told(name, holders, scope, side(name, scope) if inherits else None)
        faults |= told.faults | ({f"{name}_unverified"} if told.partial is not None and name in _EVENT else set())
        if told.value is not None:
            values[name] = told.value
        elif told.partial is not None:
            partial[name] = told.partial
    return _Context(scope, values, partial, foreign, faults)


def _reference_faults(row: Raw, scope: Optional[str]) -> Iterable[str]:
    """What is unusable in the claims of a job that is only pointed to. They are compared with those of its original later
    and say nothing of the attempt that lists it."""
    alone = _Holders([row], [], [])
    found = {why for name in (*_SUBJECT, *_EVENT, "scope", *DIMENSIONS) for why in _told(name, alone, scope).faults}
    return ("unresolved_scope" if why.startswith("scope_") else why for why in found)


def claim_faults(holder: Raw, names: Iterable[str], known: Mapping[str, str]) -> list[str]:
    """What the input or a side says of ``names`` that is unusable, contradicts itself or is not what is ``known``."""
    found = []
    for name in names:
        told = _told(name, _Holders([holder], [], []), None)
        found += sorted(told.faults - {MIXED})
        if MIXED in told.faults or told.value is not None and told.value != known.get(name, told.value):
            found.append(f"{name}_conflict")
    return found


def _claimed(subject: Mapping[str, str]) -> list[str]:
    return [*(name for name in _SUBJECT if name in subject), *_EVENT, "scope", *_RUN, "head_sha", "base_sha"]


def input_faults(document: Raw, subject: Mapping[str, str], proposed: Raw) -> list[str]:
    """What the input itself states that is unusable or that is not what it selects and its proposal states."""
    alone = _Holders([proposed], [], [])
    told = {name: _told(name, alone, None).value for name in _claimed(subject) if name not in _SUBJECT}
    return claim_faults(document, _claimed(subject), {**{name: value for name, value in told.items() if value is not None}, **subject})


def fact_faults(side: Raw, ran: frozenset[str]) -> list[str]:
    """Why the event among the recorded facts of a side is not that of its attempts, which ``ran`` on these. It is a claim
    like any other, whether or not a rule asks for it."""
    facts = as_object(side.get("facts"))
    told = _told("trigger", _Holders([facts], [], []), None)
    said = _told("trigger", _Holders([side], [], []), None).value
    apart = told.value is not None and (said not in (None, told.value) or bool(ran) and told.value not in ran)
    return [*sorted(told.faults), *(["trigger_conflict"] if apart else [])]


def side_faults(side: Raw, subject: Mapping[str, str]) -> list[str]:
    """Why the context a side states is none that its attempts may refer to."""
    return claim_faults(side, _claimed(subject), subject)


class Enclosing(NamedTuple):
    """What encloses the attempts of a side. It supplies them nothing, but none of them may contradict it."""

    claims: Mapping[str, frozenset[str]]  # every usable scope, event, run and round stated there
    faults: frozenset[str]  # why the Repository or Change stated there is none that work can be booked to


def enclosing(holders: Iterable[Raw], subject: Mapping[str, str], faults: Iterable[str]) -> Enclosing:
    """The claims of ``holders`` (the side, and for the proposal the input), of which ``faults`` are known."""
    rows = list(holders)
    claims = {name: frozenset(v for row in rows for v in _context_claims(row, name, None)) - {INVALID, UNKNOWN} for name in ("scope", *_EVENT, *_RUN)}
    return Enclosing(claims, frozenset(why for why in faults if why.startswith(_SUBJECT)))


# --- where the work of one attempt comes from --------------------------------------------------------------------------


def _is_numbered(row: Raw) -> bool:
    return provider_run(row.get("run_id")) is not None and attempt_number(row.get("run_attempt")) is not None


def _rounds(rows: Iterable[Raw]) -> list[Optional[int]]:
    """The round each of ``rows`` that has the field at all states, ``None`` for an unusable one."""
    return [attempt_number(row["run_attempt"]) for row in rows if "run_attempt" in row]


class _Origin(NamedTuple):
    run: Optional[str]
    round: Optional[int]
    pointers: frozenset[int]
    faults: set[str]
    said: Mapping[str, set[str]]  # every run and round it or, where it is silent, its rows state


def _origin(raw: Raw) -> _Origin:
    """Where the work of an attempt comes from. Its round is what the attempt or its receipt says, never what a job does. A job
    of an earlier round is only pointed to; one of a later round, or of an unclear one, has no origin."""
    receipt, jobs = as_object(raw.get("receipt")), listed_jobs(raw)
    hooks = _hooks(receipt, RECEIPT_ROWS)
    told = _told("run_id", _Holders([raw, receipt], jobs, hooks), None)
    own, nested = _rounds((raw, receipt)), _rounds(hooks)
    listed = [attempt_number(job.get("run_attempt")) for job in jobs]
    bad = None in (*own, *nested, *_rounds(jobs))
    now = own[0] if own and not bad and len({*own}) == 1 else None
    others = {*nested, *listed} - {None}
    unclear = len({*own}) > 1 or len(others) > 1 if now is None else any(at != now for at in nested) or any(at is not None and at > now for at in listed)
    receipt_id = claim_of(raw, "receipt_id")
    checks = ((bad or bool(told.faults - {MIXED}) or receipt_id in (INVALID, UNKNOWN), "execution_invalid"), (MIXED in told.faults, MIXED),
              (unclear, UNRESOLVED_ORIGIN), (told.value is None and not told.faults and receipt_id is None, "execution_unidentified"))
    pointers = frozenset(i for i, at in enumerate(listed) if at is not None and now is not None and at < now)
    run = told.value or told.partial
    said = {"run_id": set() if run is None else {run}, "run_attempt": {str(at) for at in {*own} - {None} or others}}
    return _Origin(told.value, now, pointers, {why for found, why in checks if found}, said)


def _unidentified(job: Raw) -> bool:
    """Has a job no usable name, or an id, shard or target that is not? Leaving out one of those says something else."""
    return usable(claim_of(job, "name")) is None or any(claim_of(job, key) in (INVALID, UNKNOWN) for key in ("id", "shard", "target"))


def _unassigned(row: Raw) -> bool:
    """Does a record name its runner by something that is no name? A runner that is not recorded is left out instead."""
    return claim_of(row, "runner_id") in (INVALID, UNKNOWN)


def _vet(raw: Raw, side: Expected, subject: Mapping[str, str], around: Enclosing) -> Intake:
    run, now, pointers, unclear, said = _origin(raw)
    jobs = listed_jobs(raw)
    found = _context(raw, [job for at, job in enumerate(jobs) if at not in pointers], side, subject)
    receipt = as_object(raw.get("receipt"))
    rows = (*jobs, *_hooks(receipt, RECEIPT_ROWS))
    checks = ((attempt_number(raw.get("attempt")) is None, "attempt_unresolved"), (unreadable(raw), "job_unreadable"),
              (any(map(_unidentified, rows)), "job_identity_invalid"), (any(map(_unassigned, (raw, receipt, *rows))), "runner_id_invalid"))
    context = {"scope": found.scope, **{name: found.values.get(name) for name in _EVENT}}
    stated: dict[str, set[str]] = {**said, **{name: {value} for name, value in context.items() if value is not None}}
    apart = {f"{name}_conflict" for name, values in stated.items() if not found.foreign and values and around.claims[name] - values}
    faults = {*found.faults, *unclear, *apart, *around.faults, *(why for bad, why in checks if bad), *(why for at in pointers for why in _reference_faults(jobs[at], found.scope))}
    return Intake(raw, canonical(order_free(raw)), found.scope, found.values, found.partial, run, now, found.foreign, frozenset(faults),
                  all(map(_is_numbered, (raw, *jobs))), pointers)


# --- the attempts of a side against each other -------------------------------------------------------------------------


def _apart(records: Sequence[Intake]) -> bool:
    """Is it one attempt, or one local receipt of hooks alone beside one CI run? Neither can be a retry of the other."""
    if len(records) != 2:
        return len(records) < 2
    local = [isinstance(r.raw.get("receipt"), OBJECT) for r in records]
    return sorted(local) == [False, True] and not listed_jobs(records[local.index(True)].raw) and records[local.index(False)].scope != "handoff"


def _is_retry(raw: Raw) -> bool:
    """Does any part of the attempt say that it is not the first? Then what came before it is owed, alone or not."""
    receipt = as_object(raw.get("receipt"))
    rows = _rounds((raw, receipt, *listed_jobs(raw), *_hooks(receipt, RECEIPT_ROWS)))
    return any(at is not None and at > 1 for at in (attempt_number(raw.get("attempt")), *rows))


def _uid(job: Raw) -> Optional[str]:
    return usable(claim_of(job, "id"))


def _linked(records: Sequence[Intake]) -> list[Intake]:
    """``records`` whose references all lead to the round that ran the job, and whose own jobs no other round claims."""
    owners: dict[str, set[str]] = {}
    ran: set[tuple[Optional[str], Optional[int], str]] = set()
    for r in records:
        for uid in (_uid(job) for at, job in enumerate(listed_jobs(r.raw)) if at not in r.pointers):
            if uid is not None:
                owners.setdefault(uid, set()).add(canonical([r.run, r.round] if r.numbered else r.order))
                ran.add((r.run, r.round, uid))

    def faults(r: Intake) -> Iterable[str]:
        for at, job in enumerate(listed_jobs(r.raw)):
            uid = _uid(job)
            if at not in r.pointers:
                if uid is not None and len(owners[uid]) > 1:
                    yield "shared_job"
            elif uid is None or (r.run, attempt_number(job["run_attempt"]), uid) not in ran:
                yield UNRESOLVED_ORIGIN
    return [r._replace(faults=r.faults | {*faults(r)}) for r in records]


def admit(records: Iterable[Raw], side: Raw, subject: Mapping[str, str], around: Enclosing) -> list[Intake]:
    """Every attempt of ``side`` in a stable order, each with all it fails."""
    wanted = expected(side)
    found = sorted((_vet(raw, wanted, subject, around) for raw in records), key=lambda r: r.order)
    several = not _apart(list({r.order: r for r in found}.values()))
    later = bool(around.claims["run_attempt"] - {"1"})  # what encloses them says it is a retry, but gives no attempt its number
    found = [r._replace(faults=r.faults | {UNNUMBERED}) if not r.numbered and (several or later or _is_retry(r.raw)) else r for r in found]
    return _linked(found)
