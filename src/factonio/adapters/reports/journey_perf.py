"""Journey evidence Report Parser (``journey_perf``, evidence ``schema_version`` 1, ``.json``, ``custom`` hooks):
the raw per-sample measurements a probe wrote for its hook's journey contracts (`parse_journey_evidence`). It
never computes a verdict or trusts a probe-computed statistic; unknown keys are ignored and every other deviation
(wrong type, non-finite number, duplicate journey id, malformed head) fails closed with `ports.ReportParseError`.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from ...foundation.journey_contract import (
    EVIDENCE_SCHEMA_VERSION, JOURNEY_ID_RE, SAMPLE_OUTCOMES, TOKEN_RE, JourneyEvidence, JourneyEvidenceEntry,
    JourneySample,
)
from ...foundation.ports import ReportParseError, ReportSummary, ReportThreshold, is_finite_number
from ...foundation.validators import FULL_SHA_LOWER_PATTERN
from .common import MAX_REPORT_BYTES, decode_report, decode_text, require

_WHAT = "journey_perf"
_MAX_COUNT = 10**9


def _text(value: Any, what: str, pattern: Any = TOKEN_RE) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ReportParseError(f"{_WHAT} {what} must match {pattern.pattern}")
    return value


def _count(value: Any, what: str) -> int:
    count: int = require(value, int, f"{_WHAT} {what}")
    if not 0 <= count <= _MAX_COUNT:
        raise ReportParseError(f"{_WHAT} {what} must be an integer from 0 to {_MAX_COUNT}")
    return count


def _sample(raw: Any, index: int) -> JourneySample:
    entry = require(raw, dict, f"{_WHAT} sample {index}")
    outcome = entry.get("outcome")
    if outcome not in SAMPLE_OUTCOMES:
        raise ReportParseError(f"{_WHAT} sample outcome must be one of {', '.join(SAMPLE_OUTCOMES)}")
    duration = entry.get("duration_ms")
    if not is_finite_number(duration) or duration < 0:
        raise ReportParseError(f"{_WHAT} sample duration_ms must be a finite non-negative number")
    signal: Optional[str] = _text(entry["signal"], "sample signal") if "signal" in entry else None
    return JourneySample(str(outcome), float(duration), signal)


def _entry(raw: Any) -> JourneyEvidenceEntry:
    entry = require(raw, dict, f"{_WHAT} journey")
    scale = require(entry.get("workload_scale"), dict, f"{_WHAT} journey workload_scale")
    samples = require(entry.get("samples"), list, f"{_WHAT} journey samples")
    return JourneyEvidenceEntry(
        id=_text(entry.get("id"), "journey id", JOURNEY_ID_RE), scope=_text(entry.get("scope"), "journey scope"),
        phase=_text(entry.get("phase"), "journey phase"), cache=_text(entry.get("cache"), "journey cache"),
        concurrency=_count(entry.get("concurrency"), "journey concurrency"),
        warmup=_count(entry.get("warmup"), "journey warmup"),
        workload_scale=tuple(sorted((_text(k, "workload_scale key"), _count(v, "workload_scale value"))
                                    for k, v in scale.items())),
        samples=tuple(_sample(s, i) for i, s in enumerate(samples)))


def parse_journey_evidence(data: Any, max_bytes: int = MAX_REPORT_BYTES) -> JourneyEvidence:
    """The `JourneyEvidence` of strictly UTF-8 JSON ``data`` (at most ``max_bytes``): ``{"schema_version": 1,
    "head_sha", "journeys": [{"id", "scope", "phase", "cache", "concurrency", "warmup", "workload_scale",
    "samples": [{"outcome", "duration_ms", "signal"?}]}]}``; `ReportParseError` on anything else."""
    decode_text(data, max_bytes, _WHAT)  # strict UTF-8: json.loads(bytes) would accept UTF-16/32
    doc = decode_report(data, max_bytes, _WHAT)
    version = require(doc.get("schema_version"), int, f"{_WHAT} schema_version")
    if version != EVIDENCE_SCHEMA_VERSION:
        raise ReportParseError(f"{_WHAT} schema_version must be {EVIDENCE_SCHEMA_VERSION}")
    entries = [_entry(raw) for raw in require(doc.get("journeys"), list, f"{_WHAT} journeys")]
    if len({e.id for e in entries}) != len(entries):
        raise ReportParseError(f"{_WHAT} journey ids must be unique")
    head_sha = require(doc.get("head_sha"), str, f"{_WHAT} head_sha")
    if re.fullmatch(FULL_SHA_LOWER_PATTERN, head_sha) is None:
        raise ReportParseError(f"{_WHAT} head_sha must be a 40 or 64 character lowercase hex commit id")
    return JourneyEvidence(head_sha, tuple(sorted(entries, key=lambda e: e.id)))


class JourneyPerfReportParser:
    """`ports.ReportParser` for schema-1 ``journey_perf`` evidence; the hook's ``report.journeys`` hold the
    contracts, and the summary counts journeys and samples and carries the parsed ``journey_evidence`` (the verdict
    is computed from its samples by `harness.journey_eval`)."""

    id = "journey_perf"
    suffixes: tuple[str, ...] = (".json",)
    hook_kinds: tuple[str, ...] = ("custom",)
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = ()
    supports_journeys = True

    def parse(self, data: bytes) -> ReportSummary:
        evidence = parse_journey_evidence(data, self.max_bytes)
        metrics = {"journeys": len(evidence.journeys),
                   "samples": sum(len(entry.samples) for entry in evidence.journeys)}
        return ReportSummary(self.id, metrics, (), 0, journey_evidence=evidence)
