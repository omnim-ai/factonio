"""Shared zero-I/O helpers of the built-in Report Parsers: capped strict JSON / UTF-8 / entity-free XML decoding,
fail-closed field access, barrier-scrubbed, single-line, length-capped findings and recomputed line-coverage
summaries."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Callable, NoReturn, Optional
from xml.parsers import expat

from ...foundation.ports import (
    MAX_REPORT_FINDINGS, EventPresence, FileLineCoverage, ReportFinding, ReportParseError, ReportSummary, is_finite_number,
)
from ...foundation.validators import single_line
from ...foundation.private_text import HIDDEN, for_reader
from ...foundation.vocabulary import HOLDOUT_REDACTED, WITHHELD_BARRIER, WITHHELD_SENSITIVE

MAX_REPORT_BYTES = 16 * 1024 * 1024
MAX_FINDING_TEXT = 240
ELLIPSIS = "\u2026"
_UNDECLARED_REF = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#)")


def _reject_constant(name: str) -> Any:
    raise ReportParseError(f"report holds a non-finite number {name}")


def _finite_float(text: str) -> float:
    value = float(text)
    if not is_finite_number(value):
        raise ReportParseError("report holds a non-finite number")
    return value


def strict_json(text: str) -> Any:
    """``json.loads`` of ``text`` that raises `ReportParseError` on ``NaN``, ``Infinity`` or an overflowing float
    (any other decoding error propagates unchanged)."""
    return json.loads(text, parse_constant=_reject_constant, parse_float=_finite_float)


def decode_report(data: Any, max_bytes: int, what: str) -> dict[str, Any]:
    """The JSON object of ``data`` (bytes, at most ``max_bytes``), else `ReportParseError`; ``NaN``, ``Infinity``
    and overflowing floats are rejected while decoding."""
    if not isinstance(data, bytes):
        raise ReportParseError(f"{what} report must be bytes")
    if len(data) > max_bytes:
        raise ReportParseError(f"{what} report exceeds {max_bytes} bytes")
    try:
        doc = json.loads(data, parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError) as exc:  # JSONDecodeError, UnicodeDecodeError, int digit limit, nesting
        raise ReportParseError(f"{what} report is not valid JSON: {type(exc).__name__}") from None
    return require(doc, dict, f"{what} report")


def decode_text(data: Any, max_bytes: int, what: str) -> str:
    """``data`` (bytes, at most ``max_bytes``) strictly decoded as NUL-free UTF-8, else `ReportParseError`."""
    if not isinstance(data, bytes):
        raise ReportParseError(f"{what} report must be bytes")
    if len(data) > max_bytes:
        raise ReportParseError(f"{what} report exceeds {max_bytes} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ReportParseError(f"{what} report is not valid UTF-8") from None
    if "\0" in text:
        raise ReportParseError(f"{what} report must not contain NUL")
    return text


def _strict_expat(what: str, allowed_doctype_root: Optional[str]) -> Any:
    """A UTF-8-only expat parser that never reads a DTD and fails closed on a non-UTF-8 encoding declaration, every
    entity / notation declaration, external or skipped entity reference and DOCTYPE other than
    ``<!DOCTYPE allowed_doctype_root ...>`` without internal subset."""
    def reject(*_: Any) -> NoReturn:
        raise ReportParseError(f"{what} report must not declare or reference an entity or notation")

    def doctype(name: str, _system: Any, _public: Any, has_internal_subset: int) -> None:
        if allowed_doctype_root is None or name != allowed_doctype_root or has_internal_subset:
            raise ReportParseError(f"{what} report must not declare a DOCTYPE with another root or an internal subset")

    def xml_decl(_version: str, encoding: Optional[str], _standalone: int) -> None:
        if encoding is not None and encoding.upper() != "UTF-8":
            raise ReportParseError(f"{what} report must not declare an encoding other than UTF-8")

    parser = expat.ParserCreate("utf-8")  # a caller-set encoding overrides the XML declaration's
    parser.XmlDeclHandler = xml_decl
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = doctype
    parser.EntityDeclHandler = parser.UnparsedEntityDeclHandler = parser.NotationDeclHandler = reject
    parser.ExternalEntityRefHandler = parser.SkippedEntityHandler = reject
    return parser


def _feed(parser: Any, data: bytes, what: str) -> None:
    try:
        parser.Parse(data, True)
    except ReportParseError:
        raise
    except expat.ExpatError as exc:
        raise ReportParseError(f"{what} report is not valid XML: {type(exc).__name__}") from None


def parse_xml_strict(data: Any, max_bytes: int, what: str, *, root: str,
                     start: Callable[[str, dict[str, str]], None], end: Callable[[str], None],
                     text: Optional[Callable[[str], None]] = None,
                     allowed_doctype_root: Optional[str] = None) -> None:
    """Feed ``data`` (bytes, at most ``max_bytes``, NUL-free strict UTF-8) to the ``start`` / ``end`` / ``text``
    expat handlers, else `ReportParseError` on any other input, a non-UTF-8 encoding declaration, malformed XML or a
    document element other than ``root``. No entity is ever declared, expanded or fetched (no XXE, no billion
    laughs): every entity / notation declaration, external or undeclared entity reference fails closed, and so does
    every DOCTYPE except a ``<!DOCTYPE allowed_doctype_root ...>`` without an internal subset (its external DTD is
    never read)."""
    decode_text(data, max_bytes, what)

    # Behind an unread external DTD expat silently drops an undeclared entity in an attribute value (it reports
    # only those in content as skipped), so a first pass checks every raw start tag for one.
    def start_tag(raw: str) -> None:
        if raw[:1] == "<" and raw[1:2] not in ("!", "?", "/") and _UNDECLARED_REF.search(raw):
            raise ReportParseError(f"{what} report must not declare or reference an entity or notation")

    audit = _strict_expat(what, allowed_doctype_root)
    audit.DefaultHandler = start_tag
    _feed(audit, data, what)
    seen_root = False

    def first(name: str, attrs: dict[str, str]) -> None:
        nonlocal seen_root
        if not seen_root and name != root:
            raise ReportParseError(f"{what} report root must be {root}")
        seen_root = True
        start(name, attrs)

    parser = _strict_expat(what, allowed_doctype_root)
    parser.buffer_text = True
    parser.StartElementHandler, parser.EndElementHandler = first, end
    if text is not None:
        parser.CharacterDataHandler = text
    _feed(parser, data, what)


def source_path(value: Any, what: str) -> str:
    """A coverage record's source file path: a non-blank, NUL-free string, else `ReportParseError`."""
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ReportParseError(f"{what} must be a non-empty path without NUL")
    return value


