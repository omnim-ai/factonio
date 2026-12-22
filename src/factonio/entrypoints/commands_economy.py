"""`python3 -m factonio.entrypoints.commands_economy`: the offline, report-only verification-economics CLI.

`discover` previews what a checkout already declares, `report` replays one frozen input and `measure` times that
collection path. None of them runs a check, writes a file, reaches a network or changes any gate; the decisions are
`harness.economy`'s, this module only reads bounded bytes and prints.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any, BinaryIO, Optional, Sequence

from ..foundation.confined_fs import read_confined
from ..foundation.validators import finite_json_float, no_duplicate_keys
from ..harness import declared_root_commands
from ..harness.economy import EconomyInputError, evaluate_economy
from ..harness.economy_parts.inventory import (
    Discovery, command_inventory, gap, github_inventory, gitlab_inventory, harness_inventory, summarize,
)
from ..harness.profiles import MAX_CI_CHARS, load_ci_mapping
from ..harness.runtime import discover_harness
from .commands_common import add_json_flag

MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_WORKFLOWS = 64
MAX_SAMPLES = 1000
WORKFLOW_DIR = ".github/workflows"
GITLAB_CI = ".gitlab-ci.yml"
CHECK_KINDS = ("test", "lint", "build")

INPUT_HELP = """\
input (schema_version 1, JSON; unknown fields are ignored):
  repository, change          owner/name and the Change this evidence belongs to
  policy                      version, obligations, rules, optional limits (none by default)
    obligations[]             id, source, trigger, stage, scope (handoff|pr|push|exhaustive|release), required, level
                              (command|job|target|case), job, optional workflow/shard/target, cases [{classname, name}]
                              (a trigger must also be on the attempt; level target needs a target)
    rules[]                   prior exclusions: id, version, obligation, base_sha (the proposal's base), when {fact: value}
    limits[]                  advisory only: view, metric, ceiling_ms and/or allowance_ms
  baseline, proposed          head_sha, base_sha, inputs {workload, fixtures, dependencies, plan}, runner_profile (one
                              value or one per scope), policy_version, attempts; optional facts, coverage {local, ci}
                              (complete|none|partial), proposed.inventory (the head's own obligations)
    attempts[]                attempt (in the order they ran), scope, trigger, receipt_id, run_id, run_attempt,
                              triggered_ms or created_at, outcome, cancel_reason, and
                              its own head_sha, base_sha, ... or context: "side" to state it ran in the side's context
      jobs[]                  name (= obligation job), id (the provider's, unique), shard, outcome | conclusion | ok | exit_code, start_ms/end_ms
                              or started_at/completed_at, junit_xml (the literal XML text), parent, runner_id
      receipt                 an existing Mechanical Verification receipt, as is; it is always handoff evidence

A missing result, time or binding is a reported gap, never a pass or a zero.
Worked examples: docs/examples/economy (README.md there explains each field).
"""


def _reject_constant(_: str) -> Any:
    raise ValueError("non-finite number")


def parse_input(data: bytes) -> Any:
    """One strict UTF-8 JSON document; `EconomyInputError` (never quoting it) for anything else."""
    if len(data) > MAX_INPUT_BYTES:
        raise EconomyInputError(f"the input exceeds {MAX_INPUT_BYTES} bytes")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=no_duplicate_keys, parse_constant=_reject_constant,
                          parse_float=finite_json_float)
    except (ValueError, RecursionError):
        raise EconomyInputError("the input is not one strict UTF-8 JSON document") from None


def _bounded(stream: BinaryIO) -> bytes:
    return stream.read(MAX_INPUT_BYTES + 1)


def read_input(source: str) -> bytes:
    if source == "-":
        return _bounded(sys.stdin.buffer)
    try:
        with open(source, "rb") as fh:
            return _bounded(fh)
    except (OSError, ValueError):
        raise EconomyInputError("the input file cannot be read") from None


def _confined_text(root: Path, rel: str) -> Optional[str]:
    """A bounded regular file under ``root`` read without following a symlink, else ``None``."""
    try:
        return read_confined(root, rel, 4 * MAX_CI_CHARS + 1).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _names(root: Path) -> list[str]:
    """The regular, non-symlink file names directly in ``root``."""
    try:
        with os.scandir(root) as entries:
            return sorted(entry.name for entry in entries if entry.is_file(follow_symlinks=False))
    except OSError:
        return []


def _ci_parts(root: Path) -> list[Discovery]:
    parts = []
    workflows = [name for name in _names(root / WORKFLOW_DIR) if name.endswith((".yml", ".yaml"))]
    for name in workflows[:MAX_WORKFLOWS]:
        parts.append(github_inventory(name, load_ci_mapping(_confined_text(root, f"{WORKFLOW_DIR}/{name}"))))
    if len(workflows) > MAX_WORKFLOWS:
        parts.append(Discovery([], [gap("workflow_scan_partial")]))
    if GITLAB_CI in _names(root):
        parts.append(gitlab_inventory(load_ci_mapping(_confined_text(root, GITLAB_CI))))
    return parts


def discover(path: str, commands: Sequence[str] = ()) -> dict[str, Any]:
    """The read-only inventory of the checkout at ``path``; manifest commands only when nothing else declares checks."""
    root = Path(path)
    try:
        usable = root.is_dir()
    except (OSError, ValueError):
        usable = False
    if not usable:
        raise EconomyInputError("the checkout is not a readable directory")
    info = discover_harness(root)
    parts = [harness_inventory(info["hooks"]), *_ci_parts(root)]
    if info["manifest_error"] or info["unreadable"]:
        parts.append(Discovery([], [gap("harness_unreadable")]))
    named = [("command", command) for command in commands if command.strip()]
    if not named and not any(part.rows for part in parts):
        named = declared_root_commands(root, set(_names(root)), CHECK_KINDS)
    return summarize([*parts, command_inventory(named)])


def _collect(source: str) -> tuple[bytes, dict[str, Any], str]:
    """The whole collection path of one report: read, parse, bind, account and render."""
    data = read_input(source)
    report = evaluate_economy(parse_input(data))
    return data, report, _dumps(report)


def measure(source: str, samples: int) -> dict[str, Any]:
    """Observed time of ``samples`` real collections of ``source`` on a monotonic clock; advisory, never a threshold."""
    if source == "-":
        raise EconomyInputError("measure reads its input again for every sample; name a file")
    data, report, _ = _collect(source)
    times = []
    for _ in range(samples):
        started = time.perf_counter_ns()
        _collect(source)
        times.append((time.perf_counter_ns() - started) / 1e6)
    jobs = [job for attempt in report["attempts"] for job in attempt["jobs"]]
    return {"schema_version": 1, "report_only": True, "collection_overhead": {
        "method": "monotonic wall time of repeated in-process collections after one untimed warm-up",
        "included": ["file read", "JSON and JUnit parsing", "binding", "accounting", "report rendering"],
        "excluded": ["interpreter start", "imports", "running any check", "producing the evidence"],
        "workload": {"input_bytes": len(data), "obligations": len(report["obligations"]),
                     "attempts": len(report["attempts"]), "jobs": len(jobs)},
        "samples": samples, "median_ms": round(statistics.median(times), 3), "max_ms": round(max(times), 3)}}


def _dumps(document: Any) -> str:
    return json.dumps(document, indent=2, allow_nan=False)


def _report_lines(report: dict[str, Any]) -> list[str]:
    lines = [f"Protection: {report['protection']} (report only, no gate changes)", report["cause"],
             f"Next: {report['next_action']}"]
    for view in ("recurring", "delivery"):
        for metric, row in report[view].items():
            shown = " -> ".join("-" if row[side] is None else f"{row[side]} ms" for side in ("baseline", "proposed"))
            lines.append(f"{view} {metric}: {shown} ({row['reason'] or format(row['delta'], '+')})")
    return lines + [f"gap: {row['message']}" for row in report["gaps"]]


def _discovery_lines(found: dict[str, Any]) -> list[str]:
    return [*(f"{row['id']} (scope {row['scope'] or 'unknown'})" for row in found["inventory"]),
            *(f"gap: {row['message']}" for row in found["gaps"]), f"Next: {found['next_action']}"]


def _overhead_lines(measured: dict[str, Any]) -> list[str]:
    row = measured["collection_overhead"]
    return [f"collection overhead: median {row['median_ms']} ms, max {row['max_ms']} ms over {row['samples']} samples"]


def _samples(text: str) -> int:
    value = int(text) if text.isascii() and text.isdigit() else 0
    if not 1 <= value <= MAX_SAMPLES:
        raise argparse.ArgumentTypeError(f"must be 1 to {MAX_SAMPLES}")
    return value


def build_economy_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.formatter_class, parser.epilog = argparse.RawDescriptionHelpFormatter, INPUT_HELP
    parser.add_argument("economy_action", choices=("discover", "report", "measure"), metavar="action", help=(
        "discover: preview the checks a checkout already declares; report: replay one frozen comparison; "
        "measure: time the collection of one report, apart from the report itself."))
    parser.add_argument("source", help="The checkout (discover) or a v1 input file (report also takes - for stdin).")
    parser.add_argument("--command", action="append", default=[], metavar="CMD", dest="checks",
                        help="discover: an existing check to list (repeatable); its text is never shown or run.")
    parser.add_argument("--samples", type=_samples, default=50, help="measure: timed collections (default 50).")
    add_json_flag(parser)
    return parser


def _run(args: argparse.Namespace) -> tuple[dict[str, Any], list[str]]:
    if args.economy_action == "discover":
        found = discover(args.source, args.checks)
        return found, _discovery_lines(found)
    if args.economy_action == "measure":
        measured = measure(args.source, args.samples)
        return measured, _overhead_lines(measured)
    report = evaluate_economy(parse_input(read_input(args.source)))
    return report, _report_lines(report)


def handle_economy(args: argparse.Namespace, as_json: bool) -> int:
    """Print one document and return the exit status: 0 for any report, however adverse, 2 for unusable input."""
    try:
        document, lines = _run(args)
    except EconomyInputError as exc:
        error = {"code": "invalid_input", "message": str(exc)}
        print(_dumps({"error": error}) if as_json else f"Error: {exc}", file=sys.stdout if as_json else sys.stderr)
        return 2
    print(_dumps(document) if as_json else "\n".join(lines))
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_economy_parser(argparse.ArgumentParser(prog="commands_economy", description=__doc__))
    args = parser.parse_args(argv)
    return handle_economy(args, getattr(args, "json", False))


if __name__ == "__main__":
    sys.exit(main())
