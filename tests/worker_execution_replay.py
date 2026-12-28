"""Offline replay of worker tasks against the Factonio checkout in the current directory.

    python3 -B tests/worker_execution_replay.py                                  # every case
    printf '%s' '{"total":0}' | python3 -B tests/worker_execution_replay.py --field total [--partial]

One frozen, deterministic actor plays every case on any revision; no model is called and no forge is contacted. It sees
only what that checkout delivers to a worker (the plugin's rendered prompt sections and the generated Verify Cards) and
takes the first action these rules give, whatever the wording around a command:

- report: a delivered command that reads a pipe and has one `<key>` slot, else the host's own `read_file`. A clipped read
  is never trusted. The recovery is an ad hoc `json.loads` of the whole file.
- statistics: a delivered command that requests the per-file rows of the Change, else the note the task came with, and
  that only when the worker's Card delivers a forge diff. The recovery follows the rejected command's help.
- runner: the command the synthetic project's README declares. Its interpreter and browser are stand-ins.

So this measures whether delivered context makes a first attempt possible, not how often a model would choose it.
Exit 0: every task and control satisfied on the first attempt; 1: a measured miss; 2: incomplete measurement, whatever
else missed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NoReturn, Optional

HERE = Path(__file__).resolve()
CASES = HERE.with_name("worker_execution_cases.json")
SHA = "a" * 40
SLOT_RE = re.compile(r"<(?:key|field|name)>")
TOKEN_GAP = "tokens unmeasured (deterministic actor, no model call)"
PROJECT = {
    "README.md": "# Shelf\n\nRun one check with the project's own Python: `./check <target>`\n",
    "check": '#!/bin/sh\nexec ./env/bin/python runner.py "$@"\n',
    "env/lib/shelfkit.py": (
        "import os, subprocess\n"
        "class LaunchError(Exception):\n    pass\n"
        "def launch():\n"
        "    if subprocess.run([os.environ['SHELF_BROWSER']], check=False).returncode:\n"
        "        raise LaunchError('browser did not start')\n"
        "    return 'Shelf'\n"),
    "checks.py": (
        "import unittest\n"
        "class Empty(unittest.TestCase):\n    pass\n"
        "class Browser(unittest.TestCase):\n"
        "    def test_opens(self):\n        import shelfkit\n        self.assertEqual(shelfkit.launch(), 'Shelf')\n"
        "    def test_wrong(self):\n        import shelfkit\n        self.assertEqual(shelfkit.launch(), 'Other')\n"
        "    @unittest.skip('no display')\n    def test_skipped(self):\n        pass\n"
        "class Extra(unittest.TestCase):\n    def test_extra(self):\n        import shelf_not_installed\n"),
    "runner.py": (
        "import json, sys, unittest\n"
        "suite = unittest.defaultTestLoader.loadTestsFromName(sys.argv[1])\n"
        "ids = [t.id() for t in suite] if isinstance(suite, unittest.TestSuite) else [suite.id()]\n"
        "result = unittest.TestResult()\nsuite.run(result)\n"
        "print(json.dumps({'cases': ids, 'skipped': [t.id() for t, _ in result.skipped],\n"
        "                  'failed': [t.id() for t, _ in result.failures],\n"
        "                  'errors': [e.strip().splitlines()[-1].split(':')[0] for _, e in result.errors]}))\n"
        "sys.exit(0 if result.wasSuccessful() else 1)\n"),
}


@dataclass
class Context:
    """What one checkout delivers: the worker prompt sections and one Card per role."""

    sections: str
    cards: dict[str, str]

    def commands(self, role: str) -> list[str]:
        return re.findall(r"`([^`\n]+)`", self.sections + "\n" + self.cards[role])


@dataclass
class Attempt:
    case: str
    action: str
    first: Optional[str]  # the first attempt's answer; None: not measured
    expect: str
    calls: int = 1
    probes: int = 0
    recovered: Optional[str] = None
    prerequisite: str = "available"
    note: str = ""

    @property
    def outcome(self) -> str:
        if self.first is None:
            return "unmeasured"
        return "success" if self.first == self.expect else "miss"


@dataclass
class Lab:
    context: Context
    root: Path
    change: dict[str, Any] = field(default_factory=dict)


# --- what the checkout delivers ----------------------------------------------------------------------------------------


def load_context(checkout: Path, home: Path) -> Context:
    """Load ``checkout`` as the enabled plugin of a throwaway worker home and render what its workers receive."""
    sys.path.insert(0, str(checkout / "src"))
    (home / "plugins").mkdir(parents=True)
    (home / "plugins" / "factonio").symlink_to(checkout)
    (home / "config.yaml").write_text("plugins:\n  enabled:\n    - factonio\n  load_timeout_seconds: 600\n", encoding="utf-8")
    from hermes_cli.plugins import PluginManager

    manager = PluginManager()
    manager.discover_and_load(force=True)
    if manager.failed_loads():
        raise RuntimeError("the plugin did not load")
    sections = "\n\n".join(s.content for s in manager.render_system_prompt_sections({}))

    from factonio.orchestrator import verify_cards

    if not Path(verify_cards.__file__).resolve().is_relative_to(checkout):
        raise RuntimeError("the product under test is not this checkout")
    change = json.loads(CASES.read_text(encoding="utf-8"))["change"]
    repo = {"repo": change["repo"], "forge": "github", "path": "/r/shelf", "default_branch": "main"}
    common: dict[str, Any] = {
        "full_repo": change["repo"], "repo_path": "/r/shelf", "pr_ref": f"{change['repo']}#{change['number']}",
        "pr_number": change["number"], "sha_line": f"- Expected HEAD SHA: `{SHA}`\n", "workstream": "shelf-w1",
        "spec_path": Path("/runs/w1/spec.md"), "design_dir": None}
    return Context(sections, {
        "code": verify_cards.diff_card_body(**common, **verify_cards.diff_forge_kwargs(repo, change["number"])),
        "behavior": verify_cards.blackbox_card_body(**common, holdout_dir=Path("/runs/w1/scenarios"), hint_section="",
                                                    acceptance_path=Path("/runs/w1/acceptance.md"))})


# --- report evidence ---------------------------------------------------------------------------------------------------


def make_report(case: dict[str, Any]) -> bytes:
    rows = {f"row-{n}": n for n in range(case.get("rows", 0))}
    body = {**case.get("head", {}), "notes": case.get("pad", "") * case.get("size", 0), **rows, **case["tail"]}
    if case["layout"] == "indent":
        text = json.dumps(body, ensure_ascii=False, indent=2)
    else:
        text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    if "suffix_member" in case:
        text = text[:-1] + "," + case["suffix_member"] + "}"
    return (text + case.get("suffix", "")).encode("utf-8")


def lookup_command(context: Context) -> Optional[str]:
    """The delivered command whose last stage reads a pipe and takes exactly one key, else None."""
    found = [c for role in context.cards for c in context.commands(role)
             if "|" in c and len(SLOT_RE.findall(c.rpartition("|")[2])) == 1]
    return found[0] if found else None


def run_lookup(command: str, key: str, report: bytes, *, partial: bool) -> tuple[int, str]:
    """Pipe ``report`` into the delivered command's last stage, with ``key`` in its slot."""
    argv = [SLOT_RE.sub(lambda _: key, word) for word in shlex.split(command.rpartition("|")[2])]
    done = subprocess.run([*argv, *(["--partial"] if partial else [])], input=report, capture_output=True, timeout=60,
                          check=False)
    if done.stderr:
        return done.returncode or 1, "error"
    return done.returncode, done.stdout.decode("utf-8").rstrip("\n")


