"""Normalized records of a verification-economics input: public names, times, obligations, jobs and their cases.

Everything here is supplied, untrusted data. A field that cannot be read is a reasoned gap on its record, never a
guess, and no raw name, message or document reaches a report except through `public_name`.
"""

from __future__ import annotations

import dataclasses
import json
import re
from typing import Any, Iterable, Mapping, NamedTuple, Optional

from ...foundation.ports import CaseReportParser, ReportParseError, is_finite_number
from ...foundation.registries import REPORT_PARSER_REGISTRY
from ...foundation.vocabulary import SENSITIVE_TEXT_RE, contains_holdout_reference, parse_iso

SCHEMA_VERSION = 1
SIDES: tuple[str, ...] = ("baseline", "proposed")
SCOPES: tuple[str, ...] = ("handoff", "pr", "push", "exhaustive", "release")
SCOPE_ALIASES = {"local": "handoff"}
LEVELS: tuple[str, ...] = ("command", "job", "target", "case")
SOURCES: tuple[str, ...] = ("harness", "ci", "command")
INPUT_KEYS: tuple[str, ...] = ("workload", "fixtures", "dependencies", "plan")
IDENTITY_KEYS: tuple[str, ...] = ("workflow", "job", "shard", "target")
WAIT_KEYS: tuple[str, ...] = ("queue_ms", "lock_wait_ms", "slot_wait_ms", "setup_ms", "execution_ms")
CANCEL_REASONS: tuple[str, ...] = ("superseded", "timeout", "owner", "infrastructure")
WITHHELD = "[withheld]"
MAX_MS = 10**15

_STATUS_WORDS = {
    "passed": ("passed", "pass", "success", "ok"),
    "failed": ("failed", "fail", "failure", "error", "timed_out", "startup_failure", "action_required"),
    "cancelled": ("cancelled", "canceled"),
    "skipped": ("skipped",),
    "quarantined": ("quarantined",),
    "not_run": ("not_run",),
    "not_applicable": ("not_applicable",),
}
_STATUS_OF = {word: status for status, words in _STATUS_WORDS.items() for word in words}
# Plain identifiers, with a matrix part only as ``axis=value``: free text (an address, a test parameter) never matches.
_PLAIN = r"[A-Za-z0-9_][A-Za-z0-9_.:+-]*"
_AXES = r"[A-Za-z0-9_.+-]+=[A-Za-z0-9_.+-]+(?:,[A-Za-z0-9_.+-]+=[A-Za-z0-9_.+-]+)*"
_PUBLIC_NAME_RE = re.compile(rf"{_PLAIN}(?:\[{_AXES}\][A-Za-z0-9_.:+-]*)?|{_AXES}")
_CASE_NAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
MAX_NAME = 120
# An identity value that was supplied but is unusable: it equals no usable one and is never read as absent.
INVALID = "\0"
_SHARD_RE = re.compile(r"[0-9]{1,4}/[0-9]{1,4}")
_PRIVATE_WORD_RE = re.compile(r"scenario|fixture|secret|passw|credential", re.IGNORECASE)


class EconomyInputError(ValueError):
    """The envelope is not a supported v1 input; the message is generated and never quotes the input."""


def require(ok: bool, message: str) -> None:
    if not ok:
        raise EconomyInputError(message)


