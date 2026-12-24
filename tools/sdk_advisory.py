#!/usr/bin/env python3
"""Advisory report on Factonio's readiness for the Hermes Python SDK, against one reviewed Hermes revision.

Runs, on an export of the commit checked out at the start and with disposable storage: Hermes's ordinary plugin
validation, the same with ``--require-sdk``, and the offline suite ``tests/sdk_*.py``. The report names that commit
and uses its baseline, whatever is committed meanwhile. Hermes runs from its own checkout, so that one must be clean and
at the same commit before and after the runs (a change undone in between is not seen). Each result is reported on its
own:

- ``pass``: a complete, consistent, clean result;
- ``known``: SDK findings that are all in the reviewed baseline, so still noncompliant;
- ``new``: at least one SDK finding, or one more occurrence of a known one, that is not in it;
- ``fail``: an ordinary check or a test failed, even if that kept other checks from running;
- ``no_evidence``: the check was unavailable, broke, or gave an incomplete or inconsistent result.

The headline is the worst result: ``no_evidence`` if a revision is not identified, else a failure before missing
evidence.

When Hermes cannot read or parse a Python file it stops there, so its SDK findings are incomplete and are not compared.
The report then names each such file, reason and line that Hermes gives, checked against the exported commit. In those
names ``\\uXXXX`` stands for a character that Markdown could change or hide, such as the second of two spaces.

``sdk_advisory_baseline.json`` holds the reviewed findings without line numbers, with their counts. It is edited by hand
after review; this tool never writes it.

Usage, with the interpreter of a clean Git checkout ``H`` of Hermes at the baseline's ``hermes_revision``:
``"$H/.venv/bin/python" -B tools/sdk_advisory.py --hermes "$H" --out NEW_DIR``. Exit 0 means only ``pass`` or ``known``
results, 1 anything else. ``NEW_DIR`` receives ``report.md``, ``report.json`` and the raw output of every command.
"""

from __future__ import annotations

import argparse
import ast
import json
import keyword
import os
import re
import shutil
import subprocess
import sys
import warnings
from collections import Counter
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Optional

import bench_discovery

BASELINE = Path("tools", "sdk_advisory_baseline.json")  # in the examined commit
SDK_CHECK = "Python SDK"
UNINSPECTED = "cannot inspect Python SDK declaration"  # Hermes reports its own failure to read the source as a finding
NO_OUTCOME = ("capability probe timed out", "capability probe produced no result")  # failed checks that decided nothing
TEST_FILTERS = ("session", "selector", "malformed", "worker", "advisory", "pin_panel", "pin_arena", "inspection_fault",
                "inspection_safe", "coverage_evidence", "panel_read", "arena_read", "read_refusal", "read_worker",
                "manifest_drift", "schema_drift", "observer_identity", "observer_lineage", "observer_usage",
                "observer_failure", "reasoning_discovery")  # each needs a passing `test_<filter>...` case of its own
ADVISORY_TESTS = "tests.test_sdk_advisory."  # the "advisory" cases are named by their module
# `--buffer` keeps what a test prints out of the results.
SUITE = [sys.executable, "-B", "-m", "unittest", "discover", "-v", "--buffer", "-s", "tests", "-t", ".", "-p", "sdk_*.py"]
TIMEOUT_S = 600.0
PROBE = ("import json, hermes_cli, hermes_sdk; print(json.dumps({'sdk_version': hermes_sdk.API_VERSION, "
         "'origins': [hermes_cli.__file__, hermes_sdk.__file__]}))")
VERDICTS = {  # worst first
    "fail": "FAILED (an ordinary check or a test failed)",
    "no_evidence": "NO RESULT (evidence is missing, broken or inconsistent)",
    "new": "NOT COMPLIANT (new findings)",
    "known": "NOT COMPLIANT (known findings only)",
    "pass": "COMPLIANT",
}
UNPARSED_NOTE = re.compile(r"(.+\.py): not parseable \((.*)\); not audited", re.DOTALL)
# How Python words a SyntaxError. For a file nobody knows: the name may take a part of the message, never the reverse.
LOCATED = re.compile(r"(.*?) \((.+), line ([0-9]+)\)", re.DOTALL)
UNNAMED = "<unknown>"  # the file name in it when Hermes gave the parser none
OMITTED = "[omitted]"
# A parser quotes what it repeats from the source. Only keywords, operators and plain words are shown from a reason.
TOKEN = re.compile(r"""can't|'[^']*'(?!\w)|"[^"]*"|['"].*|[^\s'"]+""", re.DOTALL)
SHOWN = re.compile(rf"""can't|'(?:utf-8|{'|'.join(keyword.kwlist)}|[!-&(-/:-@\[-^{{-~]{{1,3}})'|[.,:;?()]+
                   |\(?(?:[A-Za-z][a-z]{{0,19}}(?:-[a-z]{{1,19}})*|ASCII|[0-9]{{1,6}}(?:-[0-9]{{1,6}})?|U\+[0-9A-F]{{4,6}}
                   |0x[0-9a-f]{{2}}|\*{{1,2}}|/)[.,:;?)]*""", re.VERBOSE)