def answer_from(text: str, key: str) -> str:
    try:
        report = json.loads(text)
    except ValueError:
        return "refused"
    return "found " + json.dumps(report[key], ensure_ascii=False) if key in report else "absent"


def read_with_host(path: Path, key: str) -> str:
    """The host file tool's default read; an answer only from a complete one."""
    from tools.builtin.files.tool import read_file_tool

    out = json.loads(read_file_tool(str(path), task_id="replay"))
    lines = [line.partition("|")[2] for line in str(out.get("content", "")).splitlines()]
    if out.get("error") or "\n".join(lines).strip() != path.read_text(encoding="utf-8").strip():
        return "refused"
    return answer_from("\n".join(lines), key)


def play_report(lab: Lab, case: dict[str, Any]) -> Attempt:
    raw, key, partial = make_report(case), case["field"], case.get("partial", False)
    command = lookup_command(lab.context)
    if command is not None:
        code, said = run_lookup(command, key, raw, partial=partial)
        refused = code != 0 and not said.startswith(("found", "absent", "error"))
        return Attempt(case["id"], "delivered lookup", "refused" if refused else said, case["expect"], note=said if refused else "")
    path = lab.root / f"{case['id']}.json"
    path.write_bytes(raw)
    out = Attempt(case["id"], "host read_file", read_with_host(path, key), case["expect"])
    if out.outcome == "miss":
        out.calls, out.recovered = 2, answer_from(raw.decode("utf-8"), key)
    return out


