"""Normalized records of a verification-economics input: public names, times, obligations, jobs and their cases.

Everything here is supplied, untrusted data. A field that cannot be read is a reasoned gap on its record, never a
guess, and no raw name, message or document reaches a report except through `public_name`.
"""

from __future__ import annotations

import dataclasses
import hashlib
import itertools
import json
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any, Iterable, NamedTuple, Optional, Sequence, TypeVar

from ...foundation.ports import CaseReportParser, ReportParseError, is_finite_number
from ...foundation.registries import REPORT_PARSER_REGISTRY
from ...foundation.vocabulary import SENSITIVE_TEXT_RE, contains_holdout_reference, iso_epoch_ms_or_none

T = TypeVar("T")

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
# One whose record says that it is not known: no default and no other fact of that record stands in for it.
UNKNOWN = "\0unknown"
# What stands for no value once any brackets or marks around it are gone; "" is one made of such marks alone.
_PLACEHOLDERS = frozenset({"", "unknown", "none", "null", "nil", "undefined", "n/a", "na", "tbd", "tba", "missing", "unset", "unspecified"})
_AROUND_RE = re.compile(r"^[\W_]+|[\W_]+$")
# Letters, marks and symbols that count as printable and show nothing: fillers, joiners and variation selectors.
_BLANK_RE = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")
MAX_DEPTH = 64
# A case that passed only after a failure recorded inside the same report.
FLAKY = "flaky"
# A case listed as clean in a suite whose own totals say more cases failed or did not run than it lists.
CONTRADICTED = "contradicted"
_SHARD_RE = re.compile(r"[0-9]{1,4}/[0-9]{1,4}")
_PRIVATE_WORD_RE = re.compile(r"scenario|fixture|secret|passw|credential", re.IGNORECASE)


class EconomyInputError(ValueError):
    """The envelope is not a supported v1 input; the message is generated and never quotes the input."""


def require(ok: bool, message: str) -> None:
    if not ok:
        raise EconomyInputError(message)


OBJECT = (dict, Mapping)  # the plain class first: the abstract one alone is far slower to ask about
_SCALARS = frozenset({str, int, float, bool, type(None)})  # told apart by class first: most nodes of an input are one


def nested(level: Iterable[Any]) -> list[Any]:
    """Every item directly inside the objects and lists of ``level``."""
    return [item for node in level if node.__class__ not in _SCALARS and isinstance(node, (dict, list, Mapping))
            for item in (node if isinstance(node, list) else node.values())]


def require_shallow(document: Any) -> None:
    """Refuse nesting that a recursive reader could fail on, before any of them sees it."""
    level = [document]
    for _ in range(MAX_DEPTH):
        level = nested(level)
        if not level:
            return
    raise EconomyInputError(f"the input nests deeper than {MAX_DEPTH} levels")


_ENCODE = json.JSONEncoder(sort_keys=True, separators=(",", ":"), default=str).encode  # built once: it is called for every comparison


def canonical(value: Any) -> str:
    """One stable text per JSON value: the only sort and equality key, so input order never decides anything."""
    return _ENCODE(value)


def one(values: Iterable[Optional[T]]) -> tuple[Optional[T], bool]:
    """``(the only known value, conflict)`` of a field several records state. A conflict yields no value, so every
    record of one thing is merged in a single step: a value already withdrawn would read as one never stated."""
    given = [v for v in values if v is not None]
    if len(given) < 2:
        return (given[0] if given else None), False
    if all(v.__class__ is str for v in given):  # by far the most common kind, which needs no other key than itself
        return (given[0], False) if len({*given}) == 1 else (None, True)
    known = {canonical(v): v for v in given}
    return (next(iter(known.values())), False) if len(known) == 1 else (None, len(known) > 1)


def order_free(value: Any) -> Any:
    """``value`` with every list in one stable order: a tie-break between records, never an equality of policies."""
    if value.__class__ in _SCALARS:
        return value
    if isinstance(value, OBJECT):
        return {str(key): order_free(item) for key, item in value.items()}
    return sorted((order_free(item) for item in value), key=canonical) if isinstance(value, list) else value


