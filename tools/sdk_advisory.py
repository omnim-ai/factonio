#!/usr/bin/env python3
"""Advisory report on Factonio's readiness for the Hermes Python SDK, against one reviewed Hermes revision.

Runs, on the committed package (``git archive HEAD``) with disposable storage: Hermes's ordinary plugin validation, the
same with ``--require-sdk``, and the offline ``tests.sdk_status`` suite. Each result is reported on its own:

- ``pass``: a complete, consistent, clean result;
- ``known``: SDK findings that are all in the reviewed baseline, so still noncompliant;
- ``new``: at least one SDK finding, or one more occurrence of a known one, that is not in it;
- ``fail``: an ordinary check or a test failed;
- ``no_evidence``: the check was unavailable, broke, or gave an incomplete or inconsistent result.

``sdk_advisory_baseline.json`` holds the reviewed findings without line numbers, with their counts. It is edited by hand
after review; this tool never writes it.

Usage, with the interpreter of a clean Git checkout ``H`` of Hermes at the baseline's ``hermes_revision``:
``"$H/.venv/bin/python" -B tools/sdk_advisory.py --hermes "$H" --out NEW_DIR``. Exit 0 means only ``pass`` or ``known``
results, 1 anything else. ``NEW_DIR`` receives ``report.md``, ``report.json`` and the raw output of every command.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import bench_discovery

BASELINE = Path(__file__).with_name("sdk_advisory_baseline.json")
SDK_CHECK = "Python SDK"
UNINSPECTED = "cannot inspect Python SDK declaration"  # Hermes reports its own failure to read the source as a finding
TEST_FILTERS = ("session", "selector", "malformed", "worker", "advisory")
TIMEOUT_S = 600.0
PROBE = ("import json, hermes_cli, hermes_sdk; print(json.dumps({'sdk_version': hermes_sdk.API_VERSION, "
         "'origins': [hermes_cli.__file__, hermes_sdk.__file__]}))")
VERDICTS = {  # worst first
    "no_evidence": "NO RESULT (evidence is missing, broken or inconsistent)",
    "fail": "FAILED (an ordinary check or a test failed)",
    "new": "NOT COMPLIANT (new findings)",
    "known": "NOT COMPLIANT (known findings only)",
    "pass": "COMPLIANT",
}


class EvidenceError(Exception):
    """A check gave no result that can be classified."""


@dataclass(frozen=True)
class Run:
    exit: Optional[int]  # None: stopped at the time limit
    stdout: str
    stderr: str


@dataclass(frozen=True)
class Section:
    state: str
    detail: str
    failures: tuple[str, ...] = ()
    new: tuple[str, ...] = ()
    known: tuple[str, ...] = ()
    gone: tuple[str, ...] = ()


# --- decisions (pure) ------------------------------------------------------------------------------------------------


def _well_formed(row: Any) -> bool:
    return (isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("ok"), bool)
            and isinstance(row.get("detail"), str))


def checks_of(run: Run) -> list[dict[str, Any]]:
    """The checks of one validator run whose payload is complete and agrees with itself and the exit code."""
    try:
        payload = json.loads(run.stdout)
    except ValueError as exc:
        raise EvidenceError(f"no JSON result (exit {run.exit})") from exc
    rows = payload.get("checks") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows or not all(map(_well_formed, rows)):
        raise EvidenceError(f"the JSON result has no complete list of checks (exit {run.exit})")
    passed = all(row["ok"] for row in rows)
    if payload.get("ok") is not passed or run.exit != int(not passed):
        raise EvidenceError(f"inconsistent result: exit {run.exit}, ok {payload.get('ok')!r}, "
                            f"{sum(not row['ok'] for row in rows)} failed checks")
    return rows


def ordinary_checks(rows: list[dict[str, Any]], reviewed: list[str]) -> list[tuple[str, bool]]:
    """``(name, ok)`` of every check that is not an SDK finding; none the reviewed host runs may be missing."""
    found = [(row["name"], row["ok"]) for row in rows if row["name"] != SDK_CHECK]
    if missing := Counter(reviewed) - Counter(name for name, _ in found):
        raise EvidenceError(f"checks did not run: {', '.join(sorted(missing.elements()))}")
    return found


def ordinary_section(run: Run, baseline: dict[str, Any]) -> Section:
    rows = checks_of(run)
    ordinary_checks(rows, baseline["checks"])
    failures = tuple(f"{row['name']}: {row['detail']}" for row in rows if not row["ok"])
    if failures:
        return Section("fail", f"{len(failures)} of {len(rows)} checks failed", failures=failures)
    return Section("pass", f"{len(rows)} checks passed")


def identity(detail: str, package: str) -> str:
    """A finding without its line number and the disposable package path."""
    return re.sub(r"(\.py):\d+\b", r"\1", detail).replace(package, "<package>")


def _inspected(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The SDK rows of a run that inspected the whole package."""
    found = [row for row in rows if row["name"] == SDK_CHECK]
    if not found:
        raise EvidenceError("no Python SDK result")
    if any(row["detail"].startswith(UNINSPECTED) for row in found):
        raise EvidenceError("Hermes could not inspect the package")
    if ("capability probe", False) in [(row["name"], row["ok"]) for row in rows]:
        raise EvidenceError("the capability probe did not finish, so the declaration was not checked")
    if len({row["ok"] for row in found}) > 1:
        raise EvidenceError("inconsistent result: the Python SDK check both passed and failed")
    return found


