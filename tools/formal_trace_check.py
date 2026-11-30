#!/usr/bin/env python3
"""Standalone Quint formal model + JSONL boundary trace verifier (stdlib only, no Hermes install needed).

Usage:
    python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json
    python3 tools/formal_trace_check.py --config CFG [--spec S.qnt --module M] [--invariant I ...] [--trace T.jsonl]
        [--skip-model-check] [--max-samples N] [--max-steps N] [--seed N] [--timeout S] [--json]
    python3 tools/formal_trace_check.py --emit-panel-trace OUT.jsonl

Runs the pinned `npx --yes @informalsystems/quint@0.35.0` with `--backend typescript` (no Java, no Apalache, no
binary download) inside a throwaway `factonio-quint-*` temp directory: `parse` -> `typecheck` -> `run` (model check)
-> `test` (trace replay). The checkout is never written. The trace is `--trace`, else `$FACTONIO_FORMAL_TRACE_JSONL`,
else (with `--self-trace-panel`) 5 real traces emitted from `verification.aggregate_panel_verdicts`.

Exit codes: 0 pass; 1 model / trace violation or invalid JSONL; 2 invalid arguments / config or unrunnable verifier
(exit 126 / 127 or timeout).
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from typing import Any, Optional

# The checkout is never written: `_load`'s repo-local imports must not leave `__pycache__/*.pyc` behind.
sys.dont_write_bytecode = True

REPO_ROOT = Path(__file__).resolve().parent.parent
_PKG = "_factonio_formal_standalone"
EXIT_PASS, EXIT_FAIL, EXIT_USAGE = 0, 1, 2
_OUTPUT_TAIL = 2000

# (trace_id, steps): `add_lane` appends a lane; `resolve_pending_lane` completes the first pending lane.
PANEL_SCENARIOS: tuple[tuple[str, tuple[tuple[str, dict[str, str]], ...]], ...] = (
    ("two_vendor_pass", (
        ("add_lane", {"vendor": "openai", "status": "done", "bucket": "pass"}),
        ("add_lane", {"vendor": "anthropic", "status": "done", "bucket": "pass"}),
    )),
    ("single_vendor_degenerate", (
        ("add_lane", {"vendor": "openai", "status": "done", "bucket": "pass"}),
        ("add_lane", {"vendor": "openai", "status": "done", "bucket": "pass"}),
        ("add_lane", {"vendor": "unknown", "status": "done", "bucket": "pass"}),
    )),
    ("reject_dominates_disagreement", (
        ("add_lane", {"vendor": "openai", "status": "done", "bucket": "pass"}),
        ("add_lane", {"vendor": "anthropic", "status": "done", "bucket": "reject"}),
        ("add_lane", {"vendor": "google", "status": "done", "bucket": "inconclusive"}),
    )),
    ("inconclusive_blocks_merge", (
        ("add_lane", {"vendor": "openai", "status": "done", "bucket": "pass"}),
        ("add_lane", {"vendor": "anthropic", "status": "done", "bucket": "inconclusive"}),
        ("add_lane", {"vendor": "google", "status": "done", "bucket": "pass"}),
    )),
    ("incomplete_pass_stays_pending", (
        ("add_lane", {"vendor": "openai", "status": "running", "bucket": "pending"}),
        ("add_lane", {"vendor": "anthropic", "status": "done", "bucket": "pass"}),
        ("resolve_pending_lane", {"bucket": "pass"}),
    )),
)


def _load(name: str) -> types.ModuleType:
    # The plugin modules load as a synthetic package so relative imports resolve without executing the plugin's
    # __init__.py (which needs a Hermes runtime).
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(REPO_ROOT)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(f"{_PKG}.{name}")


def _panel_state(result: dict[str, Any]) -> dict[str, Any]:
    verdicts = result["verdicts"]
    return {
        "lane_count": result["lane_count"],
        "completed_count": result["completed_count"],
        "pass_count": len(verdicts["pass"]),
        "reject_count": len(verdicts["reject"]),
        "inconclusive_count": len(verdicts["inconclusive"]),
        "pending_count": len(verdicts["pending"]),
        "known_vendors": list(result["vendors"]),
        "distinct_vendor_count": result["distinct_vendor_count"],
        "consensus": result["consensus"],
        "merge_allowed": result["merge_allowed"],
        "has_disagreement": result["has_disagreement"],
    }


def _apply_panel_step(lanes: list[dict[str, Any]], event: str, args: dict[str, str]) -> None:
    if event == "add_lane":
        done = args["status"] == "done"
        lanes.append({"phase": "verify-diff", "task_id": f"t_lane{len(lanes) + 1}", "vendor": args["vendor"],
                      "status": args["status"], "verdict": args["bucket"] if done else None})
        return
    pending = next(lane for lane in lanes if lane["status"] != "done")
    pending.update({"status": "done", "verdict": args["bucket"]})


def emit_panel_traces() -> str:
    """5 real multi-step JSONL traces: the state after every step is what `aggregate_panel_verdicts` returns."""
    aggregate = _load("verification").aggregate_panel_verdicts
    lines: list[str] = []
    for trace_id, steps in PANEL_SCENARIOS:
        lanes: list[dict[str, Any]] = []
        records: list[tuple[str, dict[str, Any], dict[str, Any]]] = [("init", {}, _panel_state(aggregate([])))]
        for event, args in steps:
            _apply_panel_step(lanes, event, args)
            records.append((event, dict(args), _panel_state(aggregate([dict(lane) for lane in lanes]))))
        for seq, (event, args, state) in enumerate(records, 1):
            record: dict[str, Any] = {"seq": seq, "trace_id": trace_id, "event": event, "state": state}
            if args:
                record["args"] = args
            lines.append(json.dumps(record, sort_keys=True))
    return "\n".join(lines) + "\n"


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer; got {text!r}")
    return value


def _non_negative(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError(f"must be a non-negative integer; got {text!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="formal_trace_check.py", description=(__doc__ or "").split("\n\n")[0])
    p.add_argument("--config", help="Trace config JSON (default: $FACTONIO_FORMAL_TRACE_CONFIG).")
    p.add_argument("--spec", help="Override the config's repo-relative `.qnt` spec_path.")
    p.add_argument("--module", help="Override the config's Quint module name.")
    p.add_argument("--invariant", action="append", help="Override the config's invariants (repeatable).")
    p.add_argument("--trace", help="JSONL trace to replay (default: $FACTONIO_FORMAL_TRACE_JSONL).")
    p.add_argument("--self-trace-panel", action="store_true",
                   help="Replay 5 real traces emitted from verification.aggregate_panel_verdicts.")
    p.add_argument("--emit-panel-trace", metavar="PATH", help="Write the 5 real panel traces to PATH and exit.")
    p.add_argument("--skip-model-check", action="store_true", help="Only parse, typecheck and replay the trace.")
    p.add_argument("--max-samples", type=_positive)
    p.add_argument("--max-steps", type=_positive)
    p.add_argument("--seed", type=_non_negative)
    p.add_argument("--timeout", type=_positive, default=60, help="Per Quint command timeout in seconds.")
    p.add_argument("--json", action="store_true", help="Print the JSON receipt.")
    return p


class UsageError(Exception):
    """Invalid arguments or config: exit 2."""


def _resolve_config(args: argparse.Namespace, fv: types.ModuleType) -> dict[str, Any]:
    path = args.config or os.environ.get("FACTONIO_FORMAL_TRACE_CONFIG")
    if not path:
        raise UsageError("--config (or $FACTONIO_FORMAL_TRACE_CONFIG) is required")
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        overrides = {"spec_path": args.spec, "module": args.module, "invariants": args.invariant,
                     "max_samples": args.max_samples, "max_steps": args.max_steps, "seed": args.seed}
        if isinstance(raw, dict):
            raw.update({k: v for k, v in overrides.items() if v is not None})
        return fv.validate_trace_config(raw)
    except (OSError, ValueError) as exc:
        raise UsageError(f"invalid trace config {path}: {exc}") from exc


def _trace_source(args: argparse.Namespace) -> Optional[str]:
    if args.trace and args.self_trace_panel:
        raise UsageError("--trace and --self-trace-panel are mutually exclusive")
    if args.trace:
        return args.trace
    env = os.environ.get("FACTONIO_FORMAL_TRACE_JSONL")
    if env:
        return env
    return "<self-trace-panel>" if args.self_trace_panel else None


def _run(argv: list[str], cwd: str, timeout: int) -> dict[str, Any]:
    try:
        proc = subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout, check=False, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "timed_out": True, "unrunnable": True, "output": f"timed out after {timeout}s"}
    except OSError as exc:
        code = 126 if isinstance(exc, PermissionError) else 127
        return {"exit_code": code, "timed_out": False, "unrunnable": True, "output": str(exc)}
    output = (proc.stdout or "") + (proc.stderr or "")
    return {"exit_code": proc.returncode, "timed_out": False, "unrunnable": proc.returncode in (126, 127),
            "output": output[-_OUTPUT_TAIL:]}


class _Receipt:
    def __init__(self, config: dict[str, Any], trace_path: Optional[str]) -> None:
        self.data: dict[str, Any] = {
            "ok": False, "spec": config["spec_path"], "module": config["module"], "backend": "typescript",
            "model_check": {"ran": False, "ok": None, "exit_code": None, "invariants": list(config["invariants"])},
            "trace_validation": {"ran": False, "ok": None, "trace_path": trace_path, "trace_count": 0,
                                 "record_count": 0, "exit_code": None},
            "steps": [], "errors": [],
        }
        self.unrunnable = False

    def step(self, name: str, res: dict[str, Any]) -> bool:
        ok = res["exit_code"] == 0 and not res["timed_out"]
        self.data["steps"].append({"name": name, "exit_code": res["exit_code"], "ok": ok})
        if not ok:
            self.unrunnable = self.unrunnable or res["unrunnable"]
            self.data["errors"].append(f"quint {name} failed (exit {res['exit_code']}): {res['output'].strip()}")
        return ok


def _stage(config: dict[str, Any], tmp: str) -> str:
    """Copy the spec's sibling `.qnt` files into ``tmp`` (imports resolve there); return the staged spec name."""
    spec = Path(config["spec_path"])
    if not spec.is_file():
        raise UsageError(f"spec {config['spec_path']} does not exist")
    for qnt in spec.parent.glob("*.qnt"):
        shutil.copyfile(qnt, Path(tmp) / qnt.name)
    return spec.name


