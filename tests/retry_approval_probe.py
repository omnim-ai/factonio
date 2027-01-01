"""Sensitivity probe of the repair question's one-answer rule. Run explicitly from the checkout root:

    python3 -B -m tests.retry_approval_probe decided      # exits 0
    python3 -B -m tests.retry_approval_probe undecided    # the same proposal and assertion must fail

Only the fixture differs: whether the assessment already has a recorded decision. Not discovered by the suite.
"""

import sys
import unittest

from tests.test_v2_retry_limit import _Case, _events, _pins


class RetryApprovalProbe(_Case):
    fixture = ""

    def runTest(self) -> None:
        with self.home():
            self.ready()
            offer = self.api.offers()["different_approach"]
            if self.fixture == "decided":
                self.record("verification_problem")
            self.refused(_pins(offer))
            self.assertEqual([e.data["option"] for e in _events("decision.made")], ["verification_problem"])
            self.assertEqual(self.api.inbox(), [])


if __name__ == "__main__":
    if sys.argv[1:] not in (["decided"], ["undecided"]):
        sys.exit("usage: python3 -B -m tests.retry_approval_probe decided|undecided")
    RetryApprovalProbe.fixture = sys.argv[1]
    result = unittest.TextTestRunner().run(RetryApprovalProbe())
    sys.exit(not result.wasSuccessful())
