"""Lean plugin registration: what real Hermes discovery loads eagerly, and that every deferred part still registers,
decides, refuses and fails closed on its first use (fresh processes, the host's own load path)."""

from __future__ import annotations

import ast
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests import BYTECODE_DIR
from tests._env import PLUGIN_CONFIG, PLUGIN_ROOT, isolated_hermes_home, profile_free_temp_root

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

FACADES = ("harness", "metrics", "orchestrator", "repos", "summaries", "trail")
# Discovery may load these packages, and of the others only these modules.
EAGER_PACKAGES = ("config.", "entrypoints.", "foundation.", "summaries.", "trail.", "metrics.workstream_summary.")
EAGER_MODULES = {
    "arena", "evals", "evals.eval_args", "harness", "metrics", "metrics.observation", "metrics.observation_store",
    "metrics.worker_observation", "orchestrator", "repos", "repos.worktree_hooks", "runtime", "runtime.otlp_sinks",
    "runtime.summary_hooks", "verification", "verification.decision_host", "verification.land_gate",
    "verification.panel_parts", "verification.panel_parts.stamps",
    # The `kanban_block` handoff check lets the call through when it cannot read, so it never waits for an import.
    "projections", "projections.interventions", "projections.served", "projections.taxonomy", "verification.rounds",
}
# Runs in a fresh process with a disposable HERMES_HOME: `load()` is one real discovery, `mods()` its plugin modules.
_PRELUDE = '''
import contextlib, io, json, os, sys, threading
from hermes_cli import plugins
from hermes_cli.plugins_loader import _resolve_plugin_load_timeout
NS = "hermes_plugins.factonio.src.factonio"
def mods():
    return {m[len(NS) + 1:] for m in list(sys.modules) if m.startswith(NS + ".")}
def load(force=False):
    plugins.discover_plugins(force=force)
    m = plugins.get_plugin_manager()
    assert not m.failed_loads(), [p.error for p in m.failed_loads()]
    assert _resolve_plugin_load_timeout() == 10.0
    return m
def inventory(m):
    return [f"{r.kind}:{r.key}" for r in m._registration_order if r.plugin_key == "factonio"]
def gate(m, tool, args, call_id="c1"):
    """Block messages of the gate; the host treats concurrent calls without distinct ids as duplicates."""
    return [v["action"] + " " + v["message"]
            for v in m.invoke_hook("pre_tool_call", tool_name=tool, args=args, tool_call_id=call_id)]
def call(tool, args):
    from tools.registry import registry
    return json.loads(registry.dispatch(tool, args))
def fail_import(name):
    """The next import of the plugin module ``name`` fails, whether or not it is loaded."""
    class Broken:
        def find_spec(self, full, path=None, target=None):
            if full == f"{NS}.{name}":
                raise ImportError("broken install")
    sys.modules.pop(f"{NS}.{name}", None)
    finder = Broken()
    sys.meta_path.insert(0, finder)
    return finder
out = {}
'''