def canonical(value: Any) -> str:
    """One stable text per JSON value: the only sort and equality key, so input order never decides anything."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def order_free(value: Any) -> Any:
    """``value`` with every list in one stable order, for inputs whose list order carries no meaning."""
    if isinstance(value, Mapping):
        return {str(key): order_free(item) for key, item in value.items()}
    return sorted((order_free(item) for item in value), key=canonical) if isinstance(value, list) else value


def public_name(value: Any) -> Optional[str]:
    """``value`` when it is a plain identifier that names no path, secret, scenario or fixture, else ``None``."""
    if not isinstance(value, str) or len(value) > MAX_NAME or ".." in value or not _PUBLIC_NAME_RE.fullmatch(value):
        return None
    if _PRIVATE_WORD_RE.search(value) or SENSITIVE_TEXT_RE.search(value) or contains_holdout_reference(value):
        return None
    return value


def public_shard(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return value if _SHARD_RE.fullmatch(value) else public_name(value) or WITHHELD


def text_or_none(value: Any) -> Optional[str]:
    """A usable identity string: non-blank and free of NUL; anything else is absent, never coerced."""
    return value if isinstance(value, str) and value.strip() and "\0" not in value else None


def identifier(value: Any) -> Optional[str]:
    """An identity value as text (providers number their ids), ``None`` when absent, `INVALID` when unusable."""
    if value is None:
        return None
    return str(value) if type(value) is int else text_or_none(value) or INVALID


def usable(value: Optional[str]) -> Optional[str]:
    return None if value == INVALID else value


def milliseconds(value: Any) -> Optional[float]:
    """A finite, nonnegative, representable number of ms (never a boolean), else ``None``."""
    return value if is_finite_number(value) and 0 <= value <= MAX_MS else None


def shown_ms(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    rounded = round(value, 3)
    return int(rounded) if rounded == int(rounded) else rounded


class Instant(NamedTuple):
    """One point on a timeline: relative ms, or UTC when it came from a timestamp."""

    ms: Optional[float]
    utc: bool = False
    bad: bool = False


def _iso_ms(value: Any) -> Optional[float]:
    try:
        return milliseconds(parse_iso(value).timestamp() * 1000) if isinstance(value, str) else None
    except (ValueError, OverflowError):
        return None


def instant(raw: Mapping[str, Any], ms_key: str, iso_key: str) -> Instant:
    """The instant under ``ms_key`` or ``iso_key``; both at once, or an unusable value, is ``bad``."""
    given = [key for key in (ms_key, iso_key) if raw.get(key) is not None]
    if not given:
        return Instant(None)
    utc = given[0] == iso_key
    value = _iso_ms(raw[iso_key]) if utc else milliseconds(raw[ms_key])
    return Instant(None, utc, True) if len(given) > 1 or value is None else Instant(value, utc)


class Interval(NamedTuple):
    start: float
    end: float
    utc: bool


def interval(raw: Mapping[str, Any]) -> tuple[Optional[Interval], bool]:
    """``(interval, bad)`` of a job or attempt: both ends on one timeline and in order, or no interval."""
    start, end = instant(raw, "start_ms", "started_at"), instant(raw, "end_ms", "completed_at")
    if start.ms is None or end.ms is None:
        return None, start.bad or end.bad
    if start.utc != end.utc or end.ms < start.ms:
        return None, True
    return Interval(start.ms, end.ms, start.utc), False


def completion(raw: Mapping[str, Any], span: Optional[Interval]) -> Instant:
    """When a job ended, known even without its start; an end its own start contradicts is not."""
    end, start = instant(raw, "end_ms", "completed_at"), instant(raw, "start_ms", "started_at")
    disputed = span is None and start.ms is not None and end.ms is not None
    return Instant(None, False, True) if disputed else end


def _word_status(value: Any) -> str:
    return _STATUS_OF.get(value.lower(), "unknown") if isinstance(value, str) else "unknown"


def _flag_status(ok: Any) -> str:
    return "unknown" if not isinstance(ok, bool) else "passed" if ok else "failed"


def _exit_status(code: Any) -> str:
    return "unknown" if type(code) is not int else "failed" if code else "passed"


_OUTCOME_READERS = {"outcome": _word_status, "conclusion": _word_status, "ok": _flag_status, "exit_code": _exit_status}


def status_of(raw: Mapping[str, Any]) -> tuple[str, Optional[str]]:
    """``(status, reason)`` from every outcome field present; fields that disagree prove nothing."""
    found = {read(raw[key]) for key, read in _OUTCOME_READERS.items() if raw.get(key) is not None}
    if len(found) > 1:
        return "unknown", "conflicting_evidence"
    status = next(iter(found), "unknown")
    return status, "result_not_reported" if status == "unknown" else None


CaseKey = tuple[str, str]
CaseResults = Mapping[CaseKey, tuple[str, ...]]
Identity = tuple[Optional[str], ...]


@dataclasses.dataclass(frozen=True)
class Job:
    """One observed job. ``allocated`` is False when the runner, parent or id it names is unusable or disputed."""

    identity: Identity
    uid: Optional[str]
    parent: Optional[str]
    runner: Optional[str]
    status: str
    reason: Optional[str]
    span: Optional[Interval]
    end: Instant
    bad_time: bool
    allocated: bool
    cases: Optional[CaseResults]
    quarantined: frozenset[CaseKey]
    case_reason: Optional[str]
    waits: Mapping[str, float]
    batch: Optional[int]
    notes: tuple[str, ...] = ()


def case_key(raw: Any) -> Optional[CaseKey]:
    if not isinstance(raw, Mapping):
        return None
    classname, name = raw.get("classname", ""), text_or_none(raw.get("name"))
    return (classname, name) if isinstance(classname, str) and name is not None else None


def _quarantined(raw: Mapping[str, Any]) -> tuple[frozenset[CaseKey], bool]:
    """``(cases, unreadable)`` of the quarantine list, a fact beside each case's own outcome."""
    listed = raw.get("quarantined_cases")
    keys = [case_key(item) for item in listed] if isinstance(listed, list) else [None] if listed is not None else []
    return frozenset(key for key in keys if key is not None), None in keys


