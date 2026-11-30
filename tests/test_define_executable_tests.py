"""Executable public-boundary holdouts and the `bug` regression test handoff (define -> implement -> verify-diff)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.test_verify_harness import _commit_all, _git, _write

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

TENANT = "acme-sample-i9"
REPRO_HEADING = "## Failing Bug Regression Test (from define)"


def _register(home: Path, spec: str = "acme/sample") -> dict:
    from factonio.repos import add_repo

    local = home / "dev" / spec.split("/")[1]
    (local / ".git").mkdir(parents=True, exist_ok=True)
    return add_repo(spec, local_path=str(local), clone=False, inspect_remote=False)


def _task(task_id: str) -> Any:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        task = kb.get_task(conn, task_id)
    assert task is not None
    return task


def _task_count() -> int:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        return len(kb.list_tasks(conn))


def _spawn(**kwargs: Any) -> dict[str, Any]:
    from factonio.orchestrator import spawn_implementation_card

    return spawn_implementation_card("acme/sample", TENANT, "Fix crash", "Fix the empty-body crash.", **kwargs)


def _seed_repro(names: tuple[str, ...] = ("test_repro_crash.py",)) -> Path:
    from factonio.config import repro_dir_path

    repro = repro_dir_path(TENANT)
    repro.mkdir()
    for name in names:
        (repro / name).write_text("raise SystemExit(1)\n", encoding="utf-8")
    return repro


class _ToolCtx:
    def __init__(self) -> None:
        self.tools: dict[str, dict[str, Any]] = {}

    def register_tool(self, *, name: str, toolset: str, schema: dict, handler: Any, **_: Any) -> None:
        self.tools[name] = {"schema": schema, "handler": handler}


def _spawn_tool() -> dict[str, Any]:
    from factonio.agent_tools import register_tools

    ctx = _ToolCtx()
    register_tools(ctx)
    return ctx.tools["factonio_spawn_implement"]


class TestReproDirPath(unittest.TestCase):
    def test_lazy_path_reexported_and_disjoint_from_holdout(self):
        from factonio import config, orchestrator
        from factonio.vocabulary import contains_holdout_reference

        with isolated_hermes_home() as home:
            path = config.repro_dir_path(TENANT)
            self.assertEqual(path, config.run_data_dir(TENANT) / "repro")
            self.assertTrue(path.is_relative_to(home))
            self.assertFalse(path.exists())
            self.assertIs(orchestrator.repro_dir_path, config.repro_dir_path)
            holdout = config.holdout_dir_path(TENANT)
            self.assertFalse(path.is_relative_to(holdout) or holdout.is_relative_to(path))
            self.assertFalse(contains_holdout_reference(str(path)))
            self.assertTrue(contains_holdout_reference(str(holdout)))
            self.assertEqual(config.repro_dir_path(TENANT), path)
            self.assertFalse(path.exists())

    def test_barrier_audit_allows_repro_and_still_blocks_holdout(self):
        from factonio.config import holdout_dir_path, repro_dir_path
        from factonio.eval_skills import audit_barrier_leaks

        with isolated_hermes_home():
            repro = repro_dir_path(TENANT) / "test_repro_crash.py"
            hidden = holdout_dir_path(TENANT) / "01-crash.py"
            for phase in ("implement", "verify-diff"):
                with self.subTest(phase=phase):
                    reads = [{"tool": "read_file", "args": {"path": str(repro)}},
                             {"tool": "terminal", "args": {"command": f"cat {repro}"}}]
                    self.assertTrue(audit_barrier_leaks(reads, phase=phase)["clean"])
                    leak = audit_barrier_leaks([{"tool": "read_file", "args": {"path": str(hidden)}}], phase=phase)
                    self.assertTrue(leak["leaked"])


class TestBugModeContract(unittest.TestCase):
    def test_bug_contract_names_repro_dir_and_failing_test_record(self):
        from factonio.orchestrator import mode_contract_section

        repro = Path("/runs/acme-sample-i9/repro")
        text = mode_contract_section("bug", repro_dir=repro)
        self.assertTrue(text.startswith("## Bug Regression Contract\n"))
        for needle in (f"`{repro}`", "public boundary", "Never write to", "fails on the current base checkout",
                       "## Failing Regression Test", "exact artifact path", "intended repo destination path",
                       "exact run command", "failing exit code", "1-line error signature",
                       "hidden black-box bug checks distinct", "free of `holdout/` references",
                       "`repro_test_path`", "`repro_command`", "`repro_base_exit_code`"):
            self.assertIn(needle, text)
        self.assertIn("`runs/<tenant>/repro/`", mode_contract_section("bug"))

    def test_other_modes_byte_identical_with_repro_dir(self):
        from factonio.orchestrator import mode_contract_section

        repro = Path("/runs/x/repro")
        report = Path("/runs/x/investigation.md")
        for kind in ("refactor", "perf", "investigate", "feature", "quick"):
            with self.subTest(kind=kind):
                self.assertEqual(mode_contract_section(kind, report_path=report, repro_dir=repro),
                                 mode_contract_section(kind, report_path=report))
                self.assertNotIn("Bug Regression", mode_contract_section(kind, report_path=report))
        self.assertEqual(mode_contract_section("feature"), "")


class TestStartWorkstreamBug(unittest.TestCase):
    def test_bug_define_card_links_repro_dir(self):
        from factonio.orchestrator import repro_dir_path, start_workstream

        with isolated_hermes_home() as home:
            _register(home)
            res = start_workstream("acme/sample", "Crash on empty body", kind="bug", issue_number=9)
            repro = repro_dir_path(res["tenant"])
            self.assertEqual((res["phase"], res["repro_dir"]), ("define", str(repro)))
            self.assertFalse(repro.exists())
            task = _task(res["task_id"])
            self.assertEqual(task.workspace_kind, "dir")
            self.assertIn(f"- Regression test artifact directory: `{repro}`\n", task.body)
            self.assertIn("## Bug Regression Contract", task.body)
            self.assertIn("- Mode: `bug`", task.body)
            self.assertLess(task.body.index("## Instructions"), task.body.index("## Bug Regression Contract"))

    def test_non_bug_kinds_prefer_executable_scripts_without_repro(self):
        from factonio.orchestrator import start_workstream

        with isolated_hermes_home() as home:
            _register(home)
            for n, kind in enumerate(("feature", "refactor", "perf"), 1):
                with self.subTest(kind=kind):
                    res = start_workstream("acme/sample", f"Change {kind}", kind=kind, issue_number=n)
                    self.assertIsNone(res["repro_dir"])
                    body = _task(res["task_id"]).body
                    instructions = body.split("## Instructions", 1)[1]
                    self.assertIn("executable public-boundary scripts (`.py`, `.mjs`, `.js`, `.cjs`)", instructions)
                    self.assertIn("prose-only `.md` scenarios", instructions)
                    self.assertNotIn("Regression test artifact directory", body)
                    self.assertNotIn("Bug Regression Contract", body)
            inv = start_workstream("acme/sample", "Why slow", kind="investigate", issue_number=7)
            self.assertIsNone(inv["repro_dir"])
            self.assertNotIn("executable public-boundary scripts", _task(inv["task_id"]).body)

    def test_skip_define_bug_omits_define_only_contract(self):
        from factonio.orchestrator import start_workstream

        with isolated_hermes_home() as home:
            _register(home)
            res = start_workstream("acme/sample", "Crash on empty body", kind="bug", issue_number=8, skip_define=True)
            self.assertEqual((res["phase"], res["repro_dir"]), ("implement", None))
            body = _task(res["task_id"]).body
            self.assertNotIn("Bug Regression Contract", body)
            self.assertNotIn("Regression test artifact directory", body)


class TestSpawnImplementationRepro(unittest.TestCase):
    def test_omitted_when_repro_dir_absent_or_empty(self):
        from factonio.config import repro_dir_path

        with isolated_hermes_home() as home:
            _register(home)
            res = _spawn()
            self.assertEqual((res["repro_linked"], res["repro_dir"]), (False, None))
            self.assertNotIn(REPRO_HEADING, _task(res["task_id"]).body)
            repro = repro_dir_path(TENANT)
            repro.mkdir()
            (repro / ".gitkeep").write_text("", encoding="utf-8")
            (repro / "nested").mkdir()
            empty = _spawn()
            self.assertFalse(empty["repro_linked"])
            self.assertNotIn(REPRO_HEADING, _task(empty["task_id"]).body)

    def test_auto_discovers_regular_files_before_barrier(self):
        from factonio.trail import query_decisions

        with isolated_hermes_home() as home:
            _register(home)
            repro = _seed_repro(("test_b.mjs", "test_a.py"))
            (repro / ".gitkeep").write_text("", encoding="utf-8")
            os.symlink(repro / "test_a.py", repro / "zz_link.py")
            res = _spawn()
            self.assertEqual((res["repro_linked"], res["repro_dir"]), (True, str(repro)))
            body = _task(res["task_id"]).body
            section = body.split(REPRO_HEADING, 1)[1].split("\n## ", 1)[0]
            self.assertIn(f"`{repro / 'test_a.py'}`, `{repro / 'test_b.mjs'}`", section)
            for needle in ("zz_link", ".gitkeep", "holdout"):
                self.assertNotIn(needle, section)
            self.assertIn("verbatim", section)
            self.assertIn("hermes factonio harness prove-red", section)
            self.assertIn("weakening", section)
            self.assertLess(body.index(REPRO_HEADING), body.index("## Information Barrier"))
            barrier = body.split("## Information Barrier", 1)[1]
            self.assertIn(f"`{repro}`", barrier)
            self.assertIn("Do not search for or read any `holdout/` files.", barrier)
            row = query_decisions(card_id=res["task_id"])[0]
            self.assertTrue(row["evidence"]["repro_linked"])

    def test_explicit_repro_test_path_and_cap(self):
        with isolated_hermes_home() as home:
            _register(home)
            explicit_dir = home.resolve() / "define-out"
            explicit_dir.mkdir()
            explicit = str(explicit_dir / "test_repro_crash.py")
            Path(explicit).write_text("raise SystemExit(1)\n", encoding="utf-8")
            res = _spawn(repro_test_path=explicit)
            self.assertTrue(res["repro_linked"])
            body = _task(res["task_id"]).body
            self.assertIn(f"- Primary regression test: `{explicit}`", body)
            self.assertIn(f"`{explicit}`. Do not search", body)
            _seed_repro(tuple(f"test_{i:02d}.py" for i in range(20)))
            capped = _task(_spawn()["task_id"]).body
            self.assertIn("test_15.py", capped)
            self.assertNotIn("test_16.py", capped)

    def test_invalid_explicit_path_raises_before_any_card(self):
        with isolated_hermes_home() as home:
            _register(home)
            bad = ["", "   ", 7, b"x.py", ["x.py"], "a`b.py", "a\nb.py", "a\x00b.py", "x" * 1025,
                   "/runs/t/holdout/01.py", "HOLDOUT/x.py"]
            for value in bad:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    _spawn(repro_test_path=value)
            self.assertEqual(_task_count(), 0)

    def test_symlinked_or_non_dir_repro_fails_closed(self):
        from factonio.config import repro_dir_path, run_data_dir

        with isolated_hermes_home() as home:
            _register(home)
            real = home / "elsewhere"
            real.mkdir()
            (real / "test_x.py").write_text("x\n", encoding="utf-8")
            os.symlink(real, repro_dir_path(TENANT))
            self.assertFalse(_spawn()["repro_linked"])
            repro_dir_path(TENANT).unlink()
            repro_dir_path(TENANT).write_text("not a dir\n", encoding="utf-8")
            self.assertFalse(_spawn()["repro_linked"])
            other = "acme-sample-i10"
            (real / "repro").mkdir()
            (real / "repro" / "test_y.py").write_text("y\n", encoding="utf-8")
            os.symlink(real, run_data_dir(TENANT).parent / other)
            from factonio.orchestrator import spawn_implementation_card

            res = spawn_implementation_card("acme/sample", other, "Fix", "Fix it.")
            self.assertFalse(res["repro_linked"])

    def test_holdout_tenant_or_names_never_rendered(self):
        from factonio.orchestrator import _render_impl_repro_section

        self.assertEqual(_render_impl_repro_section(None, [], None), "")
        self.assertEqual(_render_impl_repro_section("/r/repro", ["/r/holdout/a.py"], None), "")
        self.assertEqual(_render_impl_repro_section("/r/holdout", [], None), "")
        ok = _render_impl_repro_section("/r/holdout", ["/r/repro/a.py"], None)
        self.assertNotIn("holdout", ok)
        self.assertIn("`/r/repro/a.py`", ok)
        self.assertEqual(_render_impl_repro_section("/r/repro", ["/r/repro/a`b.py"], None), "")

    def test_tool_schema_and_raw_forwarding(self):
        tool = _spawn_tool()
        props = tool["schema"]["parameters"]["properties"]
        self.assertEqual(props["repro_test_path"]["type"], "string")
        self.assertNotIn("repro_test_path", tool["schema"]["parameters"]["required"])
        args = {"repo": "acme/sample", "tenant": TENANT, "title": "x", "body": "y"}
        with mock.patch("factonio.agent_tools.spawn_implementation_card", return_value={"ok": True}) as spawn:
            tool["handler"](dict(args))
            tool["handler"]({**args, "repro_test_path": None})
            tool["handler"]({**args, "repro_test_path": 5})
        self.assertNotIn("repro_test_path", spawn.call_args_list[0].kwargs)
        self.assertNotIn("repro_test_path", spawn.call_args_list[1].kwargs)
        self.assertEqual(spawn.call_args_list[2].kwargs["repro_test_path"], 5)

    def test_tool_fails_closed_and_auto_discovers(self):
        tool = _spawn_tool()
        args = {"repo": "acme/sample", "tenant": TENANT, "title": "x", "body": "y"}
        with isolated_hermes_home() as home:
            _register(home)
            for value in ("/runs/t/holdout/a.py", "", 3):
                with self.subTest(value=value):
                    res = json.loads(tool["handler"]({**args, "repro_test_path": value}))
                    self.assertFalse(res["ok"])
                    self.assertIn("repro_test_path", res["error"])
            self.assertEqual(_task_count(), 0)
            repro = _seed_repro()
            res = json.loads(tool["handler"](dict(args)))
            self.assertEqual((res["ok"], res["repro_linked"], res["repro_dir"]), (True, True, str(repro)))


class TestExplicitReproFileFailsClosed(unittest.TestCase):
    """An explicit `repro_test_path` must name an existing regular file with no symlink or `..` on its path."""

    ARGS = {"repo": "acme/sample", "tenant": TENANT, "title": "x", "body": "y"}

    @staticmethod
    def _unsafe_paths(root: Path) -> dict[str, str]:
        (root / "real").mkdir()
        target = root / "real" / "target.py"
        target.write_text("raise SystemExit(1)\n", encoding="utf-8")
        (root / "alias.py").symlink_to(target)
        (root / "link_dir").symlink_to(root / "real", target_is_directory=True)
        (root / "fifo").mkdir()
        os.mkfifo(root / "fifo" / "pipe.py")
        return {
            "symlink_file": str(root / "alias.py"),
            "symlinked_parent": str(root / "link_dir" / "target.py"),
            "nonexistent": str(root / "real" / "missing.py"),
            "directory": str(root / "real"),
            "dotdot": str(root / "real" / ".." / "real" / "target.py"),
            "fifo": str(root / "fifo" / "pipe.py"),
        }

    def test_api_refuses_unsafe_paths_without_cards(self):
        with isolated_hermes_home() as home:
            _register(home)
            for case, value in self._unsafe_paths(home.resolve()).items():
                with self.subTest(case=case), self.assertRaises(ValueError) as ctx:
                    _spawn(repro_test_path=value)
                self.assertIn("repro_test_path", str(ctx.exception))
            self.assertEqual(_task_count(), 0)

    def test_tool_refuses_unsafe_paths_without_cards(self):
        tool = _spawn_tool()
        with isolated_hermes_home() as home:
            _register(home)
            for case, value in self._unsafe_paths(home.resolve()).items():
                with self.subTest(case=case):
                    res = json.loads(tool["handler"]({**self.ARGS, "repro_test_path": value}))
                    self.assertFalse(res["ok"])
                    self.assertIn("repro_test_path", res["error"])
            self.assertEqual(_task_count(), 0)

    def test_symlink_into_hidden_scenarios_refused(self):
        from factonio.config import holdout_dir_path

        with isolated_hermes_home() as home:
            _register(home)
            hidden = holdout_dir_path(TENANT)
            hidden.mkdir(parents=True, exist_ok=True)
            (hidden / "01.py").write_text("x\n", encoding="utf-8")
            alias = home.resolve() / "regression.py"
            alias.symlink_to(hidden / "01.py")
            with self.assertRaises(ValueError):
                _spawn(repro_test_path=str(alias))
            self.assertEqual(_task_count(), 0)

    def test_regular_file_accepted_by_api_and_tool(self):
        tool = _spawn_tool()
        with isolated_hermes_home() as home:
            _register(home)
            regular = home.resolve() / "test_bug.py"
            regular.write_text("raise SystemExit(1)\n", encoding="utf-8")
            api = _spawn(repro_test_path=str(regular))
            via_tool = json.loads(tool["handler"]({**self.ARGS, "repro_test_path": str(regular)}))
            self.assertTrue(via_tool["ok"])
            for res in (api, via_tool):
                self.assertTrue(res["repro_linked"])
                body = _task(res["task_id"]).body
                section = body.split(REPRO_HEADING, 1)[1].split("\n## ", 1)[0]
                self.assertIn(f"- Primary regression test: `{regular}`", section)
                self.assertIn(f"`{regular}`", body.split("## Information Barrier", 1)[1])
            self.assertEqual(_task_count(), 2)


class _Chdir:
    def __init__(self, path: Path) -> None:
        self.path, self.prev = path, os.getcwd()

    def __enter__(self) -> Path:
        os.chdir(self.path)
        return self.path

    def __exit__(self, *_: Any) -> None:
        os.chdir(self.prev)


class TestExplicitReproPathCrossCwd(unittest.TestCase):
    """A relative `repro_test_path` resolves against the caller's cwd, not the worker's worktree: refuse it."""

    ARGS = TestExplicitReproFileFailsClosed.ARGS
    RELATIVE = ("regression.py", "./regression.py")

    @staticmethod
    def _author(root: Path) -> Path:
        (root / "define").mkdir()
        (root / "worker").mkdir()
        regression = root / "define" / "regression.py"
        regression.write_text("raise SystemExit(1)\n", encoding="utf-8")
        return regression

    def test_api_refuses_relative_paths_from_author_cwd(self):
        with isolated_hermes_home() as home:
            _register(home)
            regression = self._author(home.resolve())
            with _Chdir(regression.parent):
                for value in self.RELATIVE:
                    self.assertTrue(Path(value).is_file())
                    with self.subTest(value=value), self.assertRaises(ValueError) as ctx:
                        _spawn(repro_test_path=value)
                    self.assertIn("absolute", str(ctx.exception))
            self.assertEqual(_task_count(), 0)

    def test_tool_refuses_relative_paths_from_author_cwd(self):
        tool = _spawn_tool()
        with isolated_hermes_home() as home:
            _register(home)
            regression = self._author(home.resolve())
            with _Chdir(regression.parent):
                for value in self.RELATIVE:
                    with self.subTest(value=value):
                        res = json.loads(tool["handler"]({**self.ARGS, "repro_test_path": value}))
                        self.assertFalse(res["ok"])
                        self.assertIn("absolute", res["error"])
            self.assertEqual(_task_count(), 0)

    def test_absolute_path_readable_from_other_worker_cwd(self):
        tool = _spawn_tool()
        with isolated_hermes_home() as home:
            _register(home)
            regression = self._author(home.resolve())
            with _Chdir(regression.parent):
                api = _spawn(repro_test_path=str(regression))
                via_tool = json.loads(tool["handler"]({**self.ARGS, "repro_test_path": str(regression)}))
            with _Chdir(home.resolve() / "worker"):
                for res in (api, via_tool):
                    self.assertTrue(res["repro_linked"])
                    body = _task(res["task_id"]).body
                    linked = body.split("- Primary regression test: `", 1)[1].split("`", 1)[0]
                    readable_from_worker = Path(linked).is_file() and Path(linked).read_text(encoding="utf-8") == (
                        "raise SystemExit(1)\n")
                    self.assertTrue(readable_from_worker)
                    self.assertEqual(Path(linked).resolve(), regression)
                    self.assertFalse(Path("regression.py").exists())


class TestSkillContracts(unittest.TestCase):
    @staticmethod
    def _read(rel: str) -> str:
        return (PLUGIN_ROOT / rel).read_text(encoding="utf-8")

    @staticmethod
    def _section(text: str, heading: str) -> str:
        return text.split(heading, 1)[1].split("\n### ", 1)[0].split("\n## ", 1)[0]

    def test_define_executable_first_and_bug_repro(self):
        text = self._read("skills/define/SKILL.md")
        self.assertIn("`repro/`", self._section(text, "## Inputs"))
        bug = self._section(text, "### 1. Ground in the Live Repository")
        for needle in ("`runs/<tenant>/repro/`", "`## Failing Regression Test`"):
            self.assertIn(needle, bug)
        holdout = self._section(text, "### 3. Author Hidden Holdout Checks")
        for needle in ("`.py`", "`.mjs`", "`.js`", "`.cjs`", "public", "py_compile", "node --check",
                       "fail", "prose"):
            self.assertIn(needle, holdout)
        complete = self._section(text, "### 4. Complete the Card")
        for needle in ('"executable_holdout_count"', '"prose_holdout_count"', '"repro_test_path"',
                       '"repro_command"', '"repro_base_exit_code"'):
            self.assertIn(needle, complete)
        ref = self._read("skills/define/references/spec-and-modes-reference.md")
        for needle in ("## Failing Regression Test", "executable_holdout_count", "repro_base_exit_code", ".cjs"):
            self.assertIn(needle, ref)

    def test_implement_commits_repro_verbatim(self):
        text = self._read("skills/implement/SKILL.md")
        self.assertIn("repro/", self._section(text, "## Information Barrier"))
        step2 = self._section(text, "### 2. Implement and Verify Locally")
        for needle in ("repro/", "verbatim", "prove-red", "weaken"):
            self.assertIn(needle, step2)
        self.assertNotIn("holdout", self._section(text, "### 2a. Pre-PR Verification Contract"))
        ref = self._read("skills/implement/references/workflow-reference.md")
        self.assertIn("Failing Bug Regression Test (from define)", ref)
        self.assertIn("prove-red", ref)

    def test_verify_diff_checks_failing_regression_test(self):
        text = self._read("skills/verify-diff/SKILL.md")
        self.assertIn("repro/", self._section(text, "## Information Barrier"))
        mode = text.split("11. **Mode-specific checks", 1)[1].split("\n12. ", 1)[0]
        for needle in ("`bug`", "`## Failing Regression Test`", "assertions", "base", "prove-red"):
            self.assertIn(needle, mode)
        ref = self._read("skills/verify-diff/references/review-reference.md")
        self.assertIn("## Failing Regression Test", ref)

    def test_skills_within_budget(self):
        from factonio import SKILL_NAMES
        from factonio.eval_skills import measure_skill_bloat

        for skill in SKILL_NAMES:
            with self.subTest(skill=skill):
                res = measure_skill_bloat(PLUGIN_ROOT / "skills" / skill / "SKILL.md")
                self.assertEqual(res["status"], "ok")
                self.assertLessEqual(res["estimated_tokens"], 3000)
                if skill in ("define", "implement", "verify-diff"):  # the skills this handoff edits keep headroom
                    self.assertLessEqual(res["estimated_tokens"], 2850)
                    self.assertLessEqual(res["chars"], 11400)


_BUGGY_CLI = (
    "import sys\n"
    "def main(argv):\n"
    "    words = argv[1].split(' ')\n"
    "    print(len([w for w in words]))\n"
    "if __name__ == '__main__':\n"
    "    main(sys.argv)\n"
)
_FIXED_CLI = _BUGGY_CLI.replace("[w for w in words]", "[w for w in words if w]")
_REPRO_TEST = (
    "import subprocess, sys, unittest\n"
    "class TestEmptyInput(unittest.TestCase):\n"
    "    def test_empty_input_counts_zero_words(self):\n"
    "        out = subprocess.run([sys.executable, 'wc.py', ''], capture_output=True, text=True)\n"
    "        self.assertEqual((out.returncode, out.stdout.strip()), (0, '0'))\n"
    "if __name__ == '__main__':\n"
    "    unittest.main()\n"
)
_BOUNDARY_SCRIPT = (
    "import os, subprocess, sys, tempfile\n"
    "cases = {'': '0', 'a b': '2', 'a  b ': '2'}\n"
    "with tempfile.TemporaryDirectory() as tmp:\n"
    "    for text, want in cases.items():\n"
    "        got = subprocess.run([sys.executable, 'wc.py', text], capture_output=True, text=True, cwd=os.getcwd())\n"
    "        if got.stdout.strip() != want:\n"
    "            raise SystemExit(1)\n"
)


class TestEndToEndBugRepro(unittest.TestCase):
    def _repo(self, root: Path) -> tuple[Path, str]:
        repo = root / "wc"
        repo.mkdir()
        _git(repo, "init", "-q")
        _write(repo, "wc.py", _BUGGY_CLI)
        _write(repo, "tests/__init__.py", "")
        return repo, _commit_all(repo, "buggy word count")

    def _run(self, script: Path, cwd: Path) -> int:
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([sys.executable, str(script)], cwd=str(cwd), capture_output=True, env=env,
                              timeout=60).returncode

    def test_repro_and_boundary_script_fail_on_base_and_pass_on_fix(self):
        from factonio.config import holdout_dir_path, repro_dir_path
        from factonio.eval_skills import audit_barrier_leaks
        from factonio.harness import prove_red_before_green
        from factonio.vocabulary import contains_holdout_reference

        with isolated_hermes_home() as home, tempfile.TemporaryDirectory() as scratch:
            repo, base = self._repo(home)
            repro = _seed_repro(())
            (repro / "test_wc_empty.py").write_text(_REPRO_TEST, encoding="utf-8")
            boundary = holdout_dir_path(TENANT) / "01-wc-boundary.py"
            boundary.write_text(_BOUNDARY_SCRIPT, encoding="utf-8")
            for script in (repro / "test_wc_empty.py", boundary):
                subprocess.run([sys.executable, "-m", "py_compile", str(script)], check=True,
                               env={**os.environ, "PYTHONPYCACHEPREFIX": scratch})
                self.assertNotEqual(self._run(script, repo), 0)
            self.assertEqual(_git(repo, "status", "--porcelain"), "")

            _write(repo, "tests/test_wc_empty.py", (repro / "test_wc_empty.py").read_text(encoding="utf-8"))
            _write(repo, "wc.py", _FIXED_CLI)
            _commit_all(repo, "fix empty input + regression test")
            command = "python3 -m unittest tests/test_wc_empty.py"
            proof = prove_red_before_green(str(repo), base_ref=base, command=command,
                                           test_files=["tests/test_wc_empty.py"])
            self.assertTrue(proof["red_proven"], proof["errors"])
            self.assertEqual(self._run(boundary, repo), 0)

            for value in (str(repro), (repro / "test_wc_empty.py").read_text(encoding="utf-8")):
                self.assertFalse(contains_holdout_reference(value))
            reads = [{"tool": "read_file", "args": {"path": str(repro / "test_wc_empty.py")}},
                     {"tool": "terminal", "args": {"command": f"cat {repro / 'test_wc_empty.py'}"}},
                     {"tool": "terminal", "args": {"command": command}},
                     {"tool": "terminal", "args": {"command": f"hermes factonio harness prove-red . --base {base} "
                                                              f"--cmd \"{command}\" --test-file tests/test_wc_empty.py"}}]
            self.assertTrue(audit_barrier_leaks(reads, phase="implement")["clean"])
            self.assertTrue(audit_barrier_leaks(reads, phase="verify-diff")["clean"])
            self.assertEqual(repro_dir_path(TENANT), repro)


if __name__ == "__main__":
    unittest.main()