def _model_check(fv: types.ModuleType, config: dict[str, Any], receipt: _Receipt, tmp: str, spec_name: str,
                 timeout: int) -> bool:
    res = _run(fv.quint_argv("run", spec_name, invariants=config["invariants"], max_samples=config["max_samples"],
                             max_steps=config["max_steps"], seed=config["seed"]), tmp, timeout)
    ok = receipt.step("run", res)
    receipt.data["model_check"].update({"ran": True, "ok": ok, "exit_code": res["exit_code"]})
    return ok


def _trace_check(fv: types.ModuleType, config: dict[str, Any], receipt: _Receipt, tmp: str, trace_path: str,
                 timeout: int) -> bool:
    tv = receipt.data["trace_validation"]
    tv["ran"] = True
    try:
        text = emit_panel_traces() if trace_path == "<self-trace-panel>" else Path(trace_path).read_text(
            encoding="utf-8")
        parsed = fv.parse_and_validate_trace(text, allowed_events=config["event_actions"],
                                             state_vars=config["state_vars"])
        tv.update({"trace_count": parsed["trace_count"], "record_count": parsed["record_count"]})
        replay = fv.generate_quint_trace_replay(parsed, config)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        tv["ok"] = False
        receipt.data["errors"].append(f"invalid trace {trace_path}: {exc}")
        return False
    (Path(tmp) / "_factonio_trace_replay.qnt").write_text(replay, encoding="utf-8")
    res = _run(fv.quint_argv("test", "_factonio_trace_replay.qnt"), tmp, timeout)
    tv.update({"ok": receipt.step("test", res), "exit_code": res["exit_code"]})
    return bool(tv["ok"])