def public_name(value: Any) -> Optional[str]:
    """``value`` when it is a plain identifier that names no path, secret, scenario or fixture, else ``None``."""
    if not isinstance(value, str) or len(value) > MAX_NAME or ".." in value or not _PUBLIC_NAME_RE.fullmatch(value):
        return None
    if _PRIVATE_WORD_RE.search(value) or SENSITIVE_TEXT_RE.search(value) or contains_holdout_reference(value):
        return None
    return value


class Private:
    """The branch names an input states: matched, never shown. A name is hidden wherever it is a word of its own, and one
    that is distinctive (it has a separator, or is long) wherever it occurs at all."""

    def __init__(self, names: Iterable[str] = ()) -> None:
        self.names = frozenset(names)
        parts = [re.escape(name) if not name.isalnum() or len(name) >= 8 else rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])"
                 for name in sorted(self.names)]
        self._found = re.compile("|".join(parts) or r"(?!)", re.IGNORECASE)

    def __contains__(self, text: Any) -> bool:
        return isinstance(text, str) and self._found.search(text) is not None


NO_BRANCHES = Private()


def opaque(kind: str, value: Any) -> str:
    """A stable opaque name for text that is not shown: the same text keeps it wherever it is listed."""
    return f"{kind}-{hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()[:12]}"


def shown_name(value: Optional[str], private: Private) -> Optional[str]:
    """How a report shows a supplied name: itself, an opaque branch reference, or withheld."""
    return None if value is None else opaque("branch", value) if value in private else public_name(value) or WITHHELD


def public_shard(value: Optional[str], private: Private = NO_BRANCHES) -> Optional[str]:
    return value if value is not None and value not in private and _SHARD_RE.fullmatch(value) else shown_name(value, private)


@lru_cache(maxsize=1024)  # one input states the same few identities over and over
def _visible(value: str) -> str:
    """What a reader sees of ``value``: no control, format or zero-width characters, and no blanks around it."""
    if value.isascii() and value.isprintable():
        return value.strip()
    return _BLANK_RE.sub("", "".join(c for c in value if c.isprintable())).strip()


def text_or_none(value: Any) -> Optional[str]:
    """A usable identity string: something visible and free of NUL; anything else is absent, never coerced."""
    return value if isinstance(value, str) and "\0" not in value and _visible(value) else None


def identifier(value: Any) -> Optional[str]:
    """An identity value as text (providers number their ids), ``None`` when absent, `INVALID` when unusable."""
    if value is None:
        return None
    return str(value) if type(value) is int else text_or_none(value) or INVALID


@lru_cache(maxsize=1024)
def _names_nothing(value: str) -> bool:
    shown = _visible(value)
    return bool(shown) and _AROUND_RE.sub("", shown).lower() in _PLACEHOLDERS


def is_placeholder(value: Any) -> bool:
    return isinstance(value, str) and _names_nothing(value)


def claim(value: Any) -> Optional[str]:
    """What a record says of an identity or binding: ``None`` (absent), `UNKNOWN`, `INVALID` or the value itself."""
    return None if value is None else UNKNOWN if is_placeholder(value) else identifier(value)


def claim_of(raw: Mapping[str, Any], key: str) -> Optional[str]:
    """What ``raw`` says under ``key``: a key that is there with a null says that the value is unknown."""
    return None if key not in raw else UNKNOWN if raw[key] is None else claim(raw[key])


def text_claim(value: Any) -> str:
    """A supplied text identifier, `UNKNOWN` for a null or a placeholder, `INVALID` for anything else."""
    return UNKNOWN if value is None or is_placeholder(value) else text_or_none(value) or INVALID


def usable(value: Optional[str]) -> Optional[str]:
    return None if value in (INVALID, UNKNOWN) else value


