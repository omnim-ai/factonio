#!/usr/bin/env python3
"""Parallel clean-room unittest runner for Factonio.

Pure stdlib (Python 3.12+). Runs each ``tests/test_*.py`` module in its own subprocess across a
bounded worker pool, scheduling the slowest targets first so wall-clock time approaches the
critical-path target instead of the serial sum. The oversized modules in ``_EXPAND_MODULES`` are
split into one ``tests.<mod>.<TestCase>`` target per class, or per method for an ``_EXPAND_CLASSES``
class (via ``unittest.TestLoader`` in one clean-room subprocess), falling back to the whole module (or
class) whenever the split cannot be proven to cover exactly the same tests; with ``--shard`` any such fallback is an error (exit 2) instead, so every
shard partitions the identical target list. ``--shard I/N`` balances the measured seconds of ``tools/test_durations.json``
over the N shards (greedy longest-first). Within a shard, ``_worker_batches`` groups fork publication
checks to share interpreter startup. Timings name all methods in a batch and count its elapsed time once.

Always sets ``PYTHONDONTWRITEBYTECODE=1``, unsets ``HERMES_DELEGATED_CHILD_CONTEXT``, gives every
worker a private ``TMPDIR`` (removed afterwards), and puts the checkout's ``src/`` directory on
``PYTHONPATH`` so ``import factonio`` resolves to ``src/factonio/`` from any git worktree or checkout
directory name without mutating the repository tree. Before a parallel multi-target run it installs the pinned ``npx``
packages once, serially, so concurrent workers never race a cold ``~/.npm/_npx`` install.

A failed batch is reported with its output as soon as it finishes. A batch that runs past its limit is killed
with its children and reported as failed (exit 124) with the output it had. With ``--shard`` the limit also ends
before the CI job's own timeout, which would cancel the job without a report.

With ``--coverage-dir DIR``, every worker runs under ``coverage run --parallel-mode`` writing into
``DIR`` (outside the checkout), then combines the shards and exports ``DIR/coverage.json`` for
``tools/code_health_check.py``.

Discovery defaults to everyday tests. Use ``--full`` for load and subprocess journey probes;
explicit dotted modules, classes and methods always run as requested.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import signal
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
# Python 3.12+ `python -m unittest <module>` exits 5 ("NO TESTS RAN") for a module without tests.
_NO_TESTS_EXIT = 5
_FAILURE_LINE_RE = re.compile(r"^(?:FAILED|ERROR|Traceback)\b", re.MULTILINE)

# Longest-running modules start at t=0 so tail latency stays bounded on 4-core CI runners.
_PRIORITY_MODULES: tuple[str, ...] = (
    "tests.test_harness_gates_and_baselines",
    "tests.test_mechanical_checks",
    "tests.test_mechanical_verify_gate",
    "tests.test_formal_verification",
    "tests.test_verify_harness",
    "tests.test_arena",
    "tests.test_code_health_and_profiles",
    "tests.test_recall_and_principles",
    "tests.test_watchdog_metrics_api",
    "tests.test_generated_drift_restack",
)
_PRIORITY_RANK: dict[str, int] = {name: idx for idx, name in enumerate(_PRIORITY_MODULES)}

# Modules large enough to dominate a worker or CI shard on their own; split per TestCase class.
_EXPAND_MODULES: frozenset[str] = frozenset({
    "tests.test_fork_land",
    "tests.test_journey_dogfood",
    "tests.test_projection_store",
    "tests.test_mechanical_checks",
    "tests.test_mechanical_verify_gate",
    "tests.test_owner_cli_e2e",
    "tests.test_harness_gates_and_baselines",
    "tests.test_verify_harness",
    "tests.test_watchdog_metrics_api",
    "tests.test_absorbed_stack",
    "tests.test_absorbed_stack_readback",
    "tests.test_absorbed_publication",
    "tests.test_fork_publish",
    "tests.test_upstream_release",
})
# shortcut: listed and timed before PR #624 adds the module, so main's plan applies to #624's merge ref;
# drop this set (keep the _EXPAND_MODULES entry) once tests/test_absorbed_stack.py lands on main.
_PENDING_MODULES: frozenset[str] = frozenset({"tests.test_absorbed_stack"})
# Classes of a split module too slow for one target; split per test method instead.
_EXPAND_CLASSES: frozenset[str] = frozenset({
    "tests.test_absorbed_stack.TestAttribution",
    # Only one method launches Chromium; the affected-base filter skips it and keeps the static checks.
    "tests.test_desktop_plugin.TestCaptureStaticTargets",
    "tests.test_fork_publish.TestForkPublishGuard",
})

# Keep proposal, strict-bound, codec and restart checks in everyday discovery.
_FULL_ONLY = frozenset({
    "tests.test_journey_dogfood.TestColdSidebarSlowReads",
    "tests.test_journey_dogfood.TestColdSidebarProbe",
    "tests.test_journey_dogfood.TestHistorySidebarProbe",
    "tests.test_journey_dogfood.TestHistorySyntheticHomes",
    "tests.test_journey_dogfood.TestHistoryCalibrationScale",
    "tests.test_journey_dogfood.TestHistory1xScale",
    "tests.test_journey_dogfood.TestHistory2xScale",
    "tests.test_projection_store.TestStoreControls",
})

# Measured seconds per target (median of CI `-v` shard logs, under coverage on 4-core runners). Targets
# missing from it are estimated: a class or method target takes its case share of the nearest measured class or
# module, anything else weighs its file size at _BYTES_PER_SECOND (about the median CI ratio).
DURATIONS_FILE = Path(__file__).resolve().with_name("test_durations.json")
_BYTES_PER_SECOND = 3000
_EXPAND_TIMEOUT_S = 120

# Pinned packages tests run via `npx --yes`. Concurrent cold installs of one package race on the same
# ~/.npm/_npx/<hash> directory (npm ENOTEMPTY), so main() installs each once before workers start.
_NPX_PACKAGES: tuple[str, ...] = ("@informalsystems/quint@0.35.0", "jscpd@4.0.5")
_NPX_WARM_TIMEOUT_S = 600

# A batch may take twice the 450 s that tests/test_run_tests.py allows the slowest measured target.
_BATCH_LIMIT_S = 900.0
# `timeout-minutes` of the `tests` job in .github/workflows/ci.yml, ordinary and with --full. Keep them equal.
_JOB_LIMIT_S = 900.0
_FULL_JOB_LIMIT_S = 2700.0
# Of 234 recent shard jobs, setup took 34 s (median) to 65 s, and one 600 s: a longer setup is measured. The steps after
# the tests took up to 9 s; the rest of the finish reserve covers killing batches, the coverage export and the summary.
_SETUP_RESERVE_S = 120.0
_FINISH_RESERVE_S = 30.0
_KILL_GRACE_S = 5.0
_ABORT_POLL_S = 0.5
_TIMEOUT_EXIT = 124

# Runs inside the clean-room subprocess: argv = [out_json_path, json_module_list, json_method_split_classes].
# A module maps to its per-class targets (per-method for a listed class whose method names match its test
# count, else the class stays whole), or to a reason string (run whole) when it defines load_tests, has no
# classes, fails to import/load, or its target counts do not sum to loadTestsFromModule's count.
_EXPAND_SCRIPT = """
import importlib, json, sys, unittest
loader = unittest.TestLoader()
by_method = set(json.loads(sys.argv[3]))
def expand(name):
    mod = importlib.import_module(name)
    if callable(getattr(mod, "load_tests", None)):
        return "defines load_tests"
    full = loader.loadTestsFromModule(mod).countTestCases()
    seen, out = set(), []
    for attr in dir(mod):
        obj = getattr(mod, attr)
        if isinstance(obj, type) and issubclass(obj, unittest.TestCase) and obj not in seen:
            seen.add(obj)
            cnt = loader.loadTestsFromTestCase(obj).countTestCases()
            target = name + "." + attr
            methods = loader.getTestCaseNames(obj) if target in by_method else []
            if methods and len(methods) == cnt:
                out.extend([target + "." + method, 1] for method in methods)
            elif cnt > 0:
                out.append([target, cnt])
    if full <= 0 or not out:
        return "no tests in TestCase classes"
    if sum(c for _, c in out) != full:
        return f"class tests {sum(c for _, c in out)} != module tests {full}"
    return out
