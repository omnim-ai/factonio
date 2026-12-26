"""What real Hermes hosts do with the SDK trial (#770). Opt-in, never part of the test suite or the advisory.

    "$H/.venv/bin/python" -B tests/check_sdk_host.py --hermes "$H" --suite baseline

``H`` is a clean Git checkout of one of `RELEASES` with its own locked environment; the checkout this file is in must be
clean too. ``docs/hermes-dependencies.md`` has the setup and what was measured. Each run works on an export of the commit,
in new disposable homes, with synthetic data and no credentials, and ends with one JSON report on stdout:

- ``complete`` (exit 0): everything that was planned was measured and came out as reviewed, known blockers included;
- ``failed`` (exit 1): something came out differently;
- ``no_result`` (exit 1): evidence is missing, broken or of another source, so it says nothing about compatibility.

``cutover`` is always ``blocked``: this never says that the plugin is ready.

A suite yields its cases, made with `case`, and is listed in `SUITES`. `Fixture` gives it homes and real host processes.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tests  # noqa: E402, F401  (first: drops the caller's Hermes identity and home)
from tests.test_sdk_advisory import advisory  # noqa: E402

RELEASES = {"064c0c9df2d1df27a813b5978bcd11fd757dcb2d": "1.1.0", "4f19896848cf7d09d934ec99c12f1c2e6c7de6ec": "1.1.1"}
MODES = ("in_process", "host")
RELATIONS = {"in_process": "same process", "host": "separate child process"}
PACKAGE = "package"  # the section of what does not depend on a mode
TIMEOUT_S = 600.0  # for one command; one package validation alone takes about two minutes
EXPECTED, UNEXPECTED, NO_EVIDENCE = "as expected", "unexpected", "no evidence"
ADAPTER = "factonio.entrypoints.agent_tools_sdk"
ENVIRONMENT = ("PATH", "HOME", "HERMES_HOME", "HERMES_KANBAN_DB", "HERMES_KANBAN_WORKSPACES_ROOT", "TMPDIR",
               "XDG_CACHE_HOME", "HERMES_DISABLE_LAZY_INSTALLS", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH")
NOTES = "trial-notes.jsonl"

EvidenceError = advisory.EvidenceError


# --- decisions (pure) -------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    section: str  # one of `MODES` or `PACKAGE`
    name: str
    given: str
    expected: Any
    observed: Any
    result: str
    blocks: str = ""  # why this outcome, although expected, keeps the cutover blocked


def case(section: str, name: str, given: str, expected: Any, observe: Callable[[], Any], blocks: str = "") -> Case:
    """One observation against its fixed expectation. What cannot be observed is no evidence, whatever was expected."""
    try:
        observed = observe()
    except EvidenceError as exc:
        return Case(section, name, given, expected, "; ".join(map(str, exc.args)), NO_EVIDENCE)
    same = json.dumps(observed, sort_keys=True) == json.dumps(expected, sort_keys=True)  # 1, 1.0 and true differ
    return Case(section, name, given, expected, observed, EXPECTED if same else UNEXPECTED, blocks if same else "")


def verdict(cases: list[Case], plan: Counter[tuple[str, str]], problems: list[str]) -> tuple[str, list[str]]:
    """The evidence state and what to look at. A failure goes before missing evidence, but only on identified code."""
    if problems:
        return "no_result", problems
    done = Counter((c.section, c.name) for c in cases)
    notes = [*(f"{c.section} / {c.name}: {c.result}; given {c.given}; expected {json.dumps(c.expected)}; "
               f"observed {json.dumps(c.observed)}" for c in cases if c.result != EXPECTED),
             *(f"{section} / {name}: not measured" for section, name in (plan - done).elements()),
             *(f"{section} / {name}: not planned" for section, name in (done - plan).elements())]
    if any(c.result == UNEXPECTED for c in cases):
        return "failed", notes
    return "no_result" if notes or not cases else "complete", notes


def from_roots(place: str, origins: dict[str, Any], roots: dict[str, Path]) -> None:
    """Refuse a module that was imported from anywhere but the root of its top-level name."""
    for name, path in origins.items():
        if not path or not Path(path).resolve().is_relative_to(roots[name.partition(".")[0]].resolve()):
            raise EvidenceError(f"wrong source: {place} imported {name.partition('.')[0]} from another place")


def relation(mode: str, probe: dict[str, Any], notes: list[dict[str, Any]], roots: dict[str, Path]) -> dict[str, Any]:
    """Which process loaded and ran the plugin, by the process IDs that it and Hermes gave. Refuses any other mode, a
    missing or second load, and any other source."""
    loads = [note for note in notes if note["event"] == "loaded"]
    if len(loads) != 1:
        raise EvidenceError(f"the plugin recorded {len(loads)} loads instead of one")
    load, ran_in = loads[0], {note["pid"] for note in notes}
    if missing := {"hermes_cli", "hermes_sdk", "plugin", ADAPTER} - set(load["origins"]):
        raise EvidenceError(f"the plugin process did not say where it got {', '.join(sorted(missing))}")
    from_roots("Hermes", probe["origins"], roots)
    from_roots("the plugin process", load["origins"], roots)
    own, hosted, here = probe["pid"], probe["plugin_host_pid"], probe["plugin_imported_here"]
    seen = {"in_process": hosted is None and ran_in == {own} and here,
            "host": hosted not in (None, own) and ran_in == {hosted} and load["parent_pid"] == own and not here}
    if probe["configured"] != mode or not seen[mode]:
        raise EvidenceError(f"not run as {mode}: Hermes {own}, plugin host {hosted}, plugin {sorted(ran_in)}")
    return {"hermes_pid": own, "plugin_pid": load["pid"], "plugin_parent_pid": load["parent_pid"], "relation": RELATIONS[mode]}


def registered(probe: dict[str, Any]) -> dict[str, Any]:
    """The registered inventory in the shape of ``sdk_contract.CONTRACT``."""
    ledger = probe["ledger"]
    if sorted(ledger.get("tool", [])) != sorted(probe["tools"]):
        raise EvidenceError("the tool registry and the plugin's own registrations differ")
    other = set(ledger) - {"tool", "hook", "middleware", "tool_override_policy", "on_unload"}  # Hermes adds the last two
    return {"hooks": sorted(ledger.get("hook", [])), "middleware": sorted(ledger.get("middleware", [])),
            "other": sorted(other), "tools": probe["tools"]}


def repeatable(probe: dict[str, Any], notes: list[dict[str, Any]]) -> Any:
    """A run without what must differ from the next one: process IDs and the home."""
    varies = {"pid", "plugin_host_pid", "parent_pid", "origins", "plugin_root"}
    modules = [sorted(note.get("origins", ())) for note in notes]
    return [{key: value for key, value in item.items() if key not in varies} for item in (probe, *notes)], modules


def validated(ordinary: Any, strict: Any, reviewed: dict[str, Any], package: str) -> dict[str, Any]:
    """Both validations by the advisory's rules, the findings compared with the reviewed ones in both directions."""
    plain = advisory.ordinary_section(ordinary, reviewed)
    sdk = advisory.sdk_section(strict, ordinary, reviewed, package)
    return {"ordinary": {"exit": ordinary.exit, "state": plain.state, "checks": len(advisory.checks_of(ordinary, "ordinary"))},
            "strict": {"exit": strict.exit, "reviewed": len(sdk.known), "new": list(sdk.new), "gone": list(sdk.gone)}}


