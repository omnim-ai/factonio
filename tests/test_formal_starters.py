"""Formal starters: the pure `render_formal_starter` core, the non-clobbering `prove.scaffold_formal_starter`
shell, the bundled Quint and TLA+ models / trace configs / Python, JS, Go and Rust JSONL trace emitters (byte-identical
demo output, fail-closed validation, Quint and TLC model check and trace replay) and `prove.verify_formal_model`. A
language or tool is skipped only when its toolchain (or `$FACTONIO_TLA2TOOLS_JAR`) is absent.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import math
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

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _git

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import formal_starter as fs
from factonio.harness import prove
from factonio.verification import formal as fv

TEMPLATES = PLUGIN_ROOT / "src" / "factonio" / "harness" / "templates" / "formal"
DEMO_SHA256 = "22f61131e7a075a4e33657a35e5ea680eeacaf65b73325b466bd0d1693962446"
FIRST_LINE = '{"event":"init","seq":1,"state":{"completed":0,"phase":"idle","started":0},"trace_id":"demo_success"}'
THIRD_LINE = ('{"args":{"ok":true},"event":"finish","seq":3,"state":{"completed":1,"phase":"done","started":1},'
              '"trace_id":"demo_success"}')
TWO_LINES = ('{"event":"init","seq":1,"state":{"n":0},"trace_id":"t"}\n'
             '{"event":"start","seq":2,"state":{"n":1},"trace_id":"t"}\n')
QUINT = ["npx", "--yes", "@informalsystems/quint@0.35.0"]


def _toolchain(*argv: str) -> bool:
    if shutil.which(argv[0]) is None:
        return False
    try:
        return subprocess.run(list(argv), capture_output=True, timeout=60, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


HAS_NODE = _toolchain("node", "--version")
HAS_GO = _toolchain("go", "version")


def _rust_bin() -> str:
    """The resolved toolchain's bin dir: a rustup shim needs HOME, which isolated_hermes_home() swaps out."""
    if not _toolchain("rustc", "--version"):
        return ""
    proc = subprocess.run(["rustc", "--print", "sysroot"], capture_output=True, text=True, timeout=60, check=False)
    bin_dir = Path(proc.stdout.strip()) / "bin"
    return str(bin_dir) if proc.returncode == 0 and (bin_dir / "rustc").is_file() else ""


RUST_BIN = _rust_bin()
HAS_RUSTC = bool(RUST_BIN)
HAS_NPX = shutil.which("npx") is not None
AVAILABLE = {"python": True, "js_ts": HAS_NODE, "go": HAS_GO, "rust": HAS_RUSTC}
TLA2TOOLS_JAR = os.environ.get("FACTONIO_TLA2TOOLS_JAR", "")
HAS_TLC = os.path.isabs(TLA2TOOLS_JAR) and os.path.isfile(TLA2TOOLS_JAR) and _toolchain("java", "-version")


def _templates(stack: str, backend: str = "quint") -> dict[str, str]:
    return {n: (TEMPLATES / n).read_text(encoding="utf-8")
            for n in fs.formal_starter_template_names(stack, backend).values()}


def _load_python_emitter() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("_starter_emitter", TEMPLATES / "factonio_starter_trace_emitter.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _tree(root: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            out[rel] = ("link", os.readlink(path)) if path.is_symlink() else (
                ("dir",) if path.is_dir() else ("file", path.read_bytes()))
    return out


class TestRenderFormalStarter(unittest.TestCase):
    def test_every_stack_renders_model_config_and_emitter_with_the_name_substituted(self) -> None:
        for stack in fs.FORMAL_STARTER_STACKS:
            files = fs.render_formal_starter(stack, "job", _templates(stack))
            self.assertEqual([(f["path"], f["role"]) for f in files], [
                (".factonio/formal/job.qnt", "model"), (".factonio/formal/job_trace.json", "trace_config"),
                (f".factonio/formal/job_trace_emitter.{fs.EMITTER_EXT[stack]}", "emitter")])
            self.assertTrue(all("factonio_starter" not in f["content"] for f in files))
            self.assertIn("module job {", files[0]["content"])
            config = fv.validate_trace_config(json.loads(files[1]["content"]))
            self.assertEqual({k: config[k] for k in ("spec_path", "module", "invariants", "stutter_action",
                                                     "state_vars", "event_actions", "max_samples", "max_steps",
                                                     "seed")},
                             {"spec_path": ".factonio/formal/job.qnt", "module": "job", "invariants": ["safety_inv"],
                              "stutter_action": "stutter", "state_vars": ["completed", "phase", "started"],
                              "event_actions": {"init": [], "start": [], "finish": ["ok"], "reset": []},
                              "max_samples": 500, "max_steps": 8, "seed": 42})
        self.assertEqual(fs.DEFAULT_STARTER_NAME, "state_machine")
        self.assertEqual(fs.EMITTER_EXT, {"python": "py", "js_ts": "mjs", "go": "go", "rust": "rs"})

    def test_bad_stack_name_or_missing_template_fails_closed(self) -> None:
        templates = _templates("python")
        stacks: list[Any] = ["ts", "Python", "", None, "c", ["python"]]
        for stack in stacks:
            with self.assertRaisesRegex(ValueError, "--stack must be one of"):
                fs.render_formal_starter(stack, "job", templates)
        names: list[Any] = ["module", "val", "action", "Job", "1job", "_job", "job-x", "a" * 49, "", " job", "job\n",
                            None, "jöb", 7]
        for name in names:
            with self.assertRaisesRegex(ValueError, "--name must match"):
                fs.render_formal_starter("python", name, templates)
        self.assertEqual(fs.render_formal_starter("python", "a" * 48, templates)[0]["path"],
                         f".factonio/formal/{'a' * 48}.qnt")
        with self.assertRaisesRegex(ValueError, "missing formal starter template factonio_starter_trace_emitter.go"):
            fs.render_formal_starter("go", "job", templates)

    def test_next_steps_shell_quote_the_repo_path(self) -> None:
        steps = fs.formal_starter_next_steps("/tmp/my repo", "python", "job")
        self.assertIn("verify-trace '/tmp/my repo' --config .factonio/formal/job_trace.json", steps[2])
        self.assertIn("verify-trace /tmp/repo --config", fs.formal_starter_next_steps("/tmp/repo", "go", "job")[2])

    def test_run_commands(self) -> None:
        self.assertEqual([fs.formal_starter_run_command(s, "job") for s in fs.FORMAL_STARTER_STACKS], [
            "python3 .factonio/formal/job_trace_emitter.py", "node .factonio/formal/job_trace_emitter.mjs",
            "go run .factonio/formal/job_trace_emitter.go",
            'rustc --edition 2021 -o "${TMPDIR:-/tmp}/job_trace_emitter" .factonio/formal/job_trace_emitter.rs && '
            '"${TMPDIR:-/tmp}/job_trace_emitter"'])