result = {}
for name in json.loads(sys.argv[2]):
    try:
        result[name] = expand(name)
    except Exception as exc:
        result[name] = f"{type(exc).__name__}: {exc}"[:300]
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    json.dump(result, fh)
"""

# ``--timings`` worker: `python -m unittest <target>` whose own runner (never one the tests start) also
# writes the case IDs it ran and skipped to this script's ``.json`` sibling, best effort. It lives outside the
# checkout, so coverage never measures it. A case with only some subtests skipped is in both lists.
_RECORD_SCRIPT = """
import contextlib, json, os, sys, unittest
started, whole, skipped = set(), set(), set()
class Recorder(unittest.TextTestResult):
    def startTest(self, test):
        started.add(unittest.TestCase.id(test))  # a test may define its own ``id`` or ``test_case``
        super().startTest(test)
    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        case = test.test_case if isinstance(test, unittest.case._SubTest) else test
        if isinstance(case, unittest.TestCase):  # not a class or module level skip
            skipped.add(unittest.TestCase.id(case))
            whole.update([unittest.TestCase.id(case)] if case is test else [])
    def stopTestRun(self):
        super().stopTestRun()
        with contextlib.suppress(OSError), open(__file__[:-2] + "json", "w", encoding="utf-8") as fh:
            json.dump({"ran": sorted(started - whole), "skipped": sorted(skipped)}, fh)
class Runner(unittest.TextTestRunner):
    resultclass = Recorder
if __name__ == "__main__":  # a multiprocessing spawn child re-imports this script
    if not sys.flags.safe_path:  # then sys.path[0] is this script's directory
        del sys.path[0]
    sys.path.insert(0, os.getcwd())
    sys.argv[0] = "python -m unittest"
    unittest.main(module=None, testRunner=Runner)