# --- fixtures ---------------------------------------------------------------------------------------------------------

# A trial says which process ran it and where its code came from, never what an event held.
HEAD = f"""\
import json, os, sys

def _note(event, **facts):
    with open(os.path.join(os.environ["HERMES_HOME"], "{NOTES}"), "a", encoding="utf-8") as notes:
        notes.write(json.dumps({{"event": event, "pid": os.getpid(), "parent_pid": os.getppid(), **facts}}) + "\\n")

def _offline(event, _):
    if event in ("socket.connect", "socket.getaddrinfo"):
        _note("network")
        raise OSError("this fixture has no network")

sys.addaudithook(_offline)
"""
TRIAL = """
from factonio.entrypoints.agent_tools_sdk import trial
from factonio.metrics.worker_observation import Observer
plugin = trial(Observer(write=lambda *_, **__: None), lambda hook, outcome: _note("delivered", hook=hook, outcome=outcome))
"""
TAIL = """
_note("loaded", origins={"plugin": __file__, **{name: getattr(module, "__file__", None) for name, module in list(sys.modules.items())
                         if name in ("hermes_cli", "hermes_sdk") or name.partition(".")[0] == "factonio"}})
"""
MANIFEST = "name: factonio\nversion: 0.0.0\ndescription: Disposable SDK trial\nauthor: Test\n"


