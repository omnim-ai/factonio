"""Stryker mutation-testing-report-schema v2 Report Parser (``mutation_v2``): per-status mutant counts and the
mutation score recomputed from the raw mutants (a report's own score is ignored); ``Survived`` and ``NoCoverage``
mutants are the actionable findings."""

from __future__ import annotations

from typing import Any, Optional

from ...foundation.ports import ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, Findings, decode_report, line_number, nested, optional, require

STATUS_METRICS: dict[str, str] = {
    "Killed": "killed_count", "Survived": "survived_count", "Timeout": "timeout_count",
    "NoCoverage": "no_coverage_count", "CompileError": "compile_error_count", "RuntimeError": "runtime_error_count",
    "Ignored": "ignored_count", "Pending": "pending_count",
}
ACTIONABLE_STATUSES: tuple[str, ...] = ("Survived", "NoCoverage")


def is_schema_v2(version: Any) -> bool:
    return isinstance(version, str) and (version == "2" or version.startswith("2."))


def mutation_score(counts: dict[str, int]) -> Optional[float]:
    """``100 * (killed + timeout) / (killed + timeout + survived + no_coverage)``; ``None`` over zero mutants."""
    detected = counts["killed_count"] + counts["timeout_count"]
    valid = detected + counts["survived_count"] + counts["no_coverage_count"]
    return None if valid == 0 else 100.0 * detected / valid


class MutationV2ReportParser:
    """`ports.ReportParser` for Stryker ``schemaVersion`` ``"2"`` / ``"2.x"`` mutation reports."""

    id = "mutation_v2"
    suffixes: tuple[str, ...] = (".json",)
    hook_kinds: tuple[str, ...] = ("mutation",)
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("min_mutation_score", "mutation_score", "min", 80.0),
        ReportThreshold("max_pending_count", "pending_count", "max", 0.0),
        ReportThreshold("max_survived_count", "survived_count", "max"),
        ReportThreshold("max_no_coverage_count", "no_coverage_count", "max"),
    )

    def parse(self, data: bytes) -> ReportSummary:
        return self._summary(decode_report(data, self.max_bytes, "mutation_v2"))

    def _summary(self, doc: dict[str, Any]) -> ReportSummary:
        if not is_schema_v2(doc.get("schemaVersion")):
            raise ReportParseError("mutation_v2 report schemaVersion must be '2' or '2.x'")
        counts = dict.fromkeys(STATUS_METRICS.values(), 0)
        findings = Findings()
        for path, file_result in require(doc.get("files"), dict, "mutation_v2 files").items():
            mutants = require(require(file_result, dict, "mutation_v2 file").get("mutants"), list,
                              "mutation_v2 file mutants")
            for mutant in mutants:
                mutant = require(mutant, dict, "mutation_v2 mutant")
                status = self._count(mutant, counts)
                name = optional(mutant, "mutatorName", str, "mutation_v2 mutant")
                line = line_number(nested(mutant, ("location", "start", "line"), int, "mutation_v2 mutant"),
                                   "mutation_v2 mutant location.start.line")
                if status in ACTIONABLE_STATUSES:
                    findings.add(name, status, f"{name or 'mutant'} {status}", path, line)
        metrics: dict[str, Optional[float]] = {**counts, "mutant_count": sum(counts.values()),
                                               "mutation_score": mutation_score(counts)}
        return findings.summary(self.id, metrics)

    @staticmethod
    def _count(mutant: dict[str, Any], counts: dict[str, int]) -> str:
        status = mutant.get("status")
        if not isinstance(status, str) or status not in STATUS_METRICS:
            raise ReportParseError(f"mutation_v2 mutant status must be one of {', '.join(STATUS_METRICS)}")
        counts[STATUS_METRICS[status]] += 1
        return status
