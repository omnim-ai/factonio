"""Journey evidence evaluation: the verdict of each contracted journey (`evaluate_journeys`) from the raw samples a
probe wrote, the checkout ``HEAD`` it must have measured and the host UTC day. Pure and deterministic: the statistic
is computed here (nearest rank over successful samples), never taken from the probe, and nothing ever relaxes or
renews a ceiling.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any, Optional, Sequence, Union

from ..foundation.journey_contract import (
    JourneyCeiling, JourneyContract, JourneyEvidence, JourneyEvidenceEntry, parse_review_date,
)

INVALID_EVIDENCE = "invalid_evidence"
STALE_EVIDENCE = "stale_evidence"
MISSING_EVIDENCE = "missing_evidence"
EVIDENCE_MISMATCH = "evidence_mismatch"
TOO_MANY_FAILURES = "too_many_failures"
INSUFFICIENT_SAMPLES = "insufficient_samples"
TARGET_MISSED = "target_missed"
CEILING_REVIEW_OVERDUE = "ceiling_review_overdue"
CEILING_HORIZON_EXCEEDED = "ceiling_horizon_exceeded"
MAX_CEILING_HORIZON_DAYS = 90
CLAIM = "ci_reproducibility"
_QUANTILES = {"p50": 0.5, "p90": 0.9, "p95": 0.95, "p99": 0.99, "max": 1.0}


def _num(value: float) -> str:
    return format(value, ".15g")


def nearest_rank(values: Sequence[float], statistic: str) -> Optional[float]:
    """The nearest-rank ``statistic`` (``p50`` .. ``p99``, ``max``) of ``values`` (``None`` when empty): the
    ``ceil(q * n)``-th smallest value."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(_QUANTILES[statistic] * len(ordered))) - 1]


def within(value: float, bound: float, comparison: str) -> bool:
    """``value <= bound`` (``le``) or ``value < bound`` (``lt``)."""
    return value < bound if comparison == "lt" else value <= bound


def ceiling_state(ceiling: JourneyCeiling, as_of: date) -> Optional[str]:
    """`CEILING_REVIEW_OVERDUE` when ``review_by`` precedes ``as_of``, `CEILING_HORIZON_EXCEEDED` when it lies more than
    `MAX_CEILING_HORIZON_DAYS` after it, else ``None`` (active)."""
    review_by = parse_review_date(ceiling.review_by)
    if review_by is None or review_by < as_of:
        return CEILING_REVIEW_OVERDUE
    if review_by > as_of + timedelta(days=MAX_CEILING_HORIZON_DAYS):
        return CEILING_HORIZON_EXCEEDED
    return None