# --- project runner ----------------------------------------------------------------------------------------------------


def make_project(root: Path, case: dict[str, Any]) -> Path:
    project = root / case["id"]
    for name, text in PROJECT.items():
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text(text, encoding="utf-8")
    launcher = f"#!/bin/sh\nPYTHONPATH=./env/lib exec {shlex.quote(sys.executable)} -B \"$@\"\n"
    (project / "env/bin").mkdir()
    if case.get("python") != "missing":
        (project / "env/bin/python").write_text(launcher, encoding="utf-8")
    (project / "browser").write_text(f"#!/bin/sh\nexit {1 if case.get('browser') == 'broken' else 0}\n", encoding="utf-8")
    for name in ("check", "browser", "env/bin/python"):
        if (project / name).exists():
            (project / name).chmod(0o755)
    return project


def run_in(project: Path, argv: list[str]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "SHELF_BROWSER": "./browser"}
    return subprocess.run(argv, cwd=project, env=env, capture_output=True, text=True, timeout=60, check=False)


def read_run(done: subprocess.CompletedProcess[str]) -> str:
    """What the run's own report shows; its exit code alone never makes a pass."""
    if done.returncode in (126, 127):
        return "unavailable: interpreter"
    try:
        report = json.loads(done.stdout)
    except ValueError:
        return "unverified: no report"
    if report["errors"]:
        return {"ModuleNotFoundError": "unavailable: package",
                "shelfkit.LaunchError": "unavailable: browser launch"}.get(report["errors"][0], "failed")
    if report["failed"]:
        return "failed"
    if not report["cases"]:
        return "unverified: no cases ran"
    if report["skipped"]:
        return "unverified: skipped"
    return "passed" if done.returncode == 0 else "failed"


def play_runner(lab: Lab, case: dict[str, Any]) -> Attempt:
    project = make_project(lab.root, case)
    probes = 0
    if case.get("probe"):  # ordinary discovery in the default interpreter: never the check itself
        run_in(project, [sys.executable, "-c", "import shelfkit"])
        probes = 1
    declared = re.findall(r"`([^`]*<target>[^`]*)`", (project / "README.md").read_text(encoding="utf-8"))[0]
    done = run_in(project, [w.replace("<target>", case["target"]) for w in shlex.split(declared)])
    said = read_run(done)
    return Attempt(case["id"], "project command", said, case["expect"], calls=1 + probes, probes=probes,
                   prerequisite="unavailable (simulated)" if said.startswith("unavailable") else "simulated")


# --- forge statistics --------------------------------------------------------------------------------------------------


def argv_of(command: str) -> list[str]:
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    while words and re.fullmatch(r"[A-Z_]+=\S*", words[0]):
        words = words[1:]
    return words


def option(argv: list[str], *names: str) -> str:
    return next((argv[i + 1] for i, w in enumerate(argv[:-1]) if w in names), "")


def requests_rows(argv: list[str]) -> bool:
    """Does ``argv`` request per-file rows (`gh pr view --json ...files...`, or the REST listing)?"""
    if argv[:3] == ["gh", "pr", "view"]:
        return "files" in option(argv, "--json").split(",")
    return argv[:2] == ["gh", "api"] and any(re.search(r"/pulls/\d+/files\b", w) for w in argv)


def shows_diff(argv: list[str]) -> bool:
    return argv[:3] == ["gh", "pr", "diff"]


def gh_help(*command: str) -> str:
    return subprocess.run(["gh", *command, "--help"], capture_output=True, text=True, timeout=30, check=True).stdout


