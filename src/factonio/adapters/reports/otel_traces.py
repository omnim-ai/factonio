"""OTLP/JSON trace Report Parser (``otel_traces``): one ``ExportTraceServiceRequest`` object or JSONL (one per
non-blank line), measured over the whole report: span, trace, error and orphan counts, the longest and nearest-rank
p95 span durations, per-attribute-key span presence for the host's ``required_attributes`` gate and per-name span
event counts with their own attribute presence for its ``required_events`` gate.

Trace / span ids are OTLP/JSON hex or protobuf-JSON base64 and compare as raw bytes, so a hex parent matches a
base64 child; protobuf-JSON omissions mean their defaults. Anything malformed fails closed with `ReportParseError`.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Iterable, Iterator, NamedTuple, Optional

from ...foundation.ports import EventPresence, ReportParseError, ReportSummary, ReportThreshold
from .common import MAX_REPORT_BYTES, Findings, decode_text, nested, optional, require, strict_json

MAX_UNIX_NANO = 2**64 - 1
_HEX_ID = re.compile(r"[0-9a-fA-F]+")
_DECIMAL = re.compile(r"[0-9]{1,20}")
_STATUS_ERROR: dict[Any, bool] = {0: False, 1: False, 2: True, "STATUS_CODE_UNSET": False,
                                  "STATUS_CODE_OK": False, "STATUS_CODE_ERROR": True}


class _Span(NamedTuple):
    parent: Optional[bytes]
    duration_ns: int
    error: bool
    name: str
    keys: frozenset[str]
    events: tuple[tuple[str, frozenset[str]], ...]


def _raw_id(text: str, size: int) -> Optional[bytes]:
    """The ``size`` raw bytes of a hex (``2 * size`` chars, any case) or canonical base64 id (re-encoding must give
    ``text`` back, so stray characters and non-zero padding bits never pass), else ``None``."""
    if len(text) == 2 * size and _HEX_ID.fullmatch(text):
        return bytes.fromhex(text)
    if len(text) != 4 * ((size + 2) // 3):
        return None
    try:
        raw = base64.b64decode(text)
    except ValueError:  # binascii.Error, or a non-ASCII str
        return None
    return raw if len(raw) == size and base64.b64encode(raw).decode("ascii") == text else None


def _id(value: Any, size: int, what: str) -> bytes:
    raw = _raw_id(require(value, str, what), size)
    if raw is None:
        raise ReportParseError(f"{what} must be {size * 2} hex or base64 of {size} bytes")
    if not any(raw):
        raise ReportParseError(f"{what} must not be all zero")
    return raw


def _nanos(value: Any, what: str) -> int:
    """A ``uint64`` Unix-nano timestamp given as a JSON integer or a decimal string."""
    if isinstance(value, str) and _DECIMAL.fullmatch(value):
        value = int(value)
    if type(value) is not int or not 0 <= value <= MAX_UNIX_NANO:
        raise ReportParseError(f"{what} must be an integer from 0 to 2**64 - 1")
    return value


def _attribute_keys(entries: Optional[list[Any]], what: str) -> frozenset[str]:
    keys = set()
    for entry in entries or ():
        entry = require(entry, dict, what)
        key = entry.get("key")
        if not isinstance(key, str) or not key:
            raise ReportParseError(f"{what} key must be a non-empty string")
        require(entry.get("value"), dict, f"{what} value")
        keys.add(key)
    return frozenset(keys)


def _event(event: Any) -> tuple[str, frozenset[str]]:
    """A span event's ``name`` and own attribute keys; its optional ``timeUnixNano`` is checked, not kept."""
    event = require(event, dict, "otel span event")
    name = event.get("name")
    if not isinstance(name, str) or not name:
        raise ReportParseError("otel span event name must be a non-empty string")
    if "timeUnixNano" in event:
        _nanos(event["timeUnixNano"], "otel span event timeUnixNano")
    return name, _attribute_keys(optional(event, "attributes", list, "otel span event"), "otel span event attribute")


def _is_error(span: dict[str, Any]) -> bool:
    status = optional(span, "status", dict, "otel span")
    if status is None or "code" not in status:
        return False
    code = status["code"]
    if type(code) not in (int, str) or code not in _STATUS_ERROR:
        raise ReportParseError("otel span status.code must be one of 0, 1, 2 or a STATUS_CODE_* name")
    return _STATUS_ERROR[code]


def _span(span: dict[str, Any], resource_keys: frozenset[str]) -> tuple[tuple[bytes, bytes], _Span]:
    trace = _id(span.get("traceId"), 16, "otel span traceId")
    span_id = _id(span.get("spanId"), 8, "otel span spanId")
    parent_text = optional(span, "parentSpanId", str, "otel span")
    parent = _id(parent_text, 8, "otel span parentSpanId") if parent_text else None
    start = _nanos(span.get("startTimeUnixNano"), "otel span startTimeUnixNano")
    end = _nanos(span.get("endTimeUnixNano"), "otel span endTimeUnixNano")
    if end < start:
        raise ReportParseError("otel span endTimeUnixNano must not precede startTimeUnixNano")
    keys = _attribute_keys(optional(span, "attributes", list, "otel span"), "otel span attribute")
    events = tuple(map(_event, optional(span, "events", list, "otel span") or ()))
    return (trace, span_id), _Span(parent, end - start, _is_error(span), optional(span, "name", str, "otel span") or "",
                                   keys | resource_keys, events)


