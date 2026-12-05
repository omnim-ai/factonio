"""SARIF 2.1.0 Report Parser (``sarif``): counts every result of every run by effective level, ``kind`` and
accepted suppression; ``error`` / ``warning`` / ``note`` results are the actionable findings."""

from __future__ import annotations

from typing import Any, Optional

from ...ports import ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, Findings, decode_report, line_number, nested, optional, require

LEVELS: tuple[str, ...] = ("error", "warning", "note", "none")
ACTIONABLE_LEVELS: tuple[str, ...] = ("error", "warning", "note")
SUPPRESSION_STATUSES: tuple[str, ...] = ("accepted", "underReview", "rejected")


def _level(value: Any, what: str) -> Optional[str]:
    if value is not None and require(value, str, what) not in LEVELS:
        raise ReportParseError(f"{what} must be one of {', '.join(LEVELS)}")
    return value


def _is_suppressed(result: dict[str, Any]) -> bool:
    """True when a ``suppressions`` entry has no ``status`` or is ``accepted``."""
    suppressed = False
    for entry in optional(result, "suppressions", list, "sarif result") or ():
        status = optional(require(entry, dict, "sarif suppression"), "status", str, "sarif suppression")
        if status is not None and status not in SUPPRESSION_STATUSES:
            raise ReportParseError(f"sarif suppression status must be one of {', '.join(SUPPRESSION_STATUSES)}")
        suppressed = suppressed or status in (None, "accepted")
    return suppressed


def _rule_index(result: dict[str, Any]) -> Optional[int]:
    """The result's ``ruleIndex`` (else ``rule.index``); ``None`` for absent or SARIF's ``-1`` "no index"."""
    index = optional(result, "ruleIndex", int, "sarif result")
    if index is None:
        index = nested(result, ("rule", "index"), int, "sarif result")
    if index is not None and index < -1:
        raise ReportParseError("sarif rule index must be at least -1")
    return None if index == -1 else index


def _rule(rules: Optional[list[Any]], result: dict[str, Any]) -> Optional[dict[str, Any]]:
    """The ``tool.driver.rules`` entry the result references by index, else by ``ruleId``; ``None`` when none."""
    index = _rule_index(result)
    if index is not None:
        if rules is None or index >= len(rules):
            raise ReportParseError(f"sarif rule index {index} names no tool.driver.rules entry")
        return require(rules[index], dict, "sarif rule")
    rule_id = optional(result, "ruleId", str, "sarif result")
    if rule_id is None:
        return None
    for rule in rules or ():
        if require(rule, dict, "sarif rule").get("id") == rule_id:
            return rule
    return None


def _effective_level(rules: Optional[list[Any]], result: dict[str, Any]) -> str:
    level = _level(result.get("level"), "sarif result.level")
    if level is None:
        rule = _rule(rules, result)
        level = None if rule is None else _level(
            nested(rule, ("defaultConfiguration", "level"), str, "sarif rule"), "sarif rule level")
    return level or "warning"


def _add_finding(findings: Findings, result: dict[str, Any], level: str) -> None:
    rule = optional(result, "ruleId", str, "sarif result") or nested(result, ("rule", "id"), str, "sarif result")
    message = nested(result, ("message", "text"), str, "sarif result")
    locations = optional(result, "locations", list, "sarif result") or [{}]
    location = require(locations[0], dict, "sarif location")
    physical = ("physicalLocation",)
    uri = nested(location, (*physical, "artifactLocation", "uri"), str, "sarif location")
    line = line_number(nested(location, (*physical, "region", "startLine"), int, "sarif location"),
                       "sarif region.startLine")
    findings.add(rule, level, message, uri, line)


class SarifReportParser:
    """`ports.ReportParser` for SARIF ``version: "2.1.0"`` logs."""

    id = "sarif"
    suffixes: tuple[str, ...] = (".sarif", ".sarif.json")
    hook_kinds: tuple[str, ...] = ("static_check", "architecture", "code_health", "custom", "property_test")
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("max_error_count", "error_count", "max", 0.0),
        ReportThreshold("max_warning_count", "warning_count", "max"),
        ReportThreshold("max_note_count", "note_count", "max"),
        ReportThreshold("max_total_count", "total_count", "max"),
    )

    def parse(self, data: bytes) -> ReportSummary:
        return self._summary(decode_report(data, self.max_bytes, "sarif"))

    def _summary(self, doc: dict[str, Any]) -> ReportSummary:
        if doc.get("version") != "2.1.0":
            raise ReportParseError("sarif report version must be '2.1.0'")
        counts = dict.fromkeys((*LEVELS, "suppressed"), 0)
        findings = Findings()
        for run in require(doc.get("runs"), list, "sarif runs"):
            run = require(run, dict, "sarif run")
            rules = nested(run, ("tool", "driver", "rules"), list, "sarif run")
            for result in require(run.get("results"), list, "sarif run.results"):
                bucket = self._bucket(rules, require(result, dict, "sarif result"), findings)
                counts[bucket] += 1
        metrics: dict[str, Optional[float]] = {f"{name}_count": n for name, n in counts.items()}
        metrics["total_count"] = sum(counts.values())
        return findings.summary(self.id, metrics)

    @staticmethod
    def _bucket(rules: Optional[list[Any]], result: dict[str, Any], findings: Findings) -> str:
        _level(result.get("level"), "sarif result.level")
        if _is_suppressed(result):
            return "suppressed"
        kind = optional(result, "kind", str, "sarif result")
        if kind is not None and kind != "fail":
            return "none"
        level = _effective_level(rules, result)
        if level in ACTIONABLE_LEVELS:
            _add_finding(findings, result, level)
        return level
