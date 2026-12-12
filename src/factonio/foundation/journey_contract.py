"""Journey contracts: the owner's per-journey latency expectations a ``journey_perf`` hook ``report`` declares
(`validate_journeys`), and the evidence a probe writes for them (`JourneyEvidence`, built by the zero-I/O
``journey_perf`` Report Parser). Pure and stdlib-only: `ports.ReportConfig` holds the validated contracts, so this
module imports nothing from Factonio.

Every text field is a printable single-line string without surrounding whitespace; numbers are real JSON numbers
(never a ``bool``), integers exact JSON integers. Nothing has a default except ``target_comparison`` (``le``):
there is no global latency target, every bound is the owner's.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, NoReturn, Optional

JOURNEY_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9._:-]{0,63}")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_GLOB_CHARS = frozenset("*?[]{}")

MAX_JOURNEYS_PER_HOOK = 32
MAX_TEXT_CHARS = 256
MAX_OWNER_CHARS = 128
MAX_SCALE_ENTRIES = 16
MAX_SCALE_VALUE = 10**9
MAX_CONCURRENCY = 10**6
MAX_SAMPLE_COUNT = 10000
MAX_FIXTURES = 32

SCOPES: tuple[str, ...] = ("end_to_end", "proxy")
PROVIDERS: tuple[str, ...] = ("real", "simulated", "none")
PHASES: tuple[str, ...] = ("first_useful_result", "completion")
CACHES: tuple[str, ...] = ("cold", "warm")
STATISTICS: tuple[str, ...] = ("p50", "p90", "p95", "p99", "max")
TARGET_COMPARISONS: tuple[str, ...] = ("le", "lt")
SAMPLE_OUTCOMES: tuple[str, ...] = ("success", "failure", "timeout")
# The fewest samples that make a percentile more than its sample maximum: ceil(1 / (1 - q)).
MIN_SAMPLES_FOR: Mapping[str, int] = {"p50": 2, "p90": 10, "p95": 20, "p99": 100, "max": 1}
EVIDENCE_SCHEMA_VERSION = 1

_JOURNEY_KEYS = frozenset({
    "id", "trigger", "end_boundary", "scope", "proxy_of", "provider", "phase", "cache", "metric", "statistic", "unit",
    "target", "target_comparison", "workload", "concurrency", "environment", "production_slo", "samples", "probe",
    "fixtures", "ceiling"})
_OPTIONAL_KEYS = frozenset({"proxy_of", "target_comparison", "production_slo", "ceiling"})
_BOUNDARY_KEYS = frozenset({"description", "signal"})
_WORKLOAD_KEYS = frozenset({"description", "scale"})
_SAMPLES_KEYS = frozenset({"min", "warmup", "max_failures", "timeout_ms"})
_CEILING_KEYS = frozenset({"value", "owner", "reason", "review_by"})


def _fail(message: str) -> NoReturn:
    raise ValueError(message)


def _text(value: Any, what: str, limit: int = MAX_TEXT_CHARS) -> str:
    if not (isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and value == value.strip()):
        _fail(f"{what} must be a printable single-line string of 1 to {limit} characters without surrounding "
              "whitespace")
    return str(value)


def _token(value: Any, what: str, pattern: re.Pattern[str] = TOKEN_RE) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        _fail(f"{what} must match {pattern.pattern}")
    return str(value)


def _choice(value: Any, what: str, choices: tuple[str, ...]) -> str:
    if not isinstance(value, str) or value not in choices:
        _fail(f"{what} must be one of {', '.join(choices)}")
    return str(value)


def _int(value: Any, what: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        _fail(f"{what} must be an integer from {low} to {high}")
    return int(value)


def positive_ms(value: Any, what: str) -> float:
    """``value`` as a finite positive ``float`` (an int or float, never a ``bool``), else ``ValueError``."""
    try:
        number = float(value) if type(value) in (int, float) else math.nan
    except OverflowError:
        number = math.nan
    if not math.isfinite(number) or number <= 0:
        _fail(f"{what} must be a finite positive number")
    return number


def format_ms(value: float) -> str:
    """A declared bound exactly as declared (shortest round-trip repr; ``2000`` for a whole number), never rounded."""
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def _object(value: Any, what: str, keys: frozenset[str], optional: frozenset[str] = frozenset()) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        _fail(f"{what} must be an object")
    unknown = sorted(str(k) for k in value if k not in keys)
    missing = sorted(keys - optional - set(value))
    if unknown or missing:
        _fail(f"{what} has unknown key(s) {unknown} or misses required key(s) {missing}")
    return value


def parse_review_date(value: Any) -> Optional[date]:
    """The calendar `date` of an exact ``YYYY-MM-DD`` string, else ``None``."""
    if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _segments_ok(path: str) -> bool:
    """A normalized repo-relative POSIX path (a single trailing ``/`` allowed): no leading ``/``, backslash, empty,
    ``.`` / ``..`` or ``.git`` segment."""
    body = path[:-1] if path.endswith("/") else path
    return not path.startswith("/") and "\\" not in path and all(
        seg not in ("", ".", "..", ".git") for seg in body.split("/"))


def _probe(value: Any, what: str) -> str:
    path = _text(value, what, 512)
    if path.endswith("/") or not _segments_ok(path) or _GLOB_CHARS.intersection(path):
        _fail(f"{what} must be a normalized repository-relative file path (no glob, '.', '..', '.git', backslash or "
              "leading / trailing '/')")
    return path


def _fixtures(value: Any, what: str) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > MAX_FIXTURES:
        _fail(f"{what} must be a list of at most {MAX_FIXTURES} repository-relative globs")
    globs = [_text(g, f"{what}[{i}]", 512) for i, g in enumerate(value)]
    if not all(map(_segments_ok, globs)) or len(set(globs)) != len(globs):
        _fail(f"{what} must be distinct normalized repository-relative globs (no leading '/', backslash, empty, '.', "
              "'..' or '.git' segment)")
    return tuple(sorted(globs))


@dataclass(frozen=True)
class JourneyCeiling:
    """An owner's temporary, dated exception: a miss of the target up to ``value`` ms passes until ``review_by``."""

    value: float
    owner: str
    reason: str
    review_by: str

    def to_dict(self) -> dict[str, Any]:
        return {"owner": self.owner, "reason": self.reason, "review_by": self.review_by, "value": self.value}


