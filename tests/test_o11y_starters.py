"""O11y starters: the pure `harness/o11y_starter.py` core, the non-clobbering `prove.scaffold_o11y_starter` shell and
the bundled stdlib-only Python, JS, Go and Rust OTLP/JSON captures (byte-identical demo document that `otel_traces`
parses and the suggested hook's report config passes, fail-closed capture API). Python and Node always run; Go and
Rust are skipped (never passed) when their toolchain is absent.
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
from tests.test_formal_starters import HAS_GO, HAS_RUSTC, RUST_BIN, _git_repo, _tree

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.registries import REPORT_PARSER_REGISTRY, validate_report_config
from factonio.harness import o11y_starter as o11y
from factonio.harness import prove
from factonio.harness.reports import evaluate_report
from factonio.harness.schema import validate_hooks

TEMPLATES = PLUGIN_ROOT / "src" / "factonio" / "harness" / "templates" / "o11y"
DEMO = (
    '{"resourceSpans":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":"factonio-o11y-demo"}}]},'
    '"scopeSpans":[{"scope":{"name":"factonio.otlp_capture"},"spans":['
    '{"traceId":"00000000000000000000000000000001","spanId":"0000000000000001","name":"GET /smoke",'
    '"startTimeUnixNano":"1700000000000000000","endTimeUnixNano":"1700000000005000000",'
    '"attributes":[{"key":"http.route","value":{"stringValue":"/smoke"}}],"status":{"code":0}},'
    '{"traceId":"00000000000000000000000000000001","spanId":"0000000000000002","parentSpanId":"0000000000000001",'
    '"name":"render","startTimeUnixNano":"1700000000001000000","endTimeUnixNano":"1700000000003000000",'
    '"attributes":[],"status":{"code":0}}]}]}]}\n'
)
DEMO_SHA256 = hashlib.sha256(DEMO.encode()).hexdigest()
DEMO_METRICS = {"spans": 2, "traces": 1, "error_spans": 0, "orphan_spans": 0, "duration_ms": 5.0,
                "p95_duration_ms": 5.0}


def _templates() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in TEMPLATES.glob("otlp_capture.*")}


def _load_python_capture() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("_otlp_capture", TEMPLATES / "otlp_capture.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _gate(data: bytes, stack: str = "python") -> dict[str, Any]:
    """The suggested hook's report verdict on ``data`` (parsed by `otel_traces`)."""
    report = o11y.suggested_o11y_hook(stack)["report"]
    config = validate_report_config(report, hook_kind="o11y_check")
    return evaluate_report(config, REPORT_PARSER_REGISTRY.get("otel_traces").parse(data))


