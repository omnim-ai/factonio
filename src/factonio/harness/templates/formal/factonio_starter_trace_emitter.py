#!/usr/bin/env python3
"""Factonio formal starter: stdlib-only JSONL boundary-trace emitter for the `factonio_starter` model.

Copy `TraceEmitter` next to the code you model and call `emit` right after each boundary action, passing a
snapshot of the model's `state_vars`. Every record is one compact, sorted-key JSON line (`args` omitted when
empty, no `ts`), byte-identical to the Python, JS, Go and Rust starters. Invalid input raises `ValueError` and
writes nothing.

Run the demo and replay it against the model (from the repository root):
    python3 .factonio/formal/factonio_starter_trace_emitter.py > .factonio/formal/factonio_starter_demo.jsonl
    hermes factonio harness verify-trace . --config .factonio/formal/factonio_starter_trace.json \
        --trace .factonio/formal/factonio_starter_demo.jsonl
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any, Optional, TextIO

IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
TRACE_ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}")
QUINT_RESERVED = frozenset({
    "module", "import", "export", "from", "as", "const", "var", "val", "def", "pure", "action", "run", "temporal", "nondet",
    "assume", "type", "if", "else", "and", "or", "not", "all", "any", "implies", "iff", "true", "false",
    "match", "Set", "List", "Map", "Bool", "Int", "Nat", "Rec", "Tup", "str", "int", "bool",
})
MAX_SAFE_INT = 2**53 - 1
MAX_LINE_BYTES = 65536
MAX_RECORDS = 2000


def _is_ident(value: Any) -> bool:
    """An ASCII identifier of <= 64 chars that is no Quint reserved word (what `verify-trace` accepts)."""
    return isinstance(value, str) and bool(IDENT_RE.fullmatch(value)) and value not in QUINT_RESERVED


def _scalar_kind(value: Any, label: str) -> str:
    """`bool`, an integer within +/-(2^53-1) or a printable-ASCII string without `"` / `\\`; else `ValueError`."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        if -MAX_SAFE_INT <= value <= MAX_SAFE_INT:
            return "int"
        raise ValueError(f"{label}: integer outside +/-(2^53-1)")
    if isinstance(value, str):
        if all(" " <= ch <= "~" and ch not in "\"\\" for ch in value):
            return "str"
        raise ValueError(f"{label}: strings must be printable ASCII without '\"' or '\\'")
    raise ValueError(f"{label}: unsupported value type {type(value).__name__}")


def _check_value(value: Any, label: str) -> None:
    if isinstance(value, list):
        kinds = {_scalar_kind(item, f"{label}[{idx}]") for idx, item in enumerate(value)}
        if len(kinds) > 1:
            raise ValueError(f"{label}: list items must share one type")
        return
    _scalar_kind(value, label)


def _check_fields(fields: Any, label: str) -> dict[str, Any]:
    if not isinstance(fields, dict):
        raise ValueError(f"{label} must be a dict")
    for key, value in fields.items():
        if not _is_ident(key):
            raise ValueError(f"{label}: key {key!r} is not an identifier")
        _check_value(value, f"{label}.{key}")
    return dict(fields)


class TraceEmitter:
    """Writes schema-v1 trace records; `seq` counts from 1 per `trace_id`, whose first event must be `init`."""

    def __init__(self, out: TextIO) -> None:
        self._out = out
        self._seqs: dict[str, int] = {}
        self._records = 0

    def emit(self, trace_id: str, event: str, state: dict[str, Any],
             args: Optional[dict[str, Any]] = None) -> None:
        if self._records >= MAX_RECORDS:
            raise ValueError(f"more than {MAX_RECORDS} records")
        if not isinstance(trace_id, str) or not TRACE_ID_RE.fullmatch(trace_id):
            raise ValueError(f"trace_id {trace_id!r} is not allowed")
        if not _is_ident(event):
            raise ValueError(f"event {event!r} is not an identifier")
        record: dict[str, Any] = {"event": event, "seq": self._seqs.get(trace_id, 0) + 1,
                                  "state": _check_fields(state, "state"), "trace_id": trace_id}
        checked_args = _check_fields({} if args is None else args, "args")
        if record["seq"] == 1 and event != "init":
            raise ValueError(f"trace {trace_id!r} must start with init")
        if event == "init" and checked_args:
            raise ValueError("init takes no args")
        if checked_args:
            record["args"] = checked_args
        line = json.dumps(record, sort_keys=True, separators=(",", ":"))
        if len(line.encode("utf-8")) > MAX_LINE_BYTES:
            raise ValueError(f"record exceeds {MAX_LINE_BYTES} bytes")
        self._out.write(line + "\n")
        self._seqs[trace_id] = record["seq"]
        self._records += 1


class DemoJob:
    """Stand-in for the system under test: the three-phase job the model describes."""

    def __init__(self) -> None:
        self.phase, self.started, self.completed = "idle", 0, 0

    def start(self) -> None:
        self.phase, self.started = "running", self.started + 1

    def finish(self, ok: bool) -> None:
        self.phase = "done" if ok else "idle"
        self.completed += 1 if ok else 0

    def reset(self) -> None:
        self.phase = "idle"

    def snapshot(self) -> dict[str, Any]:
        return {"completed": self.completed, "phase": self.phase, "started": self.started}


def run_demo(out: TextIO) -> None:
    emitter = TraceEmitter(out)
    job = DemoJob()
    emitter.emit("demo_success", "init", job.snapshot())
    job.start()
    emitter.emit("demo_success", "start", job.snapshot())
    job.finish(True)
    emitter.emit("demo_success", "finish", job.snapshot(), {"ok": True})
    job.reset()
    emitter.emit("demo_success", "reset", job.snapshot())

    job = DemoJob()
    emitter.emit("demo_retry", "init", job.snapshot())
    job.start()
    emitter.emit("demo_retry", "start", job.snapshot())
    job.finish(False)
    emitter.emit("demo_retry", "finish", job.snapshot(), {"ok": False})
    job.start()
    emitter.emit("demo_retry", "start", job.snapshot())
    job.finish(True)
    emitter.emit("demo_retry", "finish", job.snapshot(), {"ok": True})


if __name__ == "__main__":
    run_demo(sys.stdout)
