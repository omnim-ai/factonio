"""Run explicitly from the clean candidate root with HERMES_SDK_CHECKOUT set to the reviewed Hermes checkout.

This invokes the real advisory, so it must not itself be in the advisory's sdk_*.py discovery set.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path


class TestMergeOnlyAdvisory(unittest.TestCase):
    def test_committed_plugin_has_exactly_the_reviewed_sdk_findings(self) -> None:
        host = os.environ["HERMES_SDK_CHECKOUT"]
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        baseline = json.loads(subprocess.check_output(["git", "show", f"{head}:tools/sdk_advisory_baseline.json"]))
        reviewed = Counter(baseline["sdk_findings"])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "report"
            run = subprocess.run([sys.executable, "-B", "tools/sdk_advisory.py", "--hermes", host, "--out", str(out)],
                                 capture_output=True, text=True, check=False)
            self.assertTrue((out / "report.json").is_file(), run.stderr)
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["candidate"]["revision"], head)
        self.assertEqual(report["hermes"]["revision"], baseline["hermes_revision"])
        sections = report["sections"]
        for name in ("revisions", "ordinary validation", "offline tests"):
            self.assertEqual(sections[name]["state"], "pass", sections[name])
        self.assertEqual(report["exits"], {"ordinary validation": 0, "SDK validation": 1, "offline tests": 0})
        sdk = sections["SDK validation"]
        self.assertIn(sdk["state"], ("known", "new"), sdk["detail"])
        self.assertFalse(sdk["uninspected"] or sdk["failures"], sdk["detail"])
        self.assertEqual(Counter(sdk["known"]), reviewed)
        self.assertFalse(sdk["gone"], sdk["gone"])
        if sdk["new"]:
            self.fail(f"{sdk['detail']}: {sdk['new']!r}")
        self.assertEqual((sdk["state"], report["verdict"], run.returncode), ("known", "known", 0))


if __name__ == "__main__":
    unittest.main()
