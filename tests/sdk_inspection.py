"""The advisory over real plugins that Hermes's own validator can and cannot inspect, and the other groups it requires.

Not named ``test_*.py``, like ``tests/sdk_status.py``: it needs the Hermes revision of ``tools/sdk_advisory_baseline.json``,
from a clean Git checkout. Run ``python3 -B -m unittest discover -v -s tests -t . -p 'sdk_*.py'``; ``-k`` takes
``inspection_fault``, ``inspection_safe``, ``coverage_evidence``, ``pin_panel`` and ``pin_arena`` from here.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import hermes_cli
import hermes_sdk  # noqa: F401  (fails the run on a Hermes without the SDK)

from tests import test_sdk_advisory as pinned
from tests.test_sdk_advisory import TestFailuresThatStopLaterChecks  # noqa: F401
from tests.test_sdk_inspection import (  # noqa: F401
    TestCoverageEvidence,
    TestCoverageEvidenceCommand,
    TestInspectionSafe,
)
from tests.test_sdk_native_reads import TestArena, TestPanel  # noqa: F401

advisory = pinned.advisory
HERMES = Path(hermes_cli.__file__).resolve().parents[1]
PLUGIN = {"plugin.yaml": "name: sample\nversion: 0.1.0\ndescription: Offline sample\nauthor: Test\n",
          "__init__.py": "def register(ctx):\n    pass\n", "nested/case.py": "VALUE = 1\n"}
FINDINGS = {"__init__.py export plugin = hermes_sdk.Plugin() instead of legacy register(ctx)": 1,
            "Export a module-level hermes_sdk.Plugin as 'plugin' instead of register(ctx)": 1}


class TestInspectionFault(unittest.TestCase):
    """The whole command, with the real Hermes, over a small committed plugin."""

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.package = self.root / "package"
        self.enterContext(mock.patch.object(advisory.bench_discovery, "ROOT", self.package))
        cases = "".join(f"    def test_{word}(self): pass\n" for word in advisory.TEST_FILTERS)
        checks = [name for name in pinned.REVIEWED["checks"] if name != "desktop surface"]  # the sample has none
        self.files = {**PLUGIN, "tests/__init__.py": "",
                      "tests/sdk_status.py": f"import unittest\nclass T(unittest.TestCase):\n{cases}",
                      str(advisory.BASELINE): json.dumps({**pinned.REVIEWED, "checks": checks, "sdk_findings": FINDINGS})}

    _report = pinned.TestAdvisoryCommand._report

    def _examined(self, name: str, **changes: str) -> tuple[int, dict[str, Any], str]:
        revision = pinned._commit(self.package, {**self.files, "case.txt": name, **changes})
        self.host = HERMES
        code, report = self._report(name)
        self.assertEqual((report["candidate"]["revision"], report["hermes"]["revision"]),
                         (revision, pinned.REVIEWED["hermes_revision"]))
        sdk = report["sections"]["SDK validation"]
        # Past `--buffer`, so the advisory's raw output keeps it.
        print(f"inspection_fault {name}: advisory exit {code}, {report['verdict']}, validator exits {report['exits']}, "
              f"uninspected {sdk['uninspected']}", file=sys.__stdout__)
        return code, report, (self.root / name / "report.md").read_text(encoding="utf-8")

    def test_inspection_fault_is_explained_beside_a_healthy_control(self) -> None:
        code, report, text = self._examined("healthy")
        sdk = report["sections"]["SDK validation"]
        self.assertEqual(report["sections"]["ordinary validation"]["state"], "pass")
        self.assertEqual((code, report["verdict"], sdk["known"], sdk["uninspected"]), (0, "known", sorted(FINDINGS), []))
        self.assertNotIn("could not inspect", text)
        for name, files, shown in (
                ("syntax", {"nested/case.py": "VALUE = 1\nSECRET = = 1\n"}, ["nested/case.py, line 2: invalid syntax"]),
                ("duplicates", {"nested/case.py": "A = = 1\n", "other/case.py": "B = = 1\n"},
                 ["one of nested/case.py, other/case.py (Hermes does not say which), line 1: invalid syntax",
                  "nested/case.py: invalid syntax", "other/case.py: invalid syntax"]),
                ("spaces", {"nested/case.py": "VALUE = 1\n", "other/case.py": "", "nested/broken  case.py": "A = = 1\n",
                            "nested/broken case.py": "VALUE = 1\n"},
                 [r"nested/broken \u0020case.py, line 1: invalid syntax"]),
                ("parentheses", {"nested/broken  case.py": "", "nested/a (b, line 9).py": "A = = 1\n",
                                 "nested/a.py": "VALUE = 1\n"},
                 [r"nested/a \u0028b\u002c line 9\u0029.py, line 1: invalid syntax"]),
                ("unaudited", {"nested/case.py": "VALUE = 1\n", "nested/a (b, line 9).py": "", "docs/case.py": "f'{x!SECRET}'\n"},
                 ["docs/case.py, line 1: f-string: invalid conversion character [omitted]: "
                  "expected [omitted], [omitted], or [omitted]"])):
            with self.subTest(name):
                code, report, text = self._examined(name, **files)
                sdk = report["sections"]["SDK validation"]
                self.assertEqual(report["sections"]["ordinary validation"]["state"], "pass")
                self.assertEqual((code, report["verdict"], sdk["state"], sdk["uninspected"]),
                                 (1, "no_evidence", "no_evidence", shown))
                self.assertEqual((sdk["new"], sdk["known"], sdk["gone"]), ([], [], []))
                self.assertEqual(sorted(sdk["failures"]), sorted(f"Python SDK: {finding}" for finding in FINDINGS))
                self.assertIn("NO RESULT", text.splitlines()[0])
                self.assertIn(f"\n## SDK validation: entries about files Hermes could not inspect ({len(shown)})\n", text)
                for line in shown:
                    self.assertIn(f"- `{line}`\n", text)
                self.assertNotIn("SECRET", text + json.dumps(report))
                raw = (self.root / name / "sdk-validation.stdout").read_text(encoding="utf-8")
                self.assertIn(f"{advisory.UNINSPECTED}: ", raw)

    def test_inspection_fault_without_a_json_result_points_to_the_saved_error(self) -> None:
        self.package.mkdir()
        link = self.package / "nested" / "gone.py"
        link.parent.mkdir()
        link.symlink_to("nowhere.py")
        code, report, text = self._examined("crash")
        sdk = report["sections"]["SDK validation"]
        self.assertEqual((code, report["verdict"], report["exits"]["SDK validation"]), (1, "no_evidence", 1))
        self.assertEqual((sdk["state"], sdk["detail"]),
                         ("no_evidence", "no JSON result (exit 1); see sdk-validation.stderr"))
        self.assertEqual([sdk[key] for key in ("uninspected", "failures", "new", "known", "gone")], [[]] * 5)
        self.assertIn(sdk["detail"], text)
        self.assertNotIn("gone.py", text + json.dumps(report))
        self.assertIn("gone.py", (self.root / "crash" / "sdk-validation.stderr").read_text(encoding="utf-8"))
        link.unlink()
        code, report, _ = self._examined("restored")
        self.assertEqual((code, report["verdict"]), (0, "known"))


if __name__ == "__main__":
    unittest.main()
