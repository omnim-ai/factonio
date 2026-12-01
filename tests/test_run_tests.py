"""Tests for the parallel clean-room unittest runner (`tools/run_tests.py`)."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent


def _load_run_tests() -> ModuleType:
    spec = importlib.util.spec_from_file_location("factonio_tools_run_tests", ROOT / "tools" / "run_tests.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


rt = _load_run_tests()


class TestRunTestsTool(unittest.TestCase):
    def test_discover_modules_orders_priority_then_size_and_skips_non_test_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tests = root / "tests"
            tests.mkdir()
            (tests / "property_tests.py").write_text("# hypothesis\n", encoding="utf-8")
            (tests / "_env.py").write_text("# helper\n", encoding="utf-8")
            (tests / "test_small.py").write_text("x = 1\n", encoding="utf-8")
            (tests / "test_large.py").write_text("x = 1\n" * 200, encoding="utf-8")
            (tests / "test_verify_harness.py").write_text("x = 1\n", encoding="utf-8")
            found = rt.discover_modules(root)
            self.assertEqual(found, ["tests.test_verify_harness", "tests.test_large", "tests.test_small"])

    def test_discover_modules_rejects_invalid_names_and_handles_missing_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(rt.discover_modules(root), [])
            with self.assertRaises(ValueError):
                rt.discover_modules(root, ["--bad-flag"])
            self.assertEqual(rt.discover_modules(root, ["tests.test_a", "tests.test_a"]), ["tests.test_a"])

    def test_parse_ran_count_and_worker_cmd(self):
        self.assertEqual(rt.parse_ran_count("Ran 1 test in 0.001s\nOK\n"), 1)
        self.assertEqual(rt.parse_ran_count("Ran 42 tests in 1.2s\n"), 42)
        self.assertEqual(rt.parse_ran_count("no summary"), 0)
        plain = rt._worker_cmd("/bin/py", "tests.test_x", None)
        self.assertEqual(plain, ["/bin/py", "-m", "unittest", "tests.test_x"])
        cov = rt._worker_cmd("/bin/py", "tests.test_x", Path("/tmp/cov"))
        self.assertIn("--parallel-mode", cov)
        self.assertIn("--data-file=/tmp/cov/.coverage.tests_test_x", cov)

    def test_run_suite_passes_and_fails_without_writing_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "worktree-name-not-factonio"
            (root / "tests").mkdir(parents=True)
            (root / "__init__.py").write_text("VALUE = 7\n", encoding="utf-8")
            (root / "tests" / "__init__.py").write_text("", encoding="utf-8")
            (root / "tests" / "test_ok.py").write_text(
                "import os, unittest\n"
                "import factonio\n"
                "class T(unittest.TestCase):\n"
                "    def test_val(self):\n"
                "        self.assertEqual(factonio.VALUE, 7)\n"
                "        self.assertNotIn('HERMES_DELEGATED_CHILD_CONTEXT', os.environ)\n",
                encoding="utf-8",
            )
            (root / "tests" / "test_fail.py").write_text(
                "import unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_boom(self):\n"
                "        self.fail('expected failure')\n",
                encoding="utf-8",
            )
            env_before = os.environ.get("HERMES_DELEGATED_CHILD_CONTEXT")
            os.environ["HERMES_DELEGATED_CHILD_CONTEXT"] = "1"
            try:
                code, res, _ = rt.run_suite(root, ["tests.test_ok"], workers=2, verbose=True)
                self.assertEqual(code, 0)
                self.assertEqual((len(res), res[0].tests_ran), (1, 1))
                code_fail, res_fail, _ = rt.run_suite(root, ["tests.test_ok", "tests.test_fail"], workers=2, failfast=True)
                self.assertEqual(code_fail, 1)
                self.assertTrue(any(r.module == "tests.test_fail" and r.returncode != 0 for r in res_fail))
            finally:
                if env_before is None:
                    os.environ.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)
                else:
                    os.environ["HERMES_DELEGATED_CHILD_CONTEXT"] = env_before
            # Read-only guarantee: no __pycache__ created inside the checkout.
            self.assertEqual(list(root.rglob("__pycache__")), [])

    def test_parse_shard_and_snake_partition(self):
        self.assertEqual(rt.parse_shard("1/4"), (1, 4))
        self.assertEqual(rt.parse_shard("4/4"), (4, 4))
        for bad in ("", "0/4", "5/4", "1/0", "a/b", "1/2/3", "-1/2"):
            with self.assertRaises(ValueError, msg=bad):
                rt.parse_shard(bad)
        mods = [f"tests.test_{i}" for i in range(10)]
        buckets = [rt.shard_modules(mods, i, 4) for i in range(1, 5)]
        # Snake order balances heavy indices: shard 1 gets (0, 7, 8), shard 4 gets (3, 4).
        self.assertEqual(buckets[0], ["tests.test_0", "tests.test_7", "tests.test_8"])
        self.assertEqual(buckets[3], ["tests.test_3", "tests.test_4"])
        flat = [m for b in buckets for m in b]
        self.assertEqual(sorted(flat), sorted(mods))
        self.assertEqual(len(flat), len(mods))

    def test_main_validation_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "coverage.shard-1").write_text("x", encoding="utf-8")
            (root / "ignore.txt").write_text("x", encoding="utf-8")
            self.assertEqual(rt._coverage_shard_files(root), [str(root / "coverage.shard-1")])
            self.assertEqual(rt._coverage_shard_files(root, exclude=root / "coverage.shard-1"), [])
            (root / "coverage.shard-1").unlink()
            self.assertEqual(rt.main(["--workers", "0", "--root", tmp]), 2)
            self.assertEqual(rt.main(["--root", tmp]), 2)
            self.assertEqual(rt.main(["--root", tmp, "bad/module"]), 2)
            self.assertEqual(rt.main(["--root", tmp, "--shard", "5/4", "tests.test_a"]), 2)
            self.assertEqual(rt.main(["--root", tmp, "--combine-coverage-dir", tmp]), 1)
            ok, msg = rt._finalize_coverage(sys.executable, root, root, dict(os.environ))
            self.assertFalse(ok)
            self.assertIn("No coverage shards", msg)

    def test_cli_runs_targeted_module_directly(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "run_tests.py"), "tests.test_glossary_read_compat"],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