class TestO11yStarterCore(unittest.TestCase):
    def test_constants_and_one_verbatim_capture_per_stack(self) -> None:
        self.assertEqual(o11y.O11Y_STARTER_STACKS, ("python", "js_ts", "go", "rust"))
        self.assertEqual(o11y.CAPTURE_EXT, {"python": "py", "js_ts": "mjs", "go": "go", "rust": "rs"})
        self.assertEqual((o11y.STARTER_DIR, o11y.REPORT_PATH), (".factonio/o11y", "build/factonio/o11y/spans.json"))
        self.assertEqual(sorted(_templates()), sorted(f"otlp_capture.{e}" for e in o11y.CAPTURE_EXT.values()))
        for stack, ext in o11y.CAPTURE_EXT.items():
            with self.subTest(stack=stack):
                name = f"otlp_capture.{ext}"
                self.assertEqual(o11y.o11y_starter_template_name(stack), name)
                self.assertEqual(o11y.render_o11y_starter(stack, _templates()), [
                    {"path": f".factonio/o11y/{name}", "role": "capture", "content": _templates()[name]}])

    def test_bad_stack_or_missing_template_fails_closed(self) -> None:
        class Lookalike:  # equal to every stack id, but no str: never accepted
            __hash__ = None  # type: ignore[assignment]  # mirrors an `__eq__` override

            def __eq__(self, other: object) -> bool:
                return True

        stacks: list[Any] = ["ts", "Python", "", None, "jvm", ["python"], " python", Lookalike()]
        for stack in stacks:
            with self.subTest(stack=repr(stack)), self.assertRaisesRegex(ValueError, "--stack must be one of python, "
                                                                                    "js_ts, go, rust; got"):
                o11y.render_o11y_starter(stack, _templates())
        for templates in ({}, {"otlp_capture.go": None}, {"otlp_capture.go": b"package main"}):
            with self.subTest(templates=templates), self.assertRaisesRegex(
                    ValueError, "missing o11y starter template otlp_capture.go"):
                o11y.render_o11y_starter("go", templates)
        self.assertEqual(o11y.render_o11y_starter("go", {"otlp_capture.go": ""})[0]["content"], "")

    def test_run_commands(self) -> None:
        self.assertEqual([o11y.o11y_starter_run_command(s) for s in o11y.O11Y_STARTER_STACKS], [
            "python3 .factonio/o11y/otlp_capture.py", "node .factonio/o11y/otlp_capture.mjs",
            "go run .factonio/o11y/otlp_capture.go",
            'rustc --edition 2021 -o "${TMPDIR:-/tmp}/otlp_capture" .factonio/o11y/otlp_capture.rs && '
            '"${TMPDIR:-/tmp}/otlp_capture"'])

    def test_suggested_hook_is_valid_harness_input_gating_service_name(self) -> None:
        self.assertEqual(o11y.suggested_o11y_hook("python"), {
            "name": "o11y-traces", "kind": "o11y_check",
            "command": "python3 .factonio/o11y/otlp_capture.py --out build/factonio/o11y/spans.json",
            "optional": False,
            "description": "Gate the OTLP/JSON spans the o11y starter capture writes (replace the demo with your "
                           "instrumented run).",
            "report": {"parser": "otel_traces", "path": "build/factonio/o11y/spans.json",
                       "required_attributes": ["service.name"]},
        })
        for stack in o11y.O11Y_STARTER_STACKS:
            with self.subTest(stack=stack):
                hook = o11y.suggested_o11y_hook(stack)
                self.assertEqual(hook["command"], f"{o11y.o11y_starter_run_command(stack)} --out {o11y.REPORT_PATH}")
                [valid] = validate_hooks([hook])
                self.assertEqual((valid["kind"], valid["optional"], valid["report"]["required_attributes"]),
                                 ("o11y_check", False, ["service.name"]))

    def test_next_steps_name_the_demo_report_path_and_shell_quote_the_repo(self) -> None:
        steps = o11y.o11y_starter_next_steps("/tmp/my repo", "go")
        self.assertEqual(len(steps), 4)
        self.assertIn("go run .factonio/o11y/otlp_capture.go", steps[0])
        self.assertIn("go run .factonio/o11y/otlp_capture.go --out build/factonio/o11y/spans.json", steps[1])
        self.assertIn("harness check '/tmp/my repo' --run-hooks", steps[3])
        self.assertIn("harness check /tmp/repo --run-hooks", o11y.o11y_starter_next_steps("/tmp/repo", "go")[3])