@dataclass(frozen=True)
class JourneyContract:
    """One validated journey (build it with `validate_journey`); ``workload_scale`` is sorted ``(key, value)``
    pairs and ``fixtures`` sorted distinct globs."""

    id: str
    trigger: str
    end_boundary_description: str
    end_boundary_signal: str
    scope: str
    proxy_of: Optional[str]
    provider: str
    phase: str
    cache: str
    statistic: str
    target: float
    target_comparison: str
    workload_description: str
    workload_scale: tuple[tuple[str, int], ...]
    concurrency: int
    environment: str
    production_slo: Optional[str]
    samples_min: int
    samples_warmup: int
    samples_max_failures: int
    samples_timeout_ms: float
    probe: str
    fixtures: tuple[str, ...]
    ceiling: Optional[JourneyCeiling]
    metric: str = "latency"
    unit: str = "ms"

    def to_dict(self) -> dict[str, Any]:
        """The canonical contract: sorted keys, ``target_comparison`` always explicit, optional keys only when
        declared."""
        out: dict[str, Any] = {
            "cache": self.cache, "concurrency": self.concurrency,
            "end_boundary": {"description": self.end_boundary_description, "signal": self.end_boundary_signal},
            "environment": self.environment, "fixtures": list(self.fixtures), "id": self.id, "metric": self.metric,
            "phase": self.phase, "probe": self.probe, "provider": self.provider,
            "samples": {"max_failures": self.samples_max_failures, "min": self.samples_min,
                        "timeout_ms": self.samples_timeout_ms, "warmup": self.samples_warmup},
            "scope": self.scope, "statistic": self.statistic, "target": self.target,
            "target_comparison": self.target_comparison, "trigger": self.trigger, "unit": self.unit,
            "workload": {"description": self.workload_description, "scale": dict(self.workload_scale)},
        }
        for key, value in (("ceiling", None if self.ceiling is None else self.ceiling.to_dict()),
                           ("production_slo", self.production_slo), ("proxy_of", self.proxy_of)):
            if value is not None:
                out[key] = value
        return dict(sorted(out.items()))


def _scale(value: Any, what: str) -> tuple[tuple[str, int], ...]:
    if not isinstance(value, Mapping) or not 0 < len(value) <= MAX_SCALE_ENTRIES:
        _fail(f"{what} must be an object of 1 to {MAX_SCALE_ENTRIES} entries")
    return tuple(sorted((_token(k, f"{what} key"), _int(v, f"{what}.{k}", 1, MAX_SCALE_VALUE))
                        for k, v in value.items()))


def _ceiling(value: Any, what: str, target: float) -> JourneyCeiling:
    raw = _object(value, what, _CEILING_KEYS)
    ceiling = JourneyCeiling(positive_ms(raw["value"], f"{what}.value"), _text(raw["owner"], f"{what}.owner",
                                                                            MAX_OWNER_CHARS),
                             _text(raw["reason"], f"{what}.reason"), str(raw["review_by"]))
    if parse_review_date(raw["review_by"]) is None:
        _fail(f"{what}.review_by must be a calendar date YYYY-MM-DD")
    if ceiling.value <= target:
        _fail(f"{what}.value must be greater than target")
    return ceiling


def _scope_fields(raw: Mapping[str, Any], what: str) -> tuple[str, Optional[str], str]:
    scope = _choice(raw["scope"], f"{what}.scope", SCOPES)
    provider = _choice(raw["provider"], f"{what}.provider", PROVIDERS)
    if scope == "proxy" and "proxy_of" not in raw:
        _fail(f"{what}.proxy_of is required when scope is proxy")
    if scope == "end_to_end" and ("proxy_of" in raw or provider == "simulated"):
        _fail(f"{what}: an end_to_end journey declares no proxy_of and no simulated provider")
    proxy_of = _text(raw["proxy_of"], f"{what}.proxy_of") if "proxy_of" in raw else None
    return scope, proxy_of, provider


