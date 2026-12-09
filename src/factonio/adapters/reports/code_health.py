"""Code-health Report Parser (``code_health``) for the ``tools/code_health_check.py --json`` report: metrics are
recomputed from ``checked`` / ``violations`` / ``exempt`` / ``errors`` and the optional ``dry`` (the report's own
``ok`` is ignored); violations and errors are the actionable findings. An absent ``dry`` leaves ``dry_failed``
undefined (``None``), and ``max_dry_failed`` is unbounded unless a config declares it."""

from __future__ import annotations

from typing import Any, Optional

from ...foundation.ports import ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, Findings, decode_report, line_number, non_negative, optional, require

FunctionKey = tuple[str, str, Optional[int]]


def _entries(doc: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return [require(entry, dict, f"code_health {key} entry") for entry in require(doc.get(key), list,
                                                                                    f"code_health {key}")]


def _function(entry: dict[str, Any]) -> tuple[FunctionKey, float]:
    """An entry's ``(path, function, line)`` identity and its ``crap`` score."""
    key = (require(entry.get("path"), str, "code_health entry path"),
           require(entry.get("function"), str, "code_health entry function"),
           line_number(optional(entry, "line", int, "code_health entry"), "code_health entry line"))
    return key, non_negative(entry.get("crap"), "code_health entry crap")


def dry_failed(doc: dict[str, Any]) -> Optional[int]:
    """``None`` without a ``dry`` key; else ``1`` when the clone check ran (``dry.ran``) and failed (``dry.ok``
    false), else ``0``. A present ``dry`` (even ``null``) is validated strictly."""
    if "dry" not in doc:
        return None
    dry = require(doc["dry"], dict, "code_health dry")
    ran, ok = require(dry.get("ran"), bool, "code_health dry.ran"), require(dry.get("ok"), bool, "code_health dry.ok")
    return int(ran and not ok)


class CodeHealthReportParser:
    """`ports.ReportParser` for ``tools/code_health_check.py --json`` reports."""

    id = "code_health"
    suffixes: tuple[str, ...] = (".json",)
    hook_kinds: tuple[str, ...] = ("code_health",)
    max_bytes = MAX_REPORT_BYTES
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("max_violation_count", "violation_count", "max", 0.0),
        ReportThreshold("max_error_count", "error_count", "max", 0.0),
        ReportThreshold("max_dry_failed", "dry_failed", "max"),
        ReportThreshold("max_worst_crap", "worst_crap", "max"),
    )

    def parse(self, data: bytes) -> ReportSummary:
        return self._summary(decode_report(data, self.max_bytes, "code_health"))

    def _summary(self, doc: dict[str, Any]) -> ReportSummary:
        checked = [_function(entry) for entry in _entries(doc, "checked")]
        exempt = {_function(entry)[0] for entry in _entries(doc, "exempt")}
        violations = _entries(doc, "violations")
        errors = [require(error, str, "code_health error") for error in require(doc.get("errors"), list,
                                                                                  "code_health errors")]
        findings = Findings()
        for entry in violations:
            (path, function, line), crap = _function(entry)
            findings.add("crap", "error", f"{function} CRAP {crap:g}", path, line)
        for error in errors:
            findings.add("error", "error", error)
        metrics: dict[str, Optional[float]] = {
            "checked_count": len(checked), "violation_count": len(violations), "error_count": len(errors),
            "worst_crap": max((crap for key, crap in checked if key not in exempt), default=0.0),
            "dry_failed": dry_failed(doc),
        }
        return findings.summary(self.id, metrics)