def milliseconds(value: Any) -> Optional[float]:
    """A finite, nonnegative, representable number of ms (never a boolean), else ``None``."""
    return value if is_finite_number(value) and 0 <= value <= MAX_MS else None


SHOWN_DIGITS = 3  # decimals of a ms


def shown_ms(value: Optional[float]) -> Optional[float]:
    if value is None:
        return None
    rounded = round(value, SHOWN_DIGITS)
    return int(rounded) if rounded == int(rounded) else rounded


class Instant(NamedTuple):
    """One point on a timeline: relative ms, or UTC when it came from a timestamp."""

    ms: Optional[float]
    utc: bool = False
    bad: bool = False


DISPUTED = Instant(None, False, True)


def instant(raw: Mapping[str, Any], ms_key: str, iso_key: str) -> Instant:
    """The instant under ``ms_key`` or ``iso_key``; both at once, or an unusable value, is ``bad``."""
    given = [key for key in (ms_key, iso_key) if raw.get(key) is not None]
    if not given:
        return Instant(None)
    utc = given[0] == iso_key
    value = milliseconds(iso_epoch_ms_or_none(raw[iso_key]) if utc else raw[ms_key])
    return Instant(None, utc, True) if len(given) > 1 or value is None else Instant(float(value), utc)


def stated_points(raw: Mapping[str, Any], ms_key: str, iso_key: str) -> frozenset[Instant]:
    """Every usable time stated under either key. When both are, no instant is known, yet each still limits what is on
    its own timeline: they are marked ``bad``, as one of them is no sign of work on another timeline."""
    if raw.get(ms_key) is None or raw.get(iso_key) is None:
        return points(instant(raw, ms_key, iso_key))
    given = points(instant({ms_key: raw[ms_key]}, ms_key, iso_key), instant({iso_key: raw[iso_key]}, ms_key, iso_key))
    return frozenset(point._replace(bad=True) for point in given) if len(given) > 1 else given


def bounds_of(raw: Mapping[str, Any]) -> tuple[frozenset[Instant], frozenset[Instant]]:
    """Every start and every end a job or attempt states."""
    return stated_points(raw, "start_ms", "started_at"), stated_points(raw, "end_ms", "completed_at")


class Interval(NamedTuple):
    start: float
    end: float
    utc: bool


def ends_of(raw: Mapping[str, Any]) -> tuple[Instant, Instant]:
    """The start and end a job or attempt states, each known without the other."""
    return instant(raw, "start_ms", "started_at"), instant(raw, "end_ms", "completed_at")


def ordered(start: Instant, end: Instant) -> tuple[Instant, Instant]:
    """Both ends of one interval as given, or both disputed when they contradict each other."""
    apart = start.ms is not None and end.ms is not None and (start.utc != end.utc or end.ms < start.ms)
    return (DISPUTED, DISPUTED) if apart else (start, end)


def span_of(start: Instant, end: Instant) -> Optional[Interval]:
    return None if start.ms is None or end.ms is None else Interval(start.ms, end.ms, start.utc)


def _word_status(value: Any) -> str:
    return _STATUS_OF.get(value.lower(), "unknown") if isinstance(value, str) else "unknown"


def _flag_status(ok: Any) -> str:
    return "unknown" if not isinstance(ok, bool) else "passed" if ok else "failed"


def _exit_status(code: Any) -> str:
    return "unknown" if type(code) is not int else "failed" if code else "passed"


_OUTCOME_READERS = {"outcome": _word_status, "conclusion": _word_status, "ok": _flag_status, "exit_code": _exit_status}


def status_of(raw: Mapping[str, Any]) -> tuple[str, Optional[str]]:
    """``(status, reason)`` from every outcome field present; fields that disagree prove nothing, and one that is not
    understood is kept apart from none at all."""
    found = {read(raw[key]) for key, read in _OUTCOME_READERS.items() if raw.get(key) is not None}
    if len(found) > 1:
        return "unknown", "conflicting_evidence"
    if not found:
        return "unknown", "result_not_reported"
    status = next(iter(found))
    return status, "result_unrecognized" if status == "unknown" else None