def line_coverage_summary(parser: str, files: dict[str, FileLineCoverage]) -> ReportSummary:
    """A coverage `ReportSummary` with ``files`` as its ``line_coverage`` and the metrics recomputed from it:
    ``line_coverage`` is ``100 * covered / instrumented`` lines, ``None`` when no line is instrumented. The
    ``changed_*`` metrics stay ``None``: only the host gate (`harness.reports.apply_changed_line_coverage`) knows
    the diff."""
    covered = sum(len(lines.covered) for lines in files.values())
    instrumented = covered + sum(len(lines.missed) for lines in files.values())
    metrics: dict[str, Optional[float]] = {
        "file_count": len(files), "line_count": instrumented, "covered_line_count": covered,
        "line_coverage": None if instrumented == 0 else 100.0 * covered / instrumented,
        "changed_line_coverage": None, "changed_coverable_line_count": None, "changed_covered_line_count": None,
    }
    return ReportSummary(parser, metrics, (), 0, files)


def hit_lines_summary(parser: str, files: dict[str, dict[int, bool]]) -> ReportSummary:
    """`line_coverage_summary` of ``{path: {line: hit}}``: each file's hit lines are covered, the rest missed."""
    return line_coverage_summary(parser, {
        path: FileLineCoverage(frozenset(n for n, hit in lines.items() if hit),
                               frozenset(n for n, hit in lines.items() if not hit))
        for path, lines in files.items()})


