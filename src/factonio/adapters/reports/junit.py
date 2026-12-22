"""JUnit XML Report Parser (``junit``): metrics are recomputed from every ``<testcase>`` at any depth under a
``<testsuites>`` / ``<testsuite>`` root (suite-level count attributes are ignored); failed and errored testcases are
the actionable findings. expat reads the bytes with a fail-closed handler on every DOCTYPE, entity declaration and
external entity reference, so no entity is ever expanded or fetched (no XXE, no billion laughs)."""

from __future__ import annotations

import heapq
import re
from typing import Any, NoReturn, Optional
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
_WORST = ("error", "failure", "flaky", "skipped", "not_run")
# Children by which a runner that retries inside one report records a failure of the same case before its last result.
RERUNS = frozenset({"flakyFailure", "flakyError", "rerunFailure", "rerunError", "rerun"})
# The only nesting in which `cases` reads a result row: anything inside output, properties or a case is not one.
_ROWS: dict[str, tuple[str, ...]] = {"testsuites": ("testsuite",), "testsuite": ("testsuite", "testcase")}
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


def _local(name: str) -> str:
    """The local part of a name expat expanded as ``namespace local`` (or of one without a namespace)."""
    return name.rpartition(" ")[2]


class _Testcase:
    __slots__ = ("attrs", "index", "line", "messages")

    def __init__(self, index: int, attrs: dict[str, str]) -> None:
        self.index, self.attrs, self.line = index, attrs, _line(attrs.get("line"))
        self.messages: dict[str, Optional[str]] = {}

    def outcome(self) -> str:
        return next((tag for tag in OUTCOMES if tag in self.messages), "passed")

    def stated_outcome(self) -> str:
        """`outcome`, or worse when an attribute says the case failed or did not run or the report records an earlier
        failure of it (``flaky``); ``unknown`` for a status no reader understands."""
        words = {value.strip().lower() for key, value in self.attrs.items() if _local(key) in ("status", "result")}
        found = {self.outcome(), *(outcome for outcome, known in _STATED if words & known),
                 *("flaky" for tag in self.messages if tag in RERUNS)}
        worst = next((outcome for outcome in _WORST if outcome in found), None)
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

    def __init__(self) -> None:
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


class _CaseReader:
    """expat element handlers for `JunitReportParser.cases`: a row is a testcase directly in a suite of the root's own
    namespace. A child that takes a pass away counts under any prefix or namespace."""

    def __init__(self) -> None:
        self.path: list[str] = []  # the role of each open element, "" for one that holds no rows
        self.space = ""
        self.rows: list[_Testcase] = []

    def start(self, name: str, attrs: dict[str, str]) -> None:
        space, _, local = name.rpartition(" ")
        if not self.path:
            if local not in ROOTS:
                raise ReportParseError(f"junit report root must be one of {', '.join(ROOTS)}")
            self.space = space
            self.path.append(local)
            return
        parent = self.path[-1]
        if parent == "testcase" and (local in OUTCOMES or local in RERUNS):
            self.rows[-1].messages.setdefault(local, attrs.get("message"))
        self.path.append(local if space == self.space and local in _ROWS.get(parent, ()) else "")
        if self.path[-1] == "testcase":
            self.rows.append(_Testcase(len(self.rows) + 1, attrs))

    def end(self, _name: str) -> None:
        self.path.pop()


def _walk(data: bytes, max_bytes: int, handlers: _Collector | _CaseReader, separator: Optional[str] = None) -> None:
    """Feed ``data`` to ``handlers``; names are expanded by namespace only with a ``separator``."""
    if not isinstance(data, bytes):
        raise ReportParseError("junit report must be bytes")
    if len(data) > max_bytes:
        raise ReportParseError(f"junit report exceeds {max_bytes} bytes")
    parser = expat.ParserCreate(namespace_separator=separator)
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.EntityDeclHandler = _reject_dtd
    parser.ExternalEntityRefHandler = _reject_dtd
    parser.StartElementHandler = handlers.start
    parser.EndElementHandler = handlers.end
    try:
        parser.Parse(data, True)
    except ReportParseError:
        raise
    except (expat.ExpatError, LookupError, ValueError) as exc:  # malformed XML, unknown or multi-byte encoding
        raise ReportParseError(f"junit report is not valid XML: {type(exc).__name__}") from None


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
        collector = _Collector()
        _walk(data, self.max_bytes, collector)
        counts = collector.counts
        metrics: dict[str, Optional[float]] = {
            "tests": sum(counts.values()), "passed": counts["passed"], "failures": counts["failure"],
            "errors": counts["error"], "skipped": counts["skipped"],
        }
        return collector.findings().summary(self.id, metrics)

    def cases(self, data: bytes) -> tuple[ReportCase, ...]:
        """Every result row in document order (`ports.CaseReportParser`), names raw and never joined for display."""
        reader = _CaseReader()
        _walk(data, self.max_bytes, reader, " ")
        return tuple((case.attrs.get("classname"), case.attrs.get("name"), case.stated_outcome()) for case in reader.rows)