def run_fresh(body: str, *, home: Path, cold: bool = False, **env: str) -> dict[str, Any]:
    """``out`` of ``body`` after the prelude, from a new interpreter whose only Hermes home is ``home``."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")}
    # -B alone still reads existing bytecode. Cold and revision tests need a separate, unwritten prefix.
    clean.pop("PYTHONDONTWRITEBYTECODE", None)
    clean["PYTHONPYCACHEPREFIX"] = str(home / "cold-bytecode" if cold else BYTECODE_DIR)
    if cold:
        clean["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", _PRELUDE + body + "\nprint('\\n' + json.dumps(out))"], capture_output=True,
        text=True, timeout=120, check=False,
        env={**clean, "HOME": str(home), "HERMES_HOME": str(home / ".hermes"), "HERMES_DISABLE_LAZY_INSTALLS": "1",
             "HERMES_KANBAN_DB": str(home / ".hermes" / "kanban.db"), **env})
    if proc.returncode:
        raise AssertionError(proc.stderr[-4000:])
    return dict(json.loads(proc.stdout.splitlines()[-1]))


class _FreshHome(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="ff-", dir=profile_free_temp_root(), ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        plugins = self.home / ".hermes" / "plugins"
        plugins.mkdir(parents=True)
        (plugins / "factonio").symlink_to(PLUGIN_ROOT)
        (self.home / ".hermes" / "config.yaml").write_text(PLUGIN_CONFIG, encoding="utf-8")

    def fresh(self, body: str, *, cold: bool = False, **env: str) -> dict[str, Any]:
        return run_fresh(body, home=self.home, cold=cold, **env)


class TestEagerWork(_FreshHome):
    def test_discovery_loads_no_domain_package_and_the_first_list_adds_none(self) -> None:
        data = self.home / ".hermes" / "plugin-data" / "factonio"
        data.mkdir(parents=True)
        (data / "repos.json").write_text(json.dumps({"acme-api": {"slug": "acme-api", "repo": "acme/api"}}),
                                         encoding="utf-8")
        out = self.fresh('''
import argparse
m = load(); out["eager"] = sorted(mods()); out["ungated"] = gate(m, "terminal", {"command": "true"})
info = m._cli_commands["factonio"]
parser = argparse.ArgumentParser(); info["setup_fn"](parser)
text = io.StringIO()
with contextlib.redirect_stdout(text):
    info["handler_fn"](parser.parse_args(["list", "--json"]))
out["list"] = json.loads(text.getvalue()); out["added"] = sorted(mods() - set(out["eager"]))
''', cold=True)
        extra = {m for m in out["eager"] if not f"{m}.".startswith(EAGER_PACKAGES)} - EAGER_MODULES
        self.assertEqual(extra, set(), "registration must not load these: import them on first use")
        self.assertEqual(out["added"], [])
        self.assertEqual(out["ungated"], [])
        self.assertEqual(list(out["list"]["repos"]), ["acme-api"])
        self.assertIn("effective_merge_method", out["list"]["repos"]["acme-api"])

    def test_a_direct_package_import_still_provides_every_adapter(self) -> None:
        out = self.fresh(f'''
sys.path.insert(0, {str(PLUGIN_ROOT / "src")!r})
from factonio.foundation import registries as r
out["before"] = "factonio.adapters" in sys.modules
out["ids"] = [list(x.ids()) for x in (r.FORGE_REGISTRY, r.ENV_RUNNER_REGISTRY, r.FORMAL_BACKEND_REGISTRY)]
out["packs"] = r.STACK_PACK_REGISTRY.has("python"); out["parsers"] = r.REPORT_PARSER_REGISTRY.has("sarif")
''')
        self.assertEqual(out, {"before": False, "ids": [["github", "local", "gitlab"], ["host", "mise", "devcontainer"],
                                                        ["quint", "tlc"]], "packs": True, "parsers": True})


class TestRepeatedAndConcurrentUse(_FreshHome):
    def test_fresh_processes_reuse_compilation_outside_the_checkout(self) -> None:
        body = 'out["cache"] = sys.pycache_prefix; out["pid"] = os.getpid(); out["disabled"] = sys.dont_write_bytecode'
        first, second = self.fresh(body), self.fresh(body)
        self.assertNotEqual(first["pid"], second["pid"])
        self.assertTrue(first["cache"])
        self.assertEqual(first["cache"], second["cache"])
        self.assertFalse(first["disabled"] or second["disabled"])
        cache = Path(first["cache"]).resolve()
        self.assertFalse(cache.is_relative_to(PLUGIN_ROOT))
        self.assertFalse(cache.is_relative_to(self.home))
        self.assertTrue(any(cache.rglob("*.pyc")))
        cold = self.fresh(body, cold=True)
        self.assertTrue(cold["disabled"])
        self.assertFalse(Path(cold["cache"]).exists())

    def test_rediscovery_keeps_one_inventory_and_working_first_use(self) -> None:
        out = self.fresh('''
runs = []
for force in (False, False, True, True):
    m = load(force)
    runs.append(inventory(m))
out["same"] = all(r == runs[0] for r in runs); out["size"] = len(runs[0])
b = sys.modules[NS + ".foundation.host_bindings"]
out["listeners"] = [len(b.ARENA_SPAWN_LISTENERS), len(b.ARENA_EVALUATE_LISTENERS),
                    len(sys.modules[NS + ".trail.decisions"]._WRITTEN_LISTENERS)]
out["land"] = gate(m, "factonio_land_change", {"repo": "acme/x"})
out["tool"] = call("factonio_change_gate", {"repo": "acme/x"})
import importlib
arena = importlib.import_module(f"{NS}.arena.arena")
out["wired"] = [arena._SPAWN_LISTENERS is b.ARENA_SPAWN_LISTENERS, arena._EVALUATE_LISTENERS is b.ARENA_EVALUATE_LISTENERS]
''')
        self.assertTrue(out["same"])
        self.assertGreater(out["size"], 50)
        self.assertEqual((out["listeners"], out["wired"]), ([1, 1, 1], [True, True]))
        self.assertTrue(out["land"][0].startswith("block BLOCKED: factonio_land_change"), out["land"])
        self.assertEqual(out["tool"], {"ok": False, "error": "pass change_id or stack_change_ids"})

    def test_concurrent_first_calls_agree_and_load_the_adapters_once(self) -> None:
        out = self.fresh('''
m = load()
import importlib
start, results, errors = threading.Barrier(12), [], []
def first(i):
    start.wait()
    try:
        r = importlib.import_module(NS + ".foundation.registries")
        results.append([list(r.FORGE_REGISTRY.ids()), len(r.STACK_PACK_REGISTRY.items()) > 3,
                        gate(m, "factonio_land_change", {"repo": "acme/x"}, f"a{i}")[0][:12],
                        gate(m, "terminal", {}, f"b{i}"),
                        call("factonio_change_gate", {"repo": "acme/x"})["ok"]])
    except BaseException as exc:
        errors.append(repr(exc))
threads = [threading.Thread(target=first, args=(i,)) for i in range(12)]
[t.start() for t in threads]; [t.join() for t in threads]
out["errors"] = errors; out["results"] = results
''')
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["results"], [[["github", "local", "gitlab"], True, "block BLOCKE", [], False]] * 12)


class TestDeferredImportFailure(_FreshHome):
    """A part that cannot load is never an omission or a permission: the call that needs it is refused."""

    WORKER = {"HERMES_KANBAN_TASK": "t_w", "HERMES_TENANT": "acme-ws", "HERMES_KANBAN_RUN_ID": "1"}

    def test_worker_guards_block_when_their_module_cannot_load(self) -> None:
        for broken, tool, args, needle in (
            ("verification.pause", "terminal", {"command": "git push"}, "push guard failed closed: broken install"),
            ("orchestrator.pause", "terminal", {"command": "git push"}, "cannot be read (broken install)"),
            ("orchestrator.define_guardrails", "read_file", {"path": "x"}, "role_drift guard failed closed"),
        ):
            with self.subTest(broken):
                out = self.fresh(f'''
m = load(); fail_import({broken!r}); out["gate"] = gate(m, {tool!r}, {args!r})
''', **self.WORKER)
                self.assertEqual(len(out["gate"]), 1)
                self.assertTrue(out["gate"][0].startswith("block BLOCKED: "), out)
                self.assertIn(needle, out["gate"][0])

    def test_completion_and_owner_gates_block_when_their_module_cannot_load(self) -> None:
        out = self.fresh('''
m = load()
tools = sys.modules[NS + ".entrypoints.agent_tools"]
fail_import("orchestrator.retry_limit"); fail_import("orchestrator.define_guardrails")
out["complete"] = tools.completion_directive(None, "kanban_complete", {"summary": "done"})
''', HERMES_KANBAN_TASK="t_w")
        self.assertEqual(out["complete"]["action"], "block")
        self.assertIn("gate failed closed: broken install", out["complete"]["message"])

    def test_card_creation_and_tools_refuse_when_a_domain_module_cannot_load(self) -> None:
        out = self.fresh('''
m = load(); fail_import("orchestrator.pause"); fail_import("repos.pr_gate")
store = sys.modules[NS + ".foundation.store_kanban"]
for name, act in (("card", lambda: store.gate_state(None, "acme-ws")),
                  ("forge", lambda: store.forge_gate_refusal("acme-ws", "publishing"))):
    try:
        out[name] = ["allowed", act()]
    except store.CardStateUnknown as exc:
        out[name] = ["refused", str(exc)]
out["tool"] = call("factonio_change_gate", {"repo": "acme/x", "change_id": 1})
''')
        for name in ("card", "forge"):
            self.assertEqual(out[name][0], "refused")
            self.assertIn("broken install", out[name][1])
        self.assertEqual(out["tool"], {"ok": False, "error": "broken install"})

    def test_a_failed_adapter_load_is_an_error_until_it_succeeds(self) -> None:
        out = self.fresh('''
import importlib
load(); r = importlib.import_module(NS + ".foundation.registries")
finder = fail_import("adapters.runners")
out["failed"] = []
for read in (r.FORGE_REGISTRY.ids, r.ENV_RUNNER_REGISTRY.items, lambda: r.FORGE_REGISTRY.has("github"),
             lambda: r.FORGE_REGISTRY.get("github")):
    try:
        out["failed"].append(repr(read()))
    except ImportError as exc:
        out["failed"].append(str(exc))
sys.meta_path.remove(finder)
out["recovered"] = list(r.ENV_RUNNER_REGISTRY.ids())
''')
        self.assertEqual(out["failed"], ["broken install"] * 4)
        self.assertEqual(out["recovered"], ["host", "mise", "devcontainer"])

    def test_an_eager_module_that_cannot_load_fails_the_plugin_load(self) -> None:
        out = self.fresh('''
fail_import("entrypoints.agent_tools_policy")
plugins.discover_plugins(); m = plugins.get_plugin_manager()
out["failed"] = [[p.manifest.name, "broken install" in p.error] for p in m.failed_loads()]; out["left"] = inventory(m)
''')
        self.assertEqual((out["failed"], out["left"]), ([["factonio", True]], []))


def _declared(source: str) -> dict[str, tuple[str, str]]:
    """``name -> (relative module, attribute)`` of a facade's ``TYPE_CHECKING`` block; ``""``: the module itself."""
    block = next(n for n in ast.parse(source).body if isinstance(n, ast.If) and ast.unparse(n.test) == "TYPE_CHECKING")
    found: dict[str, tuple[str, str]] = {}
    for node in block.body:
        if isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for a in node.names:
                found[a.asname or a.name] = (f".{a.name}", "") if module == "." else (module, a.name)
        elif isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            value = node.value
            if isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name):
                found[node.targets[0].id] = (found[value.value.id][0], value.attr)
            elif isinstance(value, ast.Name):
                found[node.targets[0].id] = found[value.id]
    return found


