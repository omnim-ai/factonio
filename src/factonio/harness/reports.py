"""Opt-in hook report gate: a hook declaring ``report`` passes only when its command passes and the report it wrote
meets every effective threshold.

Pure core: `evaluate_report` (thresholds and required attributes against parsed metrics), `canonical_report` and `report_loosening` (a
committed report config weakened by the live one), `journey_loosening` (committed journey contracts weakened or their
pinned probe / fixture files changed), and the changed-line coverage core (`report_rel_path`,
`hunk_added_lines`, `apply_changed_line_coverage`). Thin host-only shell: `check_preexisting_report` before the hook
command, `gate_report` after it and `changed_lines`, the git diff a bounded ``min_changed_line_coverage`` needs. Both walk the report path from the real Repository root one component at a
time with ``O_NOFOLLOW`` (never following a symlink anywhere below the root), read at most the parser's byte cap and
remove only the regular file or symlink entry the hook created (never a symlink's target or a directory), so
re-running is idempotent. They never run inside a runner session.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Collection, Iterable, Mapping, Optional, Sequence, Union

from ..foundation.git_cli import clean_git_env, run_git_ro
from ..foundation.journey_contract import JourneyEvidence
from ..foundation.ports import (
    MAX_REPORT_FINDINGS, EventPresence, FileLineCoverage, JourneyContract, ReportConfig, ReportFinding,
    ReportParseError, ReportSummary, ReportThreshold, RequiredEvent,
)
# `scrub_public` comes through `registries` (its documented re-export) so this module keeps the Stable Dependencies
# balance with `runtime` after adding `git_cli` for `changed_lines`.
from ..foundation.registries import (
    MAX_QUARANTINE_HORIZON_DAYS, REPORT_PARSER_REGISTRY, scrub_public, validate_report_config,
)
from .journey_eval import evaluate_journeys

@dataclass(frozen=True)
class JourneyRun:
    """What a ``journey_perf`` report is judged against: the hook's name, the run's host UTC day and the checkout
    ``HEAD`` resolved before the command ran (``None``: unresolvable, so every evidence is stale)."""

    hook: str
    as_of: date
    head_sha: Optional[str]


REPORT_ERROR_CODES: tuple[str, ...] = (
    "missing", "stale", "unreadable", "too_large", "invalid", "not_run", "diff_unavailable")
MAX_REPORT_TEXT = 240
_ELLIPSIS = "\u2026"


# --- pure core --------------------------------------------------------------------------------------------------


def _num(value: Optional[float]) -> str:
    return "null" if value is None else format(value, ".15g")


def report_text(value: Any) -> str:
    """``value`` as single-line, Information-Barrier scrubbed text of at most `MAX_REPORT_TEXT` characters (every
    non-printable character, newlines included, collapses into one space)."""
    text = str(scrub_public(" ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())))
    return text if len(text) <= MAX_REPORT_TEXT else text[:MAX_REPORT_TEXT - 1].rstrip() + _ELLIPSIS


def _published(parser_id: str) -> dict[str, ReportThreshold]:
    if not REPORT_PARSER_REGISTRY.has(parser_id):
        return {}
    return {t.key: t for t in REPORT_PARSER_REGISTRY.get(parser_id).thresholds}


def _violation(threshold: Optional[ReportThreshold], key: str, limit: Optional[float],
               metrics: Mapping[str, Optional[float]]) -> Optional[str]:
    """Why ``metrics`` break the bound ``key: limit`` (``None`` unbounds it), else ``None``; an unpublished threshold
    or an undefined metric under a bound fails closed."""
    if limit is None:
        return None
    if threshold is None:
        return f"{key} {_num(limit)} is not a threshold its parser publishes"
    value = metrics.get(threshold.metric)
    if value is None:
        return f"{threshold.metric} is undefined (null) but {key} is {_num(limit)}"
    if threshold.direction == "max" and value > limit:
        return f"{threshold.metric} {_num(value)} exceeds {key} {_num(limit)}"
    if threshold.direction == "min" and value < limit:
        return f"{threshold.metric} {_num(value)} is below {key} {_num(limit)}"
    return None


def _finding(finding: ReportFinding) -> dict[str, Any]:
    return {"rule": report_text(finding.rule), "level": report_text(finding.level),
            "message": report_text(finding.message),
            "path": None if finding.path is None else report_text(finding.path), "line": finding.line}


def _attribute_violations(config: ReportConfig, summary: ReportSummary) -> list[str]:
    """One violation per ``required_attributes`` key missing on some of the summary's ``spans``; a summary without
    ``attribute_presence`` or a ``spans`` count fails closed."""
    if not config.required_attributes:
        return []
    total = summary.metrics.get("spans")
    if summary.attribute_presence is None or total is None:
        return [f"report parser {config.parser!r} reports no span attributes"]
    spans = int(total)
    missing = ((key, spans - summary.attribute_presence.get(key, 0)) for key in config.required_attributes)
    return [f"required attribute `{report_text(key)}` is missing on {m} of {spans} spans" for key, m in missing if m > 0]


def _missing_event_attributes(event: RequiredEvent, seen: EventPresence) -> list[str]:
    missing = ((key, seen.count - seen.attributes.get(key, 0)) for key in event.attributes)
    return [f"required span event `{report_text(event.name)}` attribute `{report_text(key)}` is missing on {m} of "
            f"{seen.count} events" for key, m in missing if m > 0]


def _event_violations(config: ReportConfig, summary: ReportSummary) -> list[str]:
    """One violation per ``required_events`` name absent from the summary and per listed attribute missing on some of
    that event's occurrences; a summary without ``event_presence`` fails closed."""
    if not config.required_events:
        return []
    if summary.event_presence is None:
        return [f"report parser {config.parser!r} reports no span events"]
    violations: list[str] = []
    for event in config.required_events:
        seen = summary.event_presence.get(event.name)
        if seen is None:
            violations.append(f"required span event `{report_text(event.name)}` is absent from the report")
        else:
            violations += _missing_event_attributes(event, seen)
    return violations