def execute(command: list[str], cwd: Path, env: dict[str, str], timeout: float = TIMEOUT_S) -> Any:
    """Like the advisory's, but nothing that the command started in its process group outlives it."""
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, errors="replace", start_new_session=True) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            return advisory.Run(None, "", f"stopped after {timeout:g} s")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
    return advisory.Run(process.returncode, stdout, stderr)


@dataclass
class Fixture:
    """Disposable installations of one exported commit on one Hermes."""

    hermes: Path
    scratch: Path
    package: Path  # the export
    homes: int = 0

    def environment(self, source: Optional[Path] = None) -> dict[str, str]:
        """A new home, and nothing of the caller's environment but ``PATH``."""
        self.homes += 1
        full = advisory.isolated_env(self.scratch / f"h{self.homes}", [source or self.package / "src", self.hermes])
        return {**{key: full[key] for key in ENVIRONMENT if key in full}, "LANG": "C.UTF-8"}

    def facade(self, name: str, body: str) -> Path:
        directory = self.scratch / "facades" / name.replace(" ", "-") / "factonio"
        directory.mkdir(parents=True)
        (directory / "__init__.py").write_text(HEAD + body + TAIL, encoding="utf-8")
        (directory / "plugin.yaml").write_text(MANIFEST, encoding="utf-8")
        return directory

    def manifest(self, directory: Path, *options: str) -> dict[str, Any]:
        """The manifest command's exit and message, and whether it wrote the manifest."""
        before = (directory / "plugin.yaml").read_bytes()
        run = self.plugins(self.environment(), "manifest", str(directory), *options)
        if run.exit is None:
            raise EvidenceError(run.stderr)
        said = " ".join((run.stdout + run.stderr).split()).replace(str(directory), "<plugin>")
        return {"exit": run.exit, "said": said, "written": (directory / "plugin.yaml").read_bytes() != before}

    def validate(self, package: Path) -> tuple[Any, Any]:
        """The ordinary and the strict validation."""
        with ThreadPoolExecutor(2) as pool:
            ordinary, strict = [pool.submit(self.plugins, self.environment(), "validate", str(package), "--json", *options)
                                for options in ((), ("--require-sdk",))]
            return ordinary.result(), strict.result()

    def plugins(self, env: dict[str, str], *arguments: str) -> Any:
        """One ``hermes plugins`` command."""
        return execute([sys.executable, "-B", "-m", "hermes_cli.main", "plugins", *arguments], self.scratch, env)

    def discover(self, directory: Path, mode: str, source: Optional[Path] = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """What Hermes holds after real discovery of this plugin in a new home, and what the plugin noted."""
        env = self.environment(source)
        home = Path(env["HERMES_HOME"])
        plugin, out, noted = home / "plugins" / "factonio", home / "probe.json", home / NOTES
        shutil.copytree(directory, plugin)
        (home / "config.yaml").write_text(
            f"plugins:\n  enabled: [factonio]\n  isolation: {mode}\n  load_timeout_seconds: 300\n"
            "security:\n  allow_lazy_installs: false\n", encoding="utf-8")
        run = execute([sys.executable, "-B", str(self.package / "tests" / "host_probe.py"), str(out)], self.scratch, env)
        if run.exit != 0:
            said = (run.stderr.strip().splitlines() or ["no output"])[-1].replace(str(self.scratch), "<scratch>")
            raise EvidenceError(f"no result from Hermes (exit {run.exit}): {said[:200]}")
        try:
            probe = json.loads(out.read_text(encoding="utf-8"))
            notes = [json.loads(line) for line in noted.read_text(encoding="utf-8").splitlines()] if noted.exists() else []
        except (OSError, ValueError) as exc:
            raise EvidenceError(f"unreadable result from Hermes: {type(exc).__name__}") from exc
        if probe["network"] or any(note["event"] == "network" for note in notes):
            raise EvidenceError("something tried to use the network")
        return {**probe, "plugin_root": str(plugin)}, notes

    def roots(self, probe: dict[str, Any]) -> dict[str, Path]:
        return {"hermes_cli": self.hermes, "hermes_sdk": self.hermes, "factonio": self.package / "src",
                "plugin": Path(probe["plugin_root"])}

    def trial(self, directory: Path, mode: str, source: Optional[Path] = None) -> tuple[Any, Any, dict[str, Any]]:
        """`discover` for a facade, with its proven process."""
        probe, notes = self.discover(directory, mode, source)
        return probe, notes, relation(mode, probe, notes, self.roots(probe))


# --- the baseline suite -----------------------------------------------------------------------------------------------

EXPORT = "__init__.py export plugin = hermes_sdk.Plugin() instead of legacy register(ctx)"
NATIVE = "Export a module-level hermes_sdk.Plugin as 'plugin' instead of register(ctx)"
# Declarations of `sdk_contract` that are wrong although a manifest generated from them matches.
CONTROLS = {"extra": "WRONG", "extra hook": "WRONG", "recording by default": "RELAXED", "a judge allowed": "RELAXED"}
STALE = {"nothing declared": "tools, provides_hooks", "a tool missing": "tools", "a tool added": "tools", "a hook missing": "hooks"}
ALONE = {"factonio": {"source": "user", "enabled": True, "error": None}}
BASELINE_PLAN = Counter([
    *((mode, name) for mode in MODES for name in (
        "process identity", "discovery", "declaration", "neutral turn", "repeat", "wrong source", "native discovery",
        *(f"regenerated: {name}" for name in CONTROLS))),
    *((PACKAGE, name) for name in (
        "generated", *(f"stale: {name}" for name in STALE), *(f"regenerated: {name}" for name in CONTROLS),
        "trial validation", "trial scope", "shipping validation", "shipping manifest"))])
BASELINE_UNMEASURED = (
    "tool availability and dispatch, worker refusals and effects",
    "attribution, stored counts, vetoes, NaN, bytes and null inputs and reasoning on a real host: only their native controls "
    "in tests/test_sdk_host_native.py exist",
    "a real worker launch, dispatcher admission, model turn, gateway, reload, upgrade or rollback",
    "which process runs a native callback: only whether Hermes itself imported the package",
    "network use of the manifest and validate commands, and of the native package in the plugin host; every other process refuses it",
    "whether the environment of the Hermes checkout still equals its lock file, and ignored files in either checkout")


def _manifest_cases(fixture: Fixture, contract: Any, trial: Path, wrong: dict[str, Path]) -> Iterator[Case]:
    names, hooks = contract.NAMES, contract.HOOKS
    matches = {"exit": 0, "said": "plugin.yaml matches the SDK declarations", "written": False}
    stale = {"nothing declared": ([], []), "a tool missing": (names[1:], hooks),
             "a tool added": ([*names, "factonio_spawn_arena"], hooks), "a hook missing": (names, hooks[1:])}
    for name, fields in STALE.items():
        lists = "".join(f"provides_{kind}: {json.dumps(listed)}\n" for kind, listed in zip(("tools", "hooks"), stale[name], strict=True))
        (trial / "plugin.yaml").write_text(MANIFEST + lists, encoding="utf-8")
        yield case(PACKAGE, f"stale: {name}", "manifest --check on the trial",
                   {"exit": 1, "said": f"Plugin manifest: Stale provides_{fields}. Run `hermes plugins manifest <plugin>`.",
                    "written": False}, lambda: fixture.manifest(trial, "--check"))

    def generated(directory: Path) -> dict[str, Any]:
        (directory / "plugin.yaml").write_text(MANIFEST, encoding="utf-8")
        made = fixture.manifest(directory)
        listed = (directory / "plugin.yaml").read_text(encoding="utf-8").removeprefix(MANIFEST)
        return {"generated": made["exit"] == 0 and made["written"], "check": fixture.manifest(directory, "--check"),
                "the reviewed names": " ".join(listed.split()) == contract._listed(names, hooks)}

    yield case(PACKAGE, "generated", "manifest, then manifest --check, on the trial",
               {"generated": True, "check": matches, "the reviewed names": True}, lambda: generated(trial))
    for name, directory in wrong.items():
        yield case(PACKAGE, f"regenerated: {name}", "the same on a wrong declaration, which Hermes alone accepts",
                   {"generated": True, "check": matches, "the reviewed names": CONTROLS[name] == "RELAXED"},
                   partial(generated, directory))


@dataclass
class _Mode:
    """What one mode shows. The first run of the trial serves every case that does not need a new process."""

    fixture: Fixture
    contract: Any
    mode: str
    facade: Path
    run: Optional[tuple[Any, Any, dict[str, Any]]] = None

    def first(self) -> tuple[Any, Any, dict[str, Any]]:
        if self.run is None:
            raise EvidenceError("the trial was not identified")
        return self.run

    def identity(self) -> Any:
        self.run = self.fixture.trial(self.facade, self.mode)
        return self.run[2]["relation"]

    def drift(self, probe: dict[str, Any]) -> list[str]:
        return list(self.contract._drift(registered(probe), self.contract.CONTRACT))

    def declaration(self) -> dict[str, Any]:
        probe = self.first()[0]
        found = registered(probe)
        return {"tools": sorted(found["tools"]), "hooks": found["hooks"], "differences": self.drift(probe)}

    def neutral(self) -> dict[str, Any]:
        probe, notes, _ = self.first()
        return {"directives": probe["directives"],
                "reports": [[note["hook"], note["outcome"]] for note in notes if note["event"] == "delivered"]}

    def repeated(self) -> bool:
        before, again = self.first(), self.fixture.trial(self.facade, self.mode)
        if before[2]["hermes_pid"] == again[2]["hermes_pid"]:
            raise EvidenceError("not a new process")
        return bool(repeatable(*before[:2]) == repeatable(*again[:2]))

    def regenerated(self, directory: Path) -> list[str]:
        return self.drift(self.fixture.trial(directory, self.mode)[0])

    def misled(self) -> str:
        try:
            self.fixture.trial(self.facade, self.mode, self.fixture.scratch / "decoy")
        except EvidenceError as exc:
            return str(exc.args[0])
        return "accepted"

    def native(self) -> dict[str, Any]:
        probe, _ = self.fixture.discover(self.fixture.package, self.mode)
        from_roots("Hermes", probe["origins"], self.fixture.roots(probe))
        found = registered(probe)
        return {"plugins": probe["plugins"], "tools": sorted(found["tools"]), "hooks": sorted(set(found["hooks"])),
                "imported by Hermes itself": probe["plugin_imported_here"], "plugin host": probe["plugin_host_pid"] is not None}


def _mode_cases(fixture: Fixture, contract: Any, mode: str, trial: Path, wrong: dict[str, Path],
                processes: dict[str, Any]) -> Iterator[Case]:
    import hermes_yaml  # Hermes's own reader

    seen = _Mode(fixture, contract, mode, trial)
    yield case(mode, "process identity", "the trial, loaded and called by Hermes", RELATIONS[mode], seen.identity)
    processes[mode] = seen.run[2] if seen.run else None
    yield case(mode, "discovery", "the plugins that Hermes did not bring itself", ALONE, lambda: seen.first()[0]["plugins"])
    yield case(mode, "declaration", "what is registered, and how names, schemas and hooks differ from the fixed contract",
               {"tools": contract.NAMES, "hooks": contract.HOOKS, "differences": []}, seen.declaration)
    yield case(mode, "neutral turn", "one turn start with text history, outside any worker",
               {"directives": [], "reports": [["pre_llm_call", "no SDK worker evidence"]]}, seen.neutral)
    yield case(mode, "repeat", "the same in a new home: equal but for process IDs and paths", True, seen.repeated)
    for name, directory in wrong.items():
        yield case(mode, f"regenerated: {name}", "a wrong declaration with its own manifest: differences from the fixed contract",
                   getattr(contract, CONTROLS[name])[name][1], partial(seen.regenerated, directory))
    yield case(mode, "wrong source", "the trial with an equal copy of the adapter from another directory",
               "wrong source: the plugin process imported factonio from another place", seen.misled)
    declared = hermes_yaml.safe_load((fixture.package / "plugin.yaml").read_text(encoding="utf-8"))
    yield case(mode, "native discovery", "the unmodified package alone, against its own plugin.yaml", {
        "plugins": ALONE, "tools": sorted(declared["provides_tools"]), "hooks": sorted(declared["provides_hooks"]),
        "imported by Hermes itself": mode == "in_process", "plugin host": mode == "host"}, seen.native)


def _package_cases(fixture: Fixture, trial: Path) -> Iterator[Case]:
    reviewed = json.loads((fixture.package / advisory.BASELINE).read_text(encoding="utf-8"))
    facade = {"checks": [name for name in reviewed["checks"] if name != "desktop surface"], "sdk_findings": {EXPORT: 1}}
    total = sum(reviewed["sdk_findings"].values())

    def scope() -> dict[str, Any]:
        _, notes, _ = fixture.trial(trial, "in_process")
        source = fixture.package.resolve()
        origins = next(note["origins"] for note in notes if note["event"] == "loaded")
        outside = {Path(path).resolve().relative_to(source).as_posix() for name, path in origins.items()
                   if name.partition(".")[0] == "factonio"}
        hidden = [finding for finding in reviewed["sdk_findings"] if finding.partition(" ")[0] in outside]
        return {"inspected": sorted(advisory.python_files(trial)), "loads Factonio modules from outside": bool(outside),
                "some with reviewed findings": bool(hidden)}

    def accepts(package: dict[str, Any], findings: int) -> dict[str, Any]:
        return {"ordinary": {"exit": 0, "state": "pass", "checks": len(package["checks"])},
                "strict": {"exit": 1, "reviewed": findings, "new": [], "gone": []}}

    given = "validate --json, without and with --require-sdk"
    yield case(PACKAGE, "trial validation", f"{given}, on the trial with its generated manifest", accepts(facade, 1),
               lambda: validated(*fixture.validate(trial), facade, str(trial)),
               "Hermes's static check does not take `plugin = trial(...)` for an SDK export, although Hermes loads it")
    yield case(PACKAGE, "trial scope", "the files that validation reads, and the modules that the trial loads",
               {"inspected": ["__init__.py"], "loads Factonio modules from outside": True, "some with reviewed findings": True}, scope,
               "validating the trial covers its one file, not the Factonio modules it loads, which still use native Hermes")
    yield case(PACKAGE, "shipping validation", f"{given}, on the unmodified package", accepts(reviewed, total),
               lambda: validated(*fixture.validate(fixture.package), reviewed, str(fixture.package)),
               f"the shipping package is not SDK compliant: exactly the {total} reviewed findings")
    yield case(PACKAGE, "shipping manifest", "manifest --check on the unmodified package",
               {"exit": 1, "said": f"Plugin manifest: {NATIVE}", "written": False},
               lambda: fixture.manifest(fixture.package, "--check"),
               "the shipping package registers natively, so Hermes has no SDK declaration to compare its manifest with")


def baseline(fixture: Fixture, processes: dict[str, Any]) -> Iterator[Case]:
    from tests import sdk_contract as contract  # needs the SDK

    if contract.HERMES != fixture.hermes:
        raise EvidenceError("the contract was read with another Hermes")
    shutil.copytree(fixture.package / "src", fixture.scratch / "decoy")
    trial = fixture.facade("trial", TRIAL)
    wrong = {name: fixture.facade(name, contract.VARIANT + getattr(contract, group)[name][0]) for name, group in CONTROLS.items()}
    yield from _manifest_cases(fixture, contract, trial, wrong)
    for mode in MODES:
        yield from _mode_cases(fixture, contract, mode, trial, wrong, processes)
    yield from _package_cases(fixture, trial)


@dataclass(frozen=True)
class Suite:
    cases: Callable[[Fixture, dict[str, Any]], Iterator[Case]]
    plan: Counter[tuple[str, str]]
    unmeasured: tuple[str, ...]


SUITES = {"baseline": Suite(baseline, BASELINE_PLAN, BASELINE_UNMEASURED)}


# --- command ----------------------------------------------------------------------------------------------------------


def identify(hermes: Path, scratch: Path) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Both revisions, and why they are not the clean and supported code that a run needs."""
    candidate, host = (advisory.checkout(root, untracked="normal") for root in (ROOT, hermes))
    if host["revision"] in RELEASES and not host["problem"]:  # nothing is imported from any other code
        host = advisory.inspect_host(hermes, scratch, Fixture(hermes, scratch, ROOT).environment())
    # Without the paths of whatever else was found on this machine.
    problems = [f"{name}: {side['problem'].partition(': /')[0]}" for name, side in (("Factonio", candidate), ("Hermes", host))
                if side["problem"]]
    if host["revision"] not in RELEASES:
        problems.append(f"Hermes: not a reviewed release ({', '.join(RELEASES.values())})")
    if Path(sys.prefix).resolve() != (hermes / ".venv").resolve():
        problems.append("Hermes: use the .venv/bin/python of this checkout")
    return candidate, host, problems


def measure(suite: Suite, hermes: Path, scratch: Path) -> dict[str, Any]:
    candidate, host, problems = identify(hermes, scratch)
    cases: list[Case] = []
    processes: dict[str, Any] = {}
    if not problems:
        package = scratch / "package"
        advisory.bench_discovery.export_revision(candidate["revision"], package)
        sys.path.insert(0, str(hermes))
        cases.extend(suite.cases(Fixture(hermes, scratch, package), processes))
        problems = [f"{name}: changed during the run" for name, before, root in (("Factonio", candidate, ROOT), ("Hermes", host, hermes))
                    if advisory.checkout(root, untracked="normal") != {"revision": before["revision"], "problem": ""}]
    evidence, diagnostics = verdict(cases, suite.plan, problems)
    shown = {section: {c.name: {"given": c.given, "expected": c.expected, "observed": c.observed, "result": c.result}
                       for c in cases if c.section == section} for section in (*MODES, PACKAGE)}
    return {"evidence": evidence, "factonio": {"revision": candidate["revision"]},
            "hermes": {"revision": host["revision"], "release": RELEASES.get(host["revision"]), "sdk_version": host.get("sdk_version")},
            **{mode: {"process": processes.get(mode), "cases": shown[mode]} for mode in MODES}, PACKAGE: {"cases": shown[PACKAGE]},
            "blockers": [f"{c.section} / {c.name}: {c.blocks}" for c in cases if c.blocks],
            "not_measured": list(suite.unmeasured), "diagnostics": diagnostics}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--hermes", type=Path, required=True, help="clean Git checkout of a reviewed Hermes release")
    parser.add_argument("--suite", choices=sorted(SUITES), required=True)
    args = parser.parse_args(argv)
    hermes = args.hermes.resolve()
    scratch = advisory.bench_discovery.disposable_root()
    try:
        found = measure(SUITES[args.suite], hermes, scratch)
    except Exception as exc:  # a broken run is no evidence, and says so in the same form
        found = {"evidence": "no_result", "diagnostics": [f"the check itself broke: {type(exc).__name__}: {exc}"]}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    command = shlex.join([str(hermes / ".venv/bin/python"), "-B", "tests/check_sdk_host.py", "--hermes", str(hermes),
                          "--suite", args.suite])
    print(json.dumps({"suite": args.suite, "cutover": "blocked", "reproduce": command, **found}, indent=2))
    return int(found["evidence"] != "complete")


if __name__ == "__main__":
    sys.exit(main())
