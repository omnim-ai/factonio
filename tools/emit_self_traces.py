#!/usr/bin/env python3
"""Deterministic, hermetic OTLP/JSON self-trace emitter (stdlib + Factonio's own pure modules; no network, no LLM).

Usage:
    python3 tools/emit_self_traces.py --out PATH [--json]

Drives Factonio's real `metrics.otlp` span builders over a tiny synthetic in-memory Workstream lifecycle
(``define -> build -> verify -> land_gate``, the landing authorized by the real `verification.land_gate`) and writes
one compact ``ExportTraceServiceRequest`` document to ``PATH``: every span carries ``service.name=factonio``,
``factonio.phase``, ``factonio.workstream`` and ``status.code`` OK. The same inputs always produce the same bytes.

The parent directories are created; a symlinked or otherwise non-regular ``PATH`` is refused, and the document is
written to a temporary sibling and atomically renamed into place. The written bytes are parsed back with
`adapters.reports.otel_traces` (the ``otel_traces`` report parser) and must hold spans, no error / orphan span and
every required attribute on every span.

Exit codes: 0 written and valid; 1 the emitted document failed its own validation; 2 invalid ``--out``.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import stat
import sys
import tempfile
import types
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

# The checkout is never written: the repo-local imports must not leave `__pycache__/*.pyc` behind.
sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
_PKG = "_factonio_self_traces"
EXIT_PASS, EXIT_FAIL, EXIT_USAGE = 0, 1, 2
STATUS_CODE_OK = 1
WORKSTREAM = "factonio-self-trace"
REQUIRED_ATTRIBUTES = ("factonio.phase", "factonio.workstream", "service.name")
HEAD_SHA = "0" * 39 + "1"


def _load(name: str) -> types.ModuleType:
    # The plugin modules load as a synthetic package so relative imports resolve without executing the plugin's
    # __init__.py (which needs a Hermes runtime).
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(REPO_ROOT / "src" / "factonio")]
        sys.modules[_PKG] = pkg
    return importlib.import_module(f"{_PKG}.{name}")


def _land_decision() -> Any:
    """The real land-gate decision for the synthetic Change: green gate, verified exact head, ``auto`` policy."""
    decision = _load("verification.land_gate").land_authorization(
        ci_status="green", conflict=False, head_status="exact", verify_state="pass", rigor="standard",
        panel_consensus="none", specialist_state="not_applicable", merge_policy="auto", approval="none")
    if not decision.allowed:
        raise RuntimeError(f"synthetic landing refused by the land gate: {decision.check}")
    return decision


def _events() -> list[Any]:
    event = _load("ledger.events").Event
    events: list[Any] = []

    def add(event_type: str, actor: str, cause: Any = None, **data: Any) -> Any:
        n = len(events) + 1
        events.append(event(n, f"e_{n:012x}", WORKSTREAM, n, event_type, 1, f"2027-01-15T08:0{n}:00.000000Z",
                            actor, cause.id if cause else None, None, data))
        return events[-1]

    add("request.accepted", "orchestrator", repo="omnim-ai-factonio", repository="omnim-ai/factonio",
        mode="feature", request="Self trace", title="Self trace")
    add("plan.submitted", "worker", version=1, units=["self-trace"], criteria=[])
    build = add("attempt.started", "orchestrator", unit="self-trace", number=1, charge=0)
    add("attempt.reported", "worker", build, branch="trace", head=HEAD_SHA, change_id=1, unit="self-trace")
    review = add("round.opened", "orchestrator", head=HEAD_SHA, unit="self-trace", base="main", pr_number=1, lanes=["code"])
    add("check.reported", "worker", review, lane="code", verdict="pass", findings=[])
    _land_decision()
    land = add("action.requested", "orchestrator", kind="land", change_id=1, head=HEAD_SHA)
    add("action.settled", "system", land, outcome="done", result={"merged": True})
    return events


def build_request() -> dict[str, Any]:
    """Mark successful spans OK and label the two instantaneous milestones."""
    otlp = _load("metrics.otlp")
    spans = []
    events = _events()
    phases = {events[0].id: "workstream", events[1].id: "define"}
    for event_id, group in otlp.event_groups(events, set()):
        for span in group:
            if span.error:
                raise RuntimeError(f"synthetic span {span.name!r} is an error span")
            if event_id in phases:
                span = replace(span, attributes=(*span.attributes, ("factonio.phase", phases[event_id])))
            spans.append(span)
    request: dict[str, Any] = otlp.encode_export_request(spans, service_version=None)
    for scope in request["resourceSpans"][0]["scopeSpans"]:
        for encoded in scope["spans"]:
            encoded["status"] = {"code": STATUS_CODE_OK}
    return request


def validate_document(data: bytes) -> dict[str, Any]:
    """``{ok, spans, traces, error_spans, orphan_spans, missing_attributes}`` of an OTLP/JSON document parsed by the
    ``otel_traces`` report parser."""
    summary = _load("adapters.reports.otel_traces").OtelTracesReportParser().parse(data)
    presence = summary.attribute_presence or {}
    spans = int(summary.metrics.get("spans") or 0)
    missing = {key: spans - presence.get(key, 0) for key in REQUIRED_ATTRIBUTES if presence.get(key, 0) < spans}
    counts = {key: int(summary.metrics.get(key) or 0) for key in ("traces", "error_spans", "orphan_spans")}
    ok = spans > 0 and not missing and counts["error_spans"] == 0 and counts["orphan_spans"] == 0
    return {"ok": ok, "spans": spans, **counts, "missing_attributes": missing}


def _refuse_unsafe(out: Path) -> None:
    """``ValueError`` when ``out`` exists as a symlink or any other non-regular file."""
    try:
        mode = os.lstat(out).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise ValueError(f"--out {out} exists and is a symlink or not a regular file")


def write_atomic(out: Path, text: str) -> None:
    """Write ``text`` to a temporary sibling of ``out`` and rename it into place (never following a symlink)."""
    _refuse_unsafe(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    _refuse_unsafe(out)
    fd, tmp = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=out.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="emit_self_traces.py", description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--out", required=True, help="Path of the OTLP/JSON document to write.")
    parser.add_argument("--json", action="store_true", help="Print the JSON receipt.")
    args = parser.parse_args(argv)
    if not args.out or "\x00" in args.out:
        print(json.dumps({"ok": False, "error": "--out must be a non-empty path"}))
        return EXIT_USAGE
    out = Path(os.path.abspath(args.out))
    text = _load("metrics.otlp").encode_line(build_request()) + "\n"
    try:
        write_atomic(out, text)
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": f"cannot write --out: {exc}"}))
        return EXIT_USAGE
    receipt = {**validate_document(text.encode("utf-8")), "out": str(out)}
    if args.json:
        print(json.dumps(receipt, indent=2, sort_keys=True))
    else:
        print(f"{'PASS' if receipt['ok'] else 'FAIL'}: {receipt['spans']} spans -> {out}")
    return EXIT_PASS if receipt["ok"] else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