JOURNEYS_NOT_EVALUATED = "journey evidence was not evaluated against the contracts"


def _journey_violations(config: ReportConfig, journeys: Optional[Mapping[str, Any]]) -> list[str]:
    """Every violation message of the `journey_eval.evaluate_journeys` result ``journeys``; a contracted ``config``
    without one fails closed (`JOURNEYS_NOT_EVALUATED`)."""
    if not config.journeys:
        return []
    if journeys is None:
        return [JOURNEYS_NOT_EVALUATED]
    return [v["message"] for journey in journeys["journeys"] for v in journey["violations"]]


EXPIRED_QUARANTINE = "expired_quarantine"
QUARANTINE_HORIZON_EXCEEDED = "quarantine_horizon_exceeded"


def _require_as_of(as_of: Any) -> date:
    if not isinstance(as_of, date) or isinstance(as_of, datetime):
        raise ValueError("a report with quarantined_tests or journeys needs the host UTC as_of date")
    return as_of


def quarantine_state(expires: date, as_of: date) -> Optional[str]:
    """`EXPIRED_QUARANTINE` when ``expires`` is before ``as_of``, `QUARANTINE_HORIZON_EXCEEDED` when it lies more
    than `ports.MAX_QUARANTINE_HORIZON_DAYS` days after it, else ``None`` (active)."""
    if expires < as_of:
        return EXPIRED_QUARANTINE
    if (expires - as_of).days > MAX_QUARANTINE_HORIZON_DAYS:
        return QUARANTINE_HORIZON_EXCEEDED
    return None


def active_quarantined_tests(config: ReportConfig, as_of: Optional[date]) -> list[str]:
    """The sorted ``test`` ids of ``config``'s quarantines active on the host UTC day ``as_of`` (`quarantine_state`);
    ``ValueError`` when ``as_of`` is not a `date`."""
    day = _require_as_of(as_of)
    return [q.test for q in config.quarantined_tests if quarantine_state(q.expires_on(), day) is None]


def _quarantine_violations(config: ReportConfig, as_of: date) -> list[str]:
    violations: list[str] = []
    for q in config.quarantined_tests:
        state = quarantine_state(q.expires_on(), as_of)
        if state == EXPIRED_QUARANTINE:
            violations.append(f"{state}: quarantined test `{report_text(q.test)}` expired on {q.expires_at} "
                              f"(as of {as_of.isoformat()})")
        elif state is not None:
            violations.append(f"{state}: quarantined test `{report_text(q.test)}` expires on {q.expires_at}, more "
                              f"than {MAX_QUARANTINE_HORIZON_DAYS} days after {as_of.isoformat()}")
    return violations