"""


@dataclass(frozen=True)
class ModuleResult:
    module: str
    returncode: int
    tests_ran: int
    duration_s: float
    output: str
    cases: str = ""  # with --timings, the JSON _RECORD_SCRIPT wrote; empty when there is none


def default_workers() -> int:
    """Bounded default worker count: one per reported CPU, capped at 4 (1 when unknown) so a local run leaves room
    for concurrent Harness hooks; ``-j`` overrides it."""
    return max(1, min(os.cpu_count() or 1, 4))


def shard_deadline(started: float, setup_s: float, *, full: bool) -> float:
    """When the batches of a shard that started at ``started``, ``setup_s`` into its CI job, must have ended.

    A setup shorter than the reserve, or longer than the whole job (so not this job's), counts as the reserve.
    """
    job_limit = _FULL_JOB_LIMIT_S if full else _JOB_LIMIT_S
    used = setup_s if _SETUP_RESERVE_S < setup_s < job_limit else _SETUP_RESERVE_S
    return started + job_limit - used - _FINISH_RESERVE_S


def batch_limit(now: float, deadline: Optional[float]) -> float:
    """Seconds a batch starting at ``now`` may run; zero or less when the shard has no time left."""
    return _BATCH_LIMIT_S if deadline is None else min(_BATCH_LIMIT_S, deadline - now)


def parse_ran_count(output: str) -> int:
    """Extract the module's unittest count from the final `Ran N tests in ...` line."""
    matches = list(_RAN_RE.finditer(output))
    return int(matches[-1].group(1)) if matches else 0


def effective_returncode(returncode: int, output: str) -> int:
    """Map unittest's exit 5 for a genuinely empty module to 0; every other status passes through.

    Exit 5 only counts as success when the output's final ``Ran`` line reports 0 tests, a
    ``NO TESTS RAN`` line follows it, and no ``FAILED`` / ``ERROR`` / ``Traceback`` line appears, so a
    crash or ``SystemExit(5)`` (no ``Ran`` summary) still fails closed.
    """
    if returncode != _NO_TESTS_EXIT or _FAILURE_LINE_RE.search(output):
        return returncode
    matches = list(_RAN_RE.finditer(output))
    if not matches or int(matches[-1].group(1)) != 0:
        return returncode
    tail = [line.strip() for line in output[matches[-1].end():].splitlines()]
    return 0 if "NO TESTS RAN" in tail else returncode


def _sort_key(root: Path, module: str) -> tuple[int, int, str]:
    rank = _PRIORITY_RANK.get(module, len(_PRIORITY_MODULES))
    rel = Path(*module.split(".")).with_suffix(".py")
    try:
        size = (root / rel).stat().st_size
    except OSError:
        size = 0
    return (rank, -size, module)


def parse_shard(spec: str) -> tuple[int, int]:
    """Parse a 1-based ``I/N`` shard spec; raise ValueError on malformed or out-of-range values."""
    parts = spec.strip().split("/")
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise ValueError(f"Invalid --shard value {spec!r}; expected I/N (e.g. 1/4)")
    index, count = int(parts[0]), int(parts[1])
    if count < 1 or not (1 <= index <= count):
        raise ValueError(f"Invalid --shard value {spec!r}; require 1 <= I <= N")
    return index, count


def shard_modules(targets: list[str], index: int, count: int, seconds: Optional[dict[str, float]] = None) -> list[str]:
    """Targets of 1-based shard ``index`` of ``count``: a greedy longest-first split by ``seconds``.

    Each target of heaviest-first ``targets`` goes to the shard with the least assigned seconds, ties
    broken by fewer targets, then the lower shard, so the split is deterministic and without weights
    (or with equal ones) reduces to round-robin. The shard keeps the input order.
    """
    weights = seconds or {}
    loads = [(0.0, 0)] * count
    selected: list[str] = []
    for target in targets:
        bucket = min(range(count), key=lambda b: (loads[b], b))
        loads[bucket] = (loads[bucket][0] + weights.get(target, 0.0), loads[bucket][1] + 1)
        if bucket == index - 1:
            selected.append(target)
    return selected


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


def load_durations(path: Path = DURATIONS_FILE) -> dict[str, float]:
    """Read the ``{"seconds": {target: seconds}}`` timing table; raise ValueError on any malformed entry."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Unreadable test duration table {path}: {exc}") from exc
    table = raw.get("seconds") if isinstance(raw, dict) else None
    if not isinstance(table, dict):
        raise ValueError(f"Test duration table {path} needs a 'seconds' object")
    seconds: dict[str, float] = {}
    for name, secs in table.items():
        try:
            value = float(secs) if type(secs) in (int, float) else math.nan
        except OverflowError:
            value = math.nan
        if not (_MODULE_RE.fullmatch(name) and math.isfinite(value) and value >= 0):
            raise ValueError(f"Invalid test duration entry in {path}: {name!r}")
        seconds[name] = value
    return seconds


def _owning_module(target: str) -> str:
    """``tests.<mod>`` of a class or method target."""
    return ".".join(target.split(".")[:2])


def estimate_seconds(
    targets: list[str], sizes: dict[str, int], test_counts: dict[str, int], table: dict[str, float],
) -> dict[str, float]:
    """Seconds per target: its ``table`` entry, else for a ``test_counts`` target its case share of the measured
    class it splits or of its whole module, else its own file size at ``_BYTES_PER_SECOND``.

    A module weighs its entry or file size, shared over all its listed cases: measured siblings keep their share.
    """
    totals: dict[str, int] = {}
    for target in dict.fromkeys(targets):
        if target in test_counts:
            for scope in {target.rsplit(".", 1)[0], _owning_module(target)}:
                totals[scope] = totals.get(scope, 0) + test_counts[target]

    def seconds(target: str) -> float:
        if target in table:
            return table[target]
        if target not in test_counts:
            return sizes.get(target, 0) / _BYTES_PER_SECOND
        enclosing = target.rsplit(".", 1)[0]
        scope = enclosing if enclosing in table else _owning_module(target)
        whole = table.get(scope, sizes.get(scope, 0) / _BYTES_PER_SECOND)
        return whole * test_counts[target] / max(totals[scope], 1)

    return {target: seconds(target) for target in targets}


def order_targets(targets: list[str], seconds: dict[str, float]) -> list[str]:
    """De-duplicated ``targets`` heaviest-first by ``seconds`` (missing: 0), ties broken on the name, so the
    order (and every ``--shard`` split) is deterministic."""
    return sorted(dict.fromkeys(targets), key=lambda t: (-seconds.get(t, 0.0), t))


def coverage_data_file(coverage_dir: Path, target: str) -> Path:
    """Collision-free ``.coverage.*`` data file for one worker target.

    Module targets keep the historical ``.coverage.<pkg>_<mod>`` name. Class targets (3+ parts) join
    the extra parts with ``--`` (never part of a dotted identifier) and append an 8-char SHA-256 of the
    full target, so ``tests.test_a.B`` can never collide with a module named ``tests.test_a_B``.
    """
    parts = target.split(".")
    if len(parts) < 3:
        return coverage_dir / f".coverage.{'_'.join(parts)}"
    sha8 = hashlib.sha256(target.encode("utf-8")).hexdigest()[:8]
    return coverage_dir / f".coverage.{parts[0]}_{parts[1]}--{'--'.join(parts[2:])}-{sha8}"


def _parse_expansion(payload: object, module: str) -> Optional[list[tuple[str, int]]]:
    entries = payload.get(module) if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not entries:
        return None
    parsed: list[tuple[str, int]] = []
    for entry in entries:
        ok_shape = isinstance(entry, list) and len(entry) == 2
        name, cnt = (entry[0], entry[1]) if ok_shape else (None, None)
        if not (isinstance(name, str) and name.startswith(module + ".") and _MODULE_RE.fullmatch(name)):
            return None
        if type(cnt) is not int or cnt <= 0:
            return None
        parsed.append((name, cnt))
    return parsed


def _load_expansion(root: Path, modules: list[str], python_exe: str) -> tuple[object, str]:
    """Run the TestLoader script once in a clean-room subprocess: ``(payload, "")``, or ``(None, reason)`` on failure."""
    with tempfile.TemporaryDirectory(prefix="factonio-test-expand-") as tmp:
        out_path = Path(tmp) / "expansion.json"
        try:
            classes = json.dumps(sorted(_EXPAND_CLASSES))
            proc = subprocess.run(
                [python_exe, "-c", _EXPAND_SCRIPT, str(out_path), json.dumps(modules), classes],
                cwd=str(root), env=_build_env(root), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=_EXPAND_TIMEOUT_S, check=False,
            )
            if proc.returncode != 0:
                return None, f"loader exited {proc.returncode}"
            return json.loads(out_path.read_text(encoding="utf-8")), ""
        except subprocess.TimeoutExpired:
            return None, f"loader timed out after {_EXPAND_TIMEOUT_S}s"
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return None, f"loader failed: {type(exc).__name__}"


def expand_targets(
    root: Path, modules: list[str], *, python_exe: str = sys.executable, strict: bool = False,
    split: Optional[frozenset[str]] = None,
) -> tuple[list[str], dict[str, int]]:
    """Split ``_EXPAND_MODULES`` members of ``modules`` into per-class targets.

    Returns ``(targets, test_counts)`` where ``test_counts`` maps each class target to its test count.
    Any module whose split cannot be proven exact stays a single module target (fail closed); with
    ``strict`` (shard mode) it raises ValueError naming the module and why instead, since another
    shard's run may have split it and the shards would then partition different lists.
    """
    split = _EXPAND_MODULES if split is None else split
    candidates = [m for m in modules if m in split]
    payload, load_error = _load_expansion(root, candidates, python_exe) if candidates else (None, "")
    targets: list[str] = []
    counts: dict[str, int] = {}
    for module in modules:
        expansion = _parse_expansion(payload, module) if module in split else None
        if expansion is None:
            if strict and module in split:
                raw = payload.get(module) if isinstance(payload, dict) else None
                why = load_error or (raw if isinstance(raw, str) else "malformed loader output")
                raise ValueError(f"--shard: cannot split {module} into class targets ({why}); "
                                 "refusing to shard a target list other shards may not share")
            targets.append(module)
            continue
        for name, cnt in expansion:
            targets.append(name)
            counts[name] = cnt
    return targets, counts


def _module_sizes(root: Path, modules: list[str]) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for module in modules:
        try:
            sizes[module] = (root / Path(*module.split(".")).with_suffix(".py")).stat().st_size
        except OSError:
            sizes[module] = 0
    return sizes


def warm_npx_cache(root: Path, env: dict[str, str], deadline: Optional[float] = None) -> None:
    """Install each ``_NPX_PACKAGES`` entry into the npx cache, one at a time (no-op without ``npx``).

    Best effort: a failed or offline install is left for the tests that need the package to report.
    """
    if shutil.which("npx", path=env.get("PATH")) is None:
        return
    for package in _NPX_PACKAGES:
        left = math.inf if deadline is None else max(deadline - time.monotonic(), 0.0)
        try:
            subprocess.run(
                ["npx", "--yes", package, "--version"], cwd=str(root), env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=min(_NPX_WARM_TIMEOUT_S, left), check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue


def _build_env(root: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
    env.pop("GITHUB_EVENT_PATH", None)  # a runner started by a test has its own time, not this job's
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    src_dir = root.resolve() / "src"
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing}" if existing else str(src_dir)
    return env


def _worker_cmd(python_exe: str, module: str, coverage_dir: Optional[Path], recorder: Optional[Path] = None) -> list[str]:
    program = ["-m", "unittest"] if recorder is None else [str(recorder)]
    if coverage_dir is None:
        return [python_exe, *program, module]
    data_file = coverage_data_file(coverage_dir, module)
    return [
        python_exe, "-m", "coverage", "run", "--parallel-mode",
        f"--data-file={data_file}", "--source=.", *program, module,
    ]


def _supervise(
    cmd: list[str], root: Path, env: dict[str, str], limit_s: float, abort: threading.Event,
) -> tuple[Optional[int], str]:
    """Run ``cmd`` until it exits and its output ends: ``(status, output)``, with status None if it was stopped.

    It leads its own session, so stopping it kills its children too, even when it has exited and one of them still
    holds the output pipe.
    shortcut: a child that starts a session of its own is not killed, only no longer waited for; track descendants
    if hung batches turn out to leave such processes behind.
    """
    stop_at = time.monotonic() + limit_s
    proc = subprocess.Popen(
        cmd, cwd=str(root), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", start_new_session=True,
    )
    while True:
        left = stop_at - time.monotonic()
        try:
            output, _ = proc.communicate(timeout=max(min(left, _ABORT_POLL_S), 0.0))
            return proc.returncode, output
        except subprocess.TimeoutExpired:
            if left <= _ABORT_POLL_S or abort.is_set():
                break
    # communicate() has not reaped the leader, so its PID still names this group and no other.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    try:
        output, _ = proc.communicate(timeout=_KILL_GRACE_S)
    except subprocess.TimeoutExpired as exc:
        output = (exc.output or b"").decode("utf-8", errors="replace")  # bytes even in text mode
        proc.poll()
        if proc.stdout is not None:
            proc.stdout.close()
    return None, output


def run_module(
    python_exe: str,
    root: Path,
    module: str,
    env: dict[str, str],
    coverage_dir: Optional[Path] = None,
    recorder: Optional[Path] = None,
    companions: tuple[str, ...] = (),
    limit_s: float = _BATCH_LIMIT_S,
    abort: Optional[threading.Event] = None,
) -> ModuleResult:
    """Execute one batch. Its first target uniquely names the coverage file without long filenames."""
    name = " ".join((module, *companions))
    if limit_s <= 0:
        return ModuleResult(name, _TIMEOUT_EXIT, 0, 0.0, "TIMEOUT: not started, the shard had no time left.")
    if recorder is not None:
        try:
            recorder.write_text(_RECORD_SCRIPT, encoding="utf-8")
        except OSError:
            recorder = None  # recording is advisory: run the plain worker instead
    started = time.monotonic()
    cmd = [*_worker_cmd(python_exe, module, coverage_dir, recorder), *companions]
    status, output = _supervise(cmd, root, env, limit_s, abort or threading.Event())
    elapsed = round(time.monotonic() - started, 3)
    if status is None:
        # No case count or record: whatever the worker wrote is not a complete run.
        note = f"TIMEOUT: stopped after {elapsed:.1f}s (limit {limit_s:.1f}s). Output until then:\n"
        return ModuleResult(name, _TIMEOUT_EXIT, 0, elapsed, note + (output or "(none)"))
    cases = ""
    with contextlib.suppress(OSError, ValueError):
        cases = recorder.with_suffix(".json").read_text(encoding="utf-8") if recorder is not None else ""
    return ModuleResult(
        module=name,
        returncode=effective_returncode(status, output),
        tests_ran=parse_ran_count(output),
        duration_s=elapsed,
        output=output,
        cases=cases,
    )


def _run_cov_cmds(python_exe: str, root: Path, env: dict[str, str], cmds: list[list[str]]) -> tuple[bool, str]:
    for cmd in cmds:
        proc = subprocess.run(
            cmd, cwd=str(root), env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", check=False,
        )
        if proc.returncode != 0:
            return False, proc.stdout or f"coverage command failed (exit {proc.returncode})"
    return True, "ok"


def _is_shard_file(path: Path, skip: Optional[Path]) -> bool:
    if not path.is_file() or (skip is not None and path.resolve() == skip):
        return False
    return path.name.startswith(".coverage.") or path.name.startswith("coverage.shard-")


def _coverage_shard_files(coverage_dir: Path, exclude: Optional[Path] = None) -> list[str]:
    skip = exclude.resolve() if exclude is not None else None
    return [str(p) for p in sorted(coverage_dir.iterdir()) if _is_shard_file(p, skip)]


def _finalize_coverage(
    python_exe: str,
    root: Path,
    coverage_dir: Path,
    env: dict[str, str],
    *,
    coverage_shard: Optional[Path] = None,
    json_out: Optional[Path] = None,
) -> tuple[bool, str]:
    target = coverage_shard or (coverage_dir / ".coverage")
    shards = _coverage_shard_files(coverage_dir, exclude=target)
    if not shards:
        return False, f"No coverage shards produced in {coverage_dir}"
    cmds: list[list[str]] = [[python_exe, "-m", "coverage", "combine", "--keep", f"--data-file={target}", *shards]]
    if coverage_shard is None:
        out_path = json_out or (coverage_dir / "coverage.json")
        cmds.append([python_exe, "-m", "coverage", "json", f"--data-file={target}", "-o", str(out_path)])
    ok, msg = _run_cov_cmds(python_exe, root, env, cmds)
    return ok, (str(target if coverage_shard is not None else (json_out or (coverage_dir / "coverage.json"))) if ok else msg)


def _format_progress(res: ModuleResult) -> str:
    tag = "ok" if res.returncode == 0 else f"FAIL (exit {res.returncode})"
    return f"[{res.duration_s:6.2f}s] {res.module} ({res.tests_ran} tests) ... {tag}"


def _report(res: ModuleResult, verbose: bool) -> None:
    """Print a finished batch at once: a run cancelled later still shows why this one failed."""
    if verbose:
        print(_format_progress(res), flush=True)
    if res.returncode != 0:
        header = f"\n=== FAIL: {res.module} (exit {res.returncode}, {res.duration_s:.2f}s) ==="
        print(f"{header}\n{res.output.rstrip()}", file=sys.stderr, flush=True)


def _worker_batches(targets: list[str]) -> list[list[str]]:
    """Share startup only among selected fork guard methods, after filtering and shard assignment.

    Keep each batch at its first (heaviest) method's position. These cases own fresh homes and Git
    histories per method. Other classes and modules keep their own processes.
    """
    batches: list[list[str]] = []
    guard: list[str] = []
    for target in targets:
        if target.rpartition(".")[0] != "tests.test_fork_publish.TestForkPublishGuard":
            batches.append([target])
            continue
        if not guard or len(guard) == 4:
            guard = []
            batches.append(guard)
        guard.append(target)
    return batches


def _run_one(
    python_exe: str,
    root: Path,
    batch: list[str],
    env: dict[str, str],
    coverage_dir: Optional[Path],
    failfast: bool,
    stop_event: threading.Event,
    tmp_root: Optional[Path] = None,
    record: bool = False,
    deadline: Optional[float] = None,
    abort: Optional[threading.Event] = None,
) -> Optional[ModuleResult]:
    if failfast and stop_event.is_set():
        return None
    if tmp_root is not None:
        # A private TMPDIR per worker: tests asserting "no leaked <prefix>-* dirs in gettempdir()" must
        # not observe the temp dirs of targets running concurrently in other workers.
        env = {**env, "TMPDIR": tempfile.mkdtemp(prefix="t-", dir=tmp_root)}
    recorder = Path(env["TMPDIR"]).with_suffix(".py") if record else None
    res = run_module(python_exe, root, batch[0], env, coverage_dir, recorder, companions=tuple(batch[1:]),
                     limit_s=batch_limit(time.monotonic(), deadline), abort=abort)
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
    tmp_root: Optional[Path] = None,
    record: bool = False,
    deadline: Optional[float] = None,
) -> list[ModuleResult]:
    stop_event, abort = threading.Event(), threading.Event()
    results: list[ModuleResult] = []
    batches = _worker_batches(modules)
    with ThreadPoolExecutor(max_workers=min(workers, len(batches))) as pool:
        futures = [
            pool.submit(_run_one, python_exe, root, batch, env, coverage_dir, failfast, stop_event, tmp_root, record,
                        deadline, abort)
            for batch in batches
        ]
        try:
            for fut in as_completed(futures):
                res = fut.result()
                if res is not None:
                    results.append(res)
                    _report(res, verbose)
        except (KeyboardInterrupt, SystemExit):
            # The workers' own sessions do not get the terminal's signals, so stop them here.
            abort.set()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
    return results


def _export_coverage_if_needed(
    python_exe: str,
    root: Path,
    coverage_dir: Optional[Path],
    env: dict[str, str],
    results: list[ModuleResult],
    *,
    coverage_shard: Optional[Path] = None,
) -> bool:
    if coverage_dir is None or any(r.returncode != 0 for r in results):
        return True
    cov_ok, cov_msg = _finalize_coverage(python_exe, root, coverage_dir, env, coverage_shard=coverage_shard)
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
    coverage_shard: Optional[Path] = None,
    failfast: bool = False,
    verbose: bool = False,
    record: bool = False,
    deadline: Optional[float] = None,
) -> tuple[int, list[ModuleResult], float]:
    """Run ``modules`` in parallel and return ``(exit_code, results, wall_seconds)``."""
    if not modules:
        return 2, [], 0.0
    if workers < 1:
        raise ValueError("workers must be >= 1")
    if coverage_dir is not None:
        coverage_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="factonio-test-tmp-", ignore_cleanup_errors=True) as tmp_root:
        env = _build_env(root)
        results = _run_pool(
            python_exe, root, modules, env,
            workers=workers, coverage_dir=coverage_dir, failfast=failfast, verbose=verbose, tmp_root=Path(tmp_root),
            record=record, deadline=deadline,
        )
        cov_ok = _export_coverage_if_needed(
            python_exe, root, coverage_dir, env, results, coverage_shard=coverage_shard,
        )
    wall = round(time.monotonic() - started, 3)
    ok = cov_ok and all(r.returncode == 0 for r in results)
    return (0 if ok else 1), results, wall


def _print_summary(results: list[ModuleResult], wall_s: float, exit_code: int) -> None:
    failed = sorted((r for r in results if r.returncode != 0), key=lambda r: r.module)
    for res in failed:
        print(f"FAIL: {res.module} (exit {res.returncode}, {res.duration_s:.2f}s), output above", file=sys.stderr)
    total_tests = sum(r.tests_ran for r in results)
    top_slow = sorted(results, key=lambda r: -r.duration_s)[:5]
    slow_str = ", ".join(f"{r.module.removeprefix('tests.')}={r.duration_s:.1f}s" for r in top_slow)
    print(f"\nRan {total_tests} tests across {len(results)} batches in {wall_s:.3f}s (slowest: {slow_str})")
    print("OK" if exit_code == 0 else f"FAILED ({len(failed)} module(s) failed)")


def _write_timings(path: Path, targets: list[str], results: list[ModuleResult], omitted: list[str]) -> None:
    """Advisory, so never fatal. A target without a case record (crash, ``--failfast``) leaves no file at all."""
    try:
        path.unlink(missing_ok=True)
        cases = [json.loads(r.cases) for r in results]
        if sorted(r.module for r in results) != sorted(" ".join(batch) for batch in _worker_batches(targets)):
            raise ValueError("not every target ran")
        path.write_text(json.dumps({
            "seconds": {r.module: r.duration_s for r in results}, "omitted": sorted(omitted),
            **{key: sorted({case for c in cases for case in c[key]}) for key in ("ran", "skipped")},
        }), encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"Timings not written: {exc}", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run Factonio unittest modules in parallel.")
    parser.add_argument("modules", nargs="*", help="Dotted unittest targets (default: everyday discovery).")
    parser.add_argument("--full", action="store_true", help="Include load and subprocess journey probes.")
    parser.add_argument("-j", "--workers", type=int, default=default_workers(), help="Parallel worker count.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent, help="Repository root.")
    parser.add_argument("--affected-base", metavar="REF", help="Skip disjoint browser/backend probes since the merge "
                        "base with REF (everyday discovery only; unknown changes run all everyday tests).")
    parser.add_argument("--shard", type=str, default=None, help="Run 1-based shard I/N (e.g. 1/4).")
    parser.add_argument("--coverage-dir", type=Path, default=None, help="Directory for parallel coverage + coverage.json.")
    parser.add_argument("--coverage-shard", type=Path, default=None, help="Write combined shard .coverage here (skip JSON).")
    parser.add_argument("--combine-coverage-dir", type=Path, default=None, help="Combine shard files in DIR to JSON and exit.")
    parser.add_argument("--coverage-json", type=Path, default=None, help="Output JSON path for --combine-coverage-dir.")
    parser.add_argument("--timings", type=Path, metavar="FILE", help="Write target seconds and case IDs as JSON.")
    parser.add_argument("--failfast", action="store_true", help="Stop starting new modules after the first failure.")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print each module as it finishes.")
    return parser


def _changed_paths(root: Path, base: str) -> list[str]:
    """Include local changes and untracked files. Missing history must never narrow a run."""
    if not base or base.startswith("-"):
        return []
    paths: list[str] = []
    for cmd in (["diff", "--name-only", "--no-renames", "-z", "--merge-base", base, "--"],
                ["ls-files", "--others", "--exclude-standard", "-z"]):
        try:
            out = subprocess.run(["git", *cmd], cwd=root, capture_output=True, check=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return []
        paths.extend(os.fsdecode(path) for path in out.stdout.split(b"\0") if path)
    return paths


_BROWSER_TESTS = frozenset({
    "tests.test_cli_and_tools.TestRailHeaderLayoutInChromium",
    "tests.test_cli_and_tools.TestKeyboardFocusInChromium",
    "tests.test_cli_and_tools.TestRailOneColumnGeometryInChromium",
    "tests.test_cli_and_tools.TestRailClocksAndGateEvidenceInChromium",
    "tests.test_desktop_plugin.TestCaptureStaticTargets.test_intervention_scenes_render_their_cards_with_an_empty_qa_overflow_in_chromium",
})
_BACKEND_TESTS = frozenset({"tests.test_v2_unit_rail.TestRailBackendProbe"})


def _unaffected(paths: list[str]) -> frozenset[str]:
    # Chromium uses fixture responses, not the Python domain. The backend probe never loads the bundle.
    skip = _BROWSER_TESTS | _BACKEND_TESTS
    for path in paths:
        if ".." in path.split("/"):
            return frozenset()
        if path == "README.md" or (path.startswith("docs/") and path.endswith(".md")):
            continue
        if path.startswith("src/factonio/") and path.endswith(".py"):
            skip -= _BACKEND_TESTS
        elif path == "desktop/plugin.js" or path.startswith("src/desktop/"):
            skip -= _BROWSER_TESTS
        else:
            return frozenset()
    return skip if paths else frozenset()


def _affected_targets(root: Path, targets: list[str], base: str, omitted: Optional[list[str]] = None) -> list[str]:
    skip = _unaffected(_changed_paths(root, base))
    if not skip:
        return targets
    split = frozenset(".".join(t.split(".")[:2]) for t in skip)
    expanded, _ = expand_targets(root, targets, split=split)
    if omitted is not None:
        omitted.extend(t for t in expanded if t in skip)
    return [t for t in expanded if t not in skip]


def _resolve_target_modules(args: argparse.Namespace, omitted: Optional[list[str]] = None) -> list[str]:
    shard = parse_shard(args.shard) if args.shard is not None else None
    modules = discover_modules(args.root, args.modules or None)
    targets, counts = expand_targets(args.root, modules, strict=shard is not None)
    seconds = estimate_seconds(targets, _module_sizes(args.root, modules), counts, load_durations(DURATIONS_FILE))
    everyday = not args.modules and not args.full
    if everyday:
        targets = [target for target in targets if target not in _FULL_ONLY]
    ordered = order_targets(targets, seconds)
    selected = shard_modules(ordered, *shard, seconds) if shard is not None else ordered
    # Filter *after* sharding so a missing base or failed optional split never moves tests between shards.
    if everyday and args.affected_base:
        return _affected_targets(args.root, selected, args.affected_base, omitted)
    return selected


def _job_setup_seconds() -> float:
    """Seconds since this CI job's first action started, or 0 when unknown.

    The Actions runner creates the event file's directory then. Later steps rewrite the file in place, which leaves
    the directory's modification time alone.
    """
    try:
        return time.time() - Path(os.environ["GITHUB_EVENT_PATH"]).parent.stat().st_mtime
    except (KeyError, OSError):
        return 0.0


def _discard_old_results(args: argparse.Namespace) -> None:
    """A run that never gets to write its timings or coverage must not leave those of an earlier run."""
    coverage = args.coverage_shard or (args.coverage_dir / "coverage.json" if args.coverage_dir else None)
    for path in (args.timings, coverage):
        with contextlib.suppress(OSError):
            if path is not None:
                path.unlink(missing_ok=True)


def main(argv: Optional[list[str]] = None) -> int:
    started = time.monotonic()
    args = build_parser().parse_args(argv)
    if args.combine_coverage_dir is not None:
        env = dict(os.environ)
        ok, msg = _finalize_coverage(sys.executable, args.root, args.combine_coverage_dir, env, json_out=args.coverage_json)
        if not ok:
            print(f"Coverage combine failed: {msg}", file=sys.stderr)
            return 1
        print(f"Combined coverage written to {msg}")
        return 0
    if args.workers < 1:
        print("--workers must be >= 1", file=sys.stderr)
        return 2
    deadline = None
    if args.shard is not None:
        deadline = shard_deadline(started, _job_setup_seconds(), full=args.full)
        print(f"Batches of this shard stop within {deadline - started:.0f}s", flush=True)
    _discard_old_results(args)
    omitted: list[str] = []
    try:
        modules = _resolve_target_modules(args, omitted)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not modules:
        print(f"No test modules found under {args.root / 'tests'}", file=sys.stderr)
        return 2
    if args.workers > 1 and len(modules) > 1:
        warm_npx_cache(args.root, dict(os.environ), deadline)
    code, results, wall = run_suite(
        args.root,
        modules,
        workers=args.workers,
        coverage_dir=args.coverage_dir,
        coverage_shard=args.coverage_shard,
        failfast=args.failfast,
        verbose=args.verbose,
        record=args.timings is not None,
        deadline=deadline,
    )
    if args.timings is not None:
        _write_timings(args.timings, modules, results, omitted)
    _print_summary(results, wall, code)
    return code


if __name__ == "__main__":
    # Exit through _run_pool, which stops the workers.
    for sig in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(sig) is signal.SIG_DFL:  # `nohup` ignores SIGHUP
            signal.signal(sig, lambda signum, _frame: sys.exit(128 + signum))
    raise SystemExit(main())
