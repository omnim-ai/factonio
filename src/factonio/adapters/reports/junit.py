"""JUnit XML Report Parser (``junit``): metrics are recomputed from every ``<testcase>`` at any depth under a
``<testsuites>`` / ``<testsuite>`` root (suite-level count attributes are ignored); failed and errored testcases are
the actionable findings. expat reads the bytes with a fail-closed handler on every DOCTYPE, entity declaration and
external entity reference, so no entity is ever expanded or fetched (no XXE, no billion laughs)."""

from __future__ import annotations

import heapq
import re
from typing import Any, Callable, NoReturn, Optional
from xml.parsers import expat

from ...foundation.ports import MAX_REPORT_FINDINGS, ReportCase, ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, Findings, FindingsDigest

ROOTS: tuple[str, ...] = ("testsuites", "testsuite")
# A testcase's classifying child, in precedence order; the first two are findings.
OUTCOMES: tuple[str, ...] = ("error", "failure", "skipped")
# What a testcase's own ``status`` / ``result`` attributes state, worst first; `cases` only, never the summary.
_STATED: tuple[tuple[str, frozenset[str]], ...] = (
    ("error", frozenset({"error", "errored"})), ("failure", frozenset({"failure", "failed", "fail"})),
    ("skipped", frozenset({"skipped", "skip", "ignored", "disabled", "pending"})),
    ("not_run", frozenset({"notrun", "not_run", "not run", "suppressed"})),
)
_RAN = frozenset({"", "run", "completed", "passed", "pass", "success", "successful", "ok"})
_LINE = re.compile(r"[0-9]+")


def _reject_dtd(*_: Any) -> NoReturn:
    raise ReportParseError("junit report must not declare a DOCTYPE, entity or external entity")


def _line(value: Optional[str]) -> Optional[int]:
    """A testcase ``line`` attribute as a positive int, ``None`` when absent."""
    if value is None:
        return None
    if not _LINE.fullmatch(value) or int(value) < 1:
        raise ReportParseError("junit testcase line must be a positive decimal integer")
    return int(value)


class _Testcase:
    __slots__ = ("attrs", "index", "line", "messages")

    def __init__(self, index: int, attrs: dict[str, str]) -> None:
        self.index, self.attrs, self.line = index, attrs, _line(attrs.get("line"))
        self.messages: dict[str, Optional[str]] = {}

    def outcome(self) -> str:
        return next((tag for tag in OUTCOMES if tag in self.messages), "passed")

    def stated_outcome(self) -> str:
        """`outcome`, or worse when an attribute says the case failed or did not run; ``unknown`` for a status no
        reader understands."""
        words = {self.attrs.get(key, "").strip().lower() for key in ("status", "result")}
        found = {self.outcome(), *(outcome for outcome, known in _STATED if words & known)}
        worst = next((outcome for outcome, _ in _STATED if outcome in found), None)
        return worst or ("passed" if words <= _RAN else "unknown")

    def label(self, outcome: str) -> str:
        name = ".".join(part for part in (self.attrs.get("classname"), self.attrs.get("name")) if part)
        message = self.messages.get(outcome)
        return f"{name}: {message}" if message else name


