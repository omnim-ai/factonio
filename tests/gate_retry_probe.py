"""Sensitivity probe of the Merge Gate repair admission: one passed Unit, one request, one failed check. The only input is
the head the forge serves that failure at: the verified head is admitted, any other fails the same assertion.

    python3 -B -m tests.gate_retry_probe aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa    # the verified head: exit 0
    python3 -B -m tests.gate_retry_probe bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb    # another head: exit 1
"""

from __future__ import annotations

import sys
import unittest

from tests._gate_retry_fixtures import FAILED, GateCase, pull


class Probe(GateCase):
    head = ""

    def runTest(self) -> None:
        with self.factory(), self.github(pull(head_sha=self.head, contexts=[FAILED], rollup_state="FAILURE")):
            self.passed()
            out = self.ask()
            self.assertIs(out["ok"], True, out.get("error"))


if __name__ == "__main__":
    Probe.head = sys.argv[1]
    sys.exit(not unittest.TextTestRunner().run(Probe()).wasSuccessful())
