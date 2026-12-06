"""SARIF 2.1.0 Report Parser (``sarif``): counts every result of every run by effective level, ``kind`` and
accepted suppression; ``error`` / ``warning`` / ``note`` results are the actionable findings."""

from __future__ import annotations

from typing import Any, Optional

from ...foundation.ports import ReportParseError, ReportSummary, ReportThreshold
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


RuleTable = tuple[tuple[Optional[str], str], ...]


def _rule_table(rules: list[Any]) -> RuleTable:
    """Every ``tool.driver.rules`` entry checked once as ``(id, default level)``, before any result references it."""
    table = []
    for rule in rules:
        rule = require(rule, dict, "sarif rule")
        level = _level(nested(rule, ("defaultConfiguration", "level"), str, "sarif rule"), "sarif rule level")
        table.append((optional(rule, "id", str, "sarif rule"), level or "warning"))
    return tuple(table)


def _rule_index(rules: RuleTable, result: dict[str, Any]) -> Optional[int]:
    """The result's ``ruleIndex`` (else ``rule.index``); ``None`` for absent or SARIF's ``-1`` "no index". Both
    fields must name a ``rules`` entry (or be ``-1``) whichever one wins."""
    indices = (optional(result, "ruleIndex", int, "sarif result"), nested(result, ("rule", "index"), int,
                                                                          "sarif result"))
    for index in indices:
        if index is not None and not -1 <= index < len(rules):
            raise ReportParseError(f"sarif rule index {index} names no tool.driver.rules entry")
    index = indices[1] if indices[0] is None else indices[0]
    return None if index == -1 else index


def _effective_level(rules: RuleTable, result: dict[str, Any]) -> str:
    """The result's ``level``, else the default level of the rule it references by index (else of the first rule
    matching its ``ruleId``), else ``warning``."""
    index = _rule_index(rules, result)
    rule_id = optional(result, "ruleId", str, "sarif result")
    if index is not None:
        default = rules[index][1]
    else:
        default = next((level for known, level in rules if rule_id is not None and known == rule_id), "warning")
    return _level(optional(result, "level", str, "sarif result"), "sarif result.level") or default


def _location(location: Any) -> tuple[Optional[str], Optional[int]]:
    location = require(location, dict, "sarif location")
    physical = ("physicalLocation",)
    uri = nested(location, (*physical, "artifactLocation", "uri"), str, "sarif location")
    line = line_number(nested(location, (*physical, "region", "startLine"), int, "sarif location"),
                       "sarif region.startLine")
    return uri, line


def _finding_fields(result: dict[str, Any]) -> tuple[Optional[str], Optional[str], Optional[str], Optional[int]]:
    """The checked ``(rule, message, uri, line)`` of a result: every location is checked, the first one is kept."""
    rule_id = optional(result, "ruleId", str, "sarif result")
    rule_ref = nested(result, ("rule", "id"), str, "sarif result")
    message = nested(result, ("message", "text"), str, "sarif result")
    places = [_location(entry) for entry in optional(result, "locations", list, "sarif result") or ()]
    uri, line = places[0] if places else (None, None)
    return rule_id or rule_ref, message, uri, line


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
            rules = _rule_table(nested(run, ("tool", "driver", "rules"), list, "sarif run") or [])
            for result in require(run.get("results"), list, "sarif run.results"):
                bucket = self._bucket(rules, require(result, dict, "sarif result"), findings)
                counts[bucket] += 1
        metrics: dict[str, Optional[float]] = {f"{name}_count": n for name, n in counts.items()}
        metrics["total_count"] = sum(counts.values())
        return findings.summary(self.id, metrics)

    @staticmethod
    def _bucket(rules: RuleTable, result: dict[str, Any], findings: Findings) -> str:
        """Checks every known field of ``result`` before classifying it, so no bucket skips validation."""
        level = _effective_level(rules, result)
        suppressed = _is_suppressed(result)
        kind = optional(result, "kind", str, "sarif result")
        rule, message, uri, line = _finding_fields(result)
        if suppressed:
            return "suppressed"
        if kind is not None and kind != "fail":
            return "none"
        if level in ACTIONABLE_LEVELS:
            findings.add(rule, level, message, uri, line)
        return level