class TestScaffoldO11yStarter(unittest.TestCase):
    def setUp(self) -> None:
        self._home = isolated_hermes_home()
        self.home = self._home.__enter__()
        self.addCleanup(self._home.__exit__, None, None, None)
        self.repo = _git_repo(self.home)

    def test_writes_exactly_one_new_file_and_reports_the_contract(self) -> None:
        harness = self.repo / ".factonio" / "harness.json"
        harness.parent.mkdir()
        harness.write_text('{"schema_version": 4}\n', encoding="utf-8")
        res = prove.scaffold_o11y_starter(str(self.repo), stack="js_ts")
        self.assertEqual(sorted(res), ["dry_run", "files", "next_steps", "ok", "repo", "repo_path", "run_demo", "stack",
                                       "suggested_hook", "written"])
        self.assertEqual({k: res[k] for k in ("ok", "written", "dry_run", "stack", "run_demo", "files")},
                         {"ok": True, "written": True, "dry_run": False, "stack": "js_ts",
                          "run_demo": "node .factonio/o11y/otlp_capture.mjs",
                          "files": [{"path": ".factonio/o11y/otlp_capture.mjs", "role": "capture"}]})
        self.assertEqual((res["repo_path"], res["suggested_hook"], res["next_steps"]),
                         (str(self.repo.resolve()), o11y.suggested_o11y_hook("js_ts"),
                          o11y.o11y_starter_next_steps(str(self.repo.resolve()), "js_ts")))
        self.assertEqual((self.repo / ".factonio/o11y/otlp_capture.mjs").read_bytes(),
                         (TEMPLATES / "otlp_capture.mjs").read_bytes())
        self.assertEqual(harness.read_text(encoding="utf-8"), '{"schema_version": 4}\n')
        self.assertEqual(_git_status(self.repo), ["?? .factonio/harness.json", "?? .factonio/o11y/otlp_capture.mjs"])

    def test_dry_run_returns_the_content_and_writes_nothing(self) -> None:
        before = _tree(self.repo)
        res = prove.scaffold_o11y_starter(str(self.repo), stack="rust", dry_run=True)
        self.assertEqual((res["ok"], res["written"], res["dry_run"]), (True, False, True))
        self.assertEqual(res["files"], o11y.render_o11y_starter("rust", _templates()))
        self.assertEqual(_tree(self.repo), before)

    def test_an_existing_target_is_refused_and_keeps_its_bytes(self) -> None:
        target = self.repo / ".factonio" / "o11y" / "otlp_capture.py"
        for make in (lambda p: p.write_text("mine", encoding="utf-8"), lambda p: p.mkdir(),
                     lambda p: p.symlink_to(self.home / "missing")):
            with self.subTest(make=make):
                shutil.rmtree(self.repo / ".factonio", ignore_errors=True)
                target.parent.mkdir(parents=True)
                make(target)
                before = _tree(self.repo)
                for dry_run in (False, True):
                    res = prove.scaffold_o11y_starter(str(self.repo), stack="python", dry_run=dry_run)
                    self.assertEqual((res["ok"], res["written"], res["refused"], res["existing"], res["error"]),
                                     (False, False, True, [".factonio/o11y/otlp_capture.py"],
                                      "would overwrite existing path(s): .factonio/o11y/otlp_capture.py"))
                self.assertEqual(_tree(self.repo), before)
        res = prove.scaffold_o11y_starter(str(self.repo), stack="go")  # another stack's file is no blocker
        self.assertEqual((res["ok"], res["written"]), (True, True))

    def test_symlinked_or_non_directory_starter_dirs_are_refused(self) -> None:
        outside = self.home / "outside"
        outside.mkdir()
        cases = ((".factonio", lambda p: p.symlink_to(outside, target_is_directory=True)),
                 (".factonio", lambda p: p.write_text("x", encoding="utf-8")),
                 (".factonio/o11y", lambda p: (p.parent.mkdir(), p.symlink_to(outside))),
                 (".factonio/o11y", lambda p: (p.parent.mkdir(), p.write_text("x", encoding="utf-8"))))
        for rel, make in cases:
            with self.subTest(rel=rel):
                shutil.rmtree(self.repo / ".factonio", ignore_errors=True)
                with contextlib.suppress(FileNotFoundError):
                    (self.repo / ".factonio").unlink()
                make(self.repo / rel)
                before = _tree(self.repo)
                res = prove.scaffold_o11y_starter(str(self.repo), stack="go")
                self.assertEqual((res["ok"], res["written"], res["refused"], res["existing"], res["error"]),
                                 (False, False, True, [rel], f"{rel} is a symlink or not a directory: {rel}"))
                self.assertEqual((_tree(self.repo), list(outside.iterdir())), (before, []))

    def test_a_failed_write_rolls_back_every_file_and_dir_it_created(self) -> None:
        real = prove._write_new

        def flaky(dir_fd: int, name: str, content: str, created: list[str]) -> None:
            real(dir_fd, name, "partial", created)
            raise OSError("disk full")

        before = _tree(self.repo)
        with mock.patch.object(prove, "_write_new", flaky), self.assertRaisesRegex(OSError, "disk full"):
            prove.scaffold_o11y_starter(str(self.repo), stack="python")
        self.assertEqual(_tree(self.repo), before)

    def test_a_dir_swapped_for_a_symlink_after_the_check_never_writes_outside(self) -> None:
        outside = self.home / "outside"
        outside.mkdir()
        real = prove._starter_blockers
        for rel in (".factonio", ".factonio/o11y"):
            with self.subTest(rel=rel):
                shutil.rmtree(self.repo / ".factonio", ignore_errors=True)
                with contextlib.suppress(FileNotFoundError):
                    (self.repo / ".factonio").unlink()
                (self.repo / ".factonio" / "o11y").mkdir(parents=True)

                def swap(root: Path, files: list[dict[str, str]], starter_dir: str,
                         rel: str = rel) -> tuple[list[str], str]:
                    verdict = real(root, files, starter_dir)
                    shutil.rmtree(root / rel)
                    (root / rel).symlink_to(outside, target_is_directory=True)
                    return verdict

                with mock.patch.object(prove, "_starter_blockers", swap), self.assertRaises(OSError):
                    prove.scaffold_o11y_starter(str(self.repo), stack="python")
                self.assertEqual(list(outside.iterdir()), [])

    def test_unknown_stack_raises_before_any_write(self) -> None:
        before = _tree(self.repo)
        with self.assertRaisesRegex(ValueError, "--stack must be one of"):
            prove.scaffold_o11y_starter(str(self.repo), stack="jvm")
        self.assertEqual(_tree(self.repo), before)


