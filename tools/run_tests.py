#!/usr/bin/env python3
"""Parallel clean-room unittest runner for Factonio.

Pure stdlib (Python 3.12+). Runs each ``tests/test_*.py`` module in its own subprocess across a
bounded worker pool, scheduling the slowest modules first so wall-clock time approaches the
critical-path module instead of the serial sum.

Always sets ``PYTHONDONTWRITEBYTECODE=1``, unsets ``HERMES_DELEGATED_CHILD_CONTEXT``, and puts a
temporary ``factonio`` package symlink on ``PYTHONPATH`` so the suite runs cleanly from any git
worktree or checkout directory name without mutating the repository tree.

With ``--coverage-dir DIR``, every worker runs under ``coverage run --parallel-mode`` writing into
``DIR`` (outside the checkout), then combines the shards and exports ``DIR/coverage.json`` for
``tools/code_health_check.py``.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_RAN_RE = re.compile(r"^Ran\s+(\d+)\s+tests?\s+in\s+", re.MULTILINE)
_MODULE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")

# Longest-running modules start at t=0 so tail latency stays bounded on 4-core CI runners.
_PRIORITY_MODULES: tuple[str, ...] = (
    "tests.test_verify_harness",
    "tests.test_verification_stack_phase3",
    "tests.test_watchdog_metrics_api",
    "tests.test_verification_stack_phase4",
    "tests.test_blackbox_layer_a",
    "tests.test_fast_path_formal",
    "tests.test_arena",
    "tests.test_phase_3a_gate",
    "tests.test_verification_stack_phase2",
    "tests.test_recall_and_principles",
    "tests.test_generated_drift_restack",
)
_PRIORITY_RANK: dict[str, int] = {name: idx for idx, name in enumerate(_PRIORITY_MODULES)}


@dataclass(frozen=True)
class ModuleResult:
    module: str
    returncode: int
    tests_ran: int
    duration_s: float
    output: str


def default_workers() -> int:
    """Bounded default worker count: full CPU count on CI (2-4 cores), capped at 8 locally."""
    return max(1, min(os.cpu_count() or 1, 8))


def parse_ran_count(output: str) -> int:
    """Extract the module's unittest count from the final `Ran N tests in ...` line."""
    matches = list(_RAN_RE.finditer(output))
    return int(matches[-1].group(1)) if matches else 0


def _sort_key(root: Path, module: str) -> tuple[int, int, str]:
    rank = _PRIORITY_RANK.get(module, len(_PRIORITY_MODULES))
    rel = Path(*module.split(".")).with_suffix(".py")
    try:
        size = (root / rel).stat().st_size
    except OSError:
        size = 0
    return (rank, -size, module)


def discover_modules(root: Path, requested: Optional[list[str]] = None) -> list[str]:
    """Return validated unittest module names ordered heaviest-first."""
    if requested:
        bad = [m for m in requested if not _MODULE_RE.fullmatch(m)]
        if bad:
            raise ValueError(f"Invalid test module name(s): {', '.join(bad)}")
        modules = list(dict.fromkeys(requested))
    else:
        tests_dir = root / "tests"
        if not tests_dir.is_dir():
            return []
        modules = [f"tests.{p.stem}" for p in sorted(tests_dir.glob("test_*.py")) if p.is_file()]
    return sorted(modules, key=lambda m: _sort_key(root, m))


