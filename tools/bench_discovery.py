#!/usr/bin/env python3
"""Opt-in paired comparison of cold Factonio plugin discovery and its first CLI command (not a gate, not run in CI).

    python3 -B tools/bench_discovery.py --base <sha> --head <sha> --load normal,quota7 --samples 5 --out report.json

Run it with the Hermes development environment's interpreter and ``PYTHONPATH``. Each attempt installs a revision (from
``git archive``) into a new disposable home without bytecode and starts one fresh process:

- ``discovery``: real Hermes discovery under the host's default load deadline, its registrations, then first use;
- ``cli``: ``python3 -B -m hermes_cli.main factonio list --json``, unmodified, as that home's first command;
- ``cli-phases``: the same command with registration, parser and dispatch timed (never deadline evidence).

Every process tree runs in its own ``systemd-run --user --scope``. ``quota7`` limits that scope to 7 % of one CPU from
launch to exit and counts only when the kernel reports the quota and throttling. Every attempt is kept, failures
included. A completed report is not a pass: read each ``outcome`` and the ``summary``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterator, Optional

ROOT = Path(__file__).resolve().parent.parent
CHILD = Path(__file__).with_name("bench_discovery_child.py")
VERSION = 1
DEADLINE_S = 10.0
CASES = ("discovery", "cli", "cli-phases")
LOADS: dict[str, tuple[str, ...]] = {"normal": (), "quota7": ("-p", "CPUQuota=7%", "-p", "CPUQuotaPeriodSec=100ms")}
QUOTA7 = "7000 100000"
ATTEMPT_CAP_S = 600.0  # bounds a hung process; a capped attempt is censored, never a latency
# Shell builtins only, so the scope's CPU time is the measured process tree's.
LAUNCH = """d=$1; shift
IFS=: read -r _ _ p < /proc/self/cgroup; g=/sys/fs/cgroup$p
IFS= read -r q < "$g/cpu.max"; echo "$q" > "$d/cpu.max"
"$@"; rc=$?
while IFS= read -r l; do echo "$l"; done < "$g/cpu.stat" > "$d/cpu.stat"
exit $rc"""
REPOS: dict[str, dict[str, Any]] = {
    f"acme-{name}": {"slug": f"acme-{name}", "repo": f"acme/{name}", "path": f"/nonexistent/acme-{name}",
                     "project_slug": f"acme-{name}", "default_branch": "main", "merge_policy": "ask",
                     "required_checks": ["ci"], **extra}
    for name, extra in {"api": {"merge_method": "squash"}, "web": {"gate_verify_on_ci": "always"}}.items()
}


class SetupError(RuntimeError):
    """The comparison cannot run as asked."""


# --- setup ----------------------------------------------------------------------------------------------------------


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout.strip()


def resolve_sha(ref: str) -> str:
    try:
        return git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    except subprocess.CalledProcessError as exc:
        raise SetupError(f"not a commit: {ref!r}") from exc


def disposable_root() -> Path:
    """A new directory outside every Hermes root and profile path."""
    for base in (Path(tempfile.gettempdir()), Path(os.environ.get("HOME", "/tmp")) / ".cache", Path("/tmp")):
        real = base.resolve()
        if real.is_dir() and not {".hermes", "profiles"} & set(real.parts):
            return Path(tempfile.mkdtemp(prefix="fd-", dir=real))
    raise SetupError("no temporary directory outside a Hermes home; set TMPDIR")


def export_revision(sha: str, dest: Path) -> None:
    archive = dest.with_suffix(".tar")
    git("archive", "--format=tar", "-o", str(archive), sha)
    with tarfile.open(archive) as tar:
        tar.extractall(dest, filter="data")
    archive.unlink()


def install(revision: Path, home: Path) -> dict[str, str]:
    """A cold installation of ``revision`` in the new ``home``, and the complete environment of its process."""
    hermes = home / ".hermes"
    data = hermes / "plugin-data" / "factonio"
    data.mkdir(parents=True)
    (home / "tmp").mkdir()
    shutil.copytree(revision, hermes / "plugins" / "factonio")
    (hermes / "config.yaml").write_text(
        "plugins:\n  enabled: [factonio]\nsecurity:\n  allow_lazy_installs: false\n", encoding="utf-8")
    (data / "repos.json").write_text(json.dumps(REPOS, sort_keys=True), encoding="utf-8")
    if next(hermes.rglob("*.pyc"), None) is not None:
        raise SetupError("the installed revision carries bytecode")
    return {"PATH": os.environ.get("PATH", os.defpath), "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
            "HOME": str(home), "HERMES_HOME": str(hermes), "HERMES_KANBAN_DB": str(hermes / "kanban.db"),
            "XDG_CACHE_HOME": str(home / "cache"), "TMPDIR": str(home / "tmp"), "LANG": "C.UTF-8",
            "HERMES_DISABLE_LAZY_INSTALLS": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def command(case: str, record: Path) -> list[str]:
    if case == "cli":
        return [sys.executable, "-B", "-m", "hermes_cli.main", "factonio", "list", "--json"]
    return [sys.executable, "-B", str(CHILD), case, str(record)]


# --- one attempt ----------------------------------------------------------------------------------------------------


def complete_json(raw: bytes) -> Any:
    """The parsed document, or ``None`` until it is complete."""
    if not raw.rstrip().endswith(b"}"):
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def run_process(argv: list[str], cwd: Path, stderr: Path, cap_s: float) -> dict[str, Any]:
    """Run ``argv`` in its own group: exit code, stdout and the wall time to complete JSON and to exit."""
    started = time.perf_counter()
    with stderr.open("wb") as err, subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                    stderr=err, start_new_session=True) as proc:
        assert proc.stdout is not None
        capped = threading.Event()

        def kill() -> None:
            capped.set()
            os.killpg(proc.pid, signal.SIGKILL)

        timer = threading.Timer(cap_s, kill)
        timer.daemon = True
        timer.start()
        raw, usable = b"", None
        while chunk := os.read(proc.stdout.fileno(), 65536):
            raw += chunk
            if usable is None and complete_json(raw) is not None:
                usable = time.perf_counter() - started
        code = proc.wait()
        timer.cancel()
    return {"exit_code": code, "stdout": raw, "usable_s": usable, "wall_s": time.perf_counter() - started,
            "censored": capped.is_set()}


def scope_facts(meta: Path) -> dict[str, Any]:
    """The scope's effective quota and CPU accounting as the kernel reported them."""
    try:
        quota = (meta / "cpu.max").read_text(encoding="utf-8").strip()
        stat = dict(line.split() for line in (meta / "cpu.stat").read_text(encoding="utf-8").splitlines())
    except OSError:
        return {"quota": None, "cpu_s": None, "throttled": None, "throttled_s": None}
    return {"quota": quota, "cpu_s": int(stat["usage_usec"]) / 1e6, "throttled": int(stat.get("nr_throttled", 0)),
            "throttled_s": int(stat.get("throttled_usec", 0)) / 1e6}


