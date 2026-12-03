#!/usr/bin/env python3
"""Standalone Quint formal model + JSONL boundary trace verifier (stdlib only, no Hermes install needed).

Usage:
    python3 tools/formal_trace_check.py --config .factonio/formal/panel_consensus_trace.json --self-trace-panel --json
    python3 tools/formal_trace_check.py --config .factonio/formal/fast_path_trace.json --self-trace-fast-path --json
    python3 tools/formal_trace_check.py --config CFG [--spec S.qnt --module M] [--invariant I ...] [--trace T.jsonl]
        [--skip-model-check] [--max-samples N] [--max-steps N] [--seed N] [--timeout S] [--json]
    python3 tools/formal_trace_check.py --emit-panel-trace OUT.jsonl
    python3 tools/formal_trace_check.py --emit-fast-path-trace OUT.jsonl

Runs the pinned `npx --yes @informalsystems/quint@0.35.0` with `--backend typescript` (no Java, no Apalache, no
binary download) inside a throwaway `factonio-quint-*` temp directory: `parse` -> `typecheck` -> `run` (model check)
-> `test` (trace replay). The checkout is never written. The trace is `--trace`, else `$FACTONIO_FORMAL_TRACE_JSONL`,
else (with `--self-trace-panel`) 5 real traces emitted from `verification.aggregate_panel_verdicts`.
`--self-trace-fast-path` replays `$FACTONIO_FAST_PATH_TRACE_JSONL` when set, else 5 real traces emitted from
`formal_verification.evaluate_verification_fast_path`; it never reads the panel-scoped `$FACTONIO_FORMAL_TRACE_JSONL`.
`--trace`, `--self-trace-panel` and `--self-trace-fast-path` are mutually exclusive.

Exit codes: 0 pass; 1 model / trace violation or invalid JSONL; 2 invalid arguments / config or unrunnable verifier
(exit 126 / 127 or timeout).
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from typing import Any, Callable, Optional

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

# (trace_id, steps) over `fast_path.qnt`'s event actions; `record_hook` adds one required hook named `h<n>` whose
# results are: pass -> one passing result, fail -> one failing result, missing -> none, duplicate -> two passing.
_STANDARD_GATE: dict[str, Any] = {"enable": True, "level": "standard", "ui_change": False, "specs_in_sync": True}
FAST_PATH_SCENARIOS: tuple[tuple[str, tuple[tuple[str, dict[str, Any]], ...]], ...] = (
    ("earned_fast_path_skips_exploratory_checks", (
        ("set_gate", _STANDARD_GATE),
        ("set_files", {"scope": "pure_core"}),
        ("record_hook", {"kind": "architecture", "outcome": "pass"}),
        ("record_hook", {"kind": "property_test", "outcome": "pass"}),
        ("set_mechanical_checks", {"status": "passed"}),
        ("set_holdouts", {"status": "none"}),
    )),
    ("holdout_keeps_diff_fast_path_requires_exploratory_checks", (
        ("set_gate", _STANDARD_GATE),
        ("set_files", {"scope": "pure_core"}),
        ("record_hook", {"kind": "architecture", "outcome": "pass"}),
        ("record_hook", {"kind": "formal_spec", "outcome": "pass"}),
        ("set_mechanical_checks", {"status": "passed"}),
        ("set_holdouts", {"status": "none"}),
        ("set_holdouts", {"status": "has_holdouts"}),
    )),
    ("subflag_bad_and_high_rigor_escalate_to_full", (
        ("set_gate", _STANDARD_GATE),
        ("set_files", {"scope": "pure_core"}),
        ("record_hook", {"kind": "architecture", "outcome": "pass"}),
        ("record_hook", {"kind": "mutation", "outcome": "pass"}),
        ("set_holdouts", {"status": "none"}),
        ("set_mechanical_checks", {"status": "not_clean"}),
        ("set_mechanical_checks", {"status": "subflag_bad"}),
        ("set_mechanical_checks", {"status": "subflag_bad", "case": "flag_missing"}),
        ("set_mechanical_checks", {"status": "passed"}),
        ("set_gate", {**_STANDARD_GATE, "level": "high"}),
        ("set_gate", {**_STANDARD_GATE, "level": "bogus"}),
        ("set_gate", {**_STANDARD_GATE, "ui_change": True, "specs_in_sync": False}),
    )),
    ("duplicate_hook_clears_rungs_and_escalates", (
        ("set_gate", _STANDARD_GATE),
        ("set_files", {"scope": "pure_core"}),
        ("set_mechanical_checks", {"status": "passed"}),
        ("set_holdouts", {"status": "none"}),
        ("record_hook", {"kind": "architecture", "outcome": "pass"}),
        ("record_hook", {"kind": "property_test", "outcome": "missing"}),
        ("record_hook", {"kind": "mutation", "outcome": "pass"}),
        ("record_hook", {"kind": "formal_spec", "outcome": "duplicate"}),
    )),
    ("high_risk_file_escalates_even_when_glob_covered", (
        ("set_files", {"scope": "uncovered"}),
        ("record_hook", {"kind": "architecture", "outcome": "pass"}),
        ("record_hook", {"kind": "mutation", "outcome": "pass"}),
        ("set_mechanical_checks", {"status": "passed"}),
        ("set_holdouts", {"status": "none"}),
        ("set_gate", _STANDARD_GATE),
        ("set_files", {"scope": "high_risk"}),
        ("set_files", {"scope": "pure_core"}),
        ("record_hook", {"kind": "static_check", "outcome": "fail"}),
    )),
)
# Model scope -> (changed_files, pure_core_globs); `high_risk` is glob-covered but under `.factonio/**`.
FAST_PATH_FILES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "none": ((), ()),
    "pure_core": (("validators.py", "formal_verification.py"),
                  ("validators.py", "vocabulary.py", "formal_verification.py")),
    "uncovered": (("orchestrator.py",), ("validators.py",)),
    "high_risk": ((".factonio/harness.json",), ("**",)),
}
# Model Mechanical Checks status (or a concrete `case` of it) -> the `mechanical_checks_result` input. `passed` carries
# every canonical `MECHANICAL_CHECKS_FLAGS` flag; `flag_missing` is a `subflag_bad` subcase whose canonical `read_only_probes_ok`
# flag is absent.
_MECHANICAL_CHECKS_PASSED: dict[str, bool] = {"ran": True, "ok": True, "harness_valid": True, "doctor_ok": True,
                                              "hooks_ok": True, "read_only_probes_ok": True, "formal_specs_in_sync": True}
FAST_PATH_MECHANICAL_CHECKS: dict[str, Optional[dict[str, bool]]] = {
    "not_run": None,
    "not_clean": {"ran": True, "ok": False},
    "subflag_bad": {**_MECHANICAL_CHECKS_PASSED, "hooks_ok": False},
    "flag_missing": {k: v for k, v in _MECHANICAL_CHECKS_PASSED.items() if k != "read_only_probes_ok"},
    "passed": dict(_MECHANICAL_CHECKS_PASSED),
}
# Model holdout status -> the opaque hidden scenario inventory (None: never classified).
FAST_PATH_HOLDOUTS: dict[str, Optional[tuple[dict[str, str], ...]]] = {
    "unclassified": None, "has_holdouts": ({"name": "scenario-01"},), "none": (),
}
_HOOK_RESULTS: dict[str, tuple[bool, ...]] = {"pass": (True,), "fail": (False,), "missing": (), "duplicate": (True, True)}
_GATE_INPUTS = {"enable": "gate_enabled", "level": "rigor", "ui_change": "has_ui", "specs_in_sync": "formal_sync"}
_SCALAR_EVENTS = {"set_files": ("scope", "file_scope"), "set_mechanical_checks": ("status", "mechanical_checks_status"),
                  "set_holdouts": ("status", "holdout_status")}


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
        lanes.append({"phase": "verify-code", "task_id": f"t_lane{len(lanes) + 1}", "vendor": args["vendor"],
                      "status": args["status"], "verdict": args["bucket"] if done else None})
        return
    pending = next(lane for lane in lanes if lane["status"] != "done")
    pending.update({"status": "done", "verdict": args["bucket"]})


_Record = tuple[str, dict[str, Any], dict[str, Any]]


def _trace_lines(trace_id: str, records: list[_Record]) -> list[str]:
    lines = []
    for seq, (event, args, state) in enumerate(records, 1):
        record: dict[str, Any] = {"seq": seq, "trace_id": trace_id, "event": event, "state": state}
        if args:
            record["args"] = args
        lines.append(json.dumps(record, sort_keys=True))
    return lines


def emit_panel_traces() -> str:
    """5 real multi-step JSONL traces: the state after every step is what `aggregate_panel_verdicts` returns."""
    aggregate = _load("verification").aggregate_panel_verdicts
    lines: list[str] = []
    for trace_id, steps in PANEL_SCENARIOS:
        lanes: list[dict[str, Any]] = []
        records: list[_Record] = [("init", {}, _panel_state(aggregate([])))]
        for event, args in steps:
            _apply_panel_step(lanes, event, args)
            records.append((event, dict(args), _panel_state(aggregate([dict(lane) for lane in lanes]))))
        lines += _trace_lines(trace_id, records)
    return "\n".join(lines) + "\n"


def _fast_path_inputs() -> dict[str, Any]:
    """The `evaluate_verification_fast_path` defaults, mirrored by `fast_path.qnt`'s `init`."""
    return {"gate_enabled": False, "rigor": "standard", "has_ui": False, "formal_sync": True, "file_scope": "none",
            "outcomes": [], "hooks": [], "results": [], "mechanical_checks_status": "not_run", "holdout_status": "unclassified"}