def compare(found: Counter[str], reviewed: Counter[str]) -> Section:
    """Findings against the reviewed ones by identity and count: one that went away never offsets a new one."""
    known, new, gone = (tuple(sorted(c.elements())) for c in (found & reviewed, found - reviewed, reviewed - found))
    return Section("new" if new else "known",
                   f"{found.total()} findings: {len(new)} new, {len(known)} known; {len(gone)} known no longer reported",
                   new=new, known=known, gone=gone)


def sdk_section(run: Run, ordinary: Run, baseline: dict[str, Any], package: str) -> Section:
    rows = checks_of(run)
    if ordinary_checks(rows, baseline["checks"]) != ordinary_checks(checks_of(ordinary), baseline["checks"]):
        raise EvidenceError("inconsistent result: the ordinary checks differ between the two validations")
    found = _inspected(rows)
    if found[0]["ok"]:
        return Section("pass", "no findings")
    return compare(Counter(identity(row["detail"], package) for row in found), Counter(baseline["sdk_findings"]))


def suite_section(run: Run) -> Section:
    """The offline tests: a pass needs a clean finish with nothing skipped and a test behind every public filter."""
    ran = re.search(r"^Ran (\d+) tests? in ", run.stderr, re.MULTILINE)
    last = (run.stderr.strip().splitlines() or [""])[-1]
    if ran and run.exit == 1 and last.startswith("FAILED ("):
        return Section("fail", f"{ran[1]} tests: {last}",
                       failures=tuple(re.findall(r"^((?:FAIL|ERROR): .+)$", run.stderr, re.MULTILINE)))
    if not ran or run.exit != 0 or last != "OK":
        raise EvidenceError(f"no clean finish (exit {run.exit}, last line {last[:120]!r})")
    names = re.findall(r"^\w+ \(([\w.]+)\)", run.stderr, re.MULTILINE)
    if empty := [word for word in TEST_FILTERS if not any(word in name for name in names)]:
        raise EvidenceError(f"no test ran for: {', '.join(empty)}")
    return Section("pass", f"{ran[1]} tests passed")


def revisions_section(candidate: dict[str, Any], host: dict[str, Any], baseline: dict[str, Any]) -> Section:
    problems = [f"{name}: {side['problem']}" for name, side in (("candidate", candidate), ("Hermes", host))
                if side["problem"]]
    if host["revision"] != baseline["hermes_revision"]:
        problems.append(f"the baseline was reviewed on Hermes {baseline['hermes_revision']}")
    detail = f"Factonio {candidate['revision']}, Hermes {host['revision']}, SDK {host.get('sdk_version')}"
    return Section("no_evidence" if problems else "pass", detail, failures=tuple(problems))


def section(decide: Callable[..., Section], *args: Any) -> Section:
    try:
        return decide(*args)
    except EvidenceError as exc:
        return Section("no_evidence", str(exc))


def verdict(sections: dict[str, Section]) -> str:
    states = {s.state for s in sections.values()}
    return next(state for state in VERDICTS if state in states)


def render(report: dict[str, Any]) -> str:
    lines = [f"# Hermes SDK readiness: {VERDICTS[report['verdict']]}", "",
             "Advisory. Factonio loads through native `register(ctx)`; nothing here changes that.", "",
             "| Check | Result | Detail | Exit |", "|---|---|---|---|"]
    lines += [f"| {name} | {s['state']} | {s['detail']} | {report['exits'].get(name, '')} |"
              for name, s in report["sections"].items()]
    for name, s in report["sections"].items():
        for title, key in (("failures", "failures"), ("new findings", "new"), ("known findings", "known"),
                           ("known findings no longer reported (review the baseline)", "gone")):
            if s[key]:
                lines += ["", f"## {name}: {title} ({len(s[key])})", ""]
                lines += [f"- `{item}`" + (f" x{n}" if n > 1 else "") for item, n in Counter(s[key]).items()]
    return "\n".join(lines) + "\n"


# --- commands --------------------------------------------------------------------------------------------------------


def execute(command: list[str], cwd: Path, env: dict[str, str]) -> Run:
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, errors="replace",
                              timeout=TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return Run(None, "", f"stopped after {TIMEOUT_S:.0f} s")
    return Run(done.returncode, done.stdout, done.stderr)