class EvidenceError(Exception):
    """A check gave no result that can be classified: why, then any failed checks it did report."""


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
    uninspected: tuple[str, ...] = ()  # why there is no result, never a finding


# --- decisions (pure) ------------------------------------------------------------------------------------------------


def _well_formed(row: Any) -> bool:
    return (isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("ok"), bool)
            and isinstance(row.get("detail"), str))


def _saved_as(name: str, stream: str) -> str:
    """The file in the output directory that keeps this stream of the named command."""
    return f"{name.replace(' ', '-').lower()}.{stream}"


def checks_of(run: Run, name: str) -> list[dict[str, Any]]:
    """The checks of one validator run whose payload is complete and agrees with itself and the exit code."""
    try:
        payload = json.loads(run.stdout)
    except ValueError as exc:
        saved = f"; see {_saved_as(name, 'stderr')}" if run.stderr.strip() else ""
        raise EvidenceError(f"no JSON result (exit {run.exit}){saved}") from exc
    rows = payload.get("checks") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows or not all(map(_well_formed, rows)):
        raise EvidenceError(f"the JSON result has no complete list of checks (exit {run.exit})")
    passed = all(row["ok"] for row in rows)
    if payload.get("ok") is not passed or run.exit != int(not passed):
        raise EvidenceError(f"inconsistent result: exit {run.exit}, ok {payload.get('ok')!r}, "
                            f"{sum(not row['ok'] for row in rows)} failed checks")
    return rows


def _outcomes(rows: list[dict[str, Any]]) -> list[tuple[str, bool]]:
    """``(name, ok)`` of every check that is not an SDK finding."""
    return [(row["name"], row["ok"]) for row in rows if row["name"] != SDK_CHECK]


def _not_run(rows: list[dict[str, Any]], reviewed: list[str]) -> str:
    """The checks the reviewed host runs that are missing here."""
    missing = Counter(reviewed) - Counter(name for name, _ in _outcomes(rows))
    return f"checks did not run: {', '.join(sorted(missing.elements()))}" if missing else ""