def _fast_path_hook_step(inputs: dict[str, Any], kind: str, outcome: str) -> None:
    name = f"h{len(inputs['outcomes']) + 1}"
    inputs["outcomes"].append(outcome)
    inputs["hooks"].append({"name": name, "kind": kind, "optional": False})
    inputs["results"].extend({"name": name, "ok": ok} for ok in _HOOK_RESULTS[outcome])


def _apply_fast_path_step(inputs: dict[str, Any], event: str, args: dict[str, Any]) -> None:
    if event == "record_hook":
        _fast_path_hook_step(inputs, args["kind"], args["outcome"])
    elif event == "set_gate":
        inputs.update({_GATE_INPUTS[key]: value for key, value in args.items()})
    else:
        arg, key = _SCALAR_EVENTS[event]
        inputs[key] = args[arg]
        if event == "set_mechanical_checks":
            inputs["mechanical_checks_case"] = args.get("case", args[arg])


def _model_args(args: dict[str, Any]) -> dict[str, Any]:
    """A step's model action arguments (a concrete ``case`` only selects the implementation input)."""
    return {k: v for k, v in args.items() if k != "case"}


def _evaluate_fast_path(fv: types.ModuleType, inputs: dict[str, Any]) -> dict[str, Any]:
    changed, globs = FAST_PATH_FILES[inputs["file_scope"]]
    mechanical_checks = FAST_PATH_MECHANICAL_CHECKS[inputs.get("mechanical_checks_case",
                                                                inputs["mechanical_checks_status"])]
    holdouts = FAST_PATH_HOLDOUTS[inputs["holdout_status"]]
    result: dict[str, Any] = fv.evaluate_verification_fast_path(
        enabled=inputs["gate_enabled"], rigor=inputs["rigor"], changed_files=list(changed),
        pure_core_globs=list(globs), required_hooks=[dict(h) for h in inputs["hooks"]],
        hook_results=[dict(r) for r in inputs["results"]], mechanical_checks_result=None if mechanical_checks is None else dict(mechanical_checks),
        holdout_scenarios=None if holdouts is None else [dict(h) for h in holdouts],
        has_ui=inputs["has_ui"], formal_specs_in_sync=inputs["formal_sync"])
    return result


