"""An interrupted negative control is not evidence that the check detected a fault."""

import json
import signal
import unittest

from tests._env import isolated_hermes_home
from tests._harness_fixtures import harness_cli


class TestHarnessSignalExits(unittest.TestCase):
    def test_interrupted_negative_control_is_unrunnable(self):
        with isolated_hermes_home() as home:
            repo = home / "probe"
            repo.mkdir()
            status, out, err = harness_cli()(
                "harness", "prove-sensitivity", str(repo), "--cmd", "true",
                "--negative-cmd", "exec python3 -c 'import signal; signal.raise_signal(signal.SIGTERM)'", "--json",
            )
            report = json.loads(out)
            self.assertTrue(report["positive_result"]["ok"], err)
            negative = report["negative_result"]
            self.assertEqual((negative["exit_code"], negative["timed_out"]), (-signal.SIGTERM, False))
            self.assertFalse(report["sensitive"], "SIGTERM was credited as fault detection")
            self.assertEqual((status, report["ok"], report["unrunnable"], report["vacuous"]), (1, False, True, False))
            self.assertTrue(report["errors"])