def _failed(rows: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(f"{row['name']}: {row['detail']}" for row in rows if not row["ok"])


def ordinary_section(run: Run, baseline: dict[str, Any]) -> Section:
    """A failure stays one when it kept later checks from running; those are named beside it."""
    rows = checks_of(run, "ordinary validation")
    failures, not_run = _failed(rows), _not_run(rows, baseline["checks"])
    if any(not row["ok"] and not row["detail"].startswith(NO_OUTCOME) for row in rows):
        detail = f"{len(failures)} of {len(rows)} checks failed"
        return Section("fail", f"{detail}; {not_run}" if not_run else detail, failures=failures)
    if failures or not_run:
        raise EvidenceError(not_run or "a check had no outcome", *failures)
    return Section("pass", f"{len(rows)} checks passed")


def identity(detail: str, package: str) -> str:
    """A finding without its line number and the disposable package path."""
    return re.sub(r"(\.py):\d+\b", r"\1", detail).replace(package, "<package>")


def _inspected(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The SDK rows of a run that inspected the whole package."""
    found = [row for row in rows if row["name"] == SDK_CHECK]
    if not found:
        raise EvidenceError("no Python SDK result")
    if ("capability probe", False) in [(row["name"], row["ok"]) for row in rows]:
        raise EvidenceError("the capability probe did not finish, so the declaration was not checked")
    if len({row["ok"] for row in found}) > 1:
        raise EvidenceError("inconsistent result: the Python SDK check both passed and failed")
    return found


def _inert(reason: str) -> str:
    """A reason without source text, paths or formatting: each token that is not plainly harmless is left out."""
    return " ".join(TOKEN.sub(lambda m: m[0] if SHOWN.fullmatch(m[0]) else OMITTED, reason).split())


def _shown_path(path: str) -> str:
    """One text per path, also once Markdown is rendered, where a leading or repeated space would disappear."""
    return re.sub(r"[^\w./ -]|(?<![^ ]) ", lambda m: f"\\u{ord(m[0]):04x}" if m[0] < "\U00010000" else f"\\U{ord(m[0]):08x}",
                  path, flags=re.ASCII)


def _noted(payload: dict[str, Any]) -> list[tuple[str, str]]:
    """``(path, reason)`` of every file that Hermes's isolation audit could not parse."""
    isolation = payload.get("isolation")
    notes = isolation.get("notes") if isinstance(isolation, dict) else None
    matches = [UNPARSED_NOTE.fullmatch(note) for note in notes if isinstance(note, str)] if isinstance(notes, list) else []
    return [(match[1], match[2]) for match in matches if match]


def _where(paths: list[str], name: str, export: dict[str, set[str]]) -> str:
    if len(paths) == 1:
        return _shown_path(paths[0])
    if paths:
        return f"one of {', '.join(map(_shown_path, paths))} (Hermes does not say which)"
    return f"unknown file named {_shown_path(name)}" if name in {PurePosixPath(p).name for p in export} else "unknown file"


def _split(reason: str, names: list[str]) -> tuple[str, str, str]:
    """The message, file name and line in a reason, cut at the first of these names (or none given) that it ends with."""
    for name in (*names, UNNAMED):
        if match := re.fullmatch(rf"(.*) \({re.escape(name)}(?:, line ([0-9]+))?\)", reason, re.DOTALL):
            return match[1], name, match[2] or ""
    match = LOCATED.fullmatch(reason)
    return (match[1], match[2], match[3]) if match else (reason, UNNAMED, "")


def _located(reason: str, noted: list[tuple[str, str]], export: dict[str, set[str]]) -> tuple[tuple[str, str], str]:
    """The file and message Hermes stopped at (no file unless exactly one fits), and how to show them.

    Hermes gives at most the file's base name. A path fits if that exported file fails in exactly these words or, when
    none does, if Hermes's audit notes the same message for a file of that name."""
    def noted_as(path: str, noted_message: str) -> bool:
        base = PurePosixPath(path).name
        message, name, _ = _split(reason, [base])
        return message == noted_message and name in (base, UNNAMED)

    paths = [path for path, words in export.items() if reason in words] or [
        path for path, noted_message in noted if path in export and noted_as(path, noted_message)]
    # The longest name first: one can end in another.
    names = sorted({PurePosixPath(path).name for path in paths or export}, key=len, reverse=True)
    message, name, line = _split(reason, names)
    shown = f"{_where(paths, name, export)}{line and f', line {line}'}: {_inert(message)}"
    return (paths[0] if len(paths) == 1 else "", message), shown


def uninspected(run: Run, export: dict[str, set[str]]) -> tuple[str, ...]:
    """Every file, reason and line Hermes gives for not inspecting the package, safe to show."""
    try:
        rows = checks_of(run, "SDK validation")
    except EvidenceError:
        return ()
    reasons = [row["detail"].removeprefix(UNINSPECTED).removeprefix(": ") for row in rows if _is_uninspected(row)]
    if not reasons:
        return ()
    noted = _noted(json.loads(run.stdout))
    located = dict(_located(reason, noted, export) for reason in reasons)
    others = [f"{_shown_path(path) if path in export else 'a file that is not in the examined commit'}: {_inert(message)}"
              for path, message in noted if (path, message) not in located]
    return tuple(dict.fromkeys([*located.values(), *others]))


def _is_uninspected(row: dict[str, Any]) -> bool:
    return bool(row["name"] == SDK_CHECK and row["detail"].startswith(UNINSPECTED))


def _uncompared(rows: list[dict[str, Any]], baseline: dict[str, Any], package: str) -> list[str]:
    """The SDK findings beside an incomplete inspection, whole only if their text was reviewed."""
    details = [identity(row["detail"], package) for row in rows
               if row["name"] == SDK_CHECK and not row["ok"] and not _is_uninspected(row)]
    return [f"{SDK_CHECK}: {detail if detail in baseline['sdk_findings'] else _inert(detail)}" for detail in details]


def compare(found: Counter[str], reviewed: Counter[str]) -> Section:
    """Findings against the reviewed ones by identity and count: one that went away never offsets a new one."""
    known, new, gone = (tuple(sorted(c.elements())) for c in (found & reviewed, found - reviewed, reviewed - found))
    return Section("new" if new else "known",
                   f"{found.total()} findings: {len(new)} new, {len(known)} known; {len(gone)} known no longer reported",
                   new=new, known=known, gone=gone)


def sdk_section(run: Run, ordinary: Run, baseline: dict[str, Any], package: str) -> Section:
    rows = checks_of(run, "SDK validation")
    failures = _failed([row for row in rows if row["name"] != SDK_CHECK])
    if _outcomes(rows) != _outcomes(checks_of(ordinary, "ordinary validation")):
        raise EvidenceError("inconsistent result: the ordinary checks differ between the two validations", *failures)
    if not_run := _not_run(rows, baseline["checks"]):
        raise EvidenceError(not_run, *failures)
    if any(map(_is_uninspected, rows)):
        raise EvidenceError("Hermes could not inspect the package", *_uncompared(rows, baseline, package))
    found = _inspected(rows)
    if found[0]["ok"]:
        return Section("pass", "no findings")
    return compare(Counter(identity(row["detail"], package) for row in found), Counter(baseline["sdk_findings"]))


def suite_section(run: Run) -> Section:
    """The offline tests: a pass needs a clean finish, nothing skipped and a passing test for every public filter."""
    ran = re.search(r"^Ran (\d+) tests? in ", run.stderr, re.MULTILINE)
    last = (run.stderr.strip().splitlines() or [""])[-1]
    if ran and run.exit == 1 and last.startswith("FAILED ("):
        return Section("fail", f"{ran[1]} tests: {last}",
                       failures=tuple(re.findall(r"^((?:FAIL|ERROR): .+)$", run.stderr, re.MULTILINE)))
    if not ran or run.exit != 0 or last != "OK":
        raise EvidenceError(f"no clean finish (exit {run.exit}, last line {last[:120]!r})")
    names = set(re.findall(r"^test_\w+ \((tests\.[\w.]+)\)(?:\n.*)? \.\.\. ok$", run.stderr, re.MULTILINE))
    if len(names) < int(ran[1]):
        raise EvidenceError(f"only {len(names)} of {ran[1]} tests have a passing result")
    counts = {word: sum(_in_group(name, word) for name in names) for word in TEST_FILTERS}
    if empty := [word for word, count in counts.items() if not count]:
        raise EvidenceError(f"no test passed for: {', '.join(empty)}")
    return Section("pass", f"{ran[1]} tests passed: {', '.join(f'{word} {n}' for word, n in counts.items())}")


def _in_group(name: str, word: str) -> bool:
    """By the start of the test's own name, so no other test that merely mentions the word counts."""
    return (f"{name.rpartition('.')[2]}_".startswith(f"test_{word}_")
            or word == "advisory" and name.startswith(ADVISORY_TESTS))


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
        return Section("no_evidence", exc.args[0], failures=exc.args[1:])


def verdict(sections: dict[str, Section]) -> str:
    if sections["revisions"].state != "pass":
        return "no_evidence"  # the other results belong to no identified revision
    states = {s.state for s in sections.values()}
    return next(state for state in VERDICTS if state in states)


def render(report: dict[str, Any]) -> str:
    lines = [f"# Hermes SDK readiness: {VERDICTS[report['verdict']]}", "",
             "Advisory. Factonio loads through native `register(ctx)`; nothing here changes that.", "",
             "| Check | Result | Detail | Exit |", "|---|---|---|---|"]
    lines += [f"| {name} | {s['state']} | {s['detail']} | {report['exits'].get(name, '')} |"
              for name, s in report["sections"].items()]
    for name, s in report["sections"].items():
        for title, key in (("entries about files Hermes could not inspect", "uninspected"), ("failures", "failures"),
                           ("new findings", "new"), ("known findings", "known"),
                           ("known findings no longer reported (review the baseline)", "gone")):
            if s[key]:
                lines += ["", f"## {name}: {title} ({len(s[key])})", ""]
                lines += [f"- `{' '.join(item.split())}`" + (f" x{n}" if n > 1 else "")
                          for item, n in Counter(s[key]).items()]
    return "\n".join(lines) + "\n"


# --- commands --------------------------------------------------------------------------------------------------------


def execute(command: list[str], cwd: Path, env: dict[str, str]) -> Run:
    try:
        done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, errors="replace",
                              timeout=TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return Run(None, "", f"stopped after {TIMEOUT_S:.0f} s")
    return Run(done.returncode, done.stdout, done.stderr)


def checkout(root: Path, untracked: str = "no") -> dict[str, Any]:
    """The commit of a Git checkout rooted exactly at ``root``, and why it does not identify the code there."""
    def git(*args: str) -> Optional[str]:
        run = execute(["git", "-C", str(root), *args], Path.cwd(), dict(os.environ))
        return run.stdout.strip() if run.exit == 0 else None

    if git("rev-parse", "--show-toplevel") != str(root):
        return {"revision": None, "problem": "not the root of a Git checkout"}
    revision, changes = git("rev-parse", "HEAD"), git("status", "--porcelain", f"--untracked-files={untracked}")
    if revision is None or changes is None:
        return {"revision": None, "problem": "Git could not read the checkout"}
    return {"revision": revision, "problem": "there are uncommitted changes" if changes else ""}


def inspect_host(root: Path, cwd: Path, env: dict[str, str]) -> dict[str, Any]:
    """`checkout` plus the SDK the interpreter really imports; its code must come from ``root``."""
    host = checkout(root, untracked="normal")  # an untracked module could be imported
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


def _failure(path: Path, name: str) -> set[str]:
    """How Hermes words its failure to read or parse this file, with and without the name. Nothing is executed."""
    try:
        ast.parse(path.read_text(encoding="utf-8-sig"), filename=name)
    except SyntaxError as exc:
        named, exc.filename = str(exc), UNNAMED
        return {named, str(exc)}
    except (OSError, ValueError, RecursionError, MemoryError) as exc:
        return {str(exc)}
    return set()


def python_files(package: Path) -> dict[str, set[str]]:
    """Every Python file of the export with its `_failure`, empty for a healthy one."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # they quote the source
        return {name: _failure(path, name) for path in sorted(package.rglob("*.py"))
                for name in [path.relative_to(package).as_posix()]}


def gather(hermes: Path, scratch: Path) -> tuple[dict[str, Any], dict[str, Run], dict[str, Any], dict[str, set[str]]]:
    """The examined revisions, the result of every command, and the baseline and Python files of the examined commit
    (the files only if Hermes could not inspect one)."""
    package = scratch / "factonio"
    candidate = checkout(bench_discovery.ROOT)
    bench_discovery.export_revision(candidate["revision"] or "HEAD", package)
    baseline = json.loads((package / BASELINE).read_text(encoding="utf-8"))
    env = isolated_env(scratch, [hermes])
    host = inspect_host(hermes, scratch, env)
    validate = [sys.executable, "-B", "-m", "hermes_cli.main", "plugins", "validate", str(package), "--json"]
    runs = {"ordinary validation": execute(validate, scratch, env),
            "SDK validation": execute([*validate, "--require-sdk"], scratch, env)}
    export = python_files(package) if UNINSPECTED in runs["SDK validation"].stdout else {}
    runs["offline tests"] = execute(SUITE, package, isolated_env(scratch, [package / "src", hermes]))
    after = checkout(hermes, untracked="normal")
    if not host["problem"] and after != {"revision": host["revision"], "problem": ""}:
        host["problem"] = f"changed during the run: {after['problem'] or 'now at ' + after['revision']}"
    return {"candidate": candidate, "hermes": host, "package": str(package)}, runs, baseline, export


def assess(facts: dict[str, Any], runs: dict[str, Run], baseline: dict[str, Any],
           export: Optional[dict[str, set[str]]] = None) -> dict[str, Any]:
    ordinary, strict, suite = runs.values()
    sections = {"revisions": revisions_section(facts["candidate"], facts["hermes"], baseline),
                "ordinary validation": section(ordinary_section, ordinary, baseline),
                "SDK validation": replace(section(sdk_section, strict, ordinary, baseline, facts["package"]),
                                          uninspected=uninspected(strict, export or {})),
                "offline tests": section(suite_section, suite)}
    return {"verdict": verdict(sections), **facts, "exits": {name: run.exit for name, run in runs.items()},
            "sections": {name: asdict(s) for name, s in sections.items()}}


def write(out: Path, report: dict[str, Any], runs: dict[str, Run]) -> None:
    for name, run in runs.items():
        (out / _saved_as(name, "stdout")).write_text(run.stdout, encoding="utf-8")
        (out / _saved_as(name, "stderr")).write_text(run.stderr, encoding="utf-8")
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
        facts, runs, baseline, export = gather(args.hermes.resolve(), scratch)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    report = assess(facts, runs, baseline, export)
    write(args.out, report, runs)
    print(render(report), end="")
    return int(report["verdict"] not in ("pass", "known"))


if __name__ == "__main__":
    sys.exit(main())