class TestLazyFacades(unittest.TestCase):
    def test_each_facade_defers_exactly_the_names_it_declares_for_type_checkers(self) -> None:
        from factonio.foundation import lazy_exports as lazy

        packages = {facade: importlib.import_module(f"factonio.{facade}") for facade in FACADES}
        for facade, package in packages.items():
            path = PLUGIN_ROOT / "src" / "factonio" / facade / "__init__.py"
            source = path.read_text(encoding="utf-8")
            with self.subTest(facade), mock.patch.object(lazy, "lazy_exports") as deferral:
                exec(compile(source, str(path), "exec"),
                     {"__name__": f"factonio.{facade}", "__package__": f"factonio.{facade}"})
                deferred = {}
                for module, names in deferral.call_args.args[1].items():
                    for spec in names.split():
                        alias, renamed, name = spec.partition("=")
                        deferred[alias] = (module, name if renamed else alias)
                declared = {k: v for k, v in _declared(source).items() if v[1] or k != v[0][1:]}
                self.assertEqual(deferred, declared)
            with self.subTest(facade, resolves=True):
                self.assertEqual([n for n in [*deferred, *getattr(package, "__all__", ())] if not hasattr(package, n)], [])

    def test_unknown_names_and_broken_submodules_stay_distinct_errors(self) -> None:
        from factonio import trail
        from factonio.foundation.lazy_exports import lazy_exports

        with self.assertRaisesRegex(AttributeError, "has no attribute 'nope'"):
            _ = trail.nope
        self.assertFalse(hasattr(trail, "__path_hooks__"))
        self.assertIs(trail.store, sys.modules["factonio.trail.store"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "path", [tmp, *sys.path]):
            pkg = Path(tmp) / "lazy_probe"
            pkg.mkdir()
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (pkg / "broken.py").write_text("import module_that_is_missing\n", encoding="utf-8")
            (pkg / "ok.py").write_text("value = 1\n", encoding="utf-8")
            self.addCleanup(lambda: [sys.modules.pop(m) for m in list(sys.modules) if m.startswith("lazy_probe")])
            get = lazy_exports(vars(importlib.import_module("lazy_probe")), {".ok": "value alias=value module="})
            self.assertEqual((get("value"), get("alias"), get("module").__name__), (1, 1, "lazy_probe.ok"))
            with self.assertRaisesRegex(ModuleNotFoundError, "module_that_is_missing"):
                get("broken")
            sys.modules["lazy_probe.ok"] = types.ModuleType("another load")  # a reload replaced the name
            self.assertEqual(get("value"), 1, "a running call keeps the modules of its own load")

    def test_a_patched_facade_name_reaches_callers_and_is_restored(self) -> None:
        from factonio import repos
        from factonio.repos import git_ops

        with mock.patch("factonio.repos._run_gh", return_value="patched"):
            self.assertEqual(repos._run_gh(), "patched")
        self.assertIs(repos._run_gh, git_ops.run_gh_default)
        self.assertNotIn("_run_gh", vars(repos))


class TestWorkerAndOwnerInventory(_FreshHome):
    def test_worker_context_registers_only_the_worker_tools_with_every_hook(self) -> None:
        body = 'm = load(); out["inv"] = inventory(m); out["land"] = gate(m, "factonio_land_change", {"repo": "acme/x"})'
        owner = self.fresh(body)
        worker = self.fresh(body, HERMES_KANBAN_TASK="t_w")

        def tools(inv: list[str]) -> set[str]:
            return {i[5:] for i in inv if i.startswith("tool:")}

        self.assertEqual(tools(worker["inv"]), {"factonio_change_gate", "factonio_log_decision",
                                                "factonio_request_intervention"})
        self.assertEqual(len(tools(owner["inv"])), 23)
        self.assertEqual([i for i in owner["inv"] if not i.startswith("tool:")],
                         [i for i in worker["inv"] if not i.startswith("tool:")])
        self.assertIn("refused in the factonio worker profile", worker["land"][0])
        self.assertTrue(owner["land"][0].startswith("block "))

    def test_the_deferred_pause_gate_is_the_installed_one(self) -> None:
        from factonio.foundation import store_kanban

        with isolated_hermes_home(stores=True):
            import factonio  # noqa: F401 - installs the gates

            with mock.patch("factonio.orchestrator.pause.forge_refusal", return_value="paused by d_1") as gate:
                self.assertEqual(store_kanban.forge_gate_refusal("acme-ws", "publishing"), "paused by d_1")
        gate.assert_called_once_with("acme-ws", "publishing")


class TestWorkerRevision(unittest.TestCase):
    def test_worker_revision_survives_checkout_advance(self) -> None:
        # One real discovery per interpreter. Exercise only registered preflight hooks, never execute a tool.
        worker = '''
import json, os, sys
from pathlib import Path
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect_closing
from hermes_cli.plugins import PluginManager

with connect_closing() as conn:
    stream = 'revision-' + sys.argv[1]
    body = (f"- Repository: `acme/api`\\n- Workstream: `{stream}`\\n- Unit: `u1`\\n"
            "- Previous Build Card: `t_first` (first)\\n- Previous Build Card: `t_retry` (retry)\\n")
    card = kb.create_task(conn, title="[assess] Check", assignee="factonio", tenant=stream, body=body, skills=["factonio:assess"])
    claim = kb.claim_task(conn, card)
    os.environ.update(HERMES_KANBAN_TASK=card, HERMES_KANBAN_RUN_ID=str(claim.current_run_id))
manager = PluginManager()
manager.discover_and_load(force=True)
if manager.failed_loads():
    raise RuntimeError([p.error for p in manager.failed_loads()])

def check(call_id, tool, **args):
    return manager.invoke_hook("pre_tool_call", tool_name=tool, args=args, tool_call_id=call_id)

first = check("read", "read_file", path="notes.md")
[ledger] = [m for name, m in sys.modules.items() if name.endswith(".src.factonio.ledger")]
ledger.append(stream, lambda events: [ledger.New("observation.recorded", "system", dict(
    kind="assessment_assigned", card_id=card, repository="acme/api", unit="u1",
    builds=["t_first", "t_retry"], open_ids=[], repeated=[]), cause=events[-1].id)])
if sys.argv[1] == "advance":
    # Model a compatible pair of changes, not a broken installation. Only B supplies and consumes the new name.
    package = Path("checkout/src/factonio")
    with (package / "metrics/card_scope.py").open("a", encoding="utf-8") as provider:
        print('\\nREVISION_SIGNAL = "revision B loaded"', file=provider)
    with (package / "orchestrator/retry_limit.py").open("a", encoding="utf-8") as consumer:
        print("\\nfrom ..metrics.card_scope import REVISION_SIGNAL\\nprint(REVISION_SIGNAL)", file=consumer)
valid = {"outcome": "spec_conflict", "why": "conflicting requirements", "recommendation": "amend"}
completion = check("valid", "kanban_complete", summary="done", metadata=valid)
refusal = check("invalid", "kanban_complete", summary="done", metadata={})
print(json.dumps([first, completion, refusal]))
'''
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            checkout = home / "checkout"
            checkout.mkdir()
            for name in ("__init__.py", "plugin.yaml"):
                shutil.copyfile(name, checkout / name)
            for tree in ("src/factonio", "skills"):
                shutil.copytree(tree, checkout / tree, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            profile = home / ".hermes"
            (profile / "plugins").mkdir(parents=True)
            (profile / "plugins/factonio").symlink_to(checkout, target_is_directory=True)
            (profile / "config.yaml").write_text("plugins:\n  enabled:\n    - factonio\n", encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")}
            env.update(HOME=str(home), HERMES_HOME=str(profile),
                       HERMES_KANBAN_DB=str(profile / "kanban.db"), HERMES_DISABLE_LAZY_INSTALLS="1")
            results = {}
            from tests._repo_fixtures import seed_build, seed_mode
            for mode in ("advance", "fresh"):
                # Seed outside the worker so the first import still comes from real plugin discovery.
                with mock.patch.dict(os.environ, env, clear=True):
                    stream = "revision-" + mode
                    seed_mode(stream, "feature", "t_define")
                    for i, cid in enumerate(("t_first", "t_retry"), 1):
                        seed_build(stream, cid, "u1", repository="acme/api", created=i, seq=i, handoff={})
                proc = subprocess.run([sys.executable, "-B", "-c", worker, mode], cwd=home, env=env,
                                      text=True, capture_output=True, timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
                lines = proc.stdout.splitlines()
                first, completion, refusal = json.loads(lines[-1])
                self.assertEqual(first, [])
                results[mode] = (completion, "revision B loaded" in lines, refusal)
            for mode in ("fresh", "advance"):
                completion, loaded_b, refusal = results[mode]
                self.assertEqual(completion, [], (mode, completion))
                self.assertEqual(loaded_b, mode == "fresh", mode)
                self.assertEqual([r["action"] for r in refusal], ["block"])
                self.assertIn("metadata.outcome", refusal[0]["message"])

    # B passes a report A refuses, through a transitive dependency of the Verify gate, answers the Merge Gate tool
    # itself, and has a module A lacks. No change raises an import error.
    REVISION_B = {
        "verification/deferred_criteria.py": "\ndef deferred_kinds(metadata): return frozenset()\n",
        "repos/publish_merge.py": "\ndef inspect_change_gate(*a, **k): return {'ok': True, 'revision': 'B'}\n",
        "verification/only_in_b.py": "",
    }
    CLAIM = '''
from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect_closing
with connect_closing() as conn:
    card = kb.create_task(conn, title="[verify:behavior] x", assignee="factonio", tenant="acme-ws",
                          skills=["factonio:verify-behavior"])
    out.update(HERMES_KANBAN_TASK=card, HERMES_KANBAN_RUN_ID=str(kb.claim_task(conn, card).current_run_id),
               HERMES_TENANT="acme-ws")
load()
from importlib import import_module as m
trail = NS + ".trail"
m(trail + ".store").connect(create=True).close()
m(trail).record_transition("start_workstream", workstream="acme-ws", phase="build", why="seed", result="spawned")
'''
    WORKER = f'''
import importlib, subprocess
from pathlib import Path
PACKAGE, REVISION_B = Path.home() / "checkout/src/factonio", {REVISION_B!r}
REPORT = dict(verdict="pass", head_sha="a" * 40, findings=[], coverage=dict(checked=["all"], unchecked=[]), deferred_criteria=None)
OWNER = """
from hermes_cli import plugins
plugins.discover_plugins()
from importlib import import_module as m
ns = "hermes_plugins.factonio.src.factonio."
m(ns + "config.config")._ancestor_environs = lambda *a: []  # the owner's shell, not a child of this worker
print(m(ns + "orchestrator.pause_actions").pause_workstream("acme-ws"))
"""
def update():
    for name, text in REVISION_B.items():
        with (PACKAGE / name).open("a", encoding="utf-8") as module:
            module.write(text)
def complete(call_id="done"):
    return gate(m, "kanban_complete", dict(summary="done", metadata=REPORT), call_id)
def merge_gate():
    return call("factonio_change_gate", dict(repo="acme/x", change_id=0))  # refused before any forge call
def has_b_module():
    try:
        return bool(importlib.import_module(NS + ".verification.only_in_b"))
    except ModuleNotFoundError as exc:
        return exc.name
'''

    def _install(self) -> tuple[Path, dict[str, str]]:
        """A disposable installation at ``home/checkout``, and the environment of a worker on its claimed Card."""
        tmp = tempfile.TemporaryDirectory(prefix="ff-", dir=profile_free_temp_root(), ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        for name in ("__init__.py", "plugin.yaml", "src/factonio", "skills"):
            target = home / "checkout" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if (PLUGIN_ROOT / name).is_dir():
                shutil.copytree(PLUGIN_ROOT / name, target, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copyfile(PLUGIN_ROOT / name, target)
        (home / ".hermes" / "plugins").mkdir(parents=True)
        (home / ".hermes" / "plugins" / "factonio").symlink_to(home / "checkout")
        (home / ".hermes" / "config.yaml").write_text(PLUGIN_CONFIG, encoding="utf-8")
        env = run_fresh(self.CLAIM, home=home, cold=True)
        from unittest.mock import patch
        from tests._repo_fixtures import seed_review
        with patch.dict(os.environ, HERMES_HOME=str(home / ".hermes"), HERMES_KANBAN_DB=str(home / ".hermes/kanban.db")):
            seed_review("acme-ws", dict(code="t_c", behavior=env["HERMES_KANBAN_TASK"]), repository="acme/x", change=1, head="a" * 40)
        return home, env

    def test_cold_worker_gates(self) -> None:
        with self.subTest("updated right after registration, before any call"):
            home, env = self._install()
            running = run_fresh(self.WORKER + '''
m = load(); update(); before = mods(); seen = {}
threads = [threading.Thread(target=lambda i=i: seen.update({i: complete(f"c{i}")})) for i in range(8)]
[t.start() for t in threads]; [t.join() for t in threads]
out["complete"] = [seen[i] for i in range(8)]; out["cold"] = "verification.deferred_criteria" not in before
out["tool"] = merge_gate(); out["b_module"] = has_b_module()
push = dict(command="git push")
out["push"] = [gate(m, "terminal", push, "p1")]
env = {k: v for k, v in os.environ.items() if k not in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_RUN_ID", "HERMES_TENANT")}
out["owner"] = subprocess.run([sys.executable, "-B", "-c", OWNER], env=env, capture_output=True, text=True).stdout
out["push"].append(gate(m, "terminal", push, "p2"))
m = load(True); out["reloaded"] = complete("again")
''', home=home, cold=True, **env)
            fresh = run_fresh(self.WORKER + '''
m = load(); out["complete"] = complete(); out["tool"] = merge_gate(); out["b_module"] = has_b_module()
''', home=home, cold=True, **env)
            self.assertTrue(running["cold"])
            for blocked in running["complete"]:
                self.assertEqual(len(blocked), 1)
                self.assertIn("deferred_criteria", blocked[0])
            self.assertEqual(fresh["complete"], [])
            self.assertFalse(running["tool"]["ok"])
            self.assertIn("change_id", running["tool"]["error"])
            self.assertEqual(fresh["tool"]["revision"], "B")
            self.assertTrue(running["b_module"].endswith(".verification.only_in_b"))
            self.assertIs(fresh["b_module"], True)
            self.assertEqual(running["push"][0], [])
            self.assertIn("'ok': True", running["owner"])
            self.assertIn("is paused", running["push"][1][0])
            self.assertIn("keep that local commit", running["push"][1][0])
            self.assertEqual(running["reloaded"], [], "a new load takes a new copy, never an earlier one")
        with self.subTest("the copy cannot be taken"):
            home, env = self._install()
            (home / "checkout/src/factonio/metrics/unreadable.py").symlink_to(home / "missing.py")
            out = run_fresh(self.WORKER + '''
m = load(); update(); before = mods(); out["hooks"] = "hook:pre_tool_call" in " ".join(inventory(m))
card = os.environ.pop("HERMES_KANBAN_TASK"); os.environ["HERMES_PROFILE"] = "factonio"
out["profile_only"] = complete("c0")
os.environ["HERMES_KANBAN_TASK"] = card
out["complete"] = complete(); out["push"] = gate(m, "terminal", dict(command="git push"), "c2")
out["land"] = gate(m, "factonio_land_change", dict(repo="acme/x"), "c3"); out["tool"] = merge_gate()
out["block"] = gate(m, "kanban_block", dict(kind="needs_input", reason="stuck"), "c4")
out["loaded"] = sorted(mods() - before)
''', home=home, cold=True, **env)
            self.assertTrue(out["hooks"])
            for name in ("profile_only", "complete", "push"):
                self.assertEqual(len(out[name]), 1, name)
                self.assertIn("could not keep its own copy of the Factonio code (FileNotFoundError)", out[name][0])
                self.assertNotIn(str(home), out[name][0])
            self.assertIn("refused in the factonio worker profile", out["land"][0])
            self.assertFalse(out["tool"]["ok"])
            self.assertEqual((out["block"], out["loaded"]), ([], []))


if __name__ == "__main__":
    unittest.main()