class TestTlcFormalStarterRender(unittest.TestCase):
    def test_every_stack_renders_a_tla_model_and_a_valid_tlc_config_with_the_quint_kit_events(self) -> None:
        from factonio.foundation.registries import validate_formal_config

        quint = fv.validate_trace_config(json.loads(_templates("python")["factonio_starter_trace.json"]))
        for stack in fs.FORMAL_STARTER_STACKS:
            files = fs.render_formal_starter(stack, "job", _templates(stack, "tlc"), "tlc")
            self.assertEqual([(f["path"], f["role"]) for f in files], [
                (".factonio/formal/job.tla", "model"), (".factonio/formal/job_tla_trace.json", "trace_config"),
                (f".factonio/formal/job_trace_emitter.{fs.EMITTER_EXT[stack]}", "emitter")])
            self.assertTrue(all("factonio_starter" not in f["content"] for f in files))
            self.assertTrue(files[0]["content"].startswith("---- MODULE job ----\n"))
            self.assertIn("--config .factonio/formal/job_tla_trace.json", files[2]["content"])
            self.assertNotIn("job_trace.json", files[2]["content"])
            config = validate_formal_config(json.loads(files[1]["content"])).to_dict()
            self.assertEqual(config, {
                "backend": "tlc", "schema_version": 1, "spec_path": ".factonio/formal/job.tla", "module": "job",
                "init": "Init", "next": "Next", "invariants": ["safety_inv"], "state_vars": quint["state_vars"],
                "set_vars": [], "event_actions": quint["event_actions"], "max_samples": 500, "max_steps": 8,
                "seed": 42, "mode": "check", "specification": "Spec", "properties": ["Progress"]})
        self.assertEqual((fs.FORMAL_STARTER_BACKENDS, fs.DEFAULT_STARTER_BACKEND), (("quint", "tlc"), "quint"))

    def test_the_tla_model_defines_every_configured_operator(self) -> None:
        model = (TEMPLATES / "factonio_starter.tla").read_text(encoding="utf-8")
        for definition in ("VARIABLES phase, started, completed\n", "\nInit ==", "\nstart ==", "\nfinish(ok) ==",
                           "\nreset ==", "\nNext ==", "\nSpec == Init /\\ [][Next]_vars /\\ WF_vars(Next)\n",
                           "\nsafety_inv ==", "\nProgress =="):
            self.assertIn(definition, model)
        self.assertTrue(model.rstrip().endswith("===="))

    def test_an_unknown_backend_fails_closed_everywhere(self) -> None:
        backends: list[Any] = ["apalache", "TLC", "", None, ["tlc"]]
        for backend in backends:
            with self.subTest(backend=backend):
                with self.assertRaisesRegex(ValueError, "--backend must be one of quint, tlc"):
                    fs.formal_starter_template_names("python", backend)
                with self.assertRaisesRegex(ValueError, "--backend must be one of"):
                    fs.render_formal_starter("python", "job", _templates("python"), backend)
                with self.assertRaisesRegex(ValueError, "--backend must be one of"):
                    fs.formal_starter_next_steps("/r", "python", "job", backend)
        with self.assertRaisesRegex(ValueError, "missing formal starter template factonio_starter.tla"):
            fs.render_formal_starter("python", "job", _templates("python"), "tlc")

    def test_tlc_next_steps_model_check_and_replay_with_the_tla_config(self) -> None:
        steps = fs.formal_starter_next_steps("/tmp/my repo", "go", "job", "tlc")
        self.assertEqual(steps[0], "From the repository root run the demo emitter: go run "
                                   ".factonio/formal/job_trace_emitter.go > .factonio/formal/job_demo.jsonl")
        self.assertIn("$FACTONIO_TLA2TOOLS_JAR", steps[1])
        self.assertEqual(steps[2], "Model-check: hermes factonio harness verify-model '/tmp/my repo' --config "
                                   ".factonio/formal/job_tla_trace.json")
        self.assertEqual(steps[3], "Replay the trace: hermes factonio harness verify-trace '/tmp/my repo' --config "
                                   ".factonio/formal/job_tla_trace.json --trace .factonio/formal/job_demo.jsonl")
        self.assertEqual(fs.formal_starter_next_steps("/r", "go", "job"),
                         fs.formal_starter_next_steps("/r", "go", "job", "quint"))


