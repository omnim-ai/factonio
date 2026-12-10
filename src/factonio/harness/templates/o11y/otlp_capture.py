#!/usr/bin/env python3
"""Factonio o11y starter: stdlib-only span capture that serializes OTLP/JSON for the `otel_traces` Report Parser.

Copy `OtlpCapture` next to the code you trace: create one capture per service, wrap each unit of work in
`start_span(...)` / `span.end()`, then `write(path)` the capture (one `ExportTraceServiceRequest`, compact JSON on
one line). Spans use wall-clock nanoseconds and CSPRNG ids unique within the capture; only ended spans are exported,
in start order. Attribute values map str -> stringValue, bool -> boolValue, int (64-bit) -> intValue and finite
float -> doubleValue; anything else raises `ValueError`. The demo document is byte-identical to the Python, JS,
Go and Rust starters.

Run the demo (from the repository root):
    python3 .factonio/o11y/otlp_capture.py                                       # print it
    python3 .factonio/o11y/otlp_capture.py --out build/factonio/o11y/spans.json  # write it (creates parent dirs)
"""

from __future__ import annotations

import math
import os
import sys
import time
from typing import Any, Callable, Optional

SCOPE_NAME = "factonio.otlp_capture"
MIN_INT64, MAX_INT64 = -(2**63), 2**63 - 1
MAX_ID_ATTEMPTS = 64
DEMO_SERVICE = "factonio-o11y-demo"
DEMO_START_NS = 1_700_000_000_000_000_000


def _quote(text: str) -> str:
    """A JSON string: `"` and `\\` backslash-escaped, any char outside printable ASCII as UTF-16 `\\uXXXX`."""
    out = ['"']
    for ch in text:
        code = ord(ch)
        if ch in '"\\':
            out.append("\\" + ch)
        elif 0x20 <= code <= 0x7E:
            out.append(ch)
        elif code > 0xFFFF:
            code -= 0x10000
            out.append(f"\\u{0xD800 + (code >> 10):04x}\\u{0xDC00 + (code & 0x3FF):04x}")
        else:
            out.append(f"\\u{code:04x}")
    return "".join(out) + '"'


def _any_value(value: Any) -> str:
    """The OTLP/JSON `AnyValue` of an attribute value; `ValueError` on an unsupported type or range."""
    if isinstance(value, bool):
        return '{"boolValue":' + ("true" if value else "false") + "}"
    if isinstance(value, int):
        if not MIN_INT64 <= value <= MAX_INT64:
            raise ValueError("int attribute values must fit in 64 bits")
        return '{"intValue":"' + str(value) + '"}'
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("float attribute values must be finite")
        return '{"doubleValue":' + repr(value) + "}"
    if isinstance(value, str):
        return '{"stringValue":' + _quote(value) + "}"
    raise ValueError(f"unsupported attribute value type {type(value).__name__}")


def _attributes(attributes: dict[str, str]) -> str:
    return ",".join('{"key":' + _quote(k) + ',"value":' + attributes[k] + "}" for k in sorted(attributes))


class Span:
    """One span of an `OtlpCapture`; create it with `OtlpCapture.start_span`."""

    def __init__(self, capture: OtlpCapture, trace_id: bytes, span_id: bytes, parent_id: Optional[bytes],
                 name: str, start_ns: int) -> None:
        self.capture, self.trace_id, self.span_id, self.parent_id = capture, trace_id, span_id, parent_id
        self.name, self.start_ns = name, start_ns
        self.end_ns: Optional[int] = None
        self.error = False
        self._attributes: dict[str, str] = {}

    def set_attributes(self, attributes: dict[str, Any]) -> Span:
        if not isinstance(attributes, dict):
            raise ValueError("attributes must be a dict")
        encoded = {}
        for key, value in attributes.items():
            if not isinstance(key, str) or not key:
                raise ValueError("attribute keys must be non-empty strings")
            encoded[key] = _any_value(value)
        self._attributes.update(encoded)
        return self

    def end(self, error: bool = False) -> None:
        if self.end_ns is not None:
            raise ValueError(f"span {self.name!r} already ended")
        self.end_ns = max(self.start_ns, self.capture.clock())
        self.error = bool(error)

    def to_otlp_json(self) -> str:
        parent = f',"parentSpanId":"{self.parent_id.hex()}"' if self.parent_id else ""
        return (f'{{"traceId":"{self.trace_id.hex()}","spanId":"{self.span_id.hex()}"{parent},'
                f'"name":{_quote(self.name)},"startTimeUnixNano":"{self.start_ns}","endTimeUnixNano":"{self.end_ns}",'
                f'"attributes":[{_attributes(self._attributes)}],"status":{{"code":{2 if self.error else 0}}}}}')