def _document_spans(doc: Any) -> Iterator[tuple[tuple[bytes, bytes], _Span]]:
    doc = require(doc, dict, "otel_traces document")
    for entry in require(doc.get("resourceSpans"), list, "otel_traces resourceSpans"):
        entry = require(entry, dict, "otel resourceSpans entry")
        if "instrumentationLibrarySpans" in entry and "scopeSpans" not in entry:
            raise ReportParseError("otel resourceSpans entry uses legacy instrumentationLibrarySpans, not scopeSpans")
        resource_keys = _attribute_keys(nested(entry, ("resource", "attributes"), list, "otel resourceSpans entry"),
                                        "otel resource attribute")
        for scope in optional(entry, "scopeSpans", list, "otel resourceSpans entry") or ():
            for span in optional(require(scope, dict, "otel scopeSpans entry"), "spans", list, "otel scope") or ():
                yield _span(require(span, dict, "otel span"), resource_keys)


def _loads(text: str, what: str, *, fallback: bool = False) -> Any:
    """``strict_json(text)``; a `json.JSONDecodeError` propagates only with ``fallback`` (to try JSONL instead)."""
    try:
        return strict_json(text)
    except ReportParseError:
        raise
    except json.JSONDecodeError:
        if fallback:
            raise
        raise ReportParseError(f"{what} is not valid JSON: JSONDecodeError") from None
    except (ValueError, RecursionError) as exc:  # int digit limit, nesting
        raise ReportParseError(f"{what} is not valid JSON: {type(exc).__name__}") from None


def _documents(text: str) -> list[Any]:
    """The one whole-text JSON document, else one per non-blank ``\\n``-separated line (strict JSONL)."""
    if not text.strip():
        raise ReportParseError("otel_traces report is empty")
    try:
        return [_loads(text, "otel_traces report", fallback=True)]
    except json.JSONDecodeError:
        pass
    return [_loads(line, f"otel_traces line {n}") for n, line in enumerate(text.split("\n"), 1) if line.strip()]


def _event_presence(spans: Iterable[_Span]) -> dict[str, EventPresence]:
    """Per span event name: its occurrences and, per own attribute key, the occurrences carrying it."""
    counts: dict[str, int] = {}
    keys: dict[str, dict[str, int]] = {}
    for name, attrs in (event for span in spans for event in span.events):
        counts[name] = counts.get(name, 0) + 1
        seen = keys.setdefault(name, {})
        for key in attrs:
            seen[key] = seen.get(key, 0) + 1
    return {name: EventPresence(count, keys[name]) for name, count in counts.items()}


def _summary(parser: str, spans: dict[tuple[bytes, bytes], _Span]) -> ReportSummary:
    findings = Findings()
    presence: dict[str, int] = {}
    orphans = errors = 0
    for (trace, _), span in spans.items():
        orphan = span.parent is not None and (trace, span.parent) not in spans
        errors += span.error
        orphans += orphan
        if span.error:
            findings.add("error_span", "error", span.name)
        if orphan:
            findings.add("orphan_span", "error", span.name)
        for key in span.keys:
            presence[key] = presence.get(key, 0) + 1
    durations = sorted(span.duration_ns for span in spans.values())
    n = len(durations)
    metrics: dict[str, Optional[float]] = {
        "spans": n, "traces": len({trace for trace, _ in spans}), "error_spans": errors, "orphan_spans": orphans,
        "duration_ms": durations[-1] / 1e6 if n else None,
        "p95_duration_ms": durations[(95 * n + 99) // 100 - 1] / 1e6 if n else None,
    }
    return findings.summary(parser, metrics, attribute_presence=presence,
                            event_presence=_event_presence(spans.values()))


class OtelTracesReportParser:
    """`ports.ReportParser` for OTLP/JSON trace exports (single document or JSONL)."""

    id = "otel_traces"
    suffixes: tuple[str, ...] = (".json", ".jsonl")
    hook_kinds: tuple[str, ...] = ("o11y_check",)
    max_bytes = MAX_REPORT_BYTES
    supports_required_attributes = True
    supports_required_events = True
    thresholds: tuple[ReportThreshold, ...] = (
        ReportThreshold("min_spans", "spans", "min", 1.0),
        ReportThreshold("max_error_spans", "error_spans", "max", 0.0),
        ReportThreshold("max_orphan_spans", "orphan_spans", "max", 0.0),
        ReportThreshold("max_p95_duration_ms", "p95_duration_ms", "max"),
        ReportThreshold("max_duration_ms", "duration_ms", "max"),
    )

    def parse(self, data: bytes) -> ReportSummary:
        spans: dict[tuple[bytes, bytes], _Span] = {}
        for doc in _documents(decode_text(data, self.max_bytes, "otel_traces")):
            for ids, span in _document_spans(doc):
                if ids in spans:
                    raise ReportParseError("otel_traces report repeats a (traceId, spanId)")
                spans[ids] = span
        return _summary(self.id, spans)
