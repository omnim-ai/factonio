"""Sensitivity probe of the Retry-decision preflight (#584). Run explicitly from the checkout root:

    python3 -B -m tests.retry_approval_probe decided      # exits 0
    python3 -B -m tests.retry_approval_probe undecided    # the same proposal and assertion must fail

Only the fixture differs: whether the assessment already has a recorded decision. Not discovered by the suite.
"""

import sys
import unittest

from tests.test_v2_retry_limit import TestDecidedAssessment


class RetryApprovalProbe(TestDecidedAssessment):
    fixture = ""

    def runTest(self) -> None:
        session, propose = self._proposal()
        if self.fixture == "decided":
            self._decide(session)
        directive = propose()
        self.assertEqual(directive["action"], "block", f"the owner was asked: {directive['message']}")
        self.assertIn("the owner already decided on assessment Card", directive["message"])


if __name__ == "__main__":
    if sys.argv[1:] not in (["decided"], ["undecided"]):
        sys.exit("usage: python3 -B -m tests.retry_approval_probe decided|undecided")
    RetryApprovalProbe.fixture = sys.argv[1]
    result = unittest.TextTestRunner().run(RetryApprovalProbe())
    sys.exit(not result.wasSuccessful())
