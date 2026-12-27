"""What real Hermes hosts do with the SDK trial (#770). Opt-in, never part of the test suite or the advisory.

    "$H/.venv/bin/python" -B tests/check_sdk_host.py --hermes "$H" --suite baseline  # or reads, observers, writes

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
import pwd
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
WITNESS = "witness"
MARKERS = ("Use both.", "Which cases")  # the synthetic answer and question of `tests.test_guarded_resume`

EvidenceError = advisory.EvidenceError


class WrongSource(EvidenceError):
    """Code came from another place than the examined one."""


class Refused(Exception):
    """The examined code could not be loaded. That is an outcome, with its reason, and not missing evidence."""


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


def same(observed: Any, expected: Any) -> bool:
    """Equal with the same JSON types: 1, 1.0 and true differ."""
    return json.dumps(observed, sort_keys=True) == json.dumps(expected, sort_keys=True)


def record(value: Any, what: str, **fields: tuple[type, ...]) -> dict[str, Any]:
    """What the probe, the witness or a plugin wrote down, if it holds these fields with exactly these JSON types. Names the
    wrong fields and never what they hold."""
    if not isinstance(value, dict):
        raise EvidenceError(f"{what} is malformed: no record")
    if wrong := sorted(name for name, kinds in fields.items() if name not in value or type(value[name]) not in kinds):
        raise EvidenceError(f"{what} is malformed: {', '.join(wrong)}")
    return value


def texts(value: Any, what: str) -> list[str]:
    if type(value) is not list or any(type(item) is not str for item in value):
        raise EvidenceError(f"{what} is malformed: no list of texts")
    return value


def parts(expected: dict[str, Any], looks: dict[str, Callable[[], Any]]) -> dict[str, Any]:
    """Each part by its own look, whatever happens to the others. A part without evidence shows why in its place. It leaves
    the whole without evidence, unless a part that was measured is wrong: that failure must not be lost."""
    found, missing = dict[str, Any](), dict[str, str]()
    for name, look in looks.items():
        try:
            found[name] = look()
        except EvidenceError as exc:
            missing[name] = str(exc)
            found[name] = {NO_EVIDENCE: missing[name]}
    if missing and all(same(found[name], expected[name]) for name in looks if name not in missing):
        raise EvidenceError(*dict.fromkeys(missing.values()))
    return found


def without_paths(text: str, roots: list[tuple[str, Path]]) -> str:
    """``text`` with a name for each of these directories, in this order, also where a link leads to one."""
    for name, root in roots:
        for path in sorted({str(root), str(root.resolve())}, key=len, reverse=True):
            text = text.replace(path, f"<{name}>")
    return text


def private(text: str, roots: list[tuple[str, Path]]) -> str:
    """``text`` without these directories, the homes of this process and its user, and what the fixtures' owner was asked and answered."""
    homes = [(name, Path(os.environ[name])) for name in ("HERMES_HOME", "HOME") if os.environ.get(name)] + [("user", Path(pwd.getpwuid(os.getuid()).pw_dir))]
    text = without_paths(text, [*roots, *(home for home in homes if len(home[1].parts) > 1)])
    for marker in MARKERS:
        text = text.replace(marker, "<answer>")
    return text


def case(section: str, name: str, given: str, expected: Any, observe: Callable[[], Any], blocks: str = "") -> Case:
    """One observation against its fixed expectation. What cannot be observed is no evidence, whatever was expected."""
    try:
        observed = observe()
    except Refused as exc:
        return Case(section, name, given, expected, str(exc), UNEXPECTED)
    except EvidenceError as exc:
        return Case(section, name, given, expected, "; ".join(map(str, exc.args)), NO_EVIDENCE)
    good = same(observed, expected)
    return Case(section, name, given, expected, observed, EXPECTED if good else UNEXPECTED, blocks if good else "")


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
            raise WrongSource(f"wrong source: {place} imported {name.partition('.')[0]} from another place")