class TestScaffoldFormalStarter(unittest.TestCase):
    def setUp(self) -> None:
        self._home = isolated_hermes_home()
        self.home = self._home.__enter__()
        self.addCleanup(self._home.__exit__, None, None, None)
        self.repo = _git_repo(self.home)

    def test_writes_exactly_three_new_files_and_reports_the_contract(self) -> None:
        res = prove.scaffold_formal_starter(str(self.repo), stack="go", name="job")
        self.assertEqual({k: res[k] for k in ("ok", "written", "dry_run", "stack", "name", "run_emitter")},
                         {"ok": True, "written": True, "dry_run": False, "stack": "go", "name": "job",
                          "run_emitter": "go run .factonio/formal/job_trace_emitter.go"})
        self.assertEqual(res["repo_path"], str(self.repo.resolve()))
        self.assertEqual(res["files"], [{"path": ".factonio/formal/job.qnt", "role": "model"},
                                        {"path": ".factonio/formal/job_trace.json", "role": "trace_config"},
                                        {"path": ".factonio/formal/job_trace_emitter.go", "role": "emitter"}])
        self.assertTrue(res["next_steps"])
        self.assertEqual(_git(self.repo, "status", "--porcelain", "--untracked-files=all").splitlines(),
                         [f"?? {f['path']}" for f in res["files"]])
        rendered = fs.render_formal_starter("go", "job", _templates("go"))
        self.assertEqual([(self.repo / f["path"]).read_text(encoding="utf-8") for f in rendered],
                         [f["content"] for f in rendered])

    def test_dry_run_returns_contents_and_writes_nothing(self) -> None:
        before = _tree(self.repo)
        res = prove.scaffold_formal_starter(str(self.repo), stack="rust", dry_run=True)
        self.assertEqual((res["ok"], res["written"], res["dry_run"], res["name"]), (True, False, True, "state_machine"))
        self.assertEqual(res["files"], fs.render_formal_starter("rust", "state_machine", _templates("rust")))
        self.assertEqual(_tree(self.repo), before)

    def test_tlc_kit_writes_its_own_files_and_never_clobbers(self) -> None:
        res = prove.scaffold_formal_starter(str(self.repo), stack="python", name="job", backend="tlc")
        self.assertEqual((res["ok"], res["written"], res["backend"]), (True, True, "tlc"))
        rendered = fs.render_formal_starter("python", "job", _templates("python", "tlc"), "tlc")
        self.assertEqual(res["files"], [{"path": f["path"], "role": f["role"]} for f in rendered])
        self.assertEqual([(self.repo / f["path"]).read_text(encoding="utf-8") for f in rendered],
                         [f["content"] for f in rendered])
        self.assertEqual(res["next_steps"], fs.formal_starter_next_steps(str(self.repo.resolve()), "python", "job",
                                                                         "tlc"))
        self.assertFalse((self.repo / ".factonio" / "harness.json").exists())
        before = _tree(self.repo)
        for backend, existing in (("tlc", [".factonio/formal/job.tla", ".factonio/formal/job_tla_trace.json",
                                           ".factonio/formal/job_trace_emitter.py"]),
                                  ("quint", [".factonio/formal/job_trace_emitter.py"])):
            for dry_run in (False, True):
                res = prove.scaffold_formal_starter(str(self.repo), stack="python", name="job", backend=backend,
                                                    dry_run=dry_run)
                self.assertEqual((res["ok"], res["written"], res["refused"], res["existing"]),
                                 (False, False, True, existing))
        self.assertEqual(_tree(self.repo), before)
        self.assertEqual(prove.scaffold_formal_starter(str(self.repo), stack="go", name="other")["backend"], "quint")
        with self.assertRaisesRegex(ValueError, "--backend must be one of"):
            prove.scaffold_formal_starter(str(self.repo), stack="go", name="third", backend="apalache")
        self.assertFalse((self.repo / ".factonio/formal/third.qnt").exists())

    def test_any_existing_target_refuses_the_whole_kit_and_keeps_bytes(self) -> None:
        formal = self.repo / ".factonio" / "formal"
        for make in (lambda p: p.write_text("mine", encoding="utf-8"), lambda p: p.mkdir(),
                     lambda p: p.symlink_to(self.home / "missing")):
            for target in ("job.qnt", "job_trace.json", "job_trace_emitter.py"):
                with self.subTest(target=target, make=make):
                    shutil.rmtree(self.repo / ".factonio", ignore_errors=True)
                    formal.mkdir(parents=True)
                    make(formal / target)
                    before = _tree(self.repo)
                    for dry_run in (False, True):
                        res = prove.scaffold_formal_starter(str(self.repo), stack="python", name="job", dry_run=dry_run)
                        self.assertEqual((res["ok"], res["written"], res["refused"], res["existing"]),
                                         (False, False, True, [f".factonio/formal/{target}"]))
                    self.assertEqual(_tree(self.repo), before)

    def test_symlinked_or_non_directory_factonio_dirs_are_refused(self) -> None:
        outside = self.home / "outside"
        outside.mkdir()
        cases = ((".factonio", lambda p: p.symlink_to(outside, target_is_directory=True)),
                 (".factonio", lambda p: p.write_text("x", encoding="utf-8")),
                 (".factonio/formal", lambda p: (p.parent.mkdir(), p.symlink_to(outside))),
                 (".factonio/formal", lambda p: (p.parent.mkdir(), p.write_text("x", encoding="utf-8"))))
        for rel, make in cases:
            with self.subTest(rel=rel):
                shutil.rmtree(self.repo / ".factonio", ignore_errors=True)
                with contextlib.suppress(FileNotFoundError):
                    (self.repo / ".factonio").unlink()
                make(self.repo / rel)
                before = _tree(self.repo)
                res = prove.scaffold_formal_starter(str(self.repo), stack="js_ts", name="job")
                self.assertEqual((res["ok"], res["written"], res["refused"], res["existing"]), (False, False, True, [rel]))
                self.assertEqual((_tree(self.repo), list(outside.iterdir())), (before, []))

    def test_a_failed_write_rolls_back_every_file_and_dir_it_created(self) -> None:
        real = prove._write_new
        calls = []

        def flaky(dir_fd: int, name: str, content: str, created: list[str]) -> None:
            calls.append(name)
            if len(calls) == 3:
                real(dir_fd, name, "partial", created)
                raise OSError("disk full")
            real(dir_fd, name, content, created)

        before = _tree(self.repo)
        with mock.patch.object(prove, "_write_new", flaky), self.assertRaisesRegex(OSError, "disk full"):
            prove.scaffold_formal_starter(str(self.repo), stack="python", name="job")
        self.assertEqual((len(calls), _tree(self.repo)), (3, before))

    def test_a_dir_swapped_for_a_symlink_after_the_check_never_writes_outside_nor_succeeds(self) -> None:
        outside = self.home / "outside"
        outside.mkdir()
        real = prove._starter_blockers
        for rel in (".factonio", ".factonio/formal"):
            with self.subTest(rel=rel):
                shutil.rmtree(self.repo / ".factonio", ignore_errors=True)
                with contextlib.suppress(FileNotFoundError):
                    (self.repo / ".factonio").unlink()
                (self.repo / ".factonio" / "formal").mkdir(parents=True)

                def swap(root: Path, files: list[dict[str, str]], starter_dir: str,
                         rel: str = rel) -> tuple[list[str], str]:
                    verdict = real(root, files, starter_dir)
                    shutil.rmtree(root / rel)
                    (root / rel).symlink_to(outside, target_is_directory=True)
                    return verdict

                with mock.patch.object(prove, "_starter_blockers", swap), self.assertRaises(OSError):
                    prove.scaffold_formal_starter(str(self.repo), stack="python", name="job")
                self.assertEqual(list(outside.iterdir()), [])
                self.assertTrue((self.repo / rel).is_symlink())