def _read_cases(raw: Mapping[str, Any]) -> tuple[Optional[CaseResults], Optional[str]]:
    """``(outcomes by structured case name, reason)`` of a job's literal ``junit_xml``."""
    text = raw.get("junit_xml")
    if text is None:
        return None, "case_evidence_missing"
    parser = REPORT_PARSER_REGISTRY.get("junit")
    if not isinstance(text, str) or not isinstance(parser, CaseReportParser):
        return None, "case_evidence_invalid"
    try:
        rows = parser.cases(text.encode("utf-8"))
    except (ReportParseError, UnicodeEncodeError):
        return None, "case_evidence_invalid"
    found: dict[CaseKey, tuple[str, ...]] = {}
    for classname, name, outcome in rows:
        if name is not None:
            key = (classname or "", name)
            found[key] = (*found.get(key, ()), _word_status(outcome))
    return found, None


def _seconds(value: Any) -> Optional[float]:
    ms = milliseconds(value)
    return None if ms is None else milliseconds(ms * 1000)


def _waits(raw: Mapping[str, Any], span: Optional[Interval]) -> dict[str, float]:
    """Known explanatory durations: never added to a total. The v5 receipt fields are read when present."""
    host = raw.get("host")
    aliases = {"slot_wait_ms": _seconds(raw.get("resource_wait_s")), "execution_ms": _seconds(raw.get("duration_s")),
               "lock_wait_ms": _seconds(host.get("lock_wait_s")) if isinstance(host, Mapping) else None}
    queued = instant(raw, "queued_ms", "created_at")
    if span is not None and queued.ms is not None and queued.utc == span.utc and queued.ms <= span.start:
        aliases["queue_ms"] = span.start - queued.ms
    found = {key: milliseconds(raw[key]) if raw.get(key) is not None else aliases.get(key) for key in WAIT_KEYS}
    return {key: value for key, value in found.items() if value is not None}


def read_job(raw: Mapping[str, Any], workflow: Optional[str]) -> Job:
    status, reason = status_of(raw)
    span, bad = interval(raw)
    cases, case_reason = _read_cases(raw)
    batch = raw.get("batch")
    named, name, shard, target = (identifier(raw.get(key)) for key in ("workflow", "name", "shard", "target"))
    uid, parent, runner = (identifier(raw.get(key)) for key in ("id", "parent", "runner_id"))
    quarantined, unreadable = _quarantined(raw)
    return Job((named or workflow, name, shard, target), usable(uid), usable(parent), usable(runner), status, reason,
               span, completion(raw, span), bad, INVALID not in (uid, parent, runner), cases, quarantined, case_reason,
               _waits(raw, span), batch if type(batch) is int and batch > 0 else None,
               ("quarantine_unreadable",) if unreadable else ())


RECEIPT_ROWS: tuple[str, ...] = ("required_hooks", "hook_results", "optional_hook_results")