def _verify(fv: types.ModuleType, config: dict[str, Any], args: argparse.Namespace,
            trace_path: Optional[str]) -> _Receipt:
    receipt = _Receipt(config, trace_path)
    tmp = tempfile.mkdtemp(prefix="factonio-quint-")
    try:
        spec_name = _stage(config, tmp)
        ok = all(receipt.step(sub, _run(fv.quint_argv(sub, spec_name), tmp, args.timeout))
                 for sub in ("parse", "typecheck"))
        if ok and not args.skip_model_check:
            ok = _model_check(fv, config, receipt, tmp, spec_name, args.timeout)
        if ok and trace_path is not None:
            ok = _trace_check(fv, config, receipt, tmp, trace_path, args.timeout)
        receipt.data["ok"] = ok
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return receipt


def _print(data: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return
    print(f"{'PASS' if data.get('ok') else 'FAIL'}: {data.get('spec', '')} ({data.get('module', '')})")
    for err in data.get("errors") or []:
        print(f"  - {err}")


def _emit(path: str, as_json: bool) -> int:
    text = emit_panel_traces()
    Path(path).write_text(text, encoding="utf-8")
    parsed = _load("formal_verification").parse_and_validate_trace(text)
    _print({"ok": True, "spec": path, "module": "verification.aggregate_panel_verdicts",
            "trace_count": parsed["trace_count"], "record_count": parsed["record_count"], "errors": []}, as_json)
    return EXIT_PASS


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.emit_panel_trace:
        return _emit(args.emit_panel_trace, args.json)
    fv = _load("formal_verification")
    try:
        config = _resolve_config(args, fv)
        trace_path = _trace_source(args)
        if args.skip_model_check and trace_path is None:
            raise UsageError("--skip-model-check needs a trace (--trace, $FACTONIO_FORMAL_TRACE_JSONL or "
                             "--self-trace-panel)")
        receipt = _verify(fv, config, args, trace_path)
    except UsageError as exc:
        _print({"ok": False, "errors": [str(exc)]}, args.json)
        return EXIT_USAGE
    _print(receipt.data, args.json)
    if receipt.data["ok"]:
        return EXIT_PASS
    return EXIT_USAGE if receipt.unrunnable else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