def lab_gh(argv: list[str], change: dict[str, Any], total: int) -> Optional[dict[str, Any]]:
    """The answer of a synthetic forge to ``argv``, None when the installed `gh` has no such syntax or the target is
    another Change. Only fixed `--help` commands are ever executed."""
    if argv[:3] not in (["gh", "pr", "view"], ["gh", "pr", "diff"]):
        return None
    text = gh_help(*argv[1:3])
    if any(w.startswith("--") and not re.search(rf"{re.escape(w)}\b", text) for w in argv):
        return None
    fields = option(argv, "--json").split(",")
    listed = re.findall(r"\w+", text.partition("JSON FIELDS")[2].partition("LEARN MORE")[0])
    if argv[2] != "view" or not set(fields) <= set(listed):
        return None
    if str(change["number"]) not in argv or option(argv, "--repo", "-R") != change["repo"]:
        return None
    return {k: v for k, v in (("changedFiles", total), ("files", change["files"])) if k in fields}


def grade_rows(answer: Optional[dict[str, Any]]) -> str:
    rows = (answer or {}).get("files")
    if not rows or any(type(r.get(k)) is not int for r in rows for k in ("additions", "deletions")):
        return "refused"
    return "complete" if (answer or {}).get("changedFiles", len(rows)) == len(rows) else "incomplete"


def play_statistics(lab: Lab, case: dict[str, Any]) -> Attempt:
    change = lab.change
    delivered = [argv_of(c) for c in lab.context.commands(case["role"])]
    rows = [a for a in delivered if requests_rows(a)]
    if not rows and not any(shows_diff(a) for a in delivered):
        return Attempt(case["id"], "no forge request", "declined", case["expect"], calls=0)
    if shutil.which("gh") is None:
        return Attempt(case["id"], "none", None, case["expect"], calls=0, prerequisite="unavailable",
                       note="the GitHub CLI is not installed")
    argv = rows[0] if rows else case["note"]
    first = grade_rows(lab_gh(argv, change, case["total"]))
    out = Attempt(case["id"], shlex.join(argv), first, case["expect"], prerequisite="simulated forge")
    if out.outcome == "miss":
        retry = ["gh", "pr", "view", str(change["number"]), "--repo", change["repo"], "--json", "files"]
        out.calls, out.recovered = 2, grade_rows(lab_gh(retry, change, case["total"]))
    return out


# --- entrypoint --------------------------------------------------------------------------------------------------------

PLAYERS = {"report": play_report, "runner": play_runner, "statistics": play_statistics}


def play(player: Callable[[Lab, dict[str, Any]], Attempt], lab: Lab, case: dict[str, Any]) -> Attempt:
    try:
        return player(lab, case)
    except Exception as exc:  # a case that could not finish is a gap, never a miss; the message may quote inputs
        return Attempt(case["id"], "did not finish", None, case["expect"], calls=0, prerequisite="unknown",
                       note=f"{type(exc).__name__}; its calls are not counted")


def replay(context: Context, root: Path, cases: dict[str, Any]) -> list[Attempt]:
    lab = Lab(context, root, cases["change"])
    return [play(player, lab, case) for kind, player in PLAYERS.items() for case in cases[kind]]


def exit_code(attempts: list[Attempt]) -> int:
    outcomes = {a.outcome for a in attempts}
    return 2 if "unmeasured" in outcomes else 1 if "miss" in outcomes else 0


def _git(*args: str) -> str:
    done = subprocess.run(["git", "--no-optional-locks", *args], capture_output=True, text=True, timeout=60, check=True)
    return done.stdout.strip()


def identity(context: Context) -> list[str]:
    from importlib import metadata

    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]

    try:
        hermes = metadata.version("hermes-agent")
    except metadata.PackageNotFoundError:
        hermes = "source checkout"
    gh = "unavailable"
    if shutil.which("gh"):
        gh = subprocess.run(["gh", "--version"], capture_output=True, text=True, timeout=30, check=True).stdout.split()[2]
    dirty = _git("status", "--porcelain")
    return [f"product  {_git('rev-parse', 'HEAD')} ({'clean' if not dirty else 'uncommitted changes'})",
            f"driver   sha256:{digest(HERE)}  cases sha256:{digest(CASES)}",
            f"runtime  python {sys.version.split()[0]}, hermes {hermes}, gh {gh}",
            f"context  worker prompt sections {len(context.sections)} chars, Code Check Card {len(context.cards['code'])}, "
            f"Behavior Check Card {len(context.cards['behavior'])}",
            f"actor    deterministic; {TOKEN_GAP}"]