def _git_status(repo: Path) -> list[str]:
    proc = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=str(repo),
                          capture_output=True, text=True, check=True)
    return proc.stdout.splitlines()


class TestDemoCaptures(unittest.TestCase):
    """Each scaffolded capture prints the pinned demo and writes it with the suggested hook's command."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="factonio-o11y-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _sh(self, command: str, cwd: Path) -> subprocess.CompletedProcess[bytes]:
        env = {**os.environ, "PATH": os.pathsep.join(filter(None, (RUST_BIN, os.environ.get("PATH", "")))),
               "HOME": str(self.tmp), "TMPDIR": str(self.tmp), "GOCACHE": str(self.tmp / "gocache"), "GOFLAGS": "",
               "GOTOOLCHAIN": "local"}
        return subprocess.run(["/bin/sh", "-c", command], cwd=str(cwd), capture_output=True, timeout=300,
                              check=False, env=env)

    def assert_demo(self, stack: str) -> None:
        self.assertEqual(json.loads(DEMO)["resourceSpans"][0]["resource"]["attributes"][0]["key"], "service.name")
        with isolated_hermes_home() as home:
            repo = _git_repo(home)
            res = prove.scaffold_o11y_starter(str(repo), stack=stack)
            proc = self._sh(res["run_demo"], repo)
            self.assertEqual((proc.returncode, proc.stdout.decode()), (0, DEMO), proc.stderr.decode())
            self.assertEqual(hashlib.sha256(proc.stdout).hexdigest(), DEMO_SHA256)
            self.assertEqual(dict(REPORT_PARSER_REGISTRY.get("otel_traces").parse(proc.stdout).metrics), DEMO_METRICS)
            self.assertEqual(_gate(proc.stdout, stack)["ok"], True)
            proc = self._sh(res["suggested_hook"]["command"], repo)
            self.assertEqual(proc.returncode, 0, proc.stderr.decode())
            self.assertEqual((repo / o11y.REPORT_PATH).read_bytes(), DEMO.encode())
            bad = self._sh(f"{res['run_demo']} --bogus", repo)
            self.assertEqual((bad.returncode != 0, bad.stdout), (True, b""))  # `go run` maps exit 2 to 1
            self.assertIn(b"usage: otlp_capture", bad.stderr)

    def test_python_demo(self) -> None:
        self.assert_demo("python")

    def test_js_demo(self) -> None:  # never skipped: CI always has node
        self.assert_demo("js_ts")

    @unittest.skipUnless(HAS_GO, "go unavailable")
    def test_go_demo(self) -> None:
        self.assert_demo("go")

    @unittest.skipUnless(HAS_RUSTC, "rustc unavailable")
    def test_rust_demo(self) -> None:
        self.assert_demo("rust")


class TestPythonCaptureApi(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_python_capture()

    def test_demo_capture_is_the_pinned_document_and_passes_the_gate(self) -> None:
        self.assertEqual(self.mod.demo_capture().to_otlp_json(), DEMO)
        verdict = _gate(DEMO.encode())
        self.assertEqual((verdict["ok"], verdict["violations"], verdict["metrics"]), (True, [], DEMO_METRICS))

    def test_real_spans_use_wall_clock_and_unique_nonzero_ids(self) -> None:
        capture = self.mod.OtlpCapture("svc")
        start = __import__("time").time_ns()
        root = capture.start_span("root", {"s": "é\"\\\n\U0001F600", "b": False, "i": -(2**63), "f": 0.5,
                                           "big": 2**63 - 1})
        children = [capture.start_span(f"c{n}", parent=root) for n in range(50)]
        for child in children:
            child.end(error=child.name == "c3")
        root.set_attributes({"late": 1}).end()
        doc = json.loads(capture.to_otlp_json())
        spans = doc["resourceSpans"][0]["scopeSpans"][0]["spans"]
        self.assertEqual(len({s["spanId"] for s in spans}), 51)
        self.assertEqual({s["traceId"] for s in spans}, {spans[0]["traceId"]})
        self.assertTrue(all(start <= int(s["startTimeUnixNano"]) <= int(s["endTimeUnixNano"]) for s in spans))
        self.assertEqual([s["name"] for s in spans][:2], ["root", "c0"])
        self.assertEqual({a["key"]: a["value"] for a in spans[0]["attributes"]}, {
            "b": {"boolValue": False}, "big": {"intValue": str(2**63 - 1)}, "f": {"doubleValue": 0.5},
            "i": {"intValue": str(-(2**63))}, "late": {"intValue": "1"}, "s": {"stringValue": "é\"\\\n\U0001F600"}})
        self.assertIn('"stringValue":"\\u00e9\\"\\\\\\u000a\\ud83d\\ude00"', capture.to_otlp_json())
        summary = REPORT_PARSER_REGISTRY.get("otel_traces").parse(capture.to_otlp_json().encode())
        self.assertEqual((summary.metrics["spans"], summary.metrics["error_spans"], summary.metrics["orphan_spans"]),
                         (51, 1, 0))
        second = self.mod.OtlpCapture("svc").start_span("other")
        self.assertNotEqual(second.trace_id, root.trace_id)

    def test_invalid_input_raises_and_unended_spans_are_not_exported(self) -> None:
        capture = self.mod.OtlpCapture("svc", clock=lambda: 10)
        root = capture.start_span("root")
        for bad in ({"v": math.nan}, {"v": math.inf}, {"v": 2**63}, {"v": -(2**63) - 1}, {"v": None}, {"v": [1]},
                    {"": 1}, {1: 1}, [("v", 1)]):
            with self.subTest(bad=repr(bad)), self.assertRaises(ValueError):
                root.set_attributes(bad)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            root.set_attributes({"ok": 1, "bad": math.nan})
        self.assertNotIn('"ok"', (root.end(), capture.to_otlp_json())[1])
        with self.assertRaisesRegex(ValueError, "already ended"):
            root.end()
        for args, kwargs in ((("",), {}), ((None,), {}), (("x",), {"parent": self.mod.OtlpCapture("o").start_span("p")}),
                             (("x",), {"parent": "root"})):
            with self.subTest(args=args), self.assertRaises(ValueError):
                capture.start_span(*args, **kwargs)
        for name in ("", None):
            with self.assertRaises(ValueError):
                self.mod.OtlpCapture(name)
        capture.start_span("open", parent=root)
        self.assertEqual(json.loads(capture.to_otlp_json())["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["name"],
                         "root")
        self.assertEqual(len(json.loads(capture.to_otlp_json())["resourceSpans"][0]["scopeSpans"][0]["spans"]), 1)

    def test_a_backwards_clock_never_ends_before_start_and_a_stuck_id_source_fails(self) -> None:
        ticks = iter((100, 50))
        capture = self.mod.OtlpCapture("svc", clock=lambda: next(ticks))
        span = capture.start_span("s")
        span.end()
        self.assertEqual((span.start_ns, span.end_ns), (100, 100))
        for source in (lambda n: bytes(n), lambda n: b"\x01" * (n + 1)):
            with self.subTest(source=source), self.assertRaisesRegex(ValueError, "could not draw a fresh 16-byte id"):
                self.mod.OtlpCapture("svc", new_id=source).start_span("s")
        same = self.mod.OtlpCapture("svc", new_id=lambda n: b"\x01" * n)
        same.start_span("a")
        with self.assertRaisesRegex(ValueError, "could not draw a fresh 16-byte id"):
            same.start_span("b")

    def test_write_creates_parent_dirs_and_main_rejects_other_arguments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "a" / "b" / "spans.json"
            self.assertEqual(self.mod.main(["--out", str(out)]), 0)
            self.assertEqual(out.read_text(encoding="utf-8"), DEMO)
        with mock.patch.object(sys, "stderr", io.StringIO()) as err:
            for argv in (["--out"], ["--out", ""], ["x"], ["--out", "a", "b"]):
                self.assertEqual(self.mod.main(argv), 2)
        self.assertEqual(err.getvalue(), "usage: otlp_capture.py [--out <path>]\n" * 4)


_JS_DRIVER = r"""
import assert from "node:assert/strict";
import { OtlpCapture, demoCapture } from %(url)s;
assert.equal(demoCapture().toOtlpJson(), %(demo)s);
const c = new OtlpCapture("svc");
const root = c.startSpan("root", { s: "\u00e9\"\\\n\u{1F600}", b: false, i: -(2n ** 63n), f: 0.5, n: 7 });
const kids = Array.from({ length: 50 }, (_, n) => c.startSpan(`c${n}`, null, root));
kids.forEach((k, n) => k.end(n === 3));
root.end();
c.startSpan("open", {}, root);
const doc = JSON.parse(c.toOtlpJson());
const spans = doc.resourceSpans[0].scopeSpans[0].spans;
assert.equal(spans.length, 51);
assert.equal(new Set(spans.map((s) => s.spanId)).size, 51);
assert.equal(new Set(spans.map((s) => s.traceId)).size, 1);
assert.equal(spans.filter((s) => s.status.code === 2).length, 1);
assert.ok(spans.every((s) => BigInt(s.startTimeUnixNano) <= BigInt(s.endTimeUnixNano)));
assert.deepEqual(Object.fromEntries(spans[0].attributes.map((a) => [a.key, a.value])), {
  b: { boolValue: false }, f: { doubleValue: 0.5 }, i: { intValue: "-9223372036854775808" }, n: { intValue: "7" },
  s: { stringValue: "\u00e9\"\\\n\u{1F600}" } });