def _violation(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": f"{code}: {message}"}


def _mismatches(contract: JourneyContract, entry: JourneyEvidenceEntry) -> list[str]:
    pairs = (("scope", contract.scope, entry.scope), ("phase", contract.phase, entry.phase),
             ("cache", contract.cache, entry.cache), ("concurrency", contract.concurrency, entry.concurrency),
             ("warmup", contract.samples_warmup, entry.warmup),
             ("workload_scale", contract.workload_scale, entry.workload_scale))
    return [name for name, want, got in pairs if want != got]


def _sample_violations(contract: JourneyContract, entry: JourneyEvidenceEntry) -> tuple[list[float], int,
                                                                                         list[dict[str, str]]]:
    """``(successful durations, failure count, violations)``: a sample succeeds only with outcome ``success``, the
    contract's end-boundary signal and a duration within ``timeout_ms``."""
    durations = [s.duration_ms for s in entry.samples if s.outcome == "success"
                 and s.signal == contract.end_boundary_signal and s.duration_ms <= contract.samples_timeout_ms]
    failures = len(entry.samples) - len(durations)
    violations: list[dict[str, str]] = []
    mismatched = _mismatches(contract, entry)
    if mismatched:
        violations.append(_violation(EVIDENCE_MISMATCH, f"journey `{contract.id}` evidence differs from its contract "
                                                         f"in {', '.join(mismatched)}"))
    if failures > contract.samples_max_failures:
        violations.append(_violation(TOO_MANY_FAILURES, f"journey `{contract.id}` has {failures} failed samples, more "
                                                         f"than max_failures {contract.samples_max_failures}"))
    if len(durations) < contract.samples_min:
        violations.append(_violation(INSUFFICIENT_SAMPLES, f"journey `{contract.id}` has {len(durations)} successful "
                                                            f"samples, fewer than min {contract.samples_min}"))
    return durations, failures, violations


def _bound_violations(contract: JourneyContract, value: Optional[float], as_of: date) -> tuple[bool, bool,
                                                                                               list[dict[str, str]]]:
    """``(target_met, within_active_ceiling, violations)`` of the computed ``value`` against the target and ceiling."""
    target_met = value is not None and within(value, contract.target, contract.target_comparison)
    ceiling, violations = contract.ceiling, list[dict[str, str]]()
    state = None if ceiling is None else ceiling_state(ceiling, as_of)
    if ceiling is not None and state == CEILING_REVIEW_OVERDUE:
        violations.append(_violation(state, f"journey `{contract.id}` ceiling review_by {ceiling.review_by} is before "
                                            f"{as_of.isoformat()}"))
    elif ceiling is not None and state is not None:
        violations.append(_violation(state, f"journey `{contract.id}` ceiling review_by {ceiling.review_by} is more "
                                            f"than {MAX_CEILING_HORIZON_DAYS} days after {as_of.isoformat()}"))
    in_ceiling = (value is not None and not target_met and ceiling is not None and state is None
                  and within(value, ceiling.value, contract.target_comparison))
    if value is not None and not target_met and not in_ceiling:
        bound = "<" if contract.target_comparison == "lt" else "<="
        violations.append(_violation(TARGET_MISSED, f"journey `{contract.id}` {contract.statistic} {_num(value)} ms "
                                                    f"is not {bound} target {_num(contract.target)} ms"))
    return target_met, in_ceiling, violations


def _journey(hook: str, contract: JourneyContract, entry: Optional[JourneyEvidenceEntry],
             preface: list[dict[str, str]], as_of: date) -> dict[str, Any]:
    durations: list[float] = []
    failures, violations = 0, list(preface)
    if entry is not None:
        durations, failures, sample_violations = _sample_violations(contract, entry)
        violations += sample_violations
    value = nearest_rank(durations, contract.statistic)
    target_met, in_ceiling, bound_violations = _bound_violations(contract, value, as_of)
    violations += bound_violations
    ceiling = contract.ceiling
    verdict = "failed" if violations else ("within_ceiling" if in_ceiling else "met")
    return {"id": contract.id, "hook": hook, "verdict": verdict, "statistic": contract.statistic, "value_ms": value,
            "target_ms": contract.target, "target_met": target_met,
            "ceiling_ms": None if ceiling is None else ceiling.value,
            "review_by": None if ceiling is None else ceiling.review_by, "successes": len(durations),
            "failures": failures, "violations": violations}


def evaluate_journeys(contracts: Sequence[tuple[str, JourneyContract]], evidence: Union[JourneyEvidence, str],
                      as_of: date, head_sha: Optional[str]) -> dict[str, Any]:
    """The evaluation of ``(hook, contract)`` pairs against ``evidence`` (or the reason it is invalid) measured at
    the checkout ``head_sha`` (``None``: unresolvable) on the host UTC day ``as_of``: ``{ok, as_of, head_sha, claim,
    journeys: [{id, hook, verdict: met | within_ceiling | failed, statistic, value_ms, target_ms, target_met,
    ceiling_ms, review_by, successes, failures, violations: [{code, message}]}], target_misses, uncontracted}``.
    ``ok`` only when every journey is ``met`` or ``within_ceiling``; ``target_misses`` lists every journey with a
    computed value that misses its target (an active ceiling included); evidence ids without a contract are listed
    under ``uncontracted`` and never gate."""
    preface: list[dict[str, str]] = []
    entries: dict[str, JourneyEvidenceEntry] = {}
    if isinstance(evidence, str):
        preface.append(_violation(INVALID_EVIDENCE, evidence))
    else:
        entries = {entry.id: entry for entry in evidence.journeys}
        if head_sha is None or evidence.head_sha != head_sha:
            preface.append(_violation(STALE_EVIDENCE, f"evidence measured {evidence.head_sha}, not the checkout HEAD "
                                                      f"{head_sha or '(unresolvable)'}"))
    journeys: list[dict[str, Any]] = []
    for hook, contract in sorted(contracts, key=lambda pair: pair[1].id):
        missing = [] if contract.id in entries or isinstance(evidence, str) else [
            _violation(MISSING_EVIDENCE, f"journey `{contract.id}` is absent from the evidence")]
        journeys.append(_journey(hook, contract, entries.get(contract.id), preface + missing, as_of))
    contracted = {contract.id for _, contract in contracts}
    return {"ok": all(j["verdict"] != "failed" for j in journeys), "as_of": as_of.isoformat(), "head_sha": head_sha,
            "claim": CLAIM, "journeys": journeys,
            "target_misses": [j["id"] for j in journeys if j["value_ms"] is not None and not j["target_met"]],
            "uncontracted": sorted(set(entries) - contracted)}