def load_verified(load: str, facts: dict[str, Any]) -> bool:
    if facts["quota"] is None:
        return False
    if load == "quota7":
        return facts["quota"] == QUOTA7 and facts["throttled"] > 0
    return facts["quota"].startswith("max ")


def read_record(path: Path) -> Optional[dict[str, Any]]:
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def measure(case: str, load: str, revision: Path, root: Path, cap_s: float = ATTEMPT_CAP_S) -> dict[str, Any]:
    """One fresh installation and process: raw timings, the scope's facts, the parsed result and its outcome."""
    home = Path(tempfile.mkdtemp(prefix="h-", dir=root))
    try:
        env, meta = install(revision, home), home / "meta"
        meta.mkdir()
        before = os.getloadavg()
        argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect", *LOADS[load], "sh", "-c", LAUNCH, "sh",
                str(meta), "env", "-i", *(f"{k}={v}" for k, v in env.items()), *command(case, meta / "record.json")]
        run = run_process(argv, home, meta / "stderr", cap_s)
        raw = run.pop("stdout")
        facts = scope_facts(meta)
        attempt = {"case": case, "load": load, **run, **facts, "load_verified": load_verified(load, facts),
                   "loadavg": [before, os.getloadavg()], "stdout_sha256": hashlib.sha256(raw).hexdigest(),
                   "output": complete_json(raw), "record": read_record(meta / "record.json"),
                   "stderr_tail": (meta / "stderr").read_text(encoding="utf-8", errors="replace")[-2000:],
                   "bytecode": sum(1 for _ in (home / ".hermes" / "plugins").rglob("*.pyc"))}
        return grade(attempt, home)
    finally:
        shutil.rmtree(home, ignore_errors=True)


# --- grading --------------------------------------------------------------------------------------------------------


