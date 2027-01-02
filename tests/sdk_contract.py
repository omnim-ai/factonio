"""What the SDK trial's three tools and three hooks declare, checked against Hermes's own manifest command and fixed schemas.

Not named ``test_*.py``, like ``tests/sdk_status.py``: it needs a Hermes with ``hermes_sdk``. Run ``python3 -B -m unittest
-v tests.sdk_contract``; ``-k`` takes ``manifest_drift`` and ``schema_drift``. Manifests are generated only for disposable
plugins, never for this package. The generated evidence is printed past ``--buffer``, so the advisory keeps it in
``offline-tests.stdout``.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import hermes_cli
import hermes_sdk
from hermes_sdk import Plugin

from factonio.entrypoints import agent_tools_sdk, agent_tools_sdk_observers
from factonio.metrics.worker_observation import Observer
from tests._env import isolated_hermes_home
from tests._repo_fixtures import _tools
from tests.test_sdk_advisory import advisory

ROOT, HERMES = Path(__file__).resolve().parents[1], Path(hermes_cli.__file__).resolve().parents[1]
STATUS, PANEL, ARENA = "factonio_status", "factonio_evaluate_panel", "factonio_evaluate_arena"
NAMES = [ARENA, PANEL, STATUS]
HOOKS = ["post_api_request", "post_compaction", "pre_llm_call"]


def _text(description: str, **more: Any) -> dict[str, Any]:
    return {"type": "string", "description": description, **more}


def _tool(description: str, required: list[str], **properties: Any) -> dict[str, Any]:
    return {"toolset": "factonio", "description": description, "parameters": {
        "type": "object", "additionalProperties": False, "required": required, "properties": properties}}


def _listed(tools: list[str], hooks: list[str]) -> str:
    return " ".join(f"provides_{kind}: {' '.join(f'- {name}' for name in names)}"
                    for kind, names in (("tools", tools), ("hooks", hooks)) if names)


# Written out by hand, never derived from the declarations or from native.
CONTRACT: dict[str, Any] = {"hooks": HOOKS, "middleware": [], "other": [], "tools": {
    STATUS: _tool(
        "Inspect active Factonio Workstream Cards, Phase progress, registered Repositories, and resolved per-Phase "
        "provider/model assignments. With only verify_run_id: read one Verify started by factonio_spawn_verify (state "
        "running, pass or fail plus its result), changing nothing.", [],
        workstream=_text("Optional workstream filter."),
        repo=_text("Optional Repository slug to inspect per-Repository model overrides."),
        all={"type": "boolean", "default": False, "description": "Include Cards from all sessions."},
        verify_run_id=_text("Exact ID from a running factonio_spawn_verify reply; pass it with no other argument.")),
    PANEL: _tool(
        "Aggregate a rigor='high' Verification Panel's lanes (read-only from Kanban) into a fail-closed consensus: any "
        "reject -> reject, any inconclusive -> inconclusive, unfinished lanes -> pending, pass only when every lane "
        "passed, Behavior Check included, with Code Checks across >= 2 vendor families. Returns merge_allowed, "
        "per-Verdict lanes, disagreement_summary and aggregated findings from the recorded round. Records nothing.", ["record"],
        panel_id=_text("Panel id (vp_...) from factonio_spawn_verify."),
        workstream=_text("Workstream (latest Verification Panel when panel_id is omitted)."),
        change_id={"type": "integer", "minimum": 1,
                   "description": "Change number (latest Verification Panel when panel_id is omitted)."},
        branch=_text("Local branch target filter (latest local-branch Verification Panel when panel_id is omitted)."),
        record={"type": "boolean", "const": False, "description": "Must be false: this read records nothing."}),
    ARENA: _tool(
        "Read-only arena progress from kanban.db and the candidate directories: per-candidate Card status and artifact "
        "size, judge status, status, ready_for_synthesis, synthesized and canonical_artifact_exists. Creates no judge "
        "Card and notifies nobody.", [],
        arena_id=_text("Arena id (ar_...) from factonio_spawn_arena."),
        workstream=_text("Workstream (latest arena when arena_id is omitted)."),
        spawn_judge={"type": "boolean", "const": False, "default": False,
                     "description": "Only false: this read creates no judge Card."})}}
CONTRACT["tools"][STATUS]["parameters"]["description"] = (
    "The native arguments, strictly typed. An omitted selector has no schema default, and only supplied fields are\n"
    "passed on, because native tells an absent key from an explicit one.")
# Every way the trial's schemas differ from the registered native ones.
NARROWED = {
    STATUS: ["additionalProperties", "description", "required"],
    PANEL: ["additionalProperties", "properties.change_id.minimum", "properties.record.const",
            "properties.record.default", "properties.record.description", "required"],
    ARENA: ["additionalProperties", "properties.judge_model", "properties.spawn_judge.const",
            "properties.spawn_judge.description", "properties.strict_cross_vendor", "required"]}
OTHER = ("providers", "provider_factories", "model_factories", "speech_factories", "memory_factory", "extensions",
         "blueprints", "platforms", "endpoints", "surfaces", "initializer")


def _declared(plugin: Plugin) -> dict[str, Any]:
    """Everything this plugin would give Hermes, in the shape of `CONTRACT`."""
    return {"hooks": sorted(s.hook.name for s in plugin.subscriptions), "middleware": [w.target.name for w in plugin.wrappers],
            "other": [kind for kind in OTHER if getattr(plugin, kind)],
            "tools": {tool.name: {"toolset": tool.toolset, **tool.schema} for tool in plugin.tools}}


def _drift(actual: Any, expected: Any, path: str = "") -> Iterator[str]:
    """Where two JSON values differ: ``1``, ``1.0`` and ``true`` do, and so do a missing and a null field."""
    if isinstance(actual, dict) and isinstance(expected, dict):
        for key in sorted({*actual, *expected}):
            where = f"{path}.{key}".lstrip(".")
            if key in actual and key in expected:
                yield from _drift(actual[key], expected[key], where)
            else:
                yield where
    elif json.dumps(actual) != json.dumps(expected):
        yield path


STATUS_ONLY = "from factonio.entrypoints.agent_tools_sdk import plugin\n"
READS = "from factonio.entrypoints.agent_tools_sdk import reads as plugin\n"
TRIAL = ("from factonio.entrypoints.agent_tools_sdk import trial\nfrom factonio.metrics.worker_observation import Observer\n"
         "plugin = trial(Observer(write=lambda *_, **__: None), lambda *_: None)\n")
VARIANT = """
from hermes_sdk import Plugin, ToolCall, middleware
from hermes_sdk.hooks import model, session, turn
from pydantic import ConfigDict, Field
from factonio.entrypoints import agent_tools_sdk as sdk