def _fast_path_state(inputs: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    outcomes = inputs["outcomes"]
    return {
        **{key: inputs[key] for key in ("gate_enabled", "rigor", "has_ui", "formal_sync", "file_scope",
                                        "mechanical_checks_status", "holdout_status")},
        "hook_count": len(outcomes),
        "hook_evidence_ok": all(o in ("pass", "missing") for o in outcomes),
        "missing_required_hook_count": outcomes.count("missing"),
        "active_rungs": list(result["active_rungs"]),
        **{key: result[key] for key in ("fast_path_enabled", "diff_mode", "mechanical_checks_required",
                                        "exploratory_checks_required")},
    }


def emit_fast_path_traces() -> str:
    """5 real multi-step JSONL traces: every state's outputs are what `evaluate_verification_fast_path` returns."""
    fv = _load("formal_verification")
    lines: list[str] = []
    for trace_id, steps in FAST_PATH_SCENARIOS:
        inputs = _fast_path_inputs()
        records: list[_Record] = [("init", {}, _fast_path_state(inputs, _evaluate_fast_path(fv, inputs)))]
        for event, args in steps:
            _apply_fast_path_step(inputs, event, args)
            records.append((event, _model_args(args), _fast_path_state(inputs, _evaluate_fast_path(fv, inputs))))
        lines += _trace_lines(trace_id, records)
    return "\n".join(lines) + "\n"


SELF_TRACES: dict[str, Callable[[], str]] = {
    "<self-trace-panel>": emit_panel_traces, "<self-trace-fast-path>": emit_fast_path_traces,
}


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
    p.add_argument("--self-trace-fast-path", action="store_true",
                   help="Replay $FACTONIO_FAST_PATH_TRACE_JSONL, else 5 real traces emitted from "
                        "formal_verification.evaluate_verification_fast_path.")
    p.add_argument("--emit-fast-path-trace", metavar="PATH", help="Write the 5 real fast-path traces to PATH and exit.")
    p.add_argument("--skip-model-check", action="store_true", help="Only parse, typecheck and replay the trace.")
    p.add_argument("--max-samples", type=_positive)
    p.add_argument("--max-steps", type=_positive)
    p.add_argument("--seed", type=_non_negative)
    p.add_argument("--timeout", type=_positive, default=60, help="Per Quint command timeout in seconds.")
    p.add_argument("--json", action="store_true", help="Print the JSON receipt.")
    return p


class UsageError(Exception):
    """Invalid arguments or config: exit 2."""


def _repo_path(value: str, what: str) -> str:
    """``value`` as a normalized path relative to the repository root (the working directory): no absolute path, no
    empty / ``.`` / ``..`` segment, no backslash or control character (`UsageError` otherwise)."""
    parts = value.split("/")
    if (not value or value.startswith("/") or "\\" in value or any(ord(ch) < 32 for ch in value)
            or any(part in ("", ".", "..") for part in parts)):
        raise UsageError(f"{what} must be a normalized path inside the repository; got {value!r}")
    return value


def _read_in_repo(rel: str) -> str:
    """Text of the regular file ``rel`` below the real working directory, opened component by component with
    ``O_NOFOLLOW`` against its parent's descriptor (a symlinked ancestor or leaf, a FIFO or a directory is refused
    with ``OSError``, so nothing outside the repository is ever read)."""
    try:
        return _read_nofollow(rel)
    except OSError as exc:
        raise OSError(f"{rel} is missing, unreadable, a symlink or not a regular file in the repository ({exc})") \
            from exc


def _read_nofollow(rel: str) -> str:
    nofollow, names = getattr(os, "O_NOFOLLOW", 0), rel.split("/")
    walk = (getattr(os, "O_PATH", 0) or os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0) | nofollow
    descriptors = [os.open(os.path.realpath(os.getcwd()), walk)]
    try:
        for name in names[:-1]:
            descriptors.append(os.open(name, walk, dir_fd=descriptors[-1]))
        leaf = os.open(names[-1], os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0), dir_fd=descriptors[-1])
    finally:
        for fd in descriptors:
            os.close(fd)
    with open(leaf, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(f"{rel} is not a regular file")
        return fh.read().decode("utf-8")


def _read_outside_trace(path: str) -> str:
    """An operator-supplied (``$FACTONIO_*_TRACE_JSONL``) trace may live outside the checkout (CI writes it to the
    runner temp dir), but must still be a regular non-symlink file."""
    with open(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)), "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError(f"{path} is not a regular file")
        return fh.read().decode("utf-8")