def discovery_problems(record: Optional[dict[str, Any]], home: Path) -> list[str]:
    if record is None:
        return ["no record"]
    if not record.get("enabled"):
        return [f"not loaded: {record.get('error')}"]
    names, use = record["inventory"], record.get("first_use") or {}
    checks = {
        "wrong code origin": str(record["origin"]).startswith(str(home)),
        "deadline overridden": record["deadline_s"] == DEADLINE_S,
        "failed loads": not record["failed_loads"],
        "no CLI registration": any(n.startswith("cli") and n.endswith(":factonio") for n in names),
        "late or lost registration": record["inventory_after_use"] == names and not record["loader_threads"],
        "ungated tool was blocked": use.get("ungated") == [],
        "owner tool was not refused": [v.get("action") for v in use.get("refusal") or []] == ["block"],
        "tool did not fail closed": (use.get("tool") or {}).get("ok") is False,
    }
    return [problem for problem, ok in checks.items() if not ok]


def cli_problems(attempt: dict[str, Any]) -> list[str]:
    if attempt["exit_code"] != 0:
        return [f"exit {attempt['exit_code']}"]
    repos = (attempt["output"] or {}).get("repos")
    if not isinstance(repos, dict) or set(repos) != set(REPOS):
        return ["wrong Repository list"]
    if (repos["acme-api"].get("effective_merge_method") != "squash"
            or repos["acme-web"].get("effective_gate_verify_on_ci") != "always"):
        return ["wrong effective settings"]
    return []


def grade(attempt: dict[str, Any], home: Path) -> dict[str, Any]:
    """Classify the attempt (``ok``, ``failed``, ``censored`` or ``unverified_load``) and its signed deadline margin."""
    problems = discovery_problems(attempt["record"], home) if attempt["case"] == "discovery" else cli_problems(attempt)
    if attempt["bytecode"]:
        problems.append("plugin bytecode was written")
    phases = (attempt["record"] or {}).get("phases") or []
    registration = next((row["wall_s"] for row in phases if row["phase"] == "registration"), None)
    if attempt["censored"]:
        outcome = "censored"
    elif not attempt["load_verified"]:
        outcome = "unverified_load"
    else:
        outcome = "failed" if problems else "ok"
    return {**attempt, "problems": problems, "outcome": outcome,
            "deadline_margin_s": None if registration is None else DEADLINE_S - registration}


# --- report ---------------------------------------------------------------------------------------------------------


def timings(attempt: dict[str, Any]) -> dict[str, float]:
    """The attempt's comparable numbers by metric name; ``use.*`` totals every first-use step."""
    out = {k: attempt[k] for k in ("wall_s", "cpu_s", "usable_s") if attempt.get(k) is not None}
    for row in (attempt["record"] or {}).get("phases") or []:
        for metric, value in (("wall_s", row["wall_s"]), ("cpu_s", row["cpu_s"]), ("modules", len(row["modules"]))):
            out[f"{row['phase']}.{metric}"] = value
            if row["phase"].startswith("use:"):
                out[f"use.{metric}"] = out.get(f"use.{metric}", 0) + value
    return out


def spread(values: list[float]) -> dict[str, float]:
    return {"median": statistics.median(values), "variance": statistics.pvariance(values), "best": min(values),
            "worst": max(values)}


def summarize_side(attempts: list[dict[str, Any]]) -> dict[str, Any]:
    good = [timings(a) for a in attempts if a["outcome"] == "ok"]
    return {"successes": len(good), "attempts": len(attempts), "outcomes": [a["outcome"] for a in attempts],
            "deadline_margins_s": [a["deadline_margin_s"] for a in attempts],
            "metrics": {m: spread([t[m] for t in good if m in t]) for m in sorted({m for t in good for m in t})}}


def matched(base: list[dict[str, Any]], head: list[dict[str, Any]]) -> dict[str, Any]:
    """Head minus base over the pairs where both sides succeeded, and what recovered or regressed."""
    by_sample = {a["sample"]: a for a in base}
    pairs = [(by_sample[a["sample"]], a) for a in head if a["sample"] in by_sample]
    good = [(timings(b), timings(h)) for b, h in pairs if b["outcome"] == h["outcome"] == "ok"]
    common = sorted({m for b, h in good for m in b if all(m in x and m in y for x, y in good)})
    return {"pairs": len(pairs), "matched_successes": len(good),
            "recovered": sum(b["outcome"] == "failed" and h["outcome"] == "ok" for b, h in pairs),
            "regressed": sum(b["outcome"] == "ok" and h["outcome"] != "ok" for b, h in pairs),
            "deltas": {m: spread([h[m] - b[m] for b, h in good]) for m in common}}


def results(attempts: list[dict[str, Any]]) -> set[str]:
    """The distinct registrations, first-use results and outputs of the successful attempts."""
    keys = ("inventory", "schemas", "first_use")
    return {json.dumps([a["output"], [(a["record"] or {}).get(k) for k in keys]], sort_keys=True)
            for a in attempts if a["outcome"] == "ok"}