class OtlpCapture:
    """Collects spans of one service. `clock` returns Unix nanoseconds; `new_id(n)` returns `n` random bytes."""

    def __init__(self, service_name: str, *, clock: Callable[[], int] = time.time_ns,
                 new_id: Callable[[int], bytes] = os.urandom) -> None:
        if not isinstance(service_name, str) or not service_name:
            raise ValueError("service_name must be a non-empty string")
        self.service_name, self.clock, self._new_id = service_name, clock, new_id
        self._spans: list[Span] = []
        self._ids: set[bytes] = set()

    def _fresh_id(self, size: int) -> bytes:
        for _ in range(MAX_ID_ATTEMPTS):
            raw = bytes(self._new_id(size))
            if len(raw) == size and any(raw) and raw not in self._ids:
                self._ids.add(raw)
                return raw
        raise ValueError(f"could not draw a fresh {size}-byte id")

    def start_span(self, name: str, attributes: Optional[dict[str, Any]] = None,
                   parent: Optional[Span] = None) -> Span:
        if not isinstance(name, str) or not name:
            raise ValueError("span name must be a non-empty string")
        if parent is not None and (not isinstance(parent, Span) or parent.capture is not self):
            raise ValueError("parent must be a span of this capture")
        trace_id = parent.trace_id if parent is not None else self._fresh_id(16)
        span = Span(self, trace_id, self._fresh_id(8), parent.span_id if parent else None, name, self.clock())
        span.set_attributes({} if attributes is None else attributes)
        self._spans.append(span)
        return span

    def to_otlp_json(self) -> str:
        spans = ",".join(s.to_otlp_json() for s in self._spans if s.end_ns is not None)
        return ('{"resourceSpans":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":'
                f'{_quote(self.service_name)}}}}}]}},"scopeSpans":[{{"scope":{{"name":"{SCOPE_NAME}"}},'
                f'"spans":[{spans}]}}]}}]}}\n')

    def write(self, path: str) -> None:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(self.to_otlp_json())


def demo_capture() -> OtlpCapture:
    """The deterministic demo: trace 0...01, root span 0...01 (5 ms, `http.route`) and child span 0...02 (2 ms)."""
    ticks = iter(DEMO_START_NS + ms * 1_000_000 for ms in (0, 1, 3, 5))
    counters: dict[int, int] = {}

    def next_id(size: int) -> bytes:
        counters[size] = counters.get(size, 0) + 1
        return counters[size].to_bytes(size, "big")

    capture = OtlpCapture(DEMO_SERVICE, clock=lambda: next(ticks), new_id=next_id)
    root = capture.start_span("GET /smoke", {"http.route": "/smoke"})
    child = capture.start_span("render", parent=root)
    child.end()
    root.end()
    return capture


def main(argv: list[str]) -> int:
    if not argv:
        sys.stdout.write(demo_capture().to_otlp_json())
        return 0
    if len(argv) == 2 and argv[0] == "--out" and argv[1]:
        demo_capture().write(argv[1])
        return 0
    sys.stderr.write("usage: otlp_capture.py [--out <path>]\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