assert.ok(c.toOtlpJson().includes('"stringValue":"\\u00e9\\"\\\\\\u000a\\ud83d\\ude00"'));
for (const bad of [{ v: NaN }, { v: Infinity }, { v: 2n ** 63n }, { v: null }, { v: [1] }, { "": 1 }, [1], null]) {
  assert.throws(() => root.setAttributes(bad));
}
assert.throws(() => root.end(), /already ended/);
assert.throws(() => c.startSpan(""));
assert.throws(() => c.startSpan("x", {}, new OtlpCapture("o").startSpan("p")));
assert.throws(() => new OtlpCapture(""));
assert.throws(() => new OtlpCapture("s", { newId: (n) => new Uint8Array(n) }).startSpan("x"), /fresh 16-byte id/);
const ticks = [100n, 50n];
const back = new OtlpCapture("s", { clock: () => ticks.shift() });
const s = back.startSpan("x");
s.end();
assert.equal(s.endNs, 100n);
process.stdout.write(c.toOtlpJson());
"""


def _spawn(argv: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(argv, capture_output=True, timeout=120, check=False)


class TestJsCaptureApi(unittest.TestCase):
    def test_js_capture_api_matches_the_python_contract(self) -> None:  # never skipped: CI always has node
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "driver.mjs"
            driver.write_text(_JS_DRIVER % {"url": json.dumps((TEMPLATES / "otlp_capture.mjs").as_uri()),
                                            "demo": json.dumps(DEMO)}, encoding="utf-8")
            proc = _spawn(["node", str(driver)])
        self.assertEqual(proc.returncode, 0, proc.stderr.decode())
        summary = REPORT_PARSER_REGISTRY.get("otel_traces").parse(proc.stdout)
        self.assertEqual((summary.metrics["spans"], summary.metrics["error_spans"], summary.metrics["orphan_spans"]),
                         (51, 1, 0))


_RUST_DRIVER = r"""
#[cfg(test)]
mod ownership {
    use super::*;