class _Collector:
    """expat element handlers: a stack of open elements (a `_Testcase` or ``None``), never a tree. A testcase's
    outcome is known only at its end tag, so findings are kept in a bounded max-heap on start-tag index: the
    `MAX_REPORT_FINDINGS` earliest in document order survive even when testcases nest, while ``digest`` hashes every
    failed or errored testcase's full identity (outcome, raw classname, name, message, file and line)."""

    def __init__(self, observe: Optional[Callable[[_Testcase], None]] = None) -> None:
        self.observe = observe
        self.stack: list[Optional[_Testcase]] = []
        self.counts = dict.fromkeys(("passed", *OUTCOMES), 0)
        self.started = self.finding_count = 0
        self.earliest: list[tuple[int, str, _Testcase]] = []  # (-index, outcome, case)
        self.digest = FindingsDigest()

    def start(self, name: str, attrs: dict[str, str]) -> None:
        if not self.stack and name not in ROOTS:
            raise ReportParseError(f"junit report root must be one of {', '.join(ROOTS)}")
        parent = self.stack[-1] if self.stack else None
        if parent is not None and name in OUTCOMES:
            parent.messages.setdefault(name, attrs.get("message"))
        if name == "testcase":
            self.started += 1
            self.stack.append(_Testcase(self.started, attrs))
        else:
            self.stack.append(None)

    def end(self, _name: str) -> None:
        case = self.stack.pop()
        if case is None:
            return
        outcome = case.outcome()
        self.counts[outcome] += 1
        if self.observe is not None:
            self.observe(case)
        if outcome in OUTCOMES[:2]:
            self.finding_count += 1
            self.digest.add(outcome, case.attrs.get("classname"), case.attrs.get("name"), case.messages.get(outcome),
                            case.attrs.get("file"), case.line)
            heapq.heappush(self.earliest, (-case.index, outcome, case))
            if len(self.earliest) > MAX_REPORT_FINDINGS:
                heapq.heappop(self.earliest)

    def findings(self) -> Findings:
        findings = Findings()
        for _, outcome, case in sorted(self.earliest, reverse=True):
            findings.add(outcome, "error", case.label(outcome), case.attrs.get("file"), case.line)
        findings.count, findings.digest = self.finding_count, self.digest
        return findings


def _collect(data: bytes, max_bytes: int, observe: Optional[Callable[[_Testcase], None]] = None) -> _Collector:
    if not isinstance(data, bytes):
        raise ReportParseError("junit report must be bytes")
    if len(data) > max_bytes:
        raise ReportParseError(f"junit report exceeds {max_bytes} bytes")
    collector, parser = _Collector(observe), expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.EntityDeclHandler = _reject_dtd
    parser.ExternalEntityRefHandler = _reject_dtd
    parser.StartElementHandler = collector.start
    parser.EndElementHandler = collector.end
    try:
        parser.Parse(data, True)
    except ReportParseError:
        raise
    except (expat.ExpatError, LookupError, ValueError) as exc:  # malformed XML, unknown or multi-byte encoding
        raise ReportParseError(f"junit report is not valid XML: {type(exc).__name__}") from None
    return collector


class JunitReportParser:
    """`ports.ReportParser` for JUnit XML test reports."""

    id = "junit"
    suffixes: tuple[str, ...] = (".xml",)
    hook_kinds: tuple[str, ...] = ("property_test", "custom")
    max_bytes = MAX_REPORT_BYTES
    # A hook may declare `quarantined_tests`; the runtime hands the active ids to its command.
    supports_quarantined_tests = True
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("max_failures", "failures", "max", 0.0),
        ReportThreshold("max_errors", "errors", "max", 0.0),
        ReportThreshold("min_tests", "tests", "min", 1.0),
    )

    def parse(self, data: bytes) -> ReportSummary:
        collector = _collect(data, self.max_bytes)
        counts = collector.counts
        metrics: dict[str, Optional[float]] = {
            "tests": sum(counts.values()), "passed": counts["passed"], "failures": counts["failure"],
            "errors": counts["error"], "skipped": counts["skipped"],
        }
        return collector.findings().summary(self.id, metrics)

    def cases(self, data: bytes) -> tuple[ReportCase, ...]:
        """Every testcase in document order (`ports.CaseReportParser`), names raw and never joined for display."""
        found: list[tuple[int, ReportCase]] = []
        _collect(data, self.max_bytes, lambda case: found.append(
            (case.index, (case.attrs.get("classname"), case.attrs.get("name"), case.stated_outcome()))))
        return tuple(row for _, row in sorted(found, key=lambda item: item[0]))