class TestPythonEmitterFailsClosed(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_python_emitter()

    def test_invalid_records_raise_and_write_nothing_nor_advance_seq(self) -> None:
        out = io.StringIO()
        emitter = self.mod.TraceEmitter(out)
        emitter.emit("t", "init", {"n": 0})
        bad: list[tuple[Any, ...]] = [
            ("t", "1x", {}), ("t", "a-b", {}), ("t", "", {}), ("t", "x" * 65, {}), ("t", None, {}),
            ("t", "start", {"bad-key": 1}), ("t", "start", {1: 1}), ("t", "start", {}, {"9": 1}),
            ("-x", "init", {}), ("a b", "init", {}), ("", "init", {}), ("x" * 129, "init", {}),
            ("u", "start", {}), ("v", "init", {}, {"ok": True}),
            ("t", "start", {"v": 1.5}), ("t", "start", {"v": math.nan}), ("t", "start", {"v": None}),
            ("t", "start", {"v": {}}), ("t", "start", {"v": 'a"'}), ("t", "start", {"v": "a\\"}),
            ("t", "start", {"v": "a\n"}), ("t", "start", {"v": "\x7f"}), ("t", "start", {"v": "é"}),
            ("t", "start", {"v": [1, "a"]}), ("t", "start", {"v": [True, 1]}), ("t", "start", {"v": [[1]]}),
            ("t", "start", {"v": 2**53}), ("t", "start", {"v": -(2**53)}), ("t", "start", {"v": "a" * 70000}),
            ("t", "start", [("n", 1)]), ("t", "start", {}, [("ok", True)]),
            ("t", "type", {}), ("t", "start", {"type": 1}), ("t", "start", {}, {"type": 1}),
        ]
        for case in bad:
            with self.subTest(case=repr(case)[:80]), self.assertRaises(ValueError):
                emitter.emit(*case)
        emitter.emit("t", "start", {"n": 1})
        self.assertEqual(out.getvalue(), TWO_LINES)
        emitter.emit("t", "start", {"v": [2**53 - 1, -(2**53 - 1)], "w": ["a b~"], "x": []})
        self.assertTrue(out.getvalue().endswith('"state":{"v":[9007199254740991,-9007199254740991],"w":["a b~"],'
                                                '"x":[]},"trace_id":"t"}\n'))

    def test_more_than_2000_records_is_rejected(self) -> None:
        out = io.StringIO()
        emitter = self.mod.TraceEmitter(out)
        emitter.emit("c", "init", {})
        for _ in range(1999):
            emitter.emit("c", "start", {})
        size = len(out.getvalue())
        with self.assertRaisesRegex(ValueError, "more than 2000 records"):
            emitter.emit("d", "init", {})
        self.assertEqual(len(out.getvalue()), size)
        fv.parse_and_validate_trace(out.getvalue())

    def test_python_demo_matches_the_canonical_bytes(self) -> None:
        out = io.StringIO()
        self.mod.run_demo(out)
        data = out.getvalue().encode("utf-8")
        lines = data.decode().splitlines()
        self.assertEqual((len(lines), len(data), lines[0], lines[2]), (9, 985, FIRST_LINE, THIRD_LINE))
        self.assertEqual(hashlib.sha256(data).hexdigest(), DEMO_SHA256)


_JS_DRIVER = r"""
import assert from "node:assert/strict";
import { TraceEmitter } from %(url)s;
let out = "";
const e = new TraceEmitter({ write(chunk) { out += chunk; } });
e.emit("t", "init", { n: 0 });
const bad = [
  ["t", "1x", {}], ["t", "a-b", {}], ["t", "start", { "bad-key": 1 }], ["t", "start", {}, { "9": 1 }],
  ["-x", "init", {}], ["a b", "init", {}], ["u", "start", {}], ["v", "init", {}, { ok: true }],
  ["t", "start", { v: 1.5 }], ["t", "start", { v: NaN }], ["t", "start", { v: null }], ["t", "start", { v: {} }],
  ["t", "start", { v: undefined }], ["t", "start", { v: 1n }], ["t", "start", { v: 'a"' }],
  ["t", "start", { v: "a\\" }], ["t", "start", { v: "a\n" }], ["t", "start", { v: "\u00e9" }],
  ["t", "start", { v: [1, "a"] }], ["t", "start", { v: [true, 1] }], ["t", "start", { v: [[1]] }],
  ["t", "start", { v: 2 ** 53 }], ["t", "start", { v: -(2 ** 53) }], ["t", "start", { v: "a".repeat(70000) }],
  ["t", "start", null], ["t", "start", [1]], [7, "init", {}], ["t", 7, {}],
  ["t", "start", { v: Array(2) }], ["t", "start", { v: [1, , 2] }], ["t", "start", {}, { v: [true, , true] }],
  ["t", "type", {}], ["t", "start", { type: 1 }], ["t", "start", {}, { type: 1 }],
  ["t", "start", new Map([["phase", "running"]])], ["t", "start", {}, new Map([["ok", true]])],
  ["t", "start", new Set()], ["t", "start", new Date()],
];
for (const hidden of [
  Object.defineProperty({}, "bad-key", { value: 1 }), Object.defineProperty({}, "valid", { value: 1 }),
  { [Symbol("invalid")]: 1 }, Object.defineProperty({}, "valid", { get: () => 1, enumerable: true }),
]) bad.push(["t", "start", hidden], ["t", "start", {}, hidden]);
for (const [i, c] of bad.entries()) assert.throws(() => e.emit(...c), Error, `case ${i}`);
assert.throws(() => e.emit("t", "start", { v: Array(2) }), /sparse array holes/);
let reads = 0;
const flip = Object.defineProperty([0, 1], "0", { get: () => (reads++ ? "x" : 0), enumerable: true });
assert.throws(() => e.emit("t", "start", { v: flip }), /only enumerable data elements/);
assert.throws(() => e.emit("t", "start", {}, { v: flip }), /only enumerable data elements/);
assert.throws(() => e.emit("t", "start", { v: Object.defineProperty([1], "0", { value: 1, enumerable: false }) }));
assert.equal(reads, 0);
assert.throws(() => e.emit("t", "start", new Map([["phase", "running"]])), /must be a plain object/);
let bare = "";
new TraceEmitter({ write(chunk) { bare += chunk; } }).emit("z", "init", Object.assign(Object.create(null), { n: 1 }));
assert.equal(bare, '{"event":"init","seq":1,"state":{"n":1},"trace_id":"z"}\n');
assert.equal(e.records, 1);
e.emit("t", "start", { n: 1 });
assert.equal(out, %(two)s);
const capped = new TraceEmitter({ write() {} });
capped.emit("c", "init", {});
for (let i = 0; i < 1999; i++) capped.emit("c", "start", {});
assert.throws(() => capped.emit("d", "init", {}), /more than 2000 records/);
"""

_GO_DRIVER = r"""package main

import (
	"bytes"
	"io"
	"math"
	"strings"
	"testing"
)

func TestFailClosed(t *testing.T) {
	var out bytes.Buffer
	e := NewTraceEmitter(&out)
	if err := e.Emit("t", "init", map[string]any{"n": 0}, nil); err != nil {
		t.Fatal(err)
	}
	type c struct {
		tid, ev     string
		state, args map[string]any
	}
	v := func(x any) map[string]any { return map[string]any{"v": x} }
	bad := []c{
		{"t", "1x", nil, nil}, {"t", "a-b", nil, nil}, {"t", "start", map[string]any{"bad-key": 1}, nil},
		{"t", "start", nil, map[string]any{"9": 1}}, {"-x", "init", nil, nil}, {"a b", "init", nil, nil},
		{"u", "start", nil, nil}, {"v", "init", nil, map[string]any{"ok": true}},
		{"t", "start", v(1.5), nil}, {"t", "start", v(math.NaN()), nil}, {"t", "start", v(nil), nil},
		{"t", "start", v(map[string]any{}), nil}, {"t", "start", v(struct{}{}), nil}, {"t", "start", v(`a"`), nil},
		{"t", "start", v(`a\`), nil}, {"t", "start", v("a\n"), nil}, {"t", "start", v("\u00e9"), nil},
		{"t", "start", v([]any{1, "a"}), nil}, {"t", "start", v([]any{true, 1}), nil},
		{"t", "start", v([]any{[]any{1}}), nil}, {"t", "start", v(int64(1) << 53), nil},
		{"t", "start", v(-(int64(1) << 53)), nil}, {"t", "start", v(strings.Repeat("a", 70000)), nil},
		{"t", "start", v(float32(1)), nil}, {"t", "start", v(uint64(1)), nil},
		{"t", "type", nil, nil}, {"t", "start", map[string]any{"type": 1}, nil}, {"t", "start", nil, map[string]any{"type": 1}},
	}
	for _, b := range bad {
		if err := e.Emit(b.tid, b.ev, b.state, b.args); err == nil {
			t.Errorf("accepted %%v %%v", b.tid, b.ev)
		}
	}
	if err := e.Emit("t", "start", map[string]any{"n": 1}, nil); err != nil {
		t.Fatal(err)
	}
	if out.String() != %(two)s {
		t.Fatalf("got %%q", out.String())
	}
	capped := NewTraceEmitter(io.Discard)
	_ = capped.Emit("c", "init", nil, nil)
	for i := 0; i < 1999; i++ {
		if err := capped.Emit("c", "start", nil, nil); err != nil {
			t.Fatal(err)
		}
	}
	if err := capped.Emit("d", "init", nil, nil); err == nil || !strings.Contains(err.Error(), "more than 2000") {
		t.Fatal("record cap not enforced")
	}
}
"""

_RUST_DRIVER = r"""include!("emitter.rs");

#[cfg(test)]
mod fail_closed {
    use super::*;

    fn v(x: Value) -> Vec<(&'static str, Value)> { vec![("v", x)] }

    #[test]
    fn rejects_writes_nothing_and_caps_records() {
        let mut out: Vec<u8> = Vec::new();
        {
            let mut e = TraceEmitter::new(&mut out);
            e.emit("t", "init", &[("n", Value::Int(0))], &[]).unwrap();
            let s = |x: &str| Value::Str(x.to_string());
            let none: Vec<(&str, Value)> = vec![];
            let bad: Vec<(&str, &str, Vec<(&str, Value)>, Vec<(&str, Value)>)> = vec![
                ("t", "1x", none.clone(), none.clone()), ("t", "a-b", none.clone(), none.clone()),
                ("t", "start", vec![("bad-key", Value::Int(1))], none.clone()),
                ("t", "start", none.clone(), vec![("9", Value::Int(1))]),
                ("-x", "init", none.clone(), none.clone()), ("a b", "init", none.clone(), none.clone()),
                ("u", "start", none.clone(), none.clone()), ("v", "init", none.clone(), vec![("ok", Value::Bool(true))]),
                ("t", "start", v(s("a\"")), none.clone()), ("t", "start", v(s("a\\")), none.clone()),
                ("t", "start", v(s("a\n")), none.clone()), ("t", "start", v(s("\u{e9}")), none.clone()),
                ("t", "start", v(Value::List(vec![Value::Int(1), s("a")])), none.clone()),
                ("t", "start", v(Value::List(vec![Value::List(vec![])])), none.clone()),
                ("t", "start", v(Value::Int(1 << 53)), none.clone()),
                ("t", "start", v(Value::Int(-(1 << 53))), none.clone()),
                ("t", "start", v(s(&"a".repeat(70000))), none.clone()),
                ("t", "start", vec![("n", Value::Int(1)), ("n", Value::Int(2))], none.clone()),
                ("t", "type", none.clone(), none.clone()), ("t", "start", vec![("type", Value::Int(1))], none.clone()),
                ("t", "start", none.clone(), vec![("type", Value::Int(1))]),
            ];
            for (tid, ev, st, ar) in &bad {
                assert!(e.emit(tid, ev, st, ar).is_err(), "accepted {tid} {ev}");
            }
            e.emit("t", "start", &[("n", Value::Int(1))], &[]).unwrap();
        }
        assert_eq!(String::from_utf8(out).unwrap(), %(two)s);
        let mut capped = TraceEmitter::new(std::io::sink());
        capped.emit("c", "init", &[], &[]).unwrap();
        for _ in 0..1999 {
            capped.emit("c", "start", &[], &[]).unwrap();
        }
        assert!(capped.emit("d", "init", &[], &[]).unwrap_err().contains("more than 2000"));
    }
}
"""


class TestNativeEmitters(unittest.TestCase):
    """Every available toolchain runs its real emitter: canonical bytes, schema-valid output, fail-closed input."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="factonio-starter-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _run(self, argv: list[str], cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, timeout=300, check=False,
                              env={**os.environ, "PATH": os.pathsep.join(filter(None, (RUST_BIN, os.environ.get("PATH", "")))),
                                   "GOFLAGS": "", **env})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc

    def test_each_scaffolded_emitter_prints_the_byte_identical_demo_trace(self) -> None:
        config = fv.validate_trace_config(json.loads((TEMPLATES / "factonio_starter_trace.json").read_text()))
        with isolated_hermes_home() as home:
            repo = _git_repo(home)
            for stack in (s for s in fs.FORMAL_STARTER_STACKS if AVAILABLE[s]):
                with self.subTest(stack=stack):
                    res = prove.scaffold_formal_starter(str(repo), stack=stack, name=f"job_{stack}")
                    proc = self._run(["/bin/sh", "-c", res["run_emitter"]], repo, TMPDIR=str(self.tmp))
                    data = proc.stdout.encode("utf-8")
                    self.assertEqual(hashlib.sha256(data).hexdigest(), DEMO_SHA256, proc.stdout)
                    parsed = fv.parse_and_validate_trace(proc.stdout, allowed_events=config["event_actions"],
                                                         state_vars=config["state_vars"])
                    self.assertEqual((parsed["trace_count"], parsed["record_count"]), (2, 9))

    @unittest.skipUnless(HAS_NODE, "node unavailable")
    def test_js_emitter_fails_closed(self) -> None:
        url = json.dumps((TEMPLATES / "factonio_starter_trace_emitter.mjs").as_uri())
        driver = self.tmp / "driver.mjs"
        driver.write_text(_JS_DRIVER % {"url": url, "two": json.dumps(TWO_LINES)}, encoding="utf-8")
        self._run(["node", str(driver)], self.tmp)

    @unittest.skipUnless(HAS_GO, "go unavailable")
    def test_go_emitter_fails_closed(self) -> None:
        shutil.copy(TEMPLATES / "factonio_starter_trace_emitter.go", self.tmp / "emitter.go")
        (self.tmp / "go.mod").write_text("module starter\n\ngo 1.21\n", encoding="utf-8")
        (self.tmp / "emitter_test.go").write_text(_GO_DRIVER % {"two": json.dumps(TWO_LINES)}, encoding="utf-8")
        self._run(["go", "vet", "."], self.tmp)
        self._run(["go", "test", "-count=1", "."], self.tmp)

    @unittest.skipUnless(HAS_RUSTC, "rustc unavailable")
    def test_rust_emitter_fails_closed(self) -> None:
        shutil.copy(TEMPLATES / "factonio_starter_trace_emitter.rs", self.tmp / "emitter.rs")
        (self.tmp / "driver.rs").write_text(_RUST_DRIVER % {"two": json.dumps(TWO_LINES)}, encoding="utf-8")
        self._run(["rustc", "--edition", "2021", "--test", "-o", str(self.tmp / "driver"), "driver.rs"], self.tmp)
        self._run([str(self.tmp / "driver")], self.tmp)


_FAKE_TOOL = """#!{python}
import json, os, sys
argv = sys.argv[1:]
step = ("sany" if "tla2sany.SANY" in argv else "tlc") if "-cp" in argv else argv[2]
here = os.path.dirname(os.path.abspath(__file__))
files = {{n: open(n, encoding="utf-8").read() for n in sorted(os.listdir("."))}}
with open(os.path.join(here, "calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"step": step, "argv": argv, "files": files}}) + "\\n")
sys.stdout.write(step + " out")
with open(os.path.join(here, "fail"), encoding="utf-8") as fh:
    sys.exit(12 if fh.read() == step else 0)
"""


class TestVerifyFormalModel(unittest.TestCase):
    """`prove.verify_formal_model` over the `FormalBackend` port, with fake `java` / `npx` executables on PATH."""

    def setUp(self) -> None:
        self._home = isolated_hermes_home()
        self.home = self._home.__enter__()
        self.addCleanup(self._home.__exit__, None, None, None)
        self.repo = _git_repo(self.home)
        bin_dir = self.home / "fakebin"
        bin_dir.mkdir()
        for tool in ("java", "npx"):
            (bin_dir / tool).write_text(_FAKE_TOOL.format(python=sys.executable), encoding="utf-8")
            (bin_dir / tool).chmod(0o755)
        self.jar = self.home / "tla2tools.jar"
        self.jar.write_bytes(b"PK")
        self.log, self.fail = bin_dir / "calls.jsonl", bin_dir / "fail"
        self.fail.write_text("", encoding="utf-8")
        patcher = mock.patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
                                               "FACTONIO_TLA2TOOLS_JAR": str(self.jar)})
        patcher.start()
        self.addCleanup(patcher.stop)
        prove.scaffold_formal_starter(str(self.repo), stack="python", name="job", backend="tlc")
        prove.scaffold_formal_starter(str(self.repo), stack="go", name="job")

    def _calls(self) -> list[dict[str, Any]]:
        calls = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        self.log.write_text("", encoding="utf-8")
        return calls

    def _verify(self, config: str, **kwargs: Any) -> dict[str, Any]:
        self.log.write_text("", encoding="utf-8")
        return prove.verify_formal_model(str(self.repo), config_path=f".factonio/formal/{config}", **kwargs)

    def test_tlc_runs_sany_then_exhaustive_tlc_with_spec_invariants_and_properties(self) -> None:
        res = self._verify("job_tla_trace.json")
        self.assertEqual(sorted(res), sorted(["ok", "repo", "spec", "module", "backend", "formal_backend",
                                              "model_check_ok", "steps", "exit_code", "timed_out", "unrunnable",
                                              "stdout", "stderr", "errors"]))
        self.assertEqual({k: res[k] for k in ("ok", "spec", "module", "backend", "formal_backend", "model_check_ok",
                                              "exit_code", "timed_out", "unrunnable", "stdout", "errors")},
                         {"ok": True, "spec": ".factonio/formal/job.tla", "module": "job", "backend": "tlc",
                          "formal_backend": "tlc", "model_check_ok": True, "exit_code": 0, "timed_out": False,
                          "unrunnable": False, "stdout": "tlc out", "errors": []})
        self.assertEqual(res["steps"], [{"name": n, "ok": True, "exit_code": 0, "timed_out": False, "unrunnable": False}
                                        for n in ("sany", "tlc")])
        calls = self._calls()
        self.assertEqual([c["step"] for c in calls], ["sany", "tlc"])
        self.assertEqual(calls[1]["argv"][-3:], ["-config", "_ft_sim.cfg", "job.tla"])
        self.assertNotIn("-simulate", calls[1]["argv"])
        self.assertEqual(calls[1]["files"]["_ft_sim.cfg"], "SPECIFICATION Spec\nINVARIANT safety_inv\nPROPERTY Progress\n")
        self.assertEqual(sorted(calls[1]["files"]), ["_ft_sim.cfg", "job.tla"])
        self.assertFalse(any(name.startswith("_ft_replay") for c in calls for name in c["files"]))

    def test_quint_runs_parse_typecheck_and_run_with_the_config_bounds(self) -> None:
        res = self._verify("job_trace.json")
        self.assertEqual((res["ok"], res["backend"], res["formal_backend"], res["model_check_ok"], res["spec"]),
                         (True, "typescript", "quint", True, ".factonio/formal/job.qnt"))
        self.assertEqual([s["name"] for s in res["steps"]], ["parse", "typecheck", "run"])
        run = self._calls()[-1]["argv"]
        for flag, value in (("--invariant", "safety_inv"), ("--max-samples", "500"), ("--max-steps", "8"),
                            ("--seed", "42")):
            self.assertEqual(run[run.index(flag) + 1], value)
        self.assertEqual(run[-1], "job.qnt")

    def test_a_failing_step_stops_the_run_and_fails_closed(self) -> None:
        for config, step, ran, model in (("job_tla_trace.json", "tlc", ["sany", "tlc"], False),
                                         ("job_tla_trace.json", "sany", ["sany"], None),
                                         ("job_trace.json", "run", ["parse", "typecheck", "run"], False),
                                         ("job_trace.json", "parse", ["parse"], None)):
            with self.subTest(config=config, step=step):
                self.fail.write_text(step, encoding="utf-8")
                res = self._verify(config)
                backend = "tlc" if config.endswith("tla_trace.json") else "quint"
                self.assertEqual((res["ok"], res["model_check_ok"], res["exit_code"], res["unrunnable"], res["stdout"]),
                                 (False, model, 12, False, f"{step} out"))
                self.assertEqual([s["name"] for s in res["steps"]], ran)
                self.assertEqual(res["errors"], [f"{backend} {step} failed (exit 12)"])

    def test_a_missing_jar_or_spec_is_not_ok_and_spawns_nothing(self) -> None:
        with mock.patch.dict(os.environ, {"FACTONIO_TLA2TOOLS_JAR": ""}):
            res = self._verify("job_tla_trace.json")
        self.assertEqual((res["ok"], res["unrunnable"], res["steps"], res["exit_code"]), (False, True, [], None))
        self.assertIn("$FACTONIO_TLA2TOOLS_JAR", res["errors"][0])
        (self.repo / ".factonio/formal/job.tla").unlink()
        res = self._verify("job_tla_trace.json")
        self.assertEqual((res["ok"], res["unrunnable"], res["steps"]), (False, False, []))
        self.assertTrue(res["errors"][0].startswith("invalid spec: spec .factonio/formal/job.tla is unreadable"))
        self.assertEqual(self._calls(), [])

    def test_invalid_repo_config_or_timeout_raises(self) -> None:
        (self.repo / "bad.json").write_text('{"backend": "tlc", "module": "job"}', encoding="utf-8")
        for kwargs in ({"config_path": "../x.json"}, {"config_path": "/abs.json"}, {"config_path": "missing.json"},
                       {"config_path": "bad.json"}, {"config_path": ".factonio/formal/job_tla_trace.json", "timeout": 0},
                       {"config_path": ".factonio/formal/job_tla_trace.json", "spec_path": "../job.tla"},
                       {"config_path": ".factonio/formal/job_tla_trace.json", "spec_path": ".factonio/formal/job.qnt"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                prove.verify_formal_model(str(self.repo), **kwargs)
        with self.assertRaises(ValueError):
            prove.verify_formal_model(str(self.home / "nope"), config_path=".factonio/formal/job_tla_trace.json")


@unittest.skipUnless(HAS_TLC, "java or an absolute $FACTONIO_TLA2TOOLS_JAR unavailable")
class TestTlcStarter(unittest.TestCase):
    def test_model_checks_and_the_demo_replays_while_a_broken_model_or_tampered_trace_fails(self) -> None:
        from factonio.harness import verify_formal_model, verify_formal_trace

        with isolated_hermes_home() as home:
            repo = _git_repo(home)
            prove.scaffold_formal_starter(str(repo), stack="python", name="job", backend="tlc")
            config = ".factonio/formal/job_tla_trace.json"
            model = verify_formal_model(str(repo), config_path=config, timeout=600)
            self.assertEqual((model["ok"], model["model_check_ok"], [s["name"] for s in model["steps"]]),
                             (True, True, ["sany", "tlc"]), model)
            self.assertIn("Model checking completed. No error has been found.", model["stdout"])
            demo = subprocess.run([sys.executable, ".factonio/formal/job_trace_emitter.py"], cwd=str(repo),
                                  capture_output=True, text=True, timeout=60, check=True).stdout
            self.assertEqual(hashlib.sha256(demo.encode("utf-8")).hexdigest(), DEMO_SHA256)
            (repo / "out.jsonl").write_text(demo, encoding="utf-8")
            (repo / "bad.jsonl").write_text(demo.replace(THIRD_LINE, THIRD_LINE.replace('"completed":1', '"completed":2')),
                                            encoding="utf-8")
            ok = verify_formal_trace(str(repo), config_path=config, trace_path="out.jsonl", timeout=600)
            self.assertEqual((ok["ok"], ok["trace_count"], ok["record_count"]), (True, 2, 9), ok)
            bad = verify_formal_trace(str(repo), config_path=config, trace_path="bad.jsonl", timeout=600)
            self.assertEqual((bad["ok"], bad["errors"]), (False, ["tlc replay rejected the trace (exit 11)"]), bad)
            spec = repo / ".factonio/formal/job.tla"
            good = spec.read_text(encoding="utf-8")
            for fault, violated in ((" /\\ WF_vars(Next)", "Temporal property Progress was violated"),
                                    ("completed + 1 ELSE", "Invariant safety_inv is violated")):
                spec.write_text(good.replace(fault, "" if "WF" in fault else "completed + 2 ELSE"), encoding="utf-8")
                broken = verify_formal_model(str(repo), config_path=config, timeout=600)
                self.assertEqual((broken["ok"], broken["model_check_ok"]), (False, False), broken)
                self.assertIn(violated, broken["stdout"])


@unittest.skipUnless(HAS_NPX, "npx (Quint) unavailable")
class TestQuintStarter(unittest.TestCase):
    def test_model_checks_and_the_demo_replays_while_a_tampered_trace_fails(self) -> None:
        from factonio.harness import verify_formal_trace

        with isolated_hermes_home() as home:
            repo = _git_repo(home)
            prove.scaffold_formal_starter(str(repo), stack="python", name="job")
            proc = subprocess.run([*QUINT, "run", "--backend", "typescript", "--max-samples", "500", "--max-steps", "8",
                                   "--seed", "42", "--invariant", "safety_inv", ".factonio/formal/job.qnt"],
                                  cwd=str(repo), capture_output=True, text=True, timeout=600, check=False)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            demo = subprocess.run([sys.executable, ".factonio/formal/job_trace_emitter.py"], cwd=str(repo),
                                  capture_output=True, text=True, timeout=60, check=True).stdout
            (repo / "out.jsonl").write_text(demo, encoding="utf-8")
            tampered = demo.replace('"completed":1,"phase":"done","started":1},"trace_id":"demo_success"',
                                    '"completed":2,"phase":"done","started":1},"trace_id":"demo_success"', 1)
            self.assertNotEqual(tampered, demo)
            (repo / "bad.jsonl").write_text(tampered, encoding="utf-8")
            ok = verify_formal_trace(str(repo), config_path=".factonio/formal/job_trace.json", trace_path="out.jsonl")
            self.assertEqual((ok["ok"], ok["trace_count"], ok["record_count"]), (True, 2, 9), ok)
            bad = verify_formal_trace(str(repo), config_path=".factonio/formal/job_trace.json", trace_path="bad.jsonl")
            self.assertFalse(bad["ok"], bad)


if __name__ == "__main__":
    unittest.main()
