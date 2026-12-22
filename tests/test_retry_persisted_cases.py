"""The persisted-board `early_assessment` cases of `tests.retry_repeat_evidence_cases`, `tests.retry_authorization_cases`,
`tests.retry_transition_cases` and `tests.retry_proof_cases` as a module of the full suite, which splits it per class. `tests.test_verify_reports` loads the
same classes under a ``-k`` filter (Unit 4's public command)."""

from __future__ import annotations

import unittest

from tests import retry_authorization_cases, retry_proof_cases, retry_repeat_evidence_cases, retry_transition_cases

globals().update({case.__name__: case for module in (
                      retry_repeat_evidence_cases, retry_authorization_cases, retry_transition_cases, retry_proof_cases)
                  for case in module._cases()})


if __name__ == "__main__":
    unittest.main()