def accepted(probe: dict[str, Any]) -> None:
    """Pass on why Hermes did not load the plugin that it was given."""
    plugin = probe["plugins"].get("factonio")
    if not plugin or plugin["error"] or not plugin["enabled"]:
        raise Refused(f"Hermes did not load the plugin: {plugin['error'] or 'not enabled' if plugin else 'not discovered'}")


def network_use(probe: dict[str, Any], notes: list[dict[str, Any]]) -> list[str]:
    """The processes that refused a use of the network. A process is all that is known: not which code in it tried."""
    known = {probe.get("plugin_host_pid"): "the plugin host", probe.get("pid"): "the Hermes process"}
    pids = {*([probe.get("pid")] if probe["network"] else []), *(note.get("pid") for note in notes if note["event"] == "network")}
    return sorted("a process that did not identify itself" if pid is None else f"{known.get(pid, 'another process')} (pid {pid})"
                  for pid in pids)


def relation(mode: str, probe: dict[str, Any], notes: list[dict[str, Any]], roots: dict[str, Path]) -> dict[str, Any]:
    """Which process loaded and ran the plugin, by the process IDs that it and Hermes gave. Refuses any other mode, a
    missing or second load, and any other source."""
    loads = [note for note in notes if note["event"] == "loaded"]
    if len(loads) != 1:
        raise EvidenceError(f"the plugin recorded {len(loads)} loads instead of one")
    load = record(loads[0], "the plugin's own load", parent_pid=(int,), origins=(dict,))
    ran_in = {record(note, "a note of the plugin process", pid=(int,))["pid"] for note in notes}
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
    """The registered inventory in the shape of ``sdk_contract.CONTRACT``. Hermes keeps no record of some declarations,
    such as redaction patterns, so this alone never shows that there is nothing else: see `declared`."""
    ledger = probe["ledger"]
    if sorted(ledger.get("tool", [])) != sorted(probe["tools"]):
        raise EvidenceError("the tool registry and the plugin's own registrations differ")
    other = set(ledger) - {"tool", "hook", "middleware", "tool_override_policy", "on_unload"}  # Hermes adds the last two
    return {"hooks": sorted(ledger.get("hook", [])), "middleware": sorted(ledger.get("middleware", [])),
            "other": sorted(other), "tools": probe["tools"]}


def declared(notes: list[dict[str, Any]]) -> dict[str, Any]:
    """What the exported plugin's public properties hold, in the same shape, as its own process read them. Of a tool: its
    name, toolset, schema, summary, emoji, required environment and default platforms. Not whether it has an availability
    check, which the ``reads`` suite looks at, nor which function it runs."""
    found = [note["declared"] for note in notes if note["event"] == "loaded" and "declared" in note]
    if len(found) != 1:
        raise EvidenceError("the plugin process did not say what the plugin declares")
    return record(found[0], "what the plugin declares", hooks=(list,), middleware=(list,), other=(list,), tools=(dict,))


def repeatable(probe: dict[str, Any], notes: list[dict[str, Any]]) -> Any:
    """A run without what must differ from the next one: process IDs and the home."""
    varies = {"pid", "plugin_host_pid", "parent_pid", "origins", "plugin_root"}
    modules = [sorted(note.get("origins", ())) for note in notes]
    return [{key: value for key, value in item.items() if key not in varies} for item in (probe, *notes)], modules


def _answered(run: Any, package: str) -> list[dict[str, Any]]:
    """The checks of a validation that finished, or why there are none."""
    try:
        return list(advisory.checks_of(run, "validation"))
    except EvidenceError as exc:
        said = (run.stderr.strip().splitlines() or ["nothing on stderr"])[-1].replace(package, "<package>")
        raise EvidenceError(f"{exc.args[0].partition('; see ')[0]}: {said[:200]}") from exc


def _failures(rows: list[dict[str, Any]], package: str) -> list[str]:
    """The failed checks other than SDK findings, unless none of them decided anything."""
    failed = [row for row in rows if not row["ok"] and row["name"] != advisory.SDK_CHECK]
    if all(row["detail"].startswith(advisory.NO_OUTCOME) for row in failed):
        return []
    return [f"{row['name']}: {row['detail']}".replace(package, "<package>") for row in failed]