def receipt_jobs(receipt: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The raw jobs of a Mechanical Verification receipt: hook wall times explain, they never measure a runner."""
    def rows(key: str) -> list[Any]:
        value = receipt.get(key)
        return value if isinstance(value, list) else []

    timing = ("duration_s", "resource_wait_s", "host", "batch")
    jobs = [{"name": r.get("name"), "ok": r.get("ok"), **{k: r[k] for k in timing if k in r}}
            for r in (*rows("hook_results"), *rows("optional_hook_results")) if isinstance(r, Mapping)]
    jobs += [{"name": name, "outcome": "not_run"} for name in rows("not_run_hooks")]
    seen = {canonical(job["name"]) for job in jobs}
    declared = [r.get("name") for r in rows("required_hooks") if isinstance(r, Mapping)]
    return jobs + [{"name": name} for name in declared if canonical(name) not in seen]


@dataclasses.dataclass(frozen=True)
class Case:
    key: CaseKey
    label: str


@dataclasses.dataclass(frozen=True)
class Obligation:
    raw_id: str
    label: str
    source: Optional[str]
    trigger: Optional[str]
    stage: Optional[str]
    scope: Optional[str]
    required: Optional[bool]
    level: Optional[str]
    identity: Identity
    cases: tuple[Case, ...]
    problem: Optional[str]
    conditional: bool
    change: Optional[str] = None

    @property
    def owed(self) -> bool:
        """Unknown requiredness is owed until the owner says otherwise."""
        return self.required is not False


def _member(value: Any, allowed: tuple[str, ...]) -> Optional[str]:
    return value if isinstance(value, str) and value in allowed else None


def read_scope(value: Any) -> Optional[str]:
    return _member(SCOPE_ALIASES.get(value, value) if isinstance(value, str) else None, SCOPES)


def _read_case_roster(value: Any) -> Optional[tuple[Case, ...]]:
    """The declared cases, sorted and labelled; ``None`` when any entry is unusable or repeated."""
    if value is None:
        return ()
    keys = [case_key(item) for item in value] if isinstance(value, list) and value else [None]
    known = sorted(key for key in keys if key is not None)
    if len(known) != len(keys) or len(set(known)) != len(known):
        return None
    labels = [_case_label(f"{cls}.{name}" if cls else name) for cls, name in known]
    return tuple(Case(key, label if label and labels.count(label) == 1 else f"case#{i}")
                 for i, (key, label) in enumerate(zip(known, labels, strict=True), 1))


def _case_label(joined: str) -> Optional[str]:
    """A parameter may hold fixture data, so only a name without one is shown."""
    return public_name(joined) if _CASE_NAME_RE.fullmatch(joined) else None


def _problem(scope: Optional[str], trigger: Optional[str], identity: Identity, level: Optional[str],
             cases: Optional[tuple[Case, ...]]) -> Optional[str]:
    checks = ((scope is None, "unresolved_scope"), (trigger == INVALID, "unresolved_trigger"),
              (identity[1] is None or INVALID in identity, "unresolved_identity"),
              (cases is None or level is None or (level == "case") != bool(cases), "unresolved_precision"),
              (level == "target" and identity[3] is None, "unresolved_precision"))
    return next((reason for bad, reason in checks if bad), None)


def read_obligation(raw: Mapping[str, Any], label: str, change: Optional[str] = None) -> Obligation:
    cases = _read_case_roster(raw.get("cases"))
    level = _member(raw.get("level", "case" if cases else "job"), LEVELS)
    scope = read_scope(raw.get("scope"))
    required, trigger = raw.get("required"), identifier(raw.get("trigger"))
    stage = raw.get("stage", raw.get("scope"))
    identity = tuple(identifier(raw.get(key)) for key in IDENTITY_KEYS)
    return Obligation(raw["id"], label, _member(raw.get("source"), SOURCES), trigger,
                      read_scope(stage) or text_or_none(stage), scope,
                      required if isinstance(required, bool) else None, level, identity, cases or (),
                      _problem(scope, trigger, identity, level, cases), raw.get("condition") == "unresolved", change)


def usable_rows(rows: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    """The obligation entries with a usable id, by id; a repeated id is ambiguous, so the whole input is refused."""
    usable = [r for r in rows if isinstance(r, Mapping) and text_or_none(r.get("id")) is not None]
    found = {r["id"]: r for r in usable}
    require(len(found) == len(usable), "obligation ids must be unique")
    return found


def read_obligations(prior: Mapping[str, Mapping[str, Any]],
                     head: Mapping[str, Mapping[str, Any]]) -> list[Obligation]:
    """Every prior obligation plus the ones only ``head`` declares (``added``), in id order."""
    merged = {**head, **prior}
    return [read_obligation(merged[key], public_name(key) or f"obligation#{i}", None if key in prior else "added")
            for i, key in enumerate(sorted(merged), 1)]