def says(raw: Mapping[str, Any], status: str) -> bool:
    """Does any outcome field report ``status``, whatever the others say?"""
    return any(read(raw[key]) == status for key, read in _OUTCOME_READERS.items() if raw.get(key) is not None)


CaseKey = tuple[str, str]
CaseResults = Mapping[CaseKey, tuple[str, ...]]
Identity = tuple[Optional[str], ...]


NAMELESS: CaseKey = ("", "")  # every row that names no case

Fault = tuple[Optional[CaseKey], str]  # a case (``None`` for the job itself) and what was reported against it


@dataclasses.dataclass(frozen=True)
class Job:
    """What one record states of a job, or, once `reconcile` has settled it, what one attempt may rely on of that
    physical job. ``allocated`` is False when the runner, parent or id it names is unusable or disputed. ``detail``
    explains its time and never adds to it; ``None`` there marks one that is not shown. ``starts``, ``ends`` and
    ``faults`` keep every time and adverse result any record states, whatever becomes of the time or result itself."""

    identity: Identity
    uid: Optional[str]
    parent: Optional[str]
    runner: Optional[str]
    status: str
    reason: Optional[str]
    start: Instant
    end: Instant
    allocated: bool
    cases: Optional[CaseResults]
    quarantined: frozenset[CaseKey]
    case_reason: Optional[str]
    detail: Mapping[str, Optional[float]]
    names: frozenset[Identity]  # every identity its records state
    starts: frozenset[Instant]
    ends: frozenset[Instant]
    faults: frozenset[Fault]
    worked: bool = False  # it reports a positive execution time, or a copy of it any sign that it ran, but not when
    denied: bool = False  # some record of it says that it did not run, whatever any other says
    optional: bool = False  # only a hook that its receipt calls optional reported it
    hook: bool = False  # it is a hook of a receipt, whose times are no measure of a runner
    rumours: frozenset[Fault] = frozenset()  # adverse results that only a reference to it states: open, not proven
    notes: tuple[str, ...] = ()
    execution: str = ""  # the physical job, by its run, original round and id
    number: Optional[int] = None  # the attempt that ran it
    reused: bool = False  # this attempt only lists it again

    @property
    def signalled(self) -> bool:
        """Does anything it reports show that it ran, whatever it says? A case report that cannot be read may."""
        return self.worked or bool(self.starts or self.ends or self.cases) or self.bad_time or self.case_reason == "case_evidence_invalid"

    @property
    def executed(self) -> bool:
        return self.status in ("passed", "failed") or self.status == "not_run" and self.signalled

    @property
    def span(self) -> Optional[Interval]:
        return span_of(self.start, self.end)

    @property
    def bad_time(self) -> bool:
        return self.start.bad or self.end.bad


def case_key(raw: Any) -> Optional[CaseKey]:
    if not isinstance(raw, OBJECT):
        return None
    classname, name = raw.get("classname", ""), usable(text_claim(raw.get("name")))
    return (classname, name) if name is not None and (classname == "" or usable(text_claim(classname)) is not None) else None


def _quarantined(raw: Mapping[str, Any]) -> tuple[frozenset[CaseKey], bool]:
    """``(cases, unreadable)`` of the quarantine list, a fact beside each case's own outcome."""
    listed = raw.get("quarantined_cases")
    keys = [case_key(item) for item in listed] if isinstance(listed, list) else [None] if listed is not None else []
    return frozenset(key for key in keys if key is not None), None in keys


def _read_cases(raw: Mapping[str, Any]) -> tuple[Optional[CaseResults], Optional[str]]:
    """``(outcomes by structured case name, reason)`` of a job's literal ``junit_xml``. A row without a name is no owed
    case, but still shows that something ran and what came of it; nor is one whose name or class is a placeholder."""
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
        key = case_key({"classname": classname or "", "name": name}) or NAMELESS
        found[key] = (*found.get(key, ()), outcome if outcome in (FLAKY, CONTRADICTED) else _word_status(outcome))
    return found, None


