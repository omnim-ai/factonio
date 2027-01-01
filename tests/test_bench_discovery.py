"""`tools/bench_discovery.py`: what counts as a verified, successful attempt, and that nothing is dropped or credited."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, profile_free_temp_root


def _tool(name: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(f"_{name}", PLUGIN_ROOT / "tools" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench, child = _tool("bench_discovery"), _tool("bench_discovery_child")
HOME = Path("/h")
GOOD_RECORD: dict[str, Any] = {
    "enabled": True, "error": None, "failed_loads": [], "origin": "/h/.hermes/plugins/factonio/__init__.py",
    "deadline_s": 10.0, "inventory": ["cli_command:factonio", "tool:t"], "inventory_after_use": ["cli_command:factonio", "tool:t"],
    "loader_threads": 0, "schemas": {"t": {}},
    "first_use": {"ungated": [], "refusal": [{"action": "block"}], "tool": {"ok": False}},
    "phases": [{"phase": "registration", "wall_s": 4.0, "cpu_s": 0.3, "error": None, "modules": ["a"]},
               {"phase": "use:tool", "wall_s": 1.0, "cpu_s": 0.5, "error": None, "modules": ["b", "c"]},
               {"phase": "use:refusal", "wall_s": 2.0, "cpu_s": 0.5, "error": None, "modules": []}],
}
GOOD_LIST = {"repos": {"acme-api": {"effective_merge_method": "squash"},
                       "acme-web": {"effective_gate_verify_on_ci": "always"}}}


def attempt(case: str = "discovery", **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"case": case, "load": "normal", "exit_code": 0, "censored": False, "load_verified": True,
                            "bytecode": 0, "wall_s": 5.0, "cpu_s": 1.0, "usable_s": None, "output": None,
                            "record": GOOD_RECORD if case == "discovery" else None}
    if case == "cli":
        base.update(output=GOOD_LIST, usable_s=4.0)
    return {**base, **changes}


class TestGrading(unittest.TestCase):
    def test_a_correct_attempt_is_ok_and_carries_its_signed_margin(self) -> None:
        got = bench.grade(attempt(), HOME)
        self.assertEqual((got["outcome"], got["problems"], got["deadline_margin_s"]), ("ok", [], 6.0))
        late = {**GOOD_RECORD, "enabled": False, "error": "load timed out",
                "phases": [{**GOOD_RECORD["phases"][0], "wall_s": 10.5}]}
        got = bench.grade(attempt(record=late), HOME)
        self.assertEqual((got["outcome"], got["deadline_margin_s"]), ("failed", -0.5))
        self.assertEqual(got["problems"], ["not loaded: load timed out"])
        self.assertIsNone(bench.grade(attempt("cli"), HOME)["deadline_margin_s"])

    def test_each_wrong_discovery_result_fails(self) -> None:
        use = GOOD_RECORD["first_use"]
        for change, problem in (
            ({"origin": "/elsewhere/x.py"}, "wrong code origin"),
            ({"deadline_s": 600.0}, "deadline overridden"),
            ({"failed_loads": ["factonio"]}, "failed loads"),
            ({"inventory": ["tool:t"], "inventory_after_use": ["tool:t"]}, "no CLI registration"),
            ({"inventory_after_use": []}, "late or lost registration"),
            ({"loader_threads": 1}, "late or lost registration"),
            ({"first_use": {**use, "ungated": [{"action": "block"}]}}, "ungated tool was blocked"),
            ({"first_use": {**use, "refusal": []}}, "owner tool was not refused"),
            ({"first_use": {**use, "tool": {"ok": True}}}, "tool did not fail closed"),
        ):
            with self.subTest(problem, change=change):
                got = bench.grade(attempt(record={**GOOD_RECORD, **change}), HOME)
                self.assertEqual((got["outcome"], got["problems"]), ("failed", [problem]))
        self.assertEqual(bench.grade(attempt(record=None), HOME)["problems"], ["no record"])

    def test_each_wrong_cli_result_fails(self) -> None:
        wrong = {"repos": {**GOOD_LIST["repos"], "acme-api": {}}}
        for change, problem in (({"exit_code": 2}, "exit 2"), ({"output": None}, "wrong Repository list"),
                                ({"output": {"repos": {}}}, "wrong Repository list"),
                                ({"output": wrong}, "wrong effective settings"),
                                ({"bytecode": 3}, "plugin bytecode was written")):
            with self.subTest(problem):
                got = bench.grade(attempt("cli", **change), HOME)
                self.assertEqual((got["outcome"], got["problems"]), ("failed", [problem]))

    def test_a_capped_or_unverified_attempt_is_never_ok(self) -> None:
        self.assertEqual(bench.grade(attempt(censored=True), HOME)["outcome"], "censored")
        self.assertEqual(bench.grade(attempt(load_verified=False), HOME)["outcome"], "unverified_load")

    def test_the_load_counts_only_as_the_kernel_reported_it(self) -> None:
        for load, quota, throttled, expected in (
            ("quota7", "7000 100000", 5, True), ("quota7", "7000 100000", 0, False),
            ("quota7", "max 100000", 5, False), ("normal", "max 100000", 0, True),
            ("normal", "7000 100000", 0, False), ("normal", None, None, False),
        ):
            with self.subTest(load=load, quota=quota, throttled=throttled):
                self.assertIs(bench.load_verified(load, {"quota": quota, "throttled": throttled}), expected)


class TestReport(unittest.TestCase):
    @staticmethod
    def _graded(side: str, sample: int, **changes: Any) -> dict[str, Any]:
        return {"side": side, "sample": sample, **bench.grade(attempt(**changes), HOME)}

    def test_only_matched_successes_give_deltas_and_failures_stay_listed(self) -> None:
        failed = {"record": {**GOOD_RECORD, "enabled": False}}
        rows = bench.summarize([self._graded("base", 0, wall_s=5.0), self._graded("head", 0, wall_s=3.0),
                                self._graded("base", 1, **failed), self._graded("head", 1, wall_s=9.0),
                                self._graded("base", 2), self._graded("head", 2, **failed)])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["base"]["outcomes"], ["ok", "failed", "ok"])
        self.assertEqual((row["head"]["successes"], row["head"]["attempts"]), (2, 3))
        self.assertEqual({k: v for k, v in row["matched"].items() if k != "deltas"},
                         {"pairs": 3, "matched_successes": 1, "recovered": 1, "regressed": 1})
        self.assertEqual(row["matched"]["deltas"]["wall_s"], {"median": -2.0, "variance": 0.0, "best": -2.0, "worst": -2.0})
        self.assertIs(row["identical_results"], True)
        self.assertEqual(row["head"]["metrics"]["use.wall_s"]["median"], 3.0)
        self.assertEqual(row["head"]["metrics"]["use.modules"]["median"], 2)

    def test_no_matched_success_reports_no_delta_and_no_parity(self) -> None:
        rows = bench.summarize([self._graded("base", 0, record=None), self._graded("head", 0)])
        self.assertEqual((rows[0]["matched"]["deltas"], rows[0]["matched"]["recovered"]), ({}, 1))
        self.assertIsNone(rows[0]["identical_results"])
        self.assertEqual(rows[0]["base"]["metrics"], {})

    def test_a_changed_registration_is_reported_and_one_side_alone_has_no_pairs(self) -> None:
        other = {**GOOD_RECORD, "schemas": {"t": {"x": 1}}}
        rows = bench.summarize([self._graded("base", 0), self._graded("head", 0, record=other)])
        self.assertIs(rows[0]["identical_results"], False)
        self.assertNotIn("matched", bench.summarize([self._graded("head", 0)])[0])

    def test_the_first_side_alternates_by_sample(self) -> None:
        order = [side for _l, case, _s, side in bench.schedule(["normal"], 2, ["base", "head"]) if case == "cli"]
        self.assertEqual(order, ["base", "head", "head", "base"])

    def test_arguments_are_validated(self) -> None:
        good = bench.parse_args(["--head", "HEAD", "--load", "quota7", "--samples", "2", "--out", "r.json"])
        self.assertEqual((good.load, good.samples, good.base), (["quota7"], 2, None))
        for bad in (["--samples", "0"], ["--load", "fast"], ["--load", "normal,normal"]):
            with self.subTest(bad), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                bench.parse_args(["--head", "HEAD", "--out", "r.json", *bad])


# Stands in for `systemd-run`: drops its options and runs the command, as a scope would.
FAKE_SYSTEMD_RUN = '#!/bin/sh\nwhile [ "$1" != sh ]; do shift; done\nexec "$@"\n'


class TestAttempts(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="bd-", dir=profile_free_temp_root(), ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        fake = self.tmp / "bin" / "systemd-run"
        fake.parent.mkdir()
        fake.write_text(FAKE_SYSTEMD_RUN, encoding="utf-8")
        fake.chmod(0o755)
        path = mock.patch.dict(os.environ, {"PATH": f"{fake.parent}{os.pathsep}{os.environ['PATH']}"})
        path.start()
        self.addCleanup(path.stop)
        self.revision = self.tmp / "rev"
        self.revision.mkdir()
        (self.revision / "plugin.yaml").write_text("name: factonio\n", encoding="utf-8")

    def _measure(self, code: str, **kwargs: Any) -> dict[str, Any]:
        with mock.patch.object(bench, "command", lambda _case, _record: [sys.executable, "-c", code]):
            return bench.measure("cli", "normal", self.revision, self.tmp, **kwargs)

    def test_an_attempt_runs_isolated_and_keeps_output_times_and_errors(self) -> None:
        got = self._measure("import json, os, sys, time\nsys.stderr.write('note')\n"
                            f"print(json.dumps({{**{GOOD_LIST!r}, 'env': dict(os.environ)}}), flush=True)\ntime.sleep(0.3)")
        env = got["output"]["env"]
        self.assertEqual((got["exit_code"], got["problems"], got["stderr_tail"]), (0, [], "note"))
        self.assertLess(got["usable_s"] + 0.2, got["wall_s"])
        self.assertEqual({k for k in env if k.startswith(("HERMES_", "FACTONIO_"))},
                         {"HERMES_HOME", "HERMES_KANBAN_DB", "HERMES_DISABLE_LAZY_INSTALLS"})
        self.assertTrue(env["HERMES_HOME"].startswith(f"{self.tmp}/h-"))
        self.assertFalse(Path(env["HERMES_HOME"]).exists())  # disposable

    def test_failed_and_hung_attempts_are_recorded(self) -> None:
        self.assertEqual(self._measure("raise SystemExit(3)")["problems"], ["exit 3"])
        hung = self._measure("import time; time.sleep(60)", cap_s=0.5)
        self.assertEqual((hung["outcome"], hung["usable_s"]), ("censored", None))
        self.assertLess(hung["wall_s"], 30)

    def test_scope_facts_are_absent_or_parsed_never_assumed(self) -> None:
        self.assertEqual(set(bench.scope_facts(self.tmp).values()), {None})
        (self.tmp / "cpu.max").write_text("7000 100000\n", encoding="utf-8")
        (self.tmp / "cpu.stat").write_text("usage_usec 1500000\nnr_throttled 4\nthrottled_usec 250000\n", encoding="utf-8")
        self.assertEqual(bench.scope_facts(self.tmp), {"quota": "7000 100000", "cpu_s": 1.5, "throttled": 4, "throttled_s": 0.25})

    def test_setup_refuses_bytecode_unknown_commits_and_missing_hermes(self) -> None:
        (self.revision / "x.pyc").write_bytes(b"")
        with self.assertRaisesRegex(bench.SetupError, "bytecode"):
            bench.install(self.revision, self.tmp / "home")
        with self.assertRaisesRegex(bench.SetupError, "not a commit"):
            bench.resolve_sha("--no-such-ref")
        with mock.patch.dict(os.environ, {"PYTHONPATH": ""}), \
                mock.patch.object(bench.sys, "executable", "/bin/false"), self.assertRaisesRegex(bench.SetupError, "Hermes"):
            bench.hermes_facts()
        with mock.patch.object(bench.Path, "is_dir", lambda _p: False), self.assertRaises(bench.SetupError):
            bench.disposable_root()

    def test_the_disposable_root_is_never_inside_a_hermes_home(self) -> None:
        inside = self.tmp / ".hermes" / "tmp"
        inside.mkdir(parents=True)
        with mock.patch.object(bench.tempfile, "gettempdir", return_value=str(inside)), \
                mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
            (self.tmp / ".cache").mkdir()
            root = bench.disposable_root()
        self.assertEqual(root.parent, (self.tmp / ".cache").resolve())

    def _main(self, *argv: str) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = bench.main(list(argv))
        return code, err.getvalue()

    def test_the_command_writes_every_attempt_to_a_private_report(self) -> None:
        out = self.tmp / "r.json"

        def fake(case: str, load: str, revision: Path, _root: Path) -> dict[str, Any]:
            self.assertTrue((revision / "plugin.yaml").is_file())
            return bench.grade(attempt("cli" if case == "cli" else "discovery", load=load, exit_code=0), HOME)

        with mock.patch.object(bench, "measure", fake), mock.patch.object(bench, "hermes_facts", dict):
            code, err = self._main("--base", "HEAD", "--head", "HEAD", "--load", "normal", "--samples", "2", "--out", str(out))
        self.assertEqual((code, err), (0, ""))
        report = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((len(report["attempts"]), len(report["warmup"])), (12, 2))
        self.assertEqual(report["revisions"]["base"], report["revisions"]["head"])
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        self.assertEqual(self._main("--head", "HEAD", "--out", str(out))[0], 2)  # never overwritten
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), report)

    def test_a_setup_failure_is_reported_not_replaced_by_a_result(self) -> None:
        out = self.tmp / "r.json"
        code, err = self._main("--head", "no-such-ref", "--out", str(out))
        self.assertEqual(code, 2)
        self.assertIn("not a commit", err)
        self.assertIn("not a commit", json.loads(out.read_text(encoding="utf-8"))["setup_failure"])

        good = bench.grade(attempt(), HOME)
        partial = self.tmp / "p.json"
        with mock.patch.object(bench, "measure", side_effect=[good, good, OSError("disk full")]), mock.patch.object(bench, "hermes_facts", dict):
            self.assertEqual(self._main("--head", "HEAD", "--out", str(partial))[0], 2)
        self.assertEqual(len(json.loads(partial.read_text(encoding="utf-8"))["attempts"]), 1)
        self.assertTrue(partial.with_name("p.json.setup-failure").is_file())


@contextlib.contextmanager
def fake_hermes(load: Any) -> Iterator[Any]:
    """The few host names the measured process touches; ``load(manager)`` plays discovery."""
    manager = types.SimpleNamespace(_registration_order=[], _plugins={}, failed_loads=list,
                                    invoke_hook=lambda _hook, tool_name, args: [])
    loader = types.SimpleNamespace(
        run_with_load_deadline=lambda _key, _ctx, fn: fn(), _resolve_plugin_load_timeout=lambda: 10.0,
        _LOADER_THREAD_PREFIX="no-such-thread")
    plugins = types.SimpleNamespace(discover_plugins=lambda: load(manager, loader), get_plugin_manager=lambda: manager)

    def run_main() -> None:
        plugins.discover_plugins()
        host._attach_plugin_cli_command(None, {"name": "other", "handler_fn": None})
        host._attach_plugin_cli_command(None, {"name": "factonio", "handler_fn": lambda args: args})
        raise SystemExit(0)

    handlers: list[Any] = []
    host = types.SimpleNamespace(main=run_main, _attach_plugin_cli_command=lambda _s, info: handlers.append(info) or (
        info["handler_fn"] and info["handler_fn"]("ran")))
    registry = types.SimpleNamespace(registry=types.SimpleNamespace(
        get_schema=lambda name: {"name": name}, dispatch=lambda _tool, _args: '{"ok": false}'))
    modules = {"hermes_cli": types.SimpleNamespace(plugins=plugins, plugins_loader=loader, main=host),
               "hermes_cli.plugins": plugins, "hermes_cli.plugins_loader": loader, "hermes_cli.main": host,
               "tools.registry": registry}
    with mock.patch.dict(sys.modules, modules), mock.patch.object(sys, "argv", ["x"]), mock.patch.object(sys, "path", list(sys.path)):
        yield manager


class TestMeasuredProcess(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "record.json"

    @staticmethod
    def _load(manager: Any, loader: Any) -> None:
        def register() -> None:
            for kind, key in (("tool", "t"), ("cli_command", "factonio")):
                manager._registration_order.append(types.SimpleNamespace(kind=kind, key=key, plugin_key="factonio"))
            manager._plugins["factonio"] = types.SimpleNamespace(
                enabled=True, error=None, module=types.SimpleNamespace(__file__="/h/x.py"))

        loader.run_with_load_deadline("other", None, lambda: None)
        loader.run_with_load_deadline("factonio", None, register)

    def _record(self) -> dict[str, Any]:
        return dict(json.loads(self.out.read_text(encoding="utf-8")))

    def test_discovery_records_registration_inventory_and_first_use(self) -> None:
        with fake_hermes(self._load):
            self.assertEqual(child.main(["discovery", str(self.out)]), 0)
        record = self._record()
        self.assertEqual([p["phase"] for p in record["phases"]],
                         ["registration", "discovery", "use:ungated", "use:refusal", "use:tool"])
        self.assertEqual(record["inventory"], ["tool:t", "cli_command:factonio"])
        self.assertEqual((record["schemas"], record["first_use"]["tool"]), ({"t": {"name": "t"}}, {"ok": False}))

    def test_a_failed_load_is_recorded_without_first_use(self) -> None:
        def broken(manager: Any, loader: Any) -> None:
            def fail() -> None:
                raise RuntimeError("timed out")

            with contextlib.suppress(RuntimeError):
                loader.run_with_load_deadline("factonio", None, fail)

        with fake_hermes(broken):
            child.main(["discovery", str(self.out)])
        record = self._record()
        self.assertEqual((record["enabled"], record["error"], record["phases"][0]["error"]),
                         (False, "not discovered", "RuntimeError"))
        self.assertNotIn("first_use", record)

    def test_the_cli_case_times_only_factonios_parser_and_dispatch(self) -> None:
        with fake_hermes(self._load), self.assertRaises(SystemExit):
            child.main(["cli-phases", str(self.out)])
        record = self._record()
        self.assertEqual([p["phase"] for p in record["phases"]], ["registration", "dispatch", "parser"])
        self.assertTrue(record["enabled"])


class TestRealHost(unittest.TestCase):
    def test_the_working_tree_passes_both_graded_cases_under_the_real_host(self) -> None:
        """The probe's own oracle against real Hermes, without a scope: only the load stays unverified."""
        with tempfile.TemporaryDirectory(prefix="bd-", dir=profile_free_temp_root(), ignore_cleanup_errors=True) as tmp:
            root = Path(tmp).resolve()
            files = subprocess.run(["git", "-C", str(PLUGIN_ROOT), "ls-files", "-co", "--exclude-standard", "-z", "--", "__init__.py", "plugin.yaml", "src", "skills"],
                                   capture_output=True, text=True, check=True).stdout.split("\0")
            for name in filter(None, files):
                if not (PLUGIN_ROOT / name).is_file():  # unstaged deletion in the working tree
                    continue
                target = root / "rev" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((PLUGIN_ROOT / name).read_bytes())
            for case in ("discovery", "cli"):
                home = root / case
                env = bench.install(root / "rev", home)
                run = bench.run_process(["env", "-i", *(f"{k}={v}" for k, v in env.items()), *bench.command(case, home / "r.json")],
                                        home, home / "err", 120)
                got = bench.grade({"case": case, "load": "normal", **run, "output": bench.complete_json(run["stdout"]),
                                   "record": bench.read_record(home / "r.json"), "load_verified": True, "bytecode": 0}, home)
                with self.subTest(case):
                    self.assertEqual((got["outcome"], got["problems"]), ("ok", []), (home / "err").read_text(encoding="utf-8")[-2000:])


if __name__ == "__main__":
    unittest.main()