def _resolve_config(args: argparse.Namespace, fv: types.ModuleType) -> dict[str, Any]:
    path = args.config or os.environ.get("FACTONIO_FORMAL_TRACE_CONFIG")
    if not path:
        raise UsageError("--config (or $FACTONIO_FORMAL_TRACE_CONFIG) is required")
    try:
        raw = json.loads(_read_in_repo(_repo_path(path, "--config")))
        overrides = {"spec_path": args.spec, "module": args.module, "invariants": args.invariant,
                     "max_samples": args.max_samples, "max_steps": args.max_steps, "seed": args.seed}
        if isinstance(raw, dict):
            raw.update({k: v for k, v in overrides.items() if v is not None})
        return fv.validate_trace_config(raw)
    except (OSError, ValueError) as exc:
        raise UsageError(f"invalid trace config {path}: {exc}") from exc


def _trace_source(args: argparse.Namespace) -> Optional[str]:
    if sum(bool(flag) for flag in (args.trace, args.self_trace_panel, args.self_trace_fast_path)) > 1:
        raise UsageError("--trace, --self-trace-panel and --self-trace-fast-path are mutually exclusive")
    if args.self_trace_fast_path:
        return os.environ.get("FACTONIO_FAST_PATH_TRACE_JSONL") or "<self-trace-fast-path>"
    if args.trace:
        return _repo_path(args.trace, "--trace")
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
    """Copy the spec and its sibling `.qnt` files (imports resolve there), each a regular non-symlink file inside the
    repository, into ``tmp``; return the staged spec name."""
    spec = _repo_path(config["spec_path"], "spec_path")
    parent, _, name = spec.rpartition("/")
    try:
        texts = {name: _read_in_repo(spec)}
        for sibling in sorted(n for n in os.listdir(os.path.join(os.getcwd(), parent)) if n.endswith(".qnt")):
            texts.setdefault(sibling, _read_in_repo(f"{parent}/{sibling}" if parent else sibling))
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"spec {config['spec_path']} (or a sibling .qnt) is missing, unreadable, a symlink or not a "
                         f"regular file: {exc}") from exc
    for staged, text in texts.items():
        (Path(tmp) / staged).write_text(text, encoding="utf-8")
    return name