def _seconds(value: Any) -> Optional[float]:
    ms = milliseconds(value)
    return None if ms is None else milliseconds(ms * 1000.0)


def _detail(raw: Mapping[str, Any], start: Instant) -> dict[str, Optional[float]]:
    """Known explanatory durations and the batch, never added to a total; ``None`` for one supplied but
    unusable, or stated twice with different values. The v5 receipt fields are read when present."""
    host = raw.get("host")
    aliases = {"slot_wait_ms": raw.get("resource_wait_s"), "execution_ms": raw.get("duration_s"),
               "lock_wait_ms": host.get("lock_wait_s") if isinstance(host, OBJECT) else None}
    found = {key: _seconds(value) for key, value in aliases.items() if value is not None}
    queued = instant(raw, "queued_ms", "created_at")
    if queued.bad:
        found["queue_ms"] = None
    elif start.ms is not None and queued.ms is not None and queued.utc == start.utc and queued.ms <= start.ms:
        found["queue_ms"] = start.ms - queued.ms  # a job listed again may be created after it started: no queue then
    for key in WAIT_KEYS:
        if raw.get(key) is not None:
            value = milliseconds(raw[key])
            found[key] = value if found.get(key, value) == value else None
    batch = raw.get("batch")
    if batch is not None:
        found["batch"] = batch if type(batch) is int and batch > 0 else None
    return found


def _faults(failed: bool, cases: Optional[CaseResults], quarantined: frozenset[CaseKey]) -> frozenset[Fault]:
    """Every adverse result one record states, case by case."""
    found: set[Fault] = {(key, "failed" if word in ("failed", FLAKY) else word)
                         for key, words in (cases or {}).items() for word in words if word not in ("passed", CONTRADICTED)}
    found |= {(key, "quarantined") for key in quarantined}
    return frozenset(found | ({(None, "failed")} if failed else set()))


def points(*given: Instant) -> frozenset[Instant]:
    return frozenset(point for point in given if point.ms is not None)


def attempt_number(value: Any) -> Optional[int]:
    return value if type(value) is int and 0 < value < 10**9 else None


def positive_time(raw: Mapping[str, Any]) -> bool:
    """Does the record state a positive execution time, in either unit?"""
    return any(bool(milliseconds(raw.get(key))) for key in ("execution_ms", "duration_s"))


def read_job(raw: Mapping[str, Any], workflow: Optional[str] = None, hook: bool = False) -> Job:
    """One job record as stated, of an attempt of ``workflow``: `reconcile` settles it with every other record of it."""
    status, reason = status_of(raw)
    (start, end), (starts, ends) = ends_of(raw), bounds_of(raw)
    cases, case_reason = _read_cases(raw)
    identity = (workflow or claim_of(raw, "workflow"), claim(raw.get("name")), claim_of(raw, "shard"), claim_of(raw, "target"))
    named = [claim_of(raw, key) for key in ("id", "parent", "runner_id")]
    uid, parent, runner = map(usable, named)
    quarantined, unreadable = _quarantined(raw)
    detail = _detail(raw, start)
    checks = ((unreadable, "quarantine_unreadable"), (None in detail.values(), "detail_unreadable"))
    return Job(identity, uid, parent, runner, status, reason, start, end,
               not {INVALID, UNKNOWN} & {*named}, cases, quarantined, case_reason, detail,
               frozenset([identity]), starts, ends, _faults(says(raw, "failed"), cases, quarantined), positive_time(raw),
               says(raw, "not_run"), hook and raw.get("optional") is True, hook,
               notes=tuple(note for found, note in checks if found))