def checkout(root: Path) -> dict[str, Any]:
    """The commit of a Git checkout rooted exactly at ``root``, and why it does not identify the code there."""
    def git(*args: str) -> str:
        return execute(["git", "-C", str(root), *args], Path.cwd(), dict(os.environ)).stdout.strip()

    if git("rev-parse", "--show-toplevel") != str(root):
        return {"revision": None, "problem": "not the root of a Git checkout"}
    dirty = git("status", "--porcelain", "--untracked-files=no")
    return {"revision": git("rev-parse", "HEAD"), "problem": "tracked files have uncommitted changes" if dirty else ""}


def inspect_host(root: Path, cwd: Path, env: dict[str, str]) -> dict[str, Any]:
    """`checkout` plus the SDK the interpreter really imports; its code must come from ``root``."""
    host = checkout(root)
    probe = execute([sys.executable, "-B", "-c", PROBE], cwd, env)
    if probe.exit != 0:
        return {**host, "problem": f"hermes_sdk is unavailable: {(probe.stderr.splitlines() or ['no output'])[-1]}"}
    facts = json.loads(probe.stdout)
    if not all(Path(origin).resolve().is_relative_to(root) for origin in facts["origins"]):
        return {**host, **facts, "problem": f"other code was imported: {', '.join(facts['origins'])}"}
    return {**host, **facts}


def isolated_env(scratch: Path, paths: list[Path]) -> dict[str, str]:
    """This environment, worker identity included, with every store in ``scratch``."""
    home, tmp, workspaces = scratch / "home", scratch / "tmp", scratch / "workspaces"
    for directory in (home / ".hermes", tmp, workspaces):
        directory.mkdir(parents=True, exist_ok=True)
    return {**os.environ, "HOME": str(home), "HERMES_HOME": str(home / ".hermes"), "TMPDIR": str(tmp),
            "XDG_CACHE_HOME": str(home / ".cache"), "HERMES_KANBAN_DB": str(home / ".hermes" / "kanban.db"),
            "HERMES_KANBAN_WORKSPACES_ROOT": str(workspaces), "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": os.pathsep.join(map(str, paths))}


def gather(hermes: Path, scratch: Path) -> tuple[dict[str, Any], dict[str, Run]]:
    package = scratch / "factonio"
    bench_discovery.export_revision("HEAD", package)
    env = isolated_env(scratch, [hermes])
    validate = [sys.executable, "-B", "-m", "hermes_cli.main", "plugins", "validate", str(package), "--json"]
    runs = {"ordinary validation": execute(validate, scratch, env),
            "SDK validation": execute([*validate, "--require-sdk"], scratch, env),
            "offline tests": execute([sys.executable, "-B", "-m", "unittest", "-v", "tests.sdk_status"], package,
                                     isolated_env(scratch, [package / "src", hermes]))}
    facts = {"candidate": checkout(bench_discovery.ROOT), "hermes": inspect_host(hermes, scratch, env),
             "package": str(package)}
    return facts, runs


def assess(facts: dict[str, Any], runs: dict[str, Run], baseline: dict[str, Any]) -> dict[str, Any]:
    ordinary, strict, suite = runs.values()
    sections = {"revisions": revisions_section(facts["candidate"], facts["hermes"], baseline),
                "ordinary validation": section(ordinary_section, ordinary, baseline),
                "SDK validation": section(sdk_section, strict, ordinary, baseline, facts["package"]),
                "offline tests": section(suite_section, suite)}
    return {"verdict": verdict(sections), **facts, "exits": {name: run.exit for name, run in runs.items()},
            "sections": {name: asdict(s) for name, s in sections.items()}}


def write(out: Path, report: dict[str, Any], runs: dict[str, Run]) -> None:
    for name, run in runs.items():
        stem = name.replace(" ", "-").lower()
        (out / f"{stem}.stdout").write_text(run.stdout, encoding="utf-8")
        (out / f"{stem}.stderr").write_text(run.stderr, encoding="utf-8")
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (out / "report.md").write_text(render(report), encoding="utf-8")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--hermes", type=Path, required=True, help="clean Git checkout of the reviewed Hermes revision")
    parser.add_argument("--out", type=Path, required=True, help="new directory for the report and the raw output")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True)  # never an existing one: earlier evidence must not pass for this run's
    scratch = bench_discovery.disposable_root()
    try:
        facts, runs = gather(args.hermes.resolve(), scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    report = assess(facts, runs, json.loads(BASELINE.read_text(encoding="utf-8")))
    write(args.out, report, runs)
    print(render(report), end="")
    return int(report["verdict"] not in ("pass", "known"))


if __name__ == "__main__":
    sys.exit(main())
