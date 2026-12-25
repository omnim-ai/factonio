"""Public sensitivity pair for the selected Retry base (`tests.test_non_code_findings.TestSelectedRetryBase`): one action
and one assertion, run on two fixtures that differ only in the Card the recorded base is bound to.

Not a ``test_*`` module, so the suite never runs it: `BoundRecord` passes and `MisboundRecord` must fail its assertion.
"""

from __future__ import annotations

from typing import Any

from tests import test_non_code_findings as review


class _Probe(review.FindingRetryCase):
    row: dict[str, Any]

    def check(self) -> None:
        base = review.TestSelectedRetryBase()
        with self.factory(), base.forge():  # no live forge: only the record can prove the base
            _, finding = base.reviewed_change(self, self.row)
            review._set_repo_field("acme-svc", default_branch="release")
            out = self.retry(finding)
            self.assertEqual(out.get("base_branch"), "main", out)


class BoundRecord(_Probe):
    row = {}

    def test_the_retry_continues_on_the_recorded_base(self) -> None:
        self.check()


class MisboundRecord(_Probe):
    row = {"card_id": "t_another_build"}

    def test_the_retry_continues_on_the_recorded_base(self) -> None:
        self.check()