def _build_env(alias_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{alias_dir}{os.pathsep}{existing}" if existing else str(alias_dir)
    return env


def _worker_cmd(python_exe: str, module: str, coverage_dir: Optional[Path]) -> list[str]:
    if coverage_dir is None:
        return [python_exe, "-m", "unittest", module]
    data_file = coverage_dir / f".coverage.{module.replace('.', '_')}"
    return [
        python_exe, "-m", "coverage", "run", "--parallel-mode",
        f"--data-file={data_file}", "--source=.", "-m", "unittest", module,
    ]


def run_module(
    python_exe: str,
    root: Path,
    module: str,
    env: dict[str, str],
    coverage_dir: Optional[Path] = None,
) -> ModuleResult:
    """Execute one unittest module in an isolated subprocess."""
    started = time.monotonic()
    proc = subprocess.run(
        _worker_cmd(python_exe, module, coverage_dir),
        cwd=str(root),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        check=False,
    )
    elapsed = round(time.monotonic() - started, 3)
    output = proc.stdout or ""
    return ModuleResult(
        module=module,
        returncode=proc.returncode,
        tests_ran=parse_ran_count(output),
        duration_s=elapsed,
        output=output,
    )


def _finalize_coverage(python_exe: str, root: Path, coverage_dir: Path, env: dict[str, str]) -> tuple[bool, str]:
    combined = coverage_dir / ".coverage"
    json_out = coverage_dir / "coverage.json"
    shards = sorted(str(p) for p in coverage_dir.glob(".coverage.*") if p.is_file())
    if not shards:
        return False, f"No coverage shards produced in {coverage_dir}"
    for cmd in (
        [python_exe, "-m", "coverage", "combine", f"--data-file={combined}", *shards],
        [python_exe, "-m", "coverage", "json", f"--data-file={combined}", "-o", str(json_out)],
    ):
        proc = subprocess.run(
            cmd, cwd=str(root), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", check=False,
        )
        if proc.returncode != 0:
            return False, proc.stdout or f"coverage command failed (exit {proc.returncode})"
    return True, str(json_out)


def _format_progress(res: ModuleResult) -> str:
    tag = "ok" if res.returncode == 0 else f"FAIL (exit {res.returncode})"
    return f"[{res.duration_s:6.2f}s] {res.module} ({res.tests_ran} tests) ... {tag}"


def _run_one(
    python_exe: str,
    root: Path,
    module: str,
    env: dict[str, str],
    coverage_dir: Optional[Path],
    failfast: bool,
    stop_event: threading.Event,
) -> Optional[ModuleResult]:
    if failfast and stop_event.is_set():
        return None
    res = run_module(python_exe, root, module, env, coverage_dir)
    if res.returncode != 0:
        stop_event.set()
    return res


def _run_pool(
    python_exe: str,
    root: Path,
    modules: list[str],
    env: dict[str, str],
    *,
    workers: int,
    coverage_dir: Optional[Path],
    failfast: bool,
    verbose: bool,
) -> list[ModuleResult]:
    stop_event = threading.Event()
    results: list[ModuleResult] = []
    with ThreadPoolExecutor(max_workers=min(workers, len(modules))) as pool:
        futures = [
            pool.submit(_run_one, python_exe, root, mod, env, coverage_dir, failfast, stop_event)
            for mod in modules
        ]
        for fut in as_completed(futures):
            res = fut.result()
            if res is not None:
                results.append(res)
                if verbose:
                    print(_format_progress(res), flush=True)
    return results


def _export_coverage_if_needed(
    python_exe: str,
    root: Path,
    coverage_dir: Optional[Path],
    env: dict[str, str],
    results: list[ModuleResult],
) -> bool:
    if coverage_dir is None or any(r.returncode != 0 for r in results):
        return True
    cov_ok, cov_msg = _finalize_coverage(python_exe, root, coverage_dir, env)
    if not cov_ok:
        print(f"Coverage export failed: {cov_msg}", file=sys.stderr)
    return cov_ok


def run_suite(
    root: Path,
    modules: list[str],
    *,
    workers: int,
    python_exe: str = sys.executable,
    coverage_dir: Optional[Path] = None,
    failfast: bool = False,
    verbose: bool = False,
) -> tuple[int, list[ModuleResult], float]:
    """Run ``modules`` in parallel and return ``(exit_code, results, wall_seconds)``."""
    if not modules:
        return 2, [], 0.0
    if workers < 1:
        raise ValueError("workers must be >= 1")
    if coverage_dir is not None:
        coverage_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="factonio-test-alias-") as tmp:
        alias_dir = Path(tmp)
        (alias_dir / "factonio").symlink_to(root.resolve(), target_is_directory=True)
        env = _build_env(alias_dir)
        results = _run_pool(
            python_exe, root, modules, env,
            workers=workers, coverage_dir=coverage_dir, failfast=failfast, verbose=verbose,
        )
        cov_ok = _export_coverage_if_needed(python_exe, root, coverage_dir, env, results)
    wall = round(time.monotonic() - started, 3)
    ok = cov_ok and all(r.returncode == 0 for r in results)
    return (0 if ok else 1), results, wall


def _print_summary(results: list[ModuleResult], wall_s: float, exit_code: int) -> None:
    failed = sorted((r for r in results if r.returncode != 0), key=lambda r: r.module)
    for res in failed:
        print(f"\n=== FAIL: {res.module} (exit {res.returncode}, {res.duration_s:.2f}s) ===", file=sys.stderr)
        print(res.output.rstrip(), file=sys.stderr)
    total_tests = sum(r.tests_ran for r in results)
    top_slow = sorted(results, key=lambda r: -r.duration_s)[:5]
    slow_str = ", ".join(f"{r.module.removeprefix('tests.')}={r.duration_s:.1f}s" for r in top_slow)
    print(f"\nRan {total_tests} tests across {len(results)} modules in {wall_s:.3f}s (slowest: {slow_str})")
    print("OK" if exit_code == 0 else f"FAILED ({len(failed)} module(s) failed)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Factonio unittest modules in parallel.")
    parser.add_argument("modules", nargs="*", help="Optional dotted test modules (default: all tests/test_*.py).")
    parser.add_argument("-j", "--workers", type=int, default=default_workers(), help="Parallel worker count.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent, help="Repository root.")
    parser.add_argument("--coverage-dir", type=Path, default=None, help="Directory for parallel coverage + coverage.json.")
    parser.add_argument("--failfast", action="store_true", help="Stop starting new modules after the first failure.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print each module as it finishes.")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.workers < 1:
        print("--workers must be >= 1", file=sys.stderr)
        return 2
    try:
        modules = discover_modules(args.root, args.modules or None)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not modules:
        print(f"No test modules found under {args.root / 'tests'}", file=sys.stderr)
        return 2
    code, results, wall = run_suite(
        args.root,
        modules,
        workers=args.workers,
        coverage_dir=args.coverage_dir,
        failfast=args.failfast,
        verbose=args.verbose,
    )
    _print_summary(results, wall, code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