    const FOREIGN: &str = "span handle does not belong to this capture";

    #[test]
    fn foreign_handles_fail_closed_without_touching_either_capture() {
        let mut a = Capture::new("service-a").unwrap();
        let mut b = Capture::new("service-b").unwrap();
        let ra = a.start_span("a-work", &[], None).unwrap();
        let rb = b.start_span("b-work", &[("k", "v".into())], None).unwrap();
        assert_eq!((ra.index, rb.index), (0, 0));
        assert_ne!(ra, rb);
        for (this, alien, mine) in [(&mut a, rb, ra), (&mut b, ra, rb)] {
            let before = (this.spans.len(), this.ids.len(), this.spans[0].end_ns, this.spans[0].attributes.clone());
            assert_eq!(this.end_span(alien, true), Err(FOREIGN.to_string()));
            assert_eq!(this.set_attributes(alien, &[("x", 1i64.into())]), Err(FOREIGN.to_string()));
            assert_eq!(this.start_span("child", &[], Some(alien)), Err(FOREIGN.to_string()));
            let after = (this.spans.len(), this.ids.len(), this.spans[0].end_ns, this.spans[0].attributes.clone());
            assert_eq!(before, after);
            assert!(!this.spans[0].is_error);
            let child = this.start_span("child", &[], Some(mine)).unwrap();
            this.set_attributes(mine, &[("late", true.into())]).unwrap();
            this.end_span(child, false).unwrap();
            this.end_span(mine, false).unwrap();
            assert_eq!(this.end_span(mine, false), Err(format!("span {:?} already ended", this.spans[0].name)));
        }
        for (capture, service, work) in [(&a, "service-a", "a-work"), (&b, "service-b", "b-work")] {
            let doc = capture.to_otlp_json();
            assert!(doc.contains(&format!("\"stringValue\":\"{}\"", service)), "{}", doc);
            assert!(doc.contains(&format!("\"name\":\"{}\"", work)) && doc.contains("\"name\":\"child\""), "{}", doc);
            assert!(!doc.contains("\"code\":2") && !doc.contains("\"key\":\"x\""), "{}", doc);
            assert_eq!(doc.matches("\"spanId\"").count(), 2, "{}", doc);
            assert_eq!(doc.matches("\"parentSpanId\"").count(), 1, "{}", doc);
        }
    }
}
"""


@unittest.skipUnless(HAS_RUSTC, "rustc unavailable")
class TestRustCaptureApi(unittest.TestCase):
    def test_span_handles_are_bound_to_their_capture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            attr = "#![allow(dead_code)] // the demo exercises only part of the copyable API\n"
            source = (TEMPLATES / "otlp_capture.rs").read_text(encoding="utf-8")
            self.assertEqual(source.count(attr), 1)  # an inner attribute must lead the crate, so hoist it
            (Path(tmp) / "driver.rs").write_text(attr + source.replace(attr, "") + _RUST_DRIVER, encoding="utf-8")
            env = {**os.environ, "PATH": os.pathsep.join(filter(None, (RUST_BIN, os.environ.get("PATH", "")))),
                   "TMPDIR": tmp}
            build = subprocess.run(["rustc", "--edition", "2021", "--test", "-o", "driver", "driver.rs"], cwd=tmp,
                                   capture_output=True, text=True, timeout=300, check=False, env=env)
            self.assertEqual(build.returncode, 0, build.stderr)
            proc = subprocess.run([str(Path(tmp) / "driver")], cwd=tmp, capture_output=True, text=True, timeout=120,
                                  check=False, env=env)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("test result: ok. 1 passed", proc.stdout)

if __name__ == "__main__":
    unittest.main()