def evaluate_report(config: ReportConfig, summary: ReportSummary, as_of: Optional[date] = None,
                    journeys: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """``{ok, violations, metrics, thresholds, finding_count, findings}`` of ``summary`` against every effective
    threshold of ``config`` (the parser's ``max`` / ``min`` direction), its ``required_attributes`` and its
    ``required_events``. ``ok`` only without violations: a summary of another parser, an unpublished bounded
    threshold, a bounded metric that is ``None``, required attributes without attribute data or required events
    without span-event data fail closed. At most `ports.MAX_REPORT_FINDINGS` scrubbed
    findings are kept; ``finding_count`` stays the true total. A ``config`` with ``quarantined_tests`` needs the
    host UTC day ``as_of`` (``ValueError`` otherwise), adds ``as_of`` and the ``quarantined_tests`` ids to the result
    and fails each expired or over-horizon entry (`quarantine_state`); a ``journeys`` config adds every violation of
    its evaluation ``journeys`` (`journey_eval.evaluate_journeys`), failing closed without one."""
    published = _published(config.parser)
    violations = [] if summary.parser == config.parser else [
        f"report was parsed by {report_text(summary.parser)!r}, not {config.parser!r}"]
    for key, limit in sorted(config.thresholds.items()):
        why = _violation(published.get(key), key, limit, summary.metrics)
        if why is not None:
            violations.append(why)
    violations += (_attribute_violations(config, summary) + _event_violations(config, summary)
                   + _journey_violations(config, journeys))
    quarantine: dict[str, Any] = {}
    if config.quarantined_tests:
        day = _require_as_of(as_of)
        violations += _quarantine_violations(config, day)
        quarantine = {"as_of": day.isoformat(), "quarantined_tests": [q.test for q in config.quarantined_tests]}
    return {"ok": not violations, "violations": violations,
            "metrics": {key: summary.metrics[key] for key in sorted(summary.metrics)},
            "thresholds": dict(sorted(config.thresholds.items())), "finding_count": summary.finding_count,
            "findings": [_finding(f) for f in summary.findings[:MAX_REPORT_FINDINGS]], **quarantine}


def report_config(hook: Mapping[str, Any]) -> Optional[ReportConfig]:
    """The validated `ReportConfig` of a hook declaring ``report`` (``None`` when it declares none); ``ValueError``
    when the declared one is invalid (`registries.validate_report_config`)."""
    if "report" not in hook:
        return None
    return validate_report_config(hook["report"], hook_kind=str(hook.get("kind") or "custom"))


def canonical_report(hook: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The canonical ``report`` object (`ports.ReportConfig.to_dict`, parser defaults filled) of a hook declaring
    one, else ``None``; ``ValueError`` when it is invalid."""
    config = report_config(hook)
    return None if config is None else config.to_dict()


_INVALID = "invalid"


def _comparable(hook: Mapping[str, Any]) -> tuple[str, Any]:
    """``("valid", canonical)`` or ``("invalid", raw)`` of a hook's declared ``report``."""
    try:
        return "valid", canonical_report(hook)
    except ValueError:
        return _INVALID, hook.get("report")


def _looser(key: str, base: float, live: float) -> bool:
    if key.startswith("min_"):
        return live < base
    if key.startswith("max_"):
        return live > base
    return live != base  # an unknown direction cannot be proven to tighten


def _threshold_loosening(base: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    reasons: list[str] = []
    for key, limit in sorted(base.items()):
        current = live.get(key)
        if limit is None:
            continue
        if current is None:
            reasons.append(f"unbounds its committed report threshold `{key}` (was {_num(limit)})")
        elif _looser(key, limit, current):
            reasons.append(f"loosens its committed report threshold `{key}` from {_num(limit)} to {_num(current)}")
    return reasons


def _identical(a: Any, b: Any) -> bool:
    """Structural equality that never equates values of different types (``True`` vs ``1``, ``1`` vs ``1.0``)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_identical(a[key], b[key]) for key in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(_identical, a, b))
    return bool(a == b)


def _dropped_events(base: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    kept = {event["name"]: event["attributes"] for event in live.get("required_events", [])}
    reasons: list[str] = []
    for event in base.get("required_events", []):
        name = event["name"]
        if name not in kept:
            reasons.append(f"drops its committed report required event `{name}`")
            continue
        reasons += [f"drops its committed report required event `{name}` attribute `{key}`"
                    for key in event["attributes"] if key not in kept[name]]
    return reasons


def _quarantine_loosening(base: Mapping[str, Any], live: Mapping[str, Any]) -> list[str]:
    """One reason per live ``quarantined_tests`` id the canonical ``base`` report does not quarantine and per id
    whose ``expires_at`` moved later; removing an entry or expiring it sooner tightens."""
    committed = {entry["test"]: entry["expires_at"] for entry in base.get("quarantined_tests", [])}
    reasons: list[str] = []
    for entry in live.get("quarantined_tests", []):
        test, expires = entry["test"], entry["expires_at"]
        if test not in committed:
            reasons.append(f"quarantines test `{report_text(test)}` (until {expires}) that its committed report "
                           "does not quarantine")
        elif date.fromisoformat(expires) > date.fromisoformat(committed[test]):
            reasons.append(f"extends its committed quarantine of test `{report_text(test)}` from "
                           f"{committed[test]} to {expires}")
    return reasons


def _added_report_reasons(live_hook: Mapping[str, Any]) -> list[str]:
    """A ``report`` added to a hook committed without one tightens it unless it quarantines tests: every quarantine
    is new (an invalid added report declaring ``quarantined_tests`` is flagged as a whole)."""
    state, live = _comparable(live_hook)
    if state == _INVALID:
        raw = live_hook.get("report")
        return (["adds a `report` declaring (invalid) `quarantined_tests`"]
                if isinstance(raw, Mapping) and "quarantined_tests" in raw else [])
    return _quarantine_loosening({}, live)


def _report_reasons(base_hook: Mapping[str, Any], live_hook: Mapping[str, Any]) -> list[str]:
    if "report" not in live_hook:
        return ["removes its committed `report`"]
    (base_state, base), (live_state, live) = _comparable(base_hook), _comparable(live_hook)
    if base_state == _INVALID:
        return [] if _identical(live_hook.get("report"), base) else ["changes its committed (invalid) `report`"]
    if live_state == _INVALID:
        return ["replaces its committed `report` with an invalid one"]
    quarantined = _quarantine_loosening(base, live)  # before the parser / path early return
    reasons = [f"changes its committed report `{key}` from {base[key]!r} to {live[key]!r}"
               for key in ("parser", "path") if live[key] != base[key]]
    kept = live.get("required_attributes", [])
    dropped = [f"drops its committed report required attribute `{key}`"
               for key in base.get("required_attributes", []) if key not in kept]
    dropped += _dropped_events(base, live)
    return quarantined + (reasons or _threshold_loosening(base["thresholds"], live["thresholds"]) + dropped)


def _by_name(hooks: Iterable[Any]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for hook in hooks:
        name = str(hook.get("name") or "").strip() if isinstance(hook, Mapping) else ""
        if name:
            out.setdefault(name, hook)
    return out


def report_loosening(base_hooks: Iterable[Any], live_hooks: Iterable[Any]) -> list[dict[str, Any]]:
    """``[{name, reason}]``: every way a live hook (matched by name) weakens the ``report`` of the committed hook:
    removing it, changing its ``parser`` or ``path``, replacing it with an invalid one, raising / unbounding a
    ``max_*`` or lowering / unbounding a ``min_*`` effective threshold (parser defaults filled on both sides), or
    dropping a committed ``required_attributes`` key, ``required_events`` name or attribute of a committed required
    event, quarantining a test the committed report does not (also by adding a ``report`` to a hook committed
    without one) or moving a committed quarantine's ``expires_at`` later. Adding a ``report`` without quarantines,
    tightening a threshold, adding a required attribute, event or event attribute, or dropping / shortening a
    quarantine is no finding; a removed hook is reported elsewhere."""
    live = _by_name(live_hooks)
    out: list[dict[str, Any]] = []
    for name, hook in _by_name(base_hooks).items():
        current = live.get(name)
        if current is None:
            continue
        reasons = _report_reasons(hook, current) if "report" in hook else (
            _added_report_reasons(current) if "report" in current else [])
        out.extend({"name": name, "reason": why} for why in reasons)
    return out


# Journey-contract loosening: every way the live ``journey_perf`` contracts weaken the ones committed at the trusted
# base, plus the committed journeys' pinned ``probe`` / ``fixtures`` files changed since then. A committed journey is
# matched by ``id`` across all live hooks: removing it, moving it to another hook, replacing its hook's contracts with
# invalid ones (an optional hook included) or declaring its id twice is loosening, and so is any identity edit
# (`JOURNEY_IDENTITY_FIELDS`) and every directional edit toward a weaker bound (`contract_loosening`). Tightening, a
# new journey and a new ``journey_perf`` hook are free, and a new journey's paths are never pinned (it has no committed
# yardstick yet). Findings never echo free text (``trigger``, ``reason``, ``owner``, ...).

MAX_JOURNEY_LISTED_PATHS = 5

# Fields that define *what* is measured: any edit makes the committed target meaningless, so it is loosening.
JOURNEY_IDENTITY_FIELDS: tuple[tuple[str, Callable[[JourneyContract], Any]], ...] = (
    ("trigger", lambda j: j.trigger),
    ("end_boundary", lambda j: (j.end_boundary_description, j.end_boundary_signal)),
    ("scope", lambda j: j.scope), ("proxy_of", lambda j: j.proxy_of), ("provider", lambda j: j.provider),
    ("phase", lambda j: j.phase), ("cache", lambda j: j.cache), ("metric", lambda j: j.metric),
    ("statistic", lambda j: j.statistic), ("unit", lambda j: j.unit),
    ("workload.description", lambda j: j.workload_description),
    ("workload.scale", lambda j: tuple(key for key, _ in j.workload_scale)),
    ("concurrency", lambda j: j.concurrency), ("environment", lambda j: j.environment),
    ("production_slo", lambda j: j.production_slo), ("samples.warmup", lambda j: j.samples_warmup),
    ("probe", lambda j: j.probe),
)

_Located = tuple[str, JourneyContract]


def _hook_contracts(hook: Any) -> Optional[tuple[JourneyContract, ...]]:
    """The validated journeys of a required hook's ``report``, ``()`` when it declares none (or no journeys), ``None``
    when its declared ``report`` is not a valid one or sits on an optional hook."""
    if not isinstance(hook, Mapping) or "report" not in hook:
        return ()
    try:
        config = report_config(hook)
    except ValueError:
        return None
    return None if config is None or hook.get("optional") is True else config.journeys


def declared_journeys(hooks: Iterable[Any]) -> tuple[dict[str, _Located], set[str], set[str]]:
    """``(by_id, invalid_hooks, duplicate_ids)``: every valid journey as ``id -> (hook name, contract)`` (first hook
    of a name and first id win), the names of hooks whose journey report is invalid, and ids declared twice."""
    by_id: dict[str, _Located] = {}
    invalid: set[str] = set()
    duplicates: set[str] = set()
    seen: set[str] = set()
    for hook in hooks:
        name = str(hook.get("name") or "").strip() if isinstance(hook, Mapping) else ""
        if not name or name in seen:
            continue
        seen.add(name)
        contracts = _hook_contracts(hook)
        if contracts is None:
            invalid.add(name)
            continue
        for contract in contracts:
            if contract.id in by_id:
                duplicates.add(contract.id)
            by_id.setdefault(contract.id, (name, contract))
    return by_id, invalid, duplicates


def _raised(field: str, base: float, live: float, unit: str = "") -> list[str]:
    return [f"raises `{field}` from {_num(base)} to {_num(live)}{unit}"] if live > base else []


def _lowered(field: str, base: float, live: float) -> list[str]:
    return [f"lowers `{field}` from {_num(base)} to {_num(live)}"] if live < base else []


def _ceiling_loosening(base: JourneyContract, live: JourneyContract) -> list[str]:
    if live.ceiling is None:
        return []
    if base.ceiling is None:
        return ["adds a `ceiling`"]
    reasons = _raised("ceiling.value", base.ceiling.value, live.ceiling.value, " ms")
    if live.ceiling.review_by > base.ceiling.review_by:  # validated YYYY-MM-DD strings order like dates
        reasons.append(f"moves `ceiling.review_by` later from {base.ceiling.review_by} to {live.ceiling.review_by}")
    return reasons


def contract_loosening(base: JourneyContract, live: JourneyContract) -> list[str]:
    """Every way ``live`` weakens the committed ``base`` contract of the same journey: an identity edit, a raised
    ``target`` or ``samples.max_failures`` / ``samples.timeout_ms``, ``target_comparison`` ``lt`` -> ``le``, a lowered
    ``samples.min`` or ``workload.scale`` value, a dropped ``fixtures`` glob, or an added / raised / later
    ``ceiling``. ``[]`` means every field is equal or tighter."""
    reasons = [f"changes its identity field `{label}`" for label, get in JOURNEY_IDENTITY_FIELDS if get(base) != get(live)]
    reasons += _raised("target", base.target, live.target, " ms")
    if base.target_comparison == "lt" and live.target_comparison == "le":
        reasons.append("relaxes `target_comparison` from `lt` to `le`")
    reasons += _lowered("samples.min", base.samples_min, live.samples_min)
    live_scale = dict(live.workload_scale)
    for key, value in base.workload_scale:
        if key in live_scale:
            reasons += _lowered(f"workload.scale.{key}", value, live_scale[key])
    reasons += _raised("samples.max_failures", base.samples_max_failures, live.samples_max_failures)
    reasons += _raised("samples.timeout_ms", base.samples_timeout_ms, live.samples_timeout_ms, " ms")
    reasons += [f"drops its `fixtures` glob `{glob}`" for glob in base.fixtures if glob not in live.fixtures]
    return reasons + _ceiling_loosening(base, live)


def pinned_paths(*contracts: Optional[JourneyContract]) -> list[str]:
    """The ``probe`` and ``fixtures`` globs of ``contracts`` (``None`` skipped), deduplicated in order."""
    return list(dict.fromkeys(p for c in contracts if c is not None for p in (c.probe, *c.fixtures)))


PathMatcher = Callable[[Sequence[str], str], bool]


def _pinned_reason(patterns: Sequence[str], changed_paths: Optional[Sequence[str]], match: PathMatcher) -> list[str]:
    if changed_paths is None:
        return ["cannot compare its pinned `probe` / `fixtures` files with the base"]
    hits = sorted({p for p in changed_paths if match(patterns, p)})
    if not hits:
        return []
    more = f" (+{len(hits) - MAX_JOURNEY_LISTED_PATHS} more)" if len(hits) > MAX_JOURNEY_LISTED_PATHS else ""
    return [f"changes its pinned `probe` / `fixtures` file(s) {', '.join(hits[:MAX_JOURNEY_LISTED_PATHS])}{more}"]


def journey_loosening(base_hooks: Iterable[Any], live_hooks: Iterable[Any],
                      changed_paths: Optional[Sequence[str]], *, match: PathMatcher) -> list[dict[str, str]]:
    """``[{hook, journey, reason}]`` (committed hook name, journey id) sorted by journey, for every committed valid
    journey the live hooks weaken (the rules above) and every committed journey whose base or live ``probe`` /
    ``fixtures`` matches one of ``changed_paths`` (added, modified, deleted or either side of a rename since the base);
    ``changed_paths`` ``None`` (the comparison failed) flags every committed journey. ``match(globs, path)`` is the
    schema's glob matcher (`schema_parts.glob_fields.any_match`), injected so this module stays stable."""
    base, _, _ = declared_journeys(base_hooks)
    live, invalid, duplicates = declared_journeys(live_hooks)
    out: list[dict[str, str]] = []
    for journey_id, (hook, contract) in sorted(base.items()):
        current = live.get(journey_id)
        if current is None:
            reasons = [f"replaces hook {hook!r}'s journey contracts with invalid ones" if hook in invalid
                       else "removes the journey"]
        elif journey_id in duplicates:
            reasons = ["declares the journey more than once"]
        else:
            reasons = [f"moves the journey to hook {current[0]!r}"] if current[0] != hook else []
            reasons += contract_loosening(contract, current[1])
        reasons += _pinned_reason(pinned_paths(contract, current[1] if current else None), changed_paths, match)
        out.extend({"hook": hook, "journey": journey_id, "reason": why} for why in reasons)
    return out


_UNMAPPED_TOP = frozenset({".git", ".factonio"})
_HUNK = re.compile(r"^@@ -[0-9]+(?:,[0-9]+)? \+([0-9]+)(?:,([0-9]+))? @@", re.MULTILINE)
UNCOVERED_CHANGED_LINE = "uncovered_changed_line"


def report_rel_path(path: str, roots: tuple[str, ...]) -> Optional[str]:
    """The normalized Repository-relative POSIX path of a coverage report's file ``path``, else ``None``: ``\\`` is a
    separator and ``.`` / empty components drop; an absolute path must lie below one of ``roots`` (the checkout as
    given and realpath'd). An empty or NUL path, any ``..`` component and anything under ``.git/`` / ``.factonio/``
    never map."""
    if not path or "\0" in path:
        return None
    text = path.replace("\\", "/")
    if text.startswith("/"):
        text = next((text[len(r):] for r in (root.replace("\\", "/").rstrip("/") + "/" for root in roots)
                     if text.startswith(r)), "")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or ".." in parts or parts[0] in _UNMAPPED_TOP:
        return None
    return "/".join(parts)


def hunk_added_lines(diff_text: str) -> frozenset[int]:
    """New-side line numbers of every ``@@ -a,b +c,d @@`` hunk of a ``git diff -U0`` (``d`` defaults to 1; a
    deletion-only ``d == 0`` hunk adds none)."""
    return frozenset(line for start, count in _HUNK.findall(diff_text)
                     for line in range(int(start), int(start) + int(count or "1")))


def _mapped_line_coverage(summary: ReportSummary, roots: tuple[str, ...]) -> dict[str, FileLineCoverage]:
    """``summary``'s per-file line data keyed by `report_rel_path` (unmappable keys dropped; keys mapping to one path
    merge, a line being covered when any of them hits it); `ReportParseError` without line data or a mapped key."""
    if summary.line_coverage is None:
        raise ReportParseError(f"the {summary.parser} report has no per-file line data")
    merged: dict[str, tuple[frozenset[int], frozenset[int]]] = {}
    for key, lines in summary.line_coverage.items():
        rel = report_rel_path(key, roots)
        if rel is not None:
            covered, missed = merged.get(rel, (frozenset(), frozenset()))
            merged[rel] = covered | lines.covered, missed | lines.missed
    if not merged:
        raise ReportParseError("no report file maps to a path inside the Repository (emit relative paths)")
    return {rel: FileLineCoverage(covered, missed - covered) for rel, (covered, missed) in merged.items()}


def mapped_report_paths(summary: ReportSummary, roots: tuple[str, ...]) -> frozenset[str]:
    """The Repository-relative paths ``summary``'s line data maps to (`ReportParseError` when none does)."""
    return frozenset(_mapped_line_coverage(summary, roots))


def apply_changed_line_coverage(summary: ReportSummary, changed: Mapping[str, Optional[frozenset[int]]],
                                roots: tuple[str, ...]) -> ReportSummary:
    """``summary`` with ``changed_coverable_line_count`` (changed lines the report instruments),
    ``changed_covered_line_count`` (those it hits) and ``changed_line_coverage`` (``100 * covered / coverable``,
    ``100`` when nothing coverable changed) filled in, plus one ``uncovered_changed_line`` warning per missed changed
    line (sorted by path then line, capped; ``finding_count`` stays true). ``changed`` maps Repository-relative paths
    to their changed lines (``None``: the whole file, e.g. untracked); a file absent from it changed nothing.
    `ReportParseError` when ``summary`` has no line data or none of it maps into the Repository."""
    covered_count, uncovered = 0, list[tuple[str, int]]()
    for rel, lines in sorted(_mapped_line_coverage(summary, roots).items()):
        if rel in changed:
            scope = changed[rel]
            covered_count += len(lines.covered if scope is None else lines.covered & scope)
            uncovered += [(rel, line) for line in sorted(lines.missed if scope is None else lines.missed & scope)]
    coverable = covered_count + len(uncovered)
    findings = summary.findings + tuple(ReportFinding(UNCOVERED_CHANGED_LINE, "warning", "changed line is not covered",
                                                      rel, line) for rel, line in uncovered)
    metrics = {**summary.metrics, "changed_coverable_line_count": coverable,
               "changed_covered_line_count": covered_count,
               "changed_line_coverage": 100.0 if coverable == 0 else 100.0 * covered_count / coverable}
    digest = summary.findings_digest if not uncovered else hashlib.sha256(json.dumps(
        [summary.findings_digest, uncovered]).encode("ascii")).hexdigest()
    return ReportSummary(summary.parser, metrics, findings[:MAX_REPORT_FINDINGS],
                         summary.finding_count + len(uncovered), summary.line_coverage, findings_digest=digest)


def report_failure(config: ReportConfig, error_code: str, error: str) -> dict[str, Any]:
    """The ``ok: false`` report result of a report that could not be evaluated (``error_code`` in
    `REPORT_ERROR_CODES`)."""
    return {"parser": config.parser, "path": config.path, "ok": False, "error_code": error_code, "metrics": {},
            "thresholds": dict(sorted(config.thresholds.items())), "violations": [], "errors": [error],
            "finding_count": 0, "findings": []}


# --- thin host-only shell ---------------------------------------------------------------------------------------


def _open_parent(root: Path, rel: str) -> tuple[int, str]:
    """``(descriptor of rel's parent, leaf name)``: every directory from the real ``root`` down is opened relative to
    its parent with ``O_DIRECTORY | O_NOFOLLOW``, so a symlinked or non-directory component raises `OSError`."""
    nofollow, directory = getattr(os, "O_NOFOLLOW", 0), getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory or os.open not in os.supports_dir_fd:
        raise OSError("this platform cannot open a path without following symlinks")
    flags = os.O_RDONLY | directory | nofollow
    *parents, leaf = rel.split("/")
    fd = os.open(os.path.realpath(root), flags)
    try:
        for comp in parents:
            child = os.open(comp, flags, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd, leaf


def check_preexisting_report(root: Path, config: ReportConfig) -> Optional[dict[str, Any]]:
    """Before the hook command runs: ``None`` when nothing exists at the report path, else the failed report the hook
    gets instead of running (``stale`` for any entry already there, left untouched; ``unreadable`` when a parent is
    a symlink, not a directory or cannot be opened)."""
    try:
        fd, leaf = _open_parent(root, config.path)
    except FileNotFoundError:
        return None
    except OSError:
        return report_failure(config, "unreadable", f"a parent directory of {config.path} is a symlink, not a "
                                                    "directory or unreadable; the hook command was not run")
    try:
        os.stat(leaf, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    except OSError:
        return report_failure(config, "unreadable", f"{config.path} cannot be inspected; the hook command was not run")
    finally:
        os.close(fd)
    return report_failure(config, "stale", f"{config.path} already existed before the hook started (it was left in "
                                           "place and the hook command was not run); remove it and re-run")


def _read_report(root: Path, rel: str, limit: int) -> bytes:
    """At most ``limit`` bytes of the regular file ``rel`` (`_open_parent`, leaf opened ``O_NOFOLLOW``)."""
    fd, leaf = _open_parent(root, rel)
    try:
        file_fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0), dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(file_fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(file_fd).st_mode):
            raise OSError(f"{rel} is not a regular file")
        return fh.read(limit)


def _remove_created_report(root: Path, rel: str) -> None:
    """Unlink ``rel`` when it is a regular file or a symlink (``unlinkat`` removes the link entry itself, never its
    target; a directory is never removed). Only reached when `check_preexisting_report` found nothing there, so the
    hook created it; best effort: an entry left behind fails the next run as ``stale``."""
    with contextlib.suppress(OSError):
        fd, leaf = _open_parent(root, rel)
        try:
            mode = os.stat(leaf, dir_fd=fd, follow_symlinks=False).st_mode
            if stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                os.unlink(leaf, dir_fd=fd)
        finally:
            os.close(fd)


def _git_text(root: Path, *args: str) -> str:
    """Stdout of a read-only ``git`` call in ``root`` (location overrides dropped); `RuntimeError` when it fails or
    times out."""
    proc = run_git_ro(list(args), cwd=root, timeout=60, text=False, capture_errors=True, env=clean_git_env())
    if proc.returncode != 0:
        detail = bytes(proc.stderr or b"").decode("utf-8", "replace").strip()[-200:]
        raise RuntimeError(f"git {args[0]} failed (exit {proc.returncode}): {detail}")
    return bytes(proc.stdout).decode("utf-8", "surrogateescape")


def changed_lines(root: Path, base_ref: Optional[str], paths: Collection[str]) -> dict[str, Optional[frozenset[int]]]:
    """The working-tree lines changed since ``merge-base(base_ref or HEAD, HEAD)`` of each tracked file in ``paths``
    that was added or modified (``-U0``, no renames; repo diff settings and ``-diff`` attributes that move,
    rewrite or suppress hunks are overridden), plus every untracked file as ``None`` (wholly changed). Names
    travel NUL-delimited and each file is diffed with a literal pathspec; any git failure raises `RuntimeError`."""
    base = base_ref or "HEAD"
    if base.startswith("-"):
        raise RuntimeError(f"base ref must not start with '-': {base!r}")
    merge_base = _git_text(root, "merge-base", base, "HEAD").strip()
    names = _git_text(root, "diff", "--name-only", "--relative", "-z", "--diff-filter=ACMR", "--no-renames",
                      merge_base, "--").split("\0")
    out: dict[str, Optional[frozenset[int]]] = {
        rel: hunk_added_lines(_git_text(root, "--literal-pathspecs", "diff", "-U0", "--inter-hunk-context=0",
                                        "--no-renames", "--no-color", "--no-ext-diff", "--no-textconv", "--text",
                                        merge_base,
                                        "--", rel))
        for rel in names if rel in paths}
    untracked = _git_text(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    return {**out, **{rel: None for rel in untracked if rel}}


def _with_changed_lines(root: Path, config: ReportConfig, summary: ReportSummary,
                        base_ref: Optional[str]) -> Union[ReportSummary, dict[str, Any]]:
    """``summary`` as is when ``config`` leaves ``min_changed_line_coverage`` unbounded (no diff is computed), else
    with its changed-line metrics (`apply_changed_line_coverage`) or the ``invalid`` / ``diff_unavailable`` failure."""
    if config.thresholds.get("min_changed_line_coverage") is None:
        return summary
    roots = (str(root), os.path.realpath(root))
    try:
        changed = changed_lines(root, base_ref, mapped_report_paths(summary, roots))
        return apply_changed_line_coverage(summary, changed, roots)
    except ReportParseError as exc:
        return report_failure(config, "invalid", report_text(f"{config.path} cannot gate changed lines: {exc}"))
    except (OSError, RuntimeError) as exc:
        return report_failure(config, "diff_unavailable", report_text(
            f"cannot compute the changed lines since {base_ref or 'HEAD'}: {exc}"))


def _journey_evaluation(config: ReportConfig, evidence: Union[JourneyEvidence, str, None],
                        journey: JourneyRun) -> dict[str, Any]:
    """`journey_eval.evaluate_journeys` of ``config``'s contracts against the parsed evidence (or the reason there
    is none) on the run's host UTC day and checkout ``HEAD``, without its ``ok``."""
    result = evaluate_journeys([(journey.hook, c) for c in config.journeys],
                               f"the {config.parser} parser returned no journey evidence" if evidence is None
                               else evidence, _require_as_of(journey.as_of), journey.head_sha)
    result.pop("ok")
    return result


def _evaluate_created_report(root: Path, config: ReportConfig, timed_out: bool, base_ref: Optional[str],
                             as_of: Optional[date], outcome_meta: dict[str, Any],
                             journey: Optional[JourneyRun] = None) -> dict[str, Any]:
    if timed_out:
        return report_failure(config, "not_run", "the hook command timed out, so its report was not parsed")
    parser = REPORT_PARSER_REGISTRY.get(config.parser)
    try:
        data = _read_report(root, config.path, parser.max_bytes + 1)
    except FileNotFoundError:
        return report_failure(config, "missing", f"the hook did not write {config.path}")
    except OSError:
        return report_failure(config, "unreadable", f"{config.path} is a symlink, not a regular file, below a "
                                                    "symlinked directory or unreadable")
    if len(data) > parser.max_bytes:
        return report_failure(config, "too_large", f"{config.path} exceeds {parser.max_bytes} bytes")
    try:
        summary = parser.parse(data)
    except ValueError as exc:  # `ports.ReportParseError` (a ValueError) or an invalid `ReportSummary`
        return report_failure(config, "invalid", report_text(f"{config.path} is not a valid {config.parser} report: "
                                                             f"{exc}"))
    if not isinstance(summary, ReportSummary):
        return report_failure(config, "invalid", f"the {config.parser} parser returned no report summary")
    gated = _with_changed_lines(root, config, summary, base_ref)
    if not isinstance(gated, ReportSummary):
        return gated
    journeys = None if journey is None or not config.journeys else _journey_evaluation(config, gated.journey_evidence, journey)
    evaluation = evaluate_report(config, gated, as_of, journeys)
    outcome_meta["findings_digest"] = gated.findings_digest
    extra: dict[str, Any] = {key: evaluation[key] for key in ("as_of", "quarantined_tests") if key in evaluation}
    return {"parser": config.parser, "path": config.path, "ok": evaluation.pop("ok"), "error_code": None,
            "metrics": evaluation["metrics"], "thresholds": evaluation["thresholds"],
            "violations": evaluation["violations"], "errors": [], "finding_count": evaluation["finding_count"],
            "findings": evaluation["findings"], **extra, **({} if journeys is None else {"journeys": journeys})}


def with_unevaluated_journeys(config: ReportConfig, result: dict[str, Any],
                              journey: Optional[JourneyRun]) -> dict[str, Any]:
    """``result`` plus, for a ``journeys`` config whose report could not be evaluated (``stale``, ``missing``,
    ``invalid`` ...), ``journeys`` failing every contract as ``invalid_evidence`` with the report's errors."""
    if journey is None or not config.journeys or "journeys" in result:
        return result
    return {**result, "journeys": _journey_evaluation(config, "; ".join(result["errors"]), journey)}


def read_evidence_file(path: str, limit: int) -> bytes:
    """At most ``limit`` bytes of the regular file ``path`` (its last component is never followed: ``O_NOFOLLOW``);
    `OSError` when it is missing, a symlink, not a regular file or larger than ``limit``."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(f"{path} is not a regular file")
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise OSError(f"{path} exceeds {limit} bytes")
    return data


def evaluate_evidence_file(configs: Sequence[tuple[str, ReportConfig]], path: str, as_of: date,
                           head_sha: Optional[str]) -> dict[str, Any]:
    """`journey_eval.evaluate_journeys` of every ``(hook, config)`` journey against the ``journey_perf`` evidence
    file ``path`` (`read_evidence_file`, capped at the parser's byte limit), running nothing; an unreadable or
    invalid file fails every journey as ``invalid_evidence``."""
    parser = REPORT_PARSER_REGISTRY.get("journey_perf")
    evidence: Union[JourneyEvidence, str, None]
    try:
        evidence = parser.parse(read_evidence_file(path, parser.max_bytes)).journey_evidence
    except OSError as exc:
        evidence = report_text(f"the evidence file cannot be read: {exc.strerror or exc}")
    except ValueError as exc:
        evidence = report_text(f"the evidence file is not valid journey evidence: {exc}")
    contracts = [(hook, journey) for hook, config in configs for journey in config.journeys]
    return evaluate_journeys(contracts, "the journey_perf parser returned no journey evidence" if evidence is None
                             else evidence, as_of, head_sha)


def gate_report(root: Path, config: ReportConfig, *, timed_out: bool, base_ref: Optional[str] = None,
                as_of: Optional[date] = None, outcome_meta: Optional[dict[str, Any]] = None,
                journey: Optional[JourneyRun] = None) -> dict[str, Any]:
    """After the hook command ran (on the host checkout, never inside a runner session): the report result of the
    file the hook created at ``config.path`` (``not_run`` when the command ``timed_out``; ``missing`` /
    ``unreadable`` / ``too_large`` / ``invalid`` when it cannot be evaluated; ``diff_unavailable`` when a bounded
    ``min_changed_line_coverage`` cannot diff against ``base_ref``, default ``HEAD``), then that entry is removed when
    it is a regular file or a symlink (never following it). `check_preexisting_report` must have found nothing there
    before the command ran. ``as_of`` is the host UTC day a ``quarantined_tests`` config needs (`evaluate_report`).
    A ``journeys`` config is evaluated against its evidence for the ``journey`` run (hook name, host UTC day and
    checkout ``HEAD``; omitted: fail closed) and its result gains ``journeys`` (`journey_eval.evaluate_journeys`
    without ``ok``; every journey ``invalid_evidence`` when the report could not be evaluated).
    An evaluated report sets ``outcome_meta["findings_digest"]`` (`ports.ReportSummary.findings_digest`), kept out
    of the bounded public result so flake detection compares every finding."""
    try:
        return with_unevaluated_journeys(config, _evaluate_created_report(
            Path(root), config, timed_out, base_ref, as_of, {} if outcome_meta is None else outcome_meta, journey),
            journey)
    finally:
        _remove_created_report(Path(root), config.path)