plugin = Plugin()
panel, arena = sdk.PanelParams.model_fields, sdk.ArenaParams.model_fields

def keep(*tools):
    for tool in tools:
        plugin.tool(tool, toolset="factonio")

def watch(*hooks):
    for hook in hooks:
        @plugin.on(hook)
        def observed(ctx, event):
            return None

"""
TOOLS = "keep(sdk.factonio_status, sdk.factonio_evaluate_panel, sdk.factonio_evaluate_arena)\n"
WATCH = "watch(turn.before_start, session.compacted, model.request.finished)\n"
KEEP = TOOLS + WATCH
WRONG = {  # declarations whose own regenerated manifest is consistent, with what is wrong about each
    "missing": (f"keep(sdk.factonio_status, sdk.factonio_evaluate_panel)\n{WATCH}", [f"tools.{ARENA}"]),
    "extra": (f"{KEEP}\ndef factonio_spawn_arena(call: ToolCall) -> str:\n    return ''\n\nkeep(factonio_spawn_arena)\n",
              ["tools.factonio_spawn_arena"]),
    "extra hook": (f"{KEEP}watch(model.request.started)\n", ["hooks"]),
    "missing hook": (f"{TOOLS}watch(turn.before_start, model.request.finished)\n", ["hooks"]),
    "another hook": (f"{TOOLS}watch(turn.before_start, session.compacted, model.request.failed)\n", ["hooks"]),
    "no hooks": (TOOLS, ["hooks"]),
    "middleware": (f"{KEEP}\n@plugin.middleware(middleware.llm_request)\ndef edit(ctx, request):\n    return None\n", ["middleware"])}


def _redeclared(name: str, params: str, field: str) -> str:
    """The same three tools, one of them with another field declaration."""
    others = KEEP.replace(f", sdk.{name}", "")
    return (f"{others}\nclass Params(sdk.{params}):\n    {field}\n\n"
            f"def {name}(call: ToolCall, params: Params) -> dict:\n    return {{}}\n\n"
            f"{name}.__doc__ = sdk.{name}.__doc__\nkeep({name})\n")


RELAXED = {  # the names stay right, the schema does not
    "recording by default": (
        _redeclared(PANEL, "PanelParams", "record: bool = Field(default=True, description=panel['record'].description)"),
        [f"tools.{PANEL}.parameters.properties.record.const", f"tools.{PANEL}.parameters.properties.record.default",
         f"tools.{PANEL}.parameters.required"]),
    "a default that reads as missing": (
        _redeclared(PANEL, "PanelParams",
                    "panel_id: sdk.Selector = Field(default='<missing>', description=panel['panel_id'].description)"),
        [f"tools.{PANEL}.parameters.properties.panel_id.default"]),
    "a judge allowed": (
        _redeclared(ARENA, "ArenaParams", "spawn_judge: bool = Field(default=False, description=arena['spawn_judge'].description)"),
        [f"tools.{ARENA}.parameters.properties.spawn_judge.const"]),
    "another type": (
        _redeclared(PANEL, "PanelParams", "change_id: str = Field(default_factory=str, description=panel['change_id'].description)"),
        [f"tools.{PANEL}.parameters.properties.change_id.minimum", f"tools.{PANEL}.parameters.properties.change_id.type"]),
    "a new option": (
        _redeclared(ARENA, "ArenaParams", "notify: bool = Field(default=False)"),
        [f"tools.{ARENA}.parameters.properties.notify"]),
    "open extras": (
        _redeclared(ARENA, "ArenaParams", "model_config = ConfigDict(extra='allow')"),
        [f"tools.{ARENA}.parameters.additionalProperties"])}


class _Disposable(unittest.TestCase):
    """Small plugins that export a declaration, with Hermes's own manifest command run on them."""

    GROUP = ""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.env = advisory.isolated_env(self.root / "scratch", [ROOT / "src", HERMES])
        live = (ROOT / "plugin.yaml").read_bytes()
        self.addCleanup(lambda: self.assertEqual((ROOT / "plugin.yaml").read_bytes(), live, "the live manifest changed"))

    def facade(self, name: str, source: str, provides: tuple[list[str], list[str]] = ([], [])) -> Path:
        directory = self.root / name.replace(" ", "-")
        directory.mkdir()
        (directory / "__init__.py").write_text(source, encoding="utf-8")
        self.provide(directory, *provides)
        return directory

    @staticmethod
    def provide(directory: Path, tools: list[str], hooks: list[str]) -> None:
        listed = "".join(f"provides_{kind}:\n" + "".join(f"  - {name}\n" for name in names)
                         for kind, names in (("tools", tools), ("hooks", hooks)) if names)
        (directory / "plugin.yaml").write_text(
            "name: trial\nversion: 0.1.0\ndescription: Offline trial\nauthor: Test\n"
            + listed, encoding="utf-8")

    def plugin(self, directory: Path) -> Plugin:
        name = f"sdk_contract_{directory.name.replace('-', '_')}"
        spec = importlib.util.spec_from_file_location(name, directory / "__init__.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {name: module}):
            spec.loader.exec_module(module)
        self.assertIsInstance(module.plugin, Plugin)
        return module.plugin

    def manifest(self, directory: Path, *options: str) -> tuple[Any, str]:
        """The command's exit and message."""
        run = advisory.execute([sys.executable, "-B", "-m", "hermes_cli.main", "plugins", "manifest", str(directory), *options],
                               self.root, self.env)
        said = " ".join((run.stdout + run.stderr).split()).replace(str(directory), "<plugin>")
        self.show(f"{directory.name}: hermes plugins manifest {' '.join(['<plugin>', *options])} -> exit {run.exit}: {said}")
        return run.exit, said

    @staticmethod
    def provided(directory: Path) -> str:
        """The capabilities in a manifest, all that follows what `provide` always writes."""
        return " ".join((directory / "plugin.yaml").read_text(encoding="utf-8").partition("author: Test\n")[2].split())

    def show(self, line: str) -> None:
        print(f"{self.GROUP} {line}", file=sys.__stdout__)


class TestManifestDrift(_Disposable):
    GROUP = "manifest_drift"

    def test_manifest_drift_of_stale_declarations_beside_a_generated_control(self) -> None:
        origins = advisory.execute([sys.executable, "-B", "-c", (
            "from factonio.entrypoints import agent_tools_sdk_observers as observers, agent_tools_sdk as tools; import hermes_cli, "
            "hermes_sdk; print(observers.__file__, tools.__file__, hermes_cli.__file__, hermes_sdk.__file__)")], self.root, self.env)
        ours = [agent_tools_sdk_observers.__file__, agent_tools_sdk.__file__]
        self.assertEqual(origins.stdout.split(), [*ours, hermes_cli.__file__, hermes_sdk.__file__])
        self.assertTrue(all(Path(path).is_relative_to(ROOT / "src") for path in ours))
        for name, source, right, stale in (
                ("status-only", STATUS_ONLY, ([STATUS], []), {"none": ([], [], "tools")}),
                ("reads", READS, (NAMES, []), {"none": ([], [], "tools"), "missing": (NAMES[1:], [], "tools")}),
                ("trial", TRIAL, (NAMES, HOOKS), {
                    "none": ([], [], "tools, provides_hooks"), "missing": (NAMES[1:], HOOKS, "tools"),
                    "extra": ([*NAMES, "factonio_spawn_arena"], HOOKS, "tools"), "no hooks": (NAMES, [], "hooks"),
                    "missing hook": (NAMES, HOOKS[1:], "hooks"), "extra hook": (NAMES, [*HOOKS, "pre_tool_call"], "hooks")})):
            directory = self.facade(name, source)
            for case, (tools, hooks, reported) in stale.items():
                with self.subTest(name=name, case=case):
                    self.provide(directory, tools, hooks)
                    before = (directory / "plugin.yaml").read_bytes()
                    code, said = self.manifest(directory, "--check")
                    self.assertEqual(code, 1)
                    self.assertIn(f"Stale provides_{reported}.", said)
                    self.assertEqual((directory / "plugin.yaml").read_bytes(), before, "a check writes nothing")
            self.assertEqual(self.manifest(directory)[0], 0)
            self.assertEqual(self.manifest(directory, "--check"), (0, "plugin.yaml matches the SDK declarations"))
            self.assertEqual(self.provided(directory), _listed(*right))
            self.show(f"{name}: generated {self.provided(directory)}")

    def test_manifest_drift_of_a_regenerated_but_wrong_declaration(self) -> None:
        for name, (source, wrong) in WRONG.items():
            with self.subTest(name):
                directory = self.facade(name, VARIANT + source)
                self.assertEqual(self.manifest(directory)[0], 0)
                self.assertEqual(self.manifest(directory, "--check")[0], 0, "Hermes alone is satisfied")
                self.assertNotEqual(self.provided(directory), _listed(NAMES, HOOKS))
                drift = list(_drift(_declared(self.plugin(directory)), CONTRACT))
                self.assertEqual(drift, wrong)
                self.show(f"{name}: generated {self.provided(directory)}, drift {drift}")
        control = self.facade("control", VARIANT + KEEP)
        self.assertEqual(list(_drift(_declared(self.plugin(control)), CONTRACT)), [])


class TestSchemaDrift(_Disposable):
    GROUP = "schema_drift"

    def test_schema_drift_is_found_where_the_names_still_match(self) -> None:
        trial = _declared(agent_tools_sdk.trial(Observer(), lambda *_: None))
        self.assertEqual(list(_drift(trial, CONTRACT)), [], "the control: the trial itself")
        self.assertEqual(list(_drift(_declared(agent_tools_sdk.reads), {**CONTRACT, "hooks": []})), [])
        self.show(f"trial: {json.dumps(trial, sort_keys=True)}")
        for name, (source, wrong) in RELAXED.items():
            with self.subTest(name):
                directory = self.facade(name, VARIANT + source, (NAMES, HOOKS))
                declared = _declared(self.plugin(directory))
                self.assertEqual(self.manifest(directory, "--check"), (0, "plugin.yaml matches the SDK declarations"))
                drift = list(_drift(declared, CONTRACT))
                self.assertEqual(drift, wrong)
                self.show(f"{name}: names match, drift {drift}")

    def test_schema_drift_of_any_single_value_is_found(self) -> None:
        for path, value in ((f"tools.{STATUS}.parameters.properties.all.default", 0), (f"tools.{STATUS}.description", ""),
                            (f"tools.{PANEL}.toolset", None), (f"tools.{PANEL}.parameters.required", []),
                            (f"tools.{ARENA}.parameters.properties.arena_id.default", None), ("hooks", ["pre_llm_call"]),
                            ("middleware", ["x"]), ("other", ["extensions"])):
            with self.subTest(path=path, value=value):
                changed = copy.deepcopy(CONTRACT)
                *parents, last = path.split(".")
                holder = changed
                for key in parents:
                    holder = holder[key]
                holder[last] = value
                self.assertEqual(list(_drift(changed, CONTRACT)), [path])

    def test_schema_drift_of_an_absent_key_is_found_whatever_its_value(self) -> None:
        for value in ("<missing>", "", None, False, 0, [], {}):
            with self.subTest(value=value):
                having: dict[str, Any] = {"field": {"default": value}}
                self.assertEqual(list(_drift(having, {"field": {}})), ["field.default"])
                self.assertEqual(list(_drift({"field": {}}, having)), ["field.default"])
                self.assertEqual(list(_drift(having, copy.deepcopy(having))), [])

    def test_schema_drift_from_native_is_only_the_intended_narrowing(self) -> None:
        with isolated_hermes_home():  # native registers these tools for no worker
            native = _tools()
        for name, narrowed in NARROWED.items():
            with self.subTest(name):
                tool = next(tool for tool in agent_tools_sdk.reads.tools if tool.name == name)
                self.assertEqual(tool.toolset, native[name]["toolset"])
                self.assertEqual(list(_drift(tool.schema["parameters"], native[name]["schema"]["parameters"])), narrowed)
                self.assertIsNotNone(tool.available)
                self.show(f"{name}: differs from native in {narrowed}")
        status = next(tool for tool in agent_tools_sdk.reads.tools if tool.name == STATUS)
        alone, = agent_tools_sdk.plugin.tools
        self.assertEqual((status.function, status.params, status.toolset), (alone.function, alone.params, alone.toolset))


if __name__ == "__main__":
    unittest.main()