def validate_journey(value: Any, what: str = "journey") -> JourneyContract:
    """One `JourneyContract` of a raw ``report.journeys`` entry, else ``ValueError`` (never echoing free text)."""
    raw = _object(value, what, _JOURNEY_KEYS, _OPTIONAL_KEYS)
    boundary = _object(raw["end_boundary"], f"{what}.end_boundary", _BOUNDARY_KEYS)
    workload = _object(raw["workload"], f"{what}.workload", _WORKLOAD_KEYS)
    samples = _object(raw["samples"], f"{what}.samples", _SAMPLES_KEYS)
    scope, proxy_of, provider = _scope_fields(raw, what)
    statistic = _choice(raw["statistic"], f"{what}.statistic", STATISTICS)
    target = positive_ms(raw["target"], f"{what}.target")
    sample_min = _int(samples["min"], f"{what}.samples.min", 1, MAX_SAMPLE_COUNT)
    if sample_min < MIN_SAMPLES_FOR[statistic]:
        _fail(f"{what}.samples.min must be at least {MIN_SAMPLES_FOR[statistic]} for statistic {statistic}")
    _choice(raw["metric"], f"{what}.metric", ("latency",))
    _choice(raw["unit"], f"{what}.unit", ("ms",))
    return JourneyContract(
        id=_token(raw["id"], f"{what}.id", JOURNEY_ID_RE), trigger=_text(raw["trigger"], f"{what}.trigger"),
        end_boundary_description=_text(boundary["description"], f"{what}.end_boundary.description"),
        end_boundary_signal=_token(boundary["signal"], f"{what}.end_boundary.signal"), scope=scope,
        proxy_of=proxy_of, provider=provider, phase=_choice(raw["phase"], f"{what}.phase", PHASES),
        cache=_choice(raw["cache"], f"{what}.cache", CACHES), statistic=statistic, target=target,
        target_comparison=_choice(raw.get("target_comparison", "le"), f"{what}.target_comparison",
                                  TARGET_COMPARISONS),
        workload_description=_text(workload["description"], f"{what}.workload.description"),
        workload_scale=_scale(workload["scale"], f"{what}.workload.scale"),
        concurrency=_int(raw["concurrency"], f"{what}.concurrency", 1, MAX_CONCURRENCY),
        environment=_text(raw["environment"], f"{what}.environment"),
        production_slo=(_text(raw["production_slo"], f"{what}.production_slo") if "production_slo" in raw
                        else None),
        samples_min=sample_min, samples_warmup=_int(samples["warmup"], f"{what}.samples.warmup", 0, MAX_SAMPLE_COUNT),
        samples_max_failures=_int(samples["max_failures"], f"{what}.samples.max_failures", 0, MAX_SAMPLE_COUNT),
        samples_timeout_ms=positive_ms(samples["timeout_ms"], f"{what}.samples.timeout_ms"),
        probe=_probe(raw["probe"], f"{what}.probe"), fixtures=_fixtures(raw["fixtures"], f"{what}.fixtures"),
        ceiling=_ceiling(raw["ceiling"], f"{what}.ceiling", target) if "ceiling" in raw else None)


def validate_journeys(value: Any, what: str = "report.journeys") -> tuple[JourneyContract, ...]:
    """1 to `MAX_JOURNEYS_PER_HOOK` `validate_journey` contracts with distinct ids, sorted by id."""
    if not isinstance(value, list) or not 0 < len(value) <= MAX_JOURNEYS_PER_HOOK:
        _fail(f"{what} must be a list of 1 to {MAX_JOURNEYS_PER_HOOK} journey objects")
    journeys = [validate_journey(entry, f"{what}[{i}]") for i, entry in enumerate(value)]
    ids = [j.id for j in journeys]
    if len(set(ids)) != len(ids):
        _fail(f"{what} ids must be unique")
    return tuple(sorted(journeys, key=lambda j: j.id))


# --- evidence ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class JourneySample:
    """One measured trial: its ``outcome``, ``duration_ms`` (finite, >= 0) and the observed end ``signal``."""

    outcome: str
    duration_ms: float
    signal: Optional[str] = None


@dataclass(frozen=True)
class JourneyEvidenceEntry:
    """One journey's measurement as the probe reports it: the echoed conditions and its raw samples."""

    id: str
    scope: str
    phase: str
    cache: str
    concurrency: int
    warmup: int
    workload_scale: tuple[tuple[str, int], ...]
    samples: tuple[JourneySample, ...]


@dataclass(frozen=True)
class JourneyEvidence:
    """A whole ``journey_perf`` evidence file: the ``head_sha`` it measured (a lowercase full commit id, checked by
    the parser) and its entries sorted by distinct id."""

    head_sha: str
    journeys: tuple[JourneyEvidenceEntry, ...]

    def __post_init__(self) -> None:
        ids = [entry.id for entry in self.journeys]
        if ids != sorted(set(ids)):
            raise ValueError("journey evidence entries must be sorted by distinct id")