def summarize(attempts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for case, load in dict.fromkeys((a["case"], a["load"]) for a in attempts):
        found = {side: [a for a in attempts if (a["case"], a["load"], a["side"]) == (case, load, side)]
                 for side in ("base", "head")}
        row = {"case": case, "load": load, **{side: summarize_side(rows) for side, rows in found.items() if rows}}
        if found["base"] and found["head"]:
            seen = [results(found["base"]), results(found["head"])]
            row.update(matched=matched(found["base"], found["head"]),
                       identical_results=len(seen[0] | seen[1]) == 1 if all(seen) else None)
        rows.append(row)
    return rows


def schedule(loads: list[str], samples: int, sides: list[str]) -> Iterator[tuple[str, str, int, str]]:
    """``(load, case, sample, side)``; the side that goes first alternates by sample."""
    for load in loads:
        for sample in range(samples):
            for case in CASES:
                for side in (sides if sample % 2 == 0 else sides[::-1]):
                    yield load, case, sample, side


def hermes_facts() -> dict[str, Any]:
    probe = ("import hermes_cli, json, pathlib; p = pathlib.Path(hermes_cli.__file__).parent; "
             "print(json.dumps({'version': getattr(hermes_cli, '__version__', None), "
             "'bytecode_cached': any(p.glob('__pycache__/*.pyc'))}))")
    done = subprocess.run([sys.executable, "-B", "-c", probe], capture_output=True, text=True, check=False)
    if done.returncode:
        raise SetupError("Hermes is not importable: use its interpreter and PYTHONPATH")
    return dict(json.loads(done.stdout))


def write_report(path: Path, report: dict[str, Any]) -> None:
    part = path.with_name(path.name + ".part")
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
        json.dump(report, out, indent=1)
    os.replace(part, path)


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive count")
    return value


def load_names(text: str) -> list[str]:
    names = text.split(",")
    if not set(names) <= set(LOADS) or len(set(names)) != len(names):
        raise argparse.ArgumentTypeError(f"choose from {','.join(LOADS)}")
    return names


def parse_args(argv: Optional[list[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Paired cold plugin discovery and first CLI command comparison.")
    parser.add_argument("--base", help="Base commit; omit for a head-only check.")
    parser.add_argument("--head", required=True, help="Candidate commit.")
    parser.add_argument("--load", type=load_names, default=list(LOADS), help="normal, quota7 or both (default).")
    parser.add_argument("--samples", type=positive, default=5)
    parser.add_argument("--out", type=Path, required=True, help="New private JSON report (never overwritten).")
    return parser.parse_args(argv)


def compare(args: argparse.Namespace, root: Path) -> None:
    shas = {side: resolve_sha(ref) for side, ref in (("base", args.base), ("head", args.head)) if ref}
    for side, sha in shas.items():
        export_revision(sha, root / side)
    report: dict[str, Any] = {
        "probe_version": VERSION,
        "probe_sha256": [hashlib.sha256(p.read_bytes()).hexdigest() for p in (Path(__file__), CHILD)],
        "revisions": shas, "host": platform.platform(), "cpus": os.cpu_count(), "interpreter": sys.version,
        "sqlite": sqlite3.sqlite_version, "hermes": hermes_facts(), "deadline_s": DEADLINE_S,
        "inputs": {"repositories": len(REPOS),
                   "sha256": hashlib.sha256(json.dumps(REPOS, sort_keys=True).encode()).hexdigest()},
        "warmup": [{"side": side, **measure("discovery", "normal", root / side, root)} for side in shas],
        "attempts": [], "summary": []}
    for load, case, sample, side in schedule(args.load, args.samples, list(shas)):
        attempt = {"side": side, "sample": sample, **measure(case, load, root / side, root)}
        report["attempts"].append(attempt)
        report["summary"] = summarize(report["attempts"])
        write_report(args.out, report)
        print(f"{load} {case} #{sample} {side}: {attempt['outcome']} wall {attempt['wall_s']:.2f}s "
              f"{'; '.join(attempt['problems'])}", flush=True)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    if args.out.exists():
        print(f"setup failed: {args.out} already exists", file=sys.stderr)
        return 2
    root = None
    try:
        root = disposable_root()
        compare(args, root)
    except (SetupError, OSError, subprocess.CalledProcessError) as exc:
        failure = args.out.with_name(args.out.name + ".setup-failure") if args.out.exists() else args.out
        write_report(failure, {"probe_version": VERSION, "setup_failure": f"{type(exc).__name__}: {exc}"})
        print(f"setup failed: {exc}", file=sys.stderr)
        return 2
    finally:
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)
    print(f"report: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
