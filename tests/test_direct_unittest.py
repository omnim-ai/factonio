"""Run from the checkout root; exercise the real module entry point."""

import subprocess
import sys
import unittest


class TestDirectUnittest(unittest.TestCase):
    def test_select_late_class(self):
        result = subprocess.run(
            [sys.executable, "-B", "-m", "tests.test_run_tests", "-v", "TestDefaultWorkers"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("test_default_is_one_per_cpu_up_to_four_and_explicit_overrides_stay", result.stdout)
        self.assertIn("Ran 1 test in", result.stdout)
        self.assertIn(" ... ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
