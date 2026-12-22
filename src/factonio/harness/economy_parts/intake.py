"""Admission of the raw attempts of one side, before any of them is filtered, grouped or added up.

Each attempt must be one context: one Repository, Change, head, scope, workflow and trigger, which its receipt, hooks and
jobs may repeat and never contradict. Whenever a side has several attempts, each of them and each job it lists must state
its provider run and round. What is missing is never worked out from another field, a time or another record. An attempt
that fails a check is kept with the reasons and is evidence for nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Callable, Iterable, NamedTuple, Optional, Sequence

from ...foundation.validators import full_sha_or_none
from .records import (
    INPUT_KEYS, INVALID, OBJECT, RECEIPT_ROWS, UNKNOWN, attempt_number, canonical, claim, is_placeholder, order_free, read_scope, text_claim,
    text_or_none, usable,
)

DIMENSIONS: tuple[str, ...] = ("head_sha", "base_sha", "policy_version", "runner_profile", *INPUT_KEYS)
MIXED = "mixed_executions"
UNNUMBERED = "run_unnumbered"
UNRESOLVED_ORIGIN = "origin_unresolved"
MAX_RUN = 2**63 - 1
_LABEL_RE = re.compile(r"run-([1-9][0-9]{0,18})")
# Reasons after which it is not known whose work an attempt is, or whether another record already counts it.
_UNATTRIBUTED = frozenset({MIXED, UNNUMBERED, UNRESOLVED_ORIGIN, "execution_invalid", "execution_unidentified", "shared_job", "receipt_target_unverified",
                           *(f"{name}_{why}" for name in ("repository", "change", "head_sha") for why in ("invalid", "unverified"))})

Raw = Mapping[str, Any]
Run = tuple[str, int]  # a provider run and the round of it
Expected = Callable[[str, Optional[str]], Optional[str]]  # the binding value of the side for a dimension and scope


class Intake(NamedTuple):
    """One attempt record with what it states of its context, one usable value per field."""

    raw: Raw
    order: str  # the same for two records only when they are copies of each other
    scope: Optional[str]
    values: Mapping[str, str]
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
        return not (self.foreign or self.faults & _UNATTRIBUTED)


# --- what one record says under one key --------------------------------------------------------------------------------


def _change_claim(value: Any) -> str:
    """A positive number, or the name of a branch."""
    if type(value) is int:
        return str(value) if value > 0 else INVALID
    return INVALID if isinstance(value, str) and value.strip().strip("0") == "" else text_claim(value)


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


_READERS: Mapping[str, tuple[tuple[str, ...], Callable[[Any], str]]] = {
    "repository": (("repository", "repo"), text_claim), "change": (("change", "pr_number"), _change_claim), "branch": (("branch",), text_claim),
    "trigger": (("trigger",), text_claim), "workflow": (("workflow",), text_claim), "scope": (("scope",), _scope_claim),
    "run": (("run_id",), _run_claim),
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
    """The `dimension` values of ``side``, each read once: every record of it is compared with them."""
    known: dict[tuple[str, Optional[str]], Optional[str]] = {}

    def value(name: str, scope: Optional[str]) -> Optional[str]:
        if (name, scope) not in known:
            known[name, scope] = dimension(side, name, scope)
        return known[name, scope]
    return value


def _context_claims(holder: Raw, name: str, scope: Optional[str]) -> list[str]:
    """What ``holder`` says of one field; the base its journeys were measured against is a claim about its base."""
    if name in _READERS:
        keys, read = _READERS[name]
        return [read(holder[key]) for key in keys if key in holder]
    found = [read_dimension_claim(holder, name, scope)]
    if name == "base_sha" and "journey_base_sha" in holder:
        found.append(read_dimension_claim({name: holder["journey_base_sha"]}, name, scope))
    return [value for value in found if value is not None]


def row_claims(row: Raw, scope: Optional[str]) -> dict[str, str]:
    """Every usable context value a listed job states itself."""
    found = ((name, usable(value)) for name in ("repository", "change", "trigger", "workflow", *DIMENSIONS) for value in _context_claims(row, name, scope))
    return {name: value for name, value in found if value is not None}


# --- the parts of one record -------------------------------------------------------------------------------------------


def as_object(value: Any) -> Raw:
    return value if isinstance(value, OBJECT) else {}


def listed_jobs(raw: Raw) -> list[Raw]:
    listed = raw.get("jobs")
    return [job for job in listed if isinstance(job, OBJECT)] if isinstance(listed, list) else []


def _hooks(receipt: Raw, keys: Iterable[str]) -> list[Raw]:
    return [row for key in keys if isinstance(receipt.get(key), list) for row in receipt[key] if isinstance(row, OBJECT)]


def _receipt(raw: Raw) -> Raw:
    """The attempt's receipt without the nulls that only say what does not apply to it: a base it did not measure, and the
    name of the Change that its own target mode does not use."""
    receipt = as_object(raw.get("receipt"))
    unused = {"local": "pr_number", "pr": "branch"}.get(str(receipt.get("target_mode")))
    return {key: value for key, value in receipt.items() if value is not None or key not in ("base_sha", unused)}


def unreadable(raw: Raw) -> bool:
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


# --- one context per attempt -------------------------------------------------------------------------------------------


class _Holders(NamedTuple):
    outer: Sequence[Raw]  # the attempt and its receipt, which speak for everything in it
    rows: Sequence[Raw]  # its jobs and hook results
    declared: Sequence[Raw]  # hooks its receipt only names


class _Told(NamedTuple):
    value: Optional[str]  # what the whole attempt is bound to
    partly: bool  # only some of its rows say so
    faults: frozenset[str]


def _told(name: str, holders: _Holders, scope: Optional[str], default: Optional[str] = None) -> _Told:
    """The one value the attempt states of a field. One said by the attempt or its receipt, or by every row of it, is that
    of the attempt; ``default`` counts as said by an attempt that is silent."""
    outer = [value for holder in holders.outer for value in _context_claims(holder, name, scope)]
    rows = [_context_claims(row, name, scope) for row in holders.rows]
    if default is not None and not _context_claims(holders.outer[0], name, scope):
        outer.append(default)
    said = {*outer, *(value for row in rows for value in row), *(v for row in holders.declared for v in _context_claims(row, name, scope))}
    known = said - {INVALID, UNKNOWN}
    checks = ((INVALID in said, f"{name}_invalid"), (UNKNOWN in said, f"{name}_unverified"), (len(known) > 1, MIXED))
    whole = bool(outer) or bool(rows) and all(rows)
    return _Told(next(iter(known)) if len(known) == 1 and whole else None, bool(known) and not whole, frozenset(why for bad, why in checks if bad))


def _subject(holders: _Holders, subject: Mapping[str, str]) -> tuple[dict[str, str], bool, set[str]]:
    """``(values, foreign, faults)`` of the Repository and Change. An attempt that belongs to another one as a whole is
    foreign; one that is partly so is mixed."""
    told = {name: _told(name, holders, None) for name in ("repository", "change", "branch") if name in subject}
    faults = {why.replace("branch_", "change_") for found in told.values() for why in found.faults}
    ours = {name: found.value == subject[name] for name, found in told.items() if found.value is not None}
    strange = any(value not in (subject[name], INVALID, UNKNOWN) for name, found in told.items() if found.partly
                  for row in holders.rows for value in _context_claims(row, name, None))
    if strange or "change" in ours and ours["change"] != ours.get("branch", ours["change"]):
        faults.add(MIXED)
    return {name: found.value or subject[name] for name, found in told.items()}, not all(ours.values()), faults


def _target_fault(receipt: Raw, subject: Mapping[str, str]) -> bool:
    """Does a receipt leave open which Change it verified, by the name its own target mode uses?"""
    mode = receipt.get("target_mode")
    if mode is None:
        return False
    key = {"pr": "pr_number", "local": "branch" if "branch" in subject else None}.get(mode) if isinstance(mode, str) else None
    return mode not in ("pr", "local") or key is not None and usable(claim(receipt.get(key))) is None


def _context(raw: Raw, side: Expected, subject: Mapping[str, str]) -> tuple[Optional[str], dict[str, str], bool, set[str]]:
    """``(scope, values, foreign, faults)``: every claim any part of the attempt makes, checked before it is used."""
    receipt = _receipt(raw)
    holders = _Holders([raw, receipt], [*listed_jobs(raw), *_hooks(receipt, RECEIPT_ROWS[1:])], _hooks(receipt, RECEIPT_ROWS[:1]))
    local = isinstance(raw.get("receipt"), OBJECT)
    where = _told("scope", holders._replace(outer=[raw, {**receipt, "scope": receipt.get("scope", "handoff")}] if local else [raw]), None)
    scope = "handoff" if local else where.value or usable(_scope_claim(raw.get("scope")))
    values, foreign, faults = _subject(holders, subject)
    if scope is not None and where.faults:  # a part whose own scope is unusable may be the work of another one
        faults.add(MIXED)
    faults |= where.faults & {MIXED} | ({"unresolved_scope"} if where.value is None and MIXED not in where.faults or where.faults - {MIXED} else set())
    if local and _target_fault(receipt, subject):
        faults.add("receipt_target_unverified")
    for name in ("trigger", "workflow"):
        told = _told(name, holders, scope)
        faults |= told.faults | ({f"{name}_unverified"} if told.partly else set())
        if told.value is not None:
            values[name] = told.value
    for name in DIMENSIONS:
        stated = ("inputs" if name in INPUT_KEYS else name) in raw
        told = _told(name, holders, scope, side(name, scope) if raw.get("context") == "side" and not stated else None)
        faults |= told.faults
        if told.value is not None:
            values[name] = told.value
    return scope, values, foreign, faults


# --- where the work of one attempt comes from --------------------------------------------------------------------------


def _is_numbered(row: Raw) -> bool:
    return provider_run(row.get("run_id")) is not None and attempt_number(row.get("run_attempt")) is not None


def _origin(raw: Raw) -> tuple[Optional[str], Optional[int], frozenset[int], set[str]]:
    """``(run, round, pointers, faults)``. A job of an earlier round is only pointed to; one of a later round, or of an
    unclear one, has no origin."""
    receipt, jobs = as_object(raw.get("receipt")), listed_jobs(raw)
    hooks = _hooks(receipt, RECEIPT_ROWS)
    told = _told("run", _Holders([raw, receipt], jobs, hooks), None)
    own = [holder["run_attempt"] for holder in (raw, receipt, *hooks) if "run_attempt" in holder]
    listed = [attempt_number(job["run_attempt"]) if "run_attempt" in job else None for job in jobs]
    bad = any(attempt_number(value) is None for value in own) or any(at is None and "run_attempt" in job for at, job in zip(listed, jobs, strict=True))
    rounds = {*map(attempt_number, own)} - {None} or {*listed} - {None}
    now = next(iter(rounds)) if len(rounds) == 1 and not bad else None
    receipt_id = claim(raw.get("receipt_id"))
    unclear = len(rounds) > 1 or any(at is not None and now is not None and at > now for at in listed)
    checks = ((bad or bool(told.faults - {MIXED}) or receipt_id in (INVALID, UNKNOWN), "execution_invalid"), (MIXED in told.faults, MIXED),
              (unclear, UNRESOLVED_ORIGIN), (told.value is None and not told.faults and receipt_id is None, "execution_unidentified"))
    pointers = frozenset(i for i, at in enumerate(listed) if at is not None and now is not None and at < now)
    return told.value, now, pointers, {why for found, why in checks if found}


def _vet(raw: Raw, side: Expected, subject: Mapping[str, str]) -> Intake:
    scope, values, foreign, faults = _context(raw, side, subject)
    run, now, pointers, unclear = _origin(raw)
    checks = ((attempt_number(raw.get("attempt")) is None, "attempt_unresolved"), (unreadable(raw), "job_unreadable"))
    return Intake(raw, canonical(order_free(raw)), scope, values, run, now, foreign, frozenset(faults | unclear | {why for bad, why in checks if bad}),
                  all(map(_is_numbered, (raw, *listed_jobs(raw)))), pointers)


# --- the attempts of a side against each other -------------------------------------------------------------------------


def _apart(records: Sequence[Intake]) -> bool:
    """Is it one attempt, or one local receipt of hooks alone beside one CI run? Neither can be a retry of the other."""
    if len(records) != 2:
        return len(records) < 2
    local = [isinstance(r.raw.get("receipt"), OBJECT) for r in records]
    return sorted(local) == [False, True] and not listed_jobs(records[local.index(True)].raw) and records[local.index(False)].scope != "handoff"


def _uid(job: Raw) -> Optional[str]:
    return usable(claim(job.get("id")))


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


def admit(records: Iterable[Raw], side: Raw, subject: Mapping[str, str]) -> list[Intake]:
    """Every attempt of ``side`` in a stable order, each with all it fails."""
    wanted = expected(side)
    found = sorted((_vet(raw, wanted, subject) for raw in records), key=lambda r: r.order)
    if not _apart(list({r.order: r for r in found}.values())):
        found = [r if r.numbered else r._replace(faults=r.faults | {UNNUMBERED}) for r in found]
    return _linked(found)