RECEIPT_ROWS: tuple[str, ...] = ("required_hooks", "hook_results", "optional_hook_results")
# What a hook row may state besides its name: every outcome field, the part of the check it is of, its binding context, its explanatory times and every
# other sign that it ran.
_HOOK_FACTS = (*_OUTCOME_READERS, *IDENTITY_KEYS[2:], "head_sha", "base_sha", "journey_base_sha", "policy_version", "runner_profile", "inputs",
               "workflow", "trigger", "repository", "repo", "change", "pr_number", "branch", "duration_s", "resource_wait_s",
               "host", "batch", "execution_ms", "start_ms", "end_ms", "started_at", "completed_at", "junit_xml", "quarantined_cases")


def receipt_jobs(receipt: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The raw jobs of a Mechanical Verification receipt: hook wall times explain, they never measure a runner. ``ok`` is
    the verdict of the whole hook (its report gate and reruns too), so a clean exit of its command does not dispute it. A
    pass of an optional hook, or of one of another kind, is none of the required hook that has the same name: it is left
    out beside one the receipt declares or reports, and else marked ``optional``."""
    def rows(key: str) -> list[Any]:
        value = receipt.get(key)
        return value if isinstance(value, list) else []

    def stated(row: Mapping[str, Any]) -> dict[str, Any]:
        gated = row.get("ok") is False and _exit_status(row.get("exit_code")) == "passed"
        return {k: row[k] for k in _HOOK_FACTS if k in row and not (gated and k == "exit_code")}

    kinds: dict[str, list[Any]] = {}
    declared = [r for r in rows("required_hooks") if isinstance(r, OBJECT)]
    for hook in declared:
        if hook.get("optional") is not True:
            kinds.setdefault(canonical(hook.get("name")), []).append(hook.get("kind"))
    spared = {canonical(r.get("name")) for r in declared} - {*kinds}  # what the receipt declares as optional alone
    found = [(r, canonical(r.get("name")), key == "optional_hook_results" or r.get("optional", False) is not False or canonical(r.get("name")) in spared)
             for key in RECEIPT_ROWS[1:] for r in rows(key) if isinstance(r, OBJECT)]
    owed = {*kinds, *(name for _, name, optional in found if not optional)}

    def result(row: Mapping[str, Any], name: str, optional: bool) -> dict[str, Any]:
        facts, wanted = stated(row), kinds.get(name, [])
        other = optional or bool(wanted) and "kind" in row and None not in wanted and row["kind"] not in wanted
        lent = name in owed and other and status_of(facts)[0] == "passed"
        return {"name": row.get("name"), "optional": optional, **{k: v for k, v in facts.items() if not (lent and k in _OUTCOME_READERS)}}

    jobs = [result(*row) for row in found] + [{"name": name, "outcome": "not_run"} for name in rows("not_run_hooks")]
    seen = {canonical(job["name"]) for job in jobs}
    return jobs + [{key: r[key] for key in IDENTITY_KEYS[2:] if key in r} | {"name": r.get("name")} for r in declared if canonical(r.get("name")) not in seen]


@dataclasses.dataclass(frozen=True)
class Case:
    key: CaseKey
    label: str


@dataclasses.dataclass(frozen=True)
class Obligation:
    """One owed or optional check. ``origin`` is the declared id: what a head newly asks under a prior id is a row of
    its own with that same origin. ``ruled_by`` is the prior id whose exclusion rules cover it: none for work that the
    prior inventory did not hold."""

    raw_id: str
    origin: str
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
    ruled_by: Optional[str]
    change: Optional[str] = None
    contested: bool = False  # another row asks for the same job on another event
    restaged: bool = False  # it is the prior row's very job asked for at another stage, which no record tells apart

    @property
    def owed(self) -> bool:
        """Unknown requiredness is owed until the owner says otherwise."""
        return self.required is not False


def _member(value: Any, allowed: tuple[str, ...]) -> Optional[str]:
    return value if isinstance(value, str) and value in allowed else None


def read_scope(value: Any) -> Optional[str]:
    return _member(SCOPE_ALIASES.get(value, value) if isinstance(value, str) else None, SCOPES)


def _read_case_roster(value: Any, private: Private) -> Optional[tuple[Case, ...]]:
    """The declared cases, sorted and labelled; ``None`` when any entry is unusable or repeated."""
    if value is None:
        return ()
    keys = [case_key(item) for item in value] if isinstance(value, list) and value else [None]
    known = sorted(key for key in keys if key is not None)
    if len(known) != len(keys) or len(set(known)) != len(known):
        return None
    labels = [_case_label(f"{cls}.{name}" if cls else name, private) for cls, name in known]
    return tuple(Case(key, label if label and labels.count(label) == 1 else f"case#{i}")
                 for i, (key, label) in enumerate(zip(known, labels, strict=True), 1))


def _case_label(joined: str, private: Private) -> Optional[str]:
    """A parameter may hold fixture data, so only a name without one is shown, and none that holds a branch name."""
    return public_name(joined) if _CASE_NAME_RE.fullmatch(joined) and joined not in private else None


def unusable_row(raw: Mapping[str, Any]) -> list[str]:
    """What an obligation states that cannot be used, or leaves out although every one needs it. A row that says of itself
    that it does not know a part of its identity is not one that has no such part."""
    checks = ((usable(_event_claim(raw, "trigger")) is None and "trigger" in raw, "unresolved_trigger"),
              (not {INVALID, UNKNOWN}.isdisjoint(_owed_identity(raw)), "unresolved_identity"),
              (_member(raw.get("source"), SOURCES) is None, "unresolved_source"), (_read_stage(raw.get("stage")) is None, "unresolved_stage"),
              (_read_case_roster(raw.get("cases"), NO_BRANCHES) is None, "unresolved_precision"))
    return [code for bad, code in checks if bad]


def _event_claim(raw: Mapping[str, Any], key: str) -> Optional[str]:
    """The trigger or workflow a row names, which is text and never a number."""
    return text_claim(raw[key]) if key in raw else None


def _owed_identity(raw: Mapping[str, Any]) -> Identity:
    return (_event_claim(raw, "workflow"), *(claim_of(raw, key) for key in IDENTITY_KEYS[1:]))


def _read_stage(value: Any) -> Optional[str]:
    return read_scope(value) or usable(text_claim(value))


def _problem(source: Optional[str], stage: Optional[str], scope: Optional[str], trigger: Optional[str], identity: Identity,
             level: Optional[str], cases: Optional[tuple[Case, ...]]) -> Optional[str]:
    checks = ((scope is None, "unresolved_scope"), (source is None, "unresolved_source"), (stage is None, "unresolved_stage"), (trigger in (INVALID, UNKNOWN), "unresolved_trigger"),
              (identity[1] is None or bool({INVALID, UNKNOWN} & {*identity}), "unresolved_identity"),
              (cases is None or level is None or (level == "case") != bool(cases), "unresolved_precision"),
              (level == "target" and identity[3] is None, "unresolved_precision"))
    return next((reason for bad, reason in checks if bad), None)


def read_obligation(raw: Mapping[str, Any], label: str, private: Private = NO_BRANCHES, change: Optional[str] = None) -> Obligation:
    cases = _read_case_roster(raw.get("cases"), private)
    level = _member(raw.get("level", "case" if cases else "job"), LEVELS)
    scope = read_scope(raw.get("scope"))
    required, trigger, identity = raw.get("required"), _event_claim(raw, "trigger"), _owed_identity(raw)
    source, stage = _member(raw.get("source"), SOURCES), _read_stage(raw.get("stage"))
    return Obligation(raw["id"], raw["id"], label, source, trigger, stage, scope,
                      required if isinstance(required, bool) else None, level, identity, cases or (),
                      _problem(source, stage, scope, trigger, identity, level, cases), raw.get("condition") == "unresolved",
                      raw["id"] if change is None else None, change)


def usable_rows(rows: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    """The obligation entries with a usable id, by id; a repeated id is ambiguous, so the whole input is refused."""
    named = [r for r in rows if isinstance(r, OBJECT) and usable(text_claim(r.get("id"))) is not None]
    found = {r["id"]: r for r in named}
    require(len(found) == len(named), "obligation ids must be unique")
    return found


def _newly_owed(prior: Obligation, head: Obligation, label: str) -> Optional[Obligation]:
    """What the head asks for under a prior id beyond the prior row: its new cases, or all of it when it names other
    work or cannot be read. ``None`` when nothing is added; what it drops stays owed by the prior row. Prior rules cover
    it only as part of the very job, stage and trigger they were made for."""
    def work(ob: Obligation) -> tuple[Any, ...]:
        return ob.scope, ob.stage, ob.trigger, ob.identity, ob.owed, ob.problem

    known = {case.key for case in prior.cases}
    cases = tuple(case for case in head.cases if case.key not in known) if work(prior) == work(head) else head.cases
    if not head.owed or (work(prior) == work(head) and not cases):
        return None
    same_place = (prior.scope, prior.stage, prior.trigger, prior.identity) == (head.scope, head.stage, head.trigger, head.identity)
    return dataclasses.replace(head, raw_id=f"{prior.raw_id}\0added", label=label, cases=cases, change="added",
                               ruled_by=prior.raw_id if same_place else None)


def _added_label(label: str, taken: set[str]) -> str:
    """A public id for an added row that no declared id and no other added row has."""
    names = (f"{label}:added{suffix}" for suffix in itertools.chain([""], itertools.count(2)))
    return next(name for name in names if name not in taken)


def _alike(one_part: Optional[str], other: Optional[str]) -> bool:
    return one_part is None or other is None or one_part == other


Names = Mapping[tuple[Optional[str], Identity], Sequence[Obligation]]  # the readable obligations of each (scope, job, shard, target)


def group_obligations_by_job(obligations: Iterable[Obligation]) -> Names:
    """``obligations`` by the scope, job, shard and target they name."""
    found: dict[tuple[Optional[str], Identity], list[Obligation]] = {}
    for ob in obligations:
        found.setdefault((ob.scope, ob.identity[1:]), []).append(ob)
    return found


def label_names(obligations: Iterable[Obligation]) -> Names:
    return group_obligations_by_job(ob for ob in obligations if ob.problem is None)


def _related(obligations: Iterable[Obligation]) -> list[Obligation]:
    """``obligations`` marked where one execution could be taken for the work of two of them that it cannot both be."""
    rows = list(obligations)
    groups = label_names(rows)

    def mark(ob: Obligation) -> Obligation:
        peers = [other for other in groups.get((ob.scope, ob.identity[1:]), ()) if _alike(ob.identity[0], other.identity[0])]
        return dataclasses.replace(
            ob, contested=ob.problem is None and any(not _alike(ob.trigger, other.trigger) for other in peers),
            restaged=ob.change is not None and any(other.origin == ob.origin and other.change is None and other.stage != ob.stage
                                                   and _alike(ob.trigger, other.trigger) for other in peers))
    return [mark(ob) for ob in rows]


def read_obligations(prior: Mapping[str, Mapping[str, Any]], head: Mapping[str, Mapping[str, Any]],
                     private: Private = NO_BRANCHES) -> list[Obligation]:
    """Every prior obligation plus what only ``head`` asks for (``added``), in id order; an id that holds one of the
    ``private`` names is not shown."""
    merged, out = {**head, **prior}, []
    taken = set(merged)
    for index, key in enumerate(sorted(merged), 1):
        label = None if key in private else public_name(key)
        label = label or f"obligation#{index}"
        out.append(read_obligation(merged[key], label, private, None if key in prior else "added"))
        if key not in prior or key not in head:
            continue
        added = _newly_owed(out[-1], read_obligation(head[key], label, private), _added_label(label, taken))
        if added is not None:
            taken.add(added.label)
            out.append(added)
    return _related(out)