def require(value: Any, kind: type, what: str) -> Any:
    """``value`` when it is a ``kind`` (never a ``bool`` for ``int``), else `ReportParseError`."""
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ReportParseError(f"{what} must be a JSON {kind.__name__}")
    return value


def optional(mapping: dict[str, Any], key: str, kind: type, what: str) -> Any:
    """``mapping[key]`` checked as a ``kind``, or ``None`` when the key is absent; an explicit JSON ``null`` is no
    ``kind`` and fails closed."""
    return require(mapping[key], kind, f"{what}.{key}") if key in mapping else None


def nested(mapping: dict[str, Any], keys: tuple[str, ...], kind: type, what: str) -> Any:
    """The optional value at the object path ``keys`` checked as a ``kind``; ``None`` when any key is absent."""
    for key in keys[:-1]:
        mapping = optional(mapping, key, dict, what)
        if mapping is None:
            return None
        what = f"{what}.{key}"
    return optional(mapping, keys[-1], kind, what)


def line_number(value: Any, what: str) -> Optional[int]:
    """A positive line number, ``None`` when absent."""
    if value is not None and (require(value, int, what) < 1):
        raise ReportParseError(f"{what} must be a positive integer")
    return value


def non_negative(value: Any, what: str) -> float:
    """A finite non-negative JSON number as a ``float``."""
    if not is_finite_number(value) or value < 0:
        raise ReportParseError(f"{what} must be a finite non-negative number")
    return float(value)


def clean_text(value: Any) -> str:
    """Single-lined, Information-Barrier scrubbed text capped at `MAX_FINDING_TEXT` characters."""
    text = single_line(for_reader(str(value or ""), names=()))
    if len(text) <= MAX_FINDING_TEXT:
        return text
    end = MAX_FINDING_TEXT - len(ELLIPSIS)
    for marker in (HIDDEN, WITHHELD_SENSITIVE, WITHHELD_BARRIER, HOLDOUT_REDACTED):
        start = text.find(marker, end - len(marker) + 1)
        if 0 <= start < end:
            end = start
    return text[:end].rstrip() + ELLIPSIS


class FindingsDigest:
    """An O(1)-memory, order-independent multiset hash of every actionable item (each `add` hashes its raw,
    unscrubbed parts): equal multisets give equal `hexdigest`s, so two reports whose first `MAX_REPORT_FINDINGS`
    findings match still differ when any later item does."""

    def __init__(self) -> None:
        self.count = self._acc = 0

    def add(self, *parts: Any) -> None:
        item = json.dumps(parts, default=repr).encode("ascii")
        self._acc = (self._acc + int.from_bytes(hashlib.sha256(item).digest(), "big")) & ((1 << 256) - 1)
        self.count += 1

    def hexdigest(self) -> Optional[str]:
        """``None`` when nothing was added."""
        if self.count == 0:
            return None
        return hashlib.sha256(f"{self.count}:{self._acc:064x}".encode("ascii")).hexdigest()


class Findings:
    """Counts and digests (`FindingsDigest`) every actionable item and keeps the first `MAX_REPORT_FINDINGS` as
    scrubbed findings."""

    def __init__(self) -> None:
        self.count = 0
        self.digest = FindingsDigest()
        self._kept: list[ReportFinding] = []

    def add(self, rule: Any, level: str, message: Any, path: Any = None, line: Optional[int] = None) -> None:
        self.count += 1
        self.digest.add(rule, level, message, path, line)
        if len(self._kept) < MAX_REPORT_FINDINGS:
            self._kept.append(ReportFinding(clean_text(rule), level, clean_text(message),
                                            None if path is None else clean_text(path), line))

    def summary(self, parser: str, metrics: dict[str, Optional[float]],
                attribute_presence: Optional[dict[str, int]] = None,
                event_presence: Optional[dict[str, EventPresence]] = None) -> ReportSummary:
        return ReportSummary(parser, metrics, tuple(self._kept), self.count, attribute_presence=attribute_presence,
                             event_presence=event_presence, findings_digest=self.digest.hexdigest())