def ordinary_result(run: Any, reviewed: dict[str, Any], package: str) -> dict[str, Any]:
    """The ordinary validation by the advisory's rules."""
    rows = _answered(run, package)
    state = advisory.ordinary_section(run, reviewed).state
    return {"exit": run.exit, "state": state, "checks": len(rows), "failed": _failures(rows, package)}


def strict_result(strict: Any, ordinary: Any, reviewed: dict[str, Any], package: str) -> dict[str, Any]:
    """The strict validation by the advisory's rules, its findings compared with the reviewed ones in both directions.

    What it measured to be different counts by itself. Only a result without a difference also needs an inspection of the
    whole package and an ordinary validation that agrees."""
    failed = _failures(_answered(strict, package), package)
    sdk = advisory.section(advisory.sdk_section, strict, strict, reviewed, package)
    if not (failed or sdk.new or sdk.gone):
        sdk = advisory.sdk_section(strict, ordinary, reviewed, package)
    return {"exit": strict.exit, "failed": failed, "reviewed": len(sdk.known), "new": list(sdk.new), "gone": list(sdk.gone),
            **({"findings not compared": sdk.detail} if sdk.state == "no_evidence" else {})}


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
# Every public property of the declaration counts, so one that this file does not know is reported and not missed.
TAIL = """
def _declared():
    kinds = {name for name in dir(type(plugin)) if isinstance(getattr(type(plugin), name), property) and getattr(plugin, name)}
    options = [f"{tool.name}.{name}" for tool in plugin.tools for name in ("summary", "emoji", "requires_env", "default_platforms")
               if getattr(tool, name)]
    return {"hooks": sorted(item.hook.name for item in plugin.subscriptions),
            "middleware": sorted(item.target.name for item in plugin.wrappers),
            "other": sorted(kinds - {"tools", "subscriptions", "wrappers"}) + options,
            "tools": {tool.name: {"toolset": tool.toolset, **tool.schema} for tool in plugin.tools}}

_note("loaded", declared=_declared(), origins={"plugin": __file__, **{
    name: getattr(module, "__file__", None) for name, module in list(sys.modules.items())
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
        return self.probed(self.environment(source), directory, mode)

    def beside(self, home: Path, name: str, source: str) -> None:
        """Install this file of ``tests/`` as a plugin of its own. One under ``model-providers`` is a provider."""
        plugin, kind = home / "plugins" / name, "kind: model-provider\n" if "/" in name else ""
        plugin.mkdir(parents=True)
        shutil.copy(self.package / "tests" / source, plugin / "__init__.py")
        (plugin / "plugin.yaml").write_text(MANIFEST.replace("factonio", plugin.name) + kind, encoding="utf-8")

    def probed(self, env: dict[str, str], directory: Path, mode: str, steps: Optional[list[Any]] = None,
               settings: str = "", probe_file: str = "host_probe.py",
               others: Optional[dict[str, str]] = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """The same in the home that ``env`` names, whose plugins and configuration are replaced. With ``steps``, the
        probe then takes them, beside the witness and any ``others``, which are plugins and their files."""
        home = Path(env["HERMES_HOME"])
        plugin, noted = home / "plugins" / "factonio", home / NOTES
        out, planned = (Path(env["TMPDIR"]) / name for name in ("probe.json", "steps.json"))
        shutil.rmtree(home / "plugins", ignore_errors=True)
        for old in (noted, out):
            old.unlink(missing_ok=True)
        shutil.copytree(directory, plugin)
        added = {} if steps is None else {WITNESS: "host_witness.py", **(others or {})}
        for name, source in added.items():
            self.beside(home, name, source)
        if steps is not None:
            planned.write_text(json.dumps(steps), encoding="utf-8")
        (home / "config.yaml").write_text(
            f"plugins:\n  enabled: [{', '.join(['factonio', *added])}]\n  isolation: {mode}\n"
            f"  load_timeout_seconds: 300\nsecurity:\n  allow_lazy_installs: false\n{settings}", encoding="utf-8")
        run = execute([sys.executable, "-B", str(self.package / "tests" / probe_file), str(out),
                       *([str(planned)] if steps is not None else [])], self.scratch, env)
        if run.exit != 0:
            said = self.shown((run.stderr.strip().splitlines() or ["no output"])[-1], env)
            raise EvidenceError(f"no result from Hermes (exit {run.exit}): {said[:200]}")
        try:
            probe = json.loads(out.read_text(encoding="utf-8"))
            notes = [json.loads(line) for line in noted.read_text(encoding="utf-8").splitlines()] if noted.exists() else []
        except (OSError, ValueError) as exc:
            raise EvidenceError(f"unreadable result from Hermes: {type(exc).__name__}") from exc
        record(probe, "the result from Hermes", network=(list,))
        for note in notes:
            record(note, "a note of the plugin process", event=(str,))
        if used := network_use(probe, notes):
            raise EvidenceError(f"something tried to use the network in {', '.join(used)}; which code did is not known")
        record(probe, "the result from Hermes", plugins=(dict,), origins=(dict,))
        for found in probe["plugins"].values():
            error = record(found, "a plugin in the result from Hermes", error=(str, type(None)))["error"]
            found["error"] = error and self.shown(error, env)
        probe["plugin_root"] = str(plugin)
        from_roots("Hermes", probe["origins"], self.roots(probe))
        return probe, notes

    def shown(self, text: str, env: dict[str, str]) -> str:
        """``text`` without where this machine keeps the installation that ``env`` names. Its home need not be in ``scratch``."""
        return without_paths(text, [("scratch", self.scratch), *((name, Path(env[name])) for name in ("HOME", "HERMES_HOME")), ("hermes", self.hermes)])

    def roots(self, probe: dict[str, Any]) -> dict[str, Path]:
        return {"hermes_cli": self.hermes, "hermes_sdk": self.hermes, "factonio": self.package / "src",
                "plugin": Path(probe["plugin_root"])}

    def trial(self, directory: Path, mode: str, source: Optional[Path] = None) -> tuple[Any, Any, dict[str, Any]]:
        """`discover` for a facade that Hermes loads, with its proven process."""
        return self.identified(mode, *self.discover(directory, mode, source))

    def identified(self, mode: str, probe: dict[str, Any], notes: list[dict[str, Any]]) -> tuple[Any, Any, dict[str, Any]]:
        accepted(probe)
        return probe, notes, relation(mode, probe, notes, self.roots(probe))


# --- the baseline suite -----------------------------------------------------------------------------------------------

EXPORT = "__init__.py export plugin = hermes_sdk.Plugin() instead of legacy register(ctx)"
NATIVE = "Export a module-level hermes_sdk.Plugin as 'plugin' instead of register(ctx)"
# Declarations of `sdk_contract` that are wrong although a manifest generated from them matches.
CONTROLS = {"extra": "WRONG", "extra hook": "WRONG", "recording by default": "RELAXED", "a judge allowed": "RELAXED"}
# More that a trial must not declare, added to the right declaration. Then the differences from the fixed contract that the
# plugin's own declaration shows, and those that Hermes's registrations show.
EXTRAS = {
    "setup": ("\n@plugin.setup\ndef started(ctx):\n    _note('setup')\n", ["other"], []),
    "redaction": ("plugin.redaction_patterns(['synthtok-[a-z]{10}'])\n", ["other"], []),
    "another tool name": ("\ndef other_tool(call: ToolCall) -> str:\n    'Synthetic.'\n    return ''\n\nkeep(other_tool)\n",
                          ["tools.other_tool"], ["tools.other_tool"])}
STALE = {"nothing declared": "tools, provides_hooks", "a tool missing": "tools", "a tool added": "tools", "a hook missing": "hooks"}
ALONE = {"factonio": {"source": "user", "enabled": True, "error": None}}
BASELINE_PLAN = Counter([
    *((mode, name) for mode in MODES for name in (
        "discovery", "process identity", "declaration", "registration", "neutral turn", "repeat", "wrong source", "native discovery",
        *(f"regenerated: {name}" for name in (*CONTROLS, *EXTRAS)))),
    *((PACKAGE, name) for name in (
        "trial import", "generated", *(f"stale: {name}" for name in STALE),
        *(f"regenerated: {name}" for name in (*CONTROLS, *EXTRAS)), "trial ordinary validation", "trial strict validation",
        "trial scope", "shipping ordinary validation", "shipping strict validation", "shipping manifest"))])
BASELINE_UNMEASURED = (
    "tool availability and dispatch, worker refusals and effects: see --suite reads",
    "attribution, stored counts, vetoes, NaN, bytes and null inputs and reasoning on a real host: only their native controls "
    "in tests/test_sdk_host_native.py exist",
    "a real worker launch, dispatcher admission, model turn, gateway, reload, upgrade or rollback",
    "which process runs a native callback: only whether Hermes itself imported the package",
    "network use of the manifest and validate commands, and of the native package in the plugin host; every other process refuses it",
    "whether the environment of the Hermes checkout still equals its lock file, and ignored files in either checkout")


@dataclass(frozen=True)
class Wrong:
    """A wrong declaration whose own regenerated manifest matches it."""

    facade: Path
    reviewed_names: bool  # whether that manifest still lists what the trial's does
    differences: dict[str, list[str]]


def _wrong(fixture: Fixture, contract: Any) -> dict[str, Wrong]:
    made = {}
    for name, group in CONTROLS.items():
        source, found = getattr(contract, group)[name]
        made[name] = Wrong(fixture.facade(name, contract.VARIANT + source), group == "RELAXED", {"declared": found, "registered": found})
    for name, (source, told, held) in EXTRAS.items():
        facade = fixture.facade(name, contract.VARIANT + contract.KEEP + source)
        made[name] = Wrong(facade, not held, {"declared": told, "registered": held})
    return made


def _manifest_cases(fixture: Fixture, contract: Any, trial: Path, wrong: dict[str, Wrong]) -> Iterator[Case]:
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
        if made["exit"] != 0 or not made["written"]:
            return {"generated": False, "said": made["said"]}
        listed = (directory / "plugin.yaml").read_text(encoding="utf-8").removeprefix(MANIFEST)
        return {"generated": True, "check": fixture.manifest(directory, "--check"),
                "the reviewed names": " ".join(listed.split()) == contract._listed(names, hooks)}

    yield case(PACKAGE, "generated", "manifest, then manifest --check, on the trial",
               {"generated": True, "check": matches, "the reviewed names": True}, lambda: generated(trial))
    for name, control in wrong.items():
        yield case(PACKAGE, f"regenerated: {name}", "the same on a wrong declaration, which Hermes alone accepts",
                   {"generated": True, "check": matches, "the reviewed names": control.reviewed_names},
                   partial(generated, control.facade))


@dataclass
class _Mode:
    """What one mode shows. The first run of the trial serves every case that does not need a new process."""

    fixture: Fixture
    contract: Any
    mode: str
    facade: Path
    found: Optional[tuple[dict[str, Any], list[dict[str, Any]]]] = None
    run: Optional[tuple[Any, Any, dict[str, Any]]] = None
    missing: str = "the trial was not identified"

    def first(self) -> tuple[Any, Any, dict[str, Any]]:
        if self.run is None:
            raise EvidenceError(self.missing)
        return self.run

    def discovery(self) -> Any:
        self.found = self.fixture.discover(self.facade, self.mode)
        return self.found[0]["plugins"]

    def identity(self) -> Any:
        if self.found is None:
            raise EvidenceError(self.missing)
        try:
            self.run = self.fixture.identified(self.mode, *self.found)
        except Refused as exc:  # the outcome of the discovery; the rest has nothing to look at
            self.missing = str(exc)
            raise EvidenceError(self.missing) from exc
        return self.run[2]["relation"]

    def drift(self, inventory: dict[str, Any]) -> list[str]:
        return list(self.contract._drift(inventory, self.contract.CONTRACT))

    def compared(self, inventory: dict[str, Any]) -> dict[str, Any]:
        return {"tools": sorted(inventory["tools"]), "hooks": inventory["hooks"], "other": inventory["other"],
                "differences": self.drift(inventory)}

    def neutral(self) -> dict[str, Any]:
        probe, notes, _ = self.first()
        delivered = [record(note, "the note 'delivered'", hook=(str,), outcome=(str,)) for note in notes if note["event"] == "delivered"]
        return {"directives": probe["directives"], "reports": [[note["hook"], note["outcome"]] for note in delivered]}

    def repeated(self) -> bool:
        before, again = self.first(), self.fixture.trial(self.facade, self.mode)
        if before[2]["hermes_pid"] == again[2]["hermes_pid"]:
            raise EvidenceError("not a new process")
        return bool(repeatable(*before[:2]) == repeatable(*again[:2]))

    def regenerated(self, directory: Path) -> dict[str, list[str]]:
        probe, notes, _ = self.fixture.trial(directory, self.mode)
        return {"declared": self.drift(declared(notes)), "registered": self.drift(registered(probe))}

    def misled(self) -> str:
        try:
            self.fixture.trial(self.facade, self.mode, self.fixture.scratch / "decoy")
        except WrongSource as exc:
            return str(exc)
        return "accepted"

    def native(self) -> dict[str, Any]:
        probe, _ = self.fixture.discover(self.fixture.package, self.mode)
        found = registered(probe)
        return {"plugins": probe["plugins"], "tools": sorted(found["tools"]), "hooks": sorted(set(found["hooks"])),
                "imported by Hermes itself": probe["plugin_imported_here"], "plugin host": probe["plugin_host_pid"] is not None}


def _mode_cases(fixture: Fixture, contract: Any, mode: str, trial: Path, wrong: dict[str, Wrong],
                processes: dict[str, Any]) -> Iterator[Case]:
    import hermes_yaml  # Hermes's own reader

    seen = _Mode(fixture, contract, mode, trial)
    yield case(mode, "discovery", "the plugins that Hermes did not bring itself", ALONE, seen.discovery)
    yield case(mode, "process identity", "the trial, loaded and called by Hermes", RELATIONS[mode], seen.identity)
    processes[mode] = seen.run[2] if seen.run else None
    reviewed = {"tools": contract.NAMES, "hooks": contract.HOOKS, "other": [], "differences": []}
    yield case(mode, "declaration", "the exported plugin's public properties, and how they differ from the fixed contract: tools without their "
               "availability checks and functions, hooks and every other kind", reviewed,
               lambda: seen.compared(declared(seen.first()[1])))
    yield case(mode, "registration", "what Hermes registered for it, and how that differs from the fixed contract", reviewed,
               lambda: seen.compared(registered(seen.first()[0])))
    yield case(mode, "neutral turn", "one turn start with text history, outside any worker",
               {"directives": [], "reports": [["pre_llm_call", "no SDK worker evidence"]]}, seen.neutral)
    yield case(mode, "repeat", "the same in a new home: equal but for process IDs and paths", True, seen.repeated)
    for name, control in wrong.items():
        yield case(mode, f"regenerated: {name}", "a wrong declaration with its own manifest: differences from the fixed contract",
                   control.differences, partial(seen.regenerated, control.facade))
    yield case(mode, "wrong source", "the trial with an equal copy of the adapter from another directory",
               "wrong source: the plugin process imported factonio from another place", seen.misled)
    native = hermes_yaml.safe_load((fixture.package / "plugin.yaml").read_text(encoding="utf-8"))
    yield case(mode, "native discovery", "the unmodified package alone, against its own plugin.yaml", {
        "plugins": ALONE, "tools": sorted(native["provides_tools"]), "hooks": sorted(native["provides_hooks"]),
        "imported by Hermes itself": mode == "in_process", "plugin host": mode == "host"}, seen.native)


def _package_cases(fixture: Fixture, trial: Path) -> Iterator[Case]:
    reviewed = json.loads((fixture.package / advisory.BASELINE).read_text(encoding="utf-8"))
    facade = {"checks": [name for name in reviewed["checks"] if name != "desktop surface"], "sdk_findings": {EXPORT: 1}}
    total = sum(reviewed["sdk_findings"].values())

    def scope(strict: Any) -> dict[str, Any]:
        named = {row["detail"].partition(":")[0].partition(" ")[0] for row in _answered(strict, str(trial))
                 if row["name"] == advisory.SDK_CHECK and not row["ok"]}
        _, notes, _ = fixture.trial(trial, "in_process")
        source = fixture.package.resolve()
        origins = next(note["origins"] for note in notes if note["event"] == "loaded")
        outside = {Path(path).resolve().relative_to(source).as_posix() for name, path in origins.items()
                   if name.partition(".")[0] == "factonio"}
        hidden = [finding for finding in reviewed["sdk_findings"] if finding.partition(" ")[0] in outside]
        return {"Python files in the package": sorted(advisory.python_files(trial)), "files named by its strict findings": sorted(named),
                "loads Factonio modules from outside": bool(outside), "some with reviewed findings": bool(hidden)}

    def validations(name: str, package: Path, rules: dict[str, Any], blocks: str) -> Iterator[Case]:
        """Both, each with its own result, whatever happens to the other."""
        ordinary, strict = fixture.validate(package)
        strictly[name] = strict
        yield case(PACKAGE, f"{name} ordinary validation", f"validate --json on {given[name]}",
                   {"exit": 0, "state": "pass", "checks": len(rules["checks"]), "failed": []},
                   lambda: ordinary_result(ordinary, rules, str(package)))
        yield case(PACKAGE, f"{name} strict validation", f"validate --json --require-sdk on {given[name]}",
                   {"exit": 1, "failed": [], "reviewed": sum(rules["sdk_findings"].values()), "new": [], "gone": []},
                   lambda: strict_result(strict, ordinary, rules, str(package)), blocks)

    strictly: dict[str, Any] = {}
    given = {"trial": "the trial with its generated manifest", "shipping": "the unmodified package"}
    yield from validations("trial", trial, facade,
                           "Hermes's static check does not take `plugin = trial(...)` for an SDK export, although Hermes loads it")
    yield case(PACKAGE, "trial scope", "the files in the validated package, those that its strict findings name, and the modules it loads",
               {"Python files in the package": ["__init__.py"], "files named by its strict findings": ["__init__.py"],
                "loads Factonio modules from outside": True, "some with reviewed findings": True},
               lambda: scope(strictly["trial"]),
               "validating the trial reports nothing about the Factonio modules it loads, which still use native Hermes")
    yield from validations("shipping", fixture.package, reviewed,
                           f"the shipping package is not SDK compliant: exactly the {total} reviewed findings")
    yield case(PACKAGE, "shipping manifest", "manifest --check on the unmodified package",
               {"exit": 1, "said": f"Plugin manifest: {NATIVE}", "written": False},
               lambda: fixture.manifest(fixture.package, "--check"),
               "the shipping package registers natively, so Hermes has no SDK declaration to compare its manifest with")


def _imported() -> str:
    try:
        from factonio.entrypoints import agent_tools_sdk
    except Exception as exc:
        raise Refused(private(f"{type(exc).__name__}: {exc}", [])) from exc
    return agent_tools_sdk.__name__


def baseline(fixture: Fixture, processes: dict[str, Any]) -> Iterator[Case]:
    imported = case(PACKAGE, "trial import", "the module that declares the trial, with this Hermes", ADAPTER, _imported)
    yield imported
    if imported.result != EXPECTED:
        return  # the fixed contract imports it too, so there is nothing to compare with
    from tests import sdk_contract as contract  # needs the SDK

    if contract.HERMES != fixture.hermes:
        raise EvidenceError("the contract was read with another Hermes")
    shutil.copytree(fixture.package / "src", fixture.scratch / "decoy")
    trial = fixture.facade("trial", TRIAL)
    wrong = _wrong(fixture, contract)
    yield from _manifest_cases(fixture, contract, trial, wrong)
    for mode in MODES:
        yield from _mode_cases(fixture, contract, mode, trial, wrong, processes)
    yield from _package_cases(fixture, trial)


@dataclass(frozen=True)
class Suite:
    cases: Callable[[Fixture, dict[str, Any]], Iterator[Case]]
    plan: Counter[tuple[str, str]]
    unmeasured: tuple[str, ...]


def _reads() -> Suite:
    from tests import host_reads  # it uses this module

    return Suite(host_reads.reads, host_reads.PLAN, host_reads.UNMEASURED)


def _observers() -> Suite:
    from tests import host_observers  # it uses this module

    return Suite(host_observers.observers, host_observers.PLAN, host_observers.UNMEASURED)


def _writes() -> Suite:
    from tests import host_writes  # it uses this module

    return Suite(host_writes.writes, host_writes.PLAN, host_writes.UNMEASURED)


SUITES: dict[str, Callable[[], Suite]] = {
    "baseline": lambda: Suite(baseline, BASELINE_PLAN, BASELINE_UNMEASURED), "reads": _reads, "observers": _observers, "writes": _writes}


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


def _broke(exc: Exception) -> str:
    return f"the check itself broke: {type(exc).__name__}: {exc}"


def measure(suite: Suite, hermes: Path, scratch: Path) -> dict[str, Any]:
    candidate, host, problems = identify(hermes, scratch)
    cases: list[Case] = []
    processes: dict[str, Any] = {}
    broken = []
    if not problems:
        package = scratch / "package"
        try:
            advisory.bench_discovery.export_revision(candidate["revision"], package)
            sys.path.insert(0, str(hermes))
            for done in suite.cases(Fixture(hermes, scratch, package), processes):
                cases.append(done)  # one by one: what was measured stays when a later case breaks
        except Exception as exc:
            broken = [_broke(exc)]
        problems = [f"{name}: changed during the run" for name, before, root in (("Factonio", candidate, ROOT), ("Hermes", host, hermes))
                    if advisory.checkout(root, untracked="normal") != {"revision": before["revision"], "problem": ""}]
    evidence, diagnostics = verdict(cases, suite.plan, problems)
    if broken and evidence != "failed":
        evidence = "no_result"
    shown = {section: {c.name: {"given": c.given, "expected": c.expected, "observed": c.observed, "result": c.result}
                       for c in cases if c.section == section} for section in (*MODES, PACKAGE)}
    return {"evidence": evidence, "factonio": {"revision": candidate["revision"]},
            "hermes": {"revision": host["revision"], "release": RELEASES.get(host["revision"]), "sdk_version": host.get("sdk_version")},
            **{mode: {"process": processes.get(mode), "cases": shown[mode]} for mode in MODES}, PACKAGE: {"cases": shown[PACKAGE]},
            "blockers": [f"{c.section} / {c.name}: {c.blocks}" for c in cases if c.blocks],
            "not_measured": list(suite.unmeasured), "diagnostics": [*broken, *diagnostics]}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--hermes", type=Path, required=True, help="clean Git checkout of a reviewed Hermes release")
    parser.add_argument("--suite", choices=sorted(SUITES), required=True)
    args = parser.parse_args(argv)
    hermes = args.hermes.resolve()
    scratch = advisory.bench_discovery.disposable_root()
    try:
        found = measure(SUITES[args.suite](), hermes, scratch)
    except Exception as exc:  # a broken run is no evidence, and says so in the same form
        found = {"evidence": "no_result", "diagnostics": [_broke(exc)]}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    # What named a path in a way of its own, such as an import error. Only the command below may say where the checkout is.
    found = json.loads(private(json.dumps(found, ensure_ascii=False), [("scratch", scratch), ("hermes", hermes), ("factonio", ROOT)]))
    command = shlex.join([str(hermes / ".venv/bin/python"), "-B", "tests/check_sdk_host.py", "--hermes", str(hermes),
                          "--suite", args.suite])
    print(json.dumps({"suite": args.suite, "cutover": "blocked", "reproduce": command, **found}, indent=2))
    return int(found["evidence"] != "complete")


if __name__ == "__main__":
    from tests import check_sdk_host  # the copy that the suites import, so that there is one of each class

    sys.exit(check_sdk_host.main())