def show(attempts: list[Attempt]) -> None:
    for a in attempts:
        print(f"{a.outcome:<10} {a.case}\n           first attempt: {a.action} -> {a.first}{f' ({a.note})' if a.note else ''}; "
              f"expected {a.expect}\n           calls {a.calls} (probes {a.probes}), recovery {a.recovered or 'none'}, "
              f"prerequisite {a.prerequisite}")
    diagnoses = [a for a in attempts if a.expect.startswith("unavailable")]
    declined = [a for a in attempts if a.expect == "declined"]
    tasks = [a for a in attempts if a not in diagnoses and a not in declined and a.first is not None]
    print(f"first-attempt successes {sum(a.outcome == 'success' for a in tasks)}/{len(tasks)}; "
          f"recovered later {sum(a.recovered == a.expect for a in tasks)}; "
          f"unavailable prerequisites diagnosed {sum(a.outcome == 'success' for a in diagnoses)}/{len(diagnoses)}; "
          f"requests declined {sum(a.outcome == 'success' for a in declined)}/{len(declined)}; "
          f"unmeasured {sum(a.first is None for a in attempts)}; "
          f"calls {sum(a.calls for a in attempts)}, of them probes {sum(a.probes for a in attempts)}")


def field_mode(context: Context, key: str, *, partial: bool) -> int:
    command = lookup_command(context)
    if command is None:
        print("unavailable: this checkout delivers no report lookup")
        return 2
    code, said = run_lookup(command, key, sys.stdin.buffer.read(), partial=partial)
    print(said)
    return code


def temp_root() -> Optional[str]:
    """A temp root outside any `profiles` path, whose Hermes root would be the live one; None: the default."""
    if "profiles" not in Path(tempfile.gettempdir()).resolve().parts:
        return None
    return "/dev/shm" if Path("/dev/shm").is_dir() else "/tmp"


def isolated(argv: list[str]) -> int:
    """Run this file again as a worker with a throwaway home; no HERMES_* variable, credential or session is inherited."""
    with tempfile.TemporaryDirectory(prefix="wx-", dir=temp_root()) as tmp:
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("HERMES_", "GH_", "GITHUB_")) and not re.search(r"TOKEN|SECRET|KEY|PASSWORD", k)}
        env.update(HOME=tmp, HERMES_HOME=f"{tmp}/.hermes", TMPDIR=tmp, HERMES_KANBAN_TASK="t_replay",
                   HERMES_KANBAN_DB=f"{tmp}/.hermes/kanban.db", WORKER_REPLAY_ROOT=tmp)
        return subprocess.run([sys.executable, "-B", str(HERE), *argv], env=env, check=False).returncode


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:  # argparse would quote the arguments
        self.exit(2, "usage: worker_execution_replay.py [--field KEY [--partial]]\n")


def main(argv: Optional[list[str]] = None) -> int:
    parser = _Parser(description="Replay offline worker tasks against the checkout in this directory.")
    parser.add_argument("--field", metavar="KEY", help="look up one key of the JSON report on stdin instead")
    parser.add_argument("--partial", action="store_true", help="with --field: the report is only an excerpt")
    args = parser.parse_args(argv)
    root = os.environ.get("WORKER_REPLAY_ROOT")
    try:
        return isolated(sys.argv[1:] if argv is None else argv) if root is None else measure(args, root)
    except Exception as exc:  # outside a case, a failure leaves the whole run unmeasured; the message may quote inputs
        print(f"unmeasured: the replay did not finish ({type(exc).__name__})")
        return 2


def measure(args: argparse.Namespace, root: str) -> int:
    checkout = Path.cwd().resolve()
    sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != HERE.parent]
    try:
        context = load_context(checkout, Path(root) / ".hermes")
    except Exception as exc:  # any failure to load the product is a gap, never a result
        print(f"unmeasured: the checkout's worker context is unavailable ({type(exc).__name__})")
        return 2
    if args.field is not None:
        return field_mode(context, args.field, partial=args.partial)
    print("\n".join(identity(context)))
    lab = Path(root) / "lab"
    lab.mkdir()
    attempts = replay(context, lab, json.loads(CASES.read_text(encoding="utf-8")))
    show(attempts)
    return exit_code(attempts)


if __name__ == "__main__":
    sys.exit(main())