def _model_check(fv: types.ModuleType, config: dict[str, Any], receipt: _Receipt, tmp: str, spec_name: str,
                 timeout: int) -> bool:
    res = _run(fv.quint_argv("run", spec_name, invariants=config["invariants"], max_samples=config["max_samples"],
                             max_steps=config["max_steps"], seed=config["seed"]), tmp, timeout)
    ok = receipt.step("run", res)
    receipt.data["model_check"].update({"ran": True, "ok": ok, "exit_code": res["exit_code"]})
    return ok


def _trace_text(trace_path: str) -> str:
    """A self-trace emitter's output, an absolute operator trace (only `$FACTONIO_*_TRACE_JSONL` may be absolute:
    `--trace` never is) or a regular non-symlink trace file inside the repository."""
    emitter = SELF_TRACES.get(trace_path)
    if emitter:
        return emitter()
    if os.path.isabs(trace_path):
        return _read_outside_trace(trace_path)
    return _read_in_repo(_repo_path(trace_path, "trace path"))


def _trace_check(fv: types.ModuleType, config: dict[str, Any], receipt: _Receipt, tmp: str, trace_path: str,
                 timeout: int) -> bool:
    tv = receipt.data["trace_validation"]
    tv["ran"] = True
    try:
        text = _trace_text(trace_path)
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


_EMITTERS: tuple[tuple[str, str, Callable[[], str]], ...] = (
    ("emit_panel_trace", "verification.aggregate_panel_verdicts", emit_panel_traces),
    ("emit_fast_path_trace", "formal_verification.evaluate_verification_fast_path", emit_fast_path_traces),
)


def _emit(args: argparse.Namespace) -> Optional[int]:
    """Write the requested real traces (``--emit-*-trace PATH``) and exit 0; None when no emit flag is set."""
    requested = [(getattr(args, flag), module, emitter) for flag, module, emitter in _EMITTERS if getattr(args, flag)]
    for path, module, emitter in requested:
        text = emitter()
        Path(path).write_text(text, encoding="utf-8")
        parsed = _load("formal_verification").parse_and_validate_trace(text)
        _print({"ok": True, "spec": path, "module": module, "trace_count": parsed["trace_count"],
                "record_count": parsed["record_count"], "errors": []}, args.json)
    return EXIT_PASS if requested else None


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    emitted = _emit(args)
    if emitted is not None:
        return emitted
    fv = _load("formal_verification")
    try:
        config = _resolve_config(args, fv)
        trace_path = _trace_source(args)
        if args.skip_model_check and trace_path is None:
            raise UsageError("--skip-model-check needs a trace (--trace, $FACTONIO_FORMAL_TRACE_JSONL, "
                             "--self-trace-panel or --self-trace-fast-path)")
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
