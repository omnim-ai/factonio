"""Zero-I/O mutation-hardening cases of the repeated-defect Pure Core (`verification.rounds`,
`verification.retry_assessment`): `mutation-core` runs this module first, so a mutant dies here in milliseconds
instead of surviving a full `tests.test_retry_limit` run."""

from __future__ import annotations

import sys
import unittest

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import retry_assessment as ra, rounds  # noqa: E402
from factonio.verification.findings_ledger import review_reports  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, SHA2, card, run  # noqa: E402
from tests.test_retry_limit import REOPENED, repeat_round, target_stamp  # noqa: E402


class TestRepeatPureCore(unittest.TestCase):
    def test_a_branch_claim_needs_a_non_blank_branch_without_spaces_or_backticks(self):
        self.assertEqual(rounds.branch_claim("wt/a"), ("branch", "wt/a"))
        for bad in ("", None, 7, "wt a", "wt`a"):
            with self.subTest(value=bad):
                self.assertIsNone(rounds.branch_claim(bad))

    def test_a_verify_pin_needs_a_pr_or_local_stamp_in_the_header_whatever_the_run_claims(self):
        meta = {"pr_number": 7, "repo": REPO, "head_sha": SHA1}
        stamped = f"## Factonio Card\n- Pull Request: `{REPO}#7`\n- Expected HEAD SHA: `{SHA1}`\n\n## U\n"
        self.assertEqual(ra.verify_pin(stamped, meta, repo=REPO), (("pr", REPO, 7), SHA1))
        repo_only = f"## Factonio Card\n- Repository: `{REPO}` (`/r`)\n- Expected HEAD SHA: `{SHA1}`\n\n## U\n"
        self.assertIsNone(ra.verify_pin(repo_only, meta, repo=REPO))

    def test_only_completed_governing_rounds_of_a_lane_are_rejections(self):
        tasks, runs = repeat_round(REOPENED)
        out = ra.governing_rejections(tasks, runs, review_reports(tasks, runs, unit="u1"), unit="u1")
        self.assertEqual(set(out), {(1, "code"), (2, "code")})  # no empty entry for the lane without a Verify Card
        tasks.append({**card("t_v2b", "code", 4, status="running"), "parents": ("t_b2",)})  # no settled run yet
        out = ra.governing_rejections(tasks, runs, review_reports(tasks, runs, unit="u1"), unit="u1")
        self.assertEqual(set(out), {(1, "code")})

    @staticmethod
    def _governing(cid: str, lane: str) -> dict[tuple[int, str], list[object]]:
        """`governing_rejections` after a newer passing Verdict ``cid`` of ``lane`` joins the rejecting round 2."""
        tasks, runs = repeat_round(REOPENED)
        tasks.append({**card(cid, lane, 4, header=target_stamp(7, SHA2, 1)), "parents": ("t_b2",)})
        runs[cid] = [{**run("pass", [], head_sha=SHA2), "id": 14}]
        return ra.governing_rejections(tasks, runs, review_reports(tasks, runs, unit="u1"), unit="u1")

    def test_a_newer_unpaneled_verdict_of_the_lane_alone_governs_its_round(self):
        out = self._governing("t_v2n", "code")
        self.assertEqual((set(out), out[(2, "code")]), ({(1, "code"), (2, "code")}, []))

    def test_each_lane_governs_its_round_apart_from_a_newer_verdict_of_the_other_lane(self):
        out = self._governing("t_h2", "behavior")
        self.assertEqual(set(out), {(1, "code"), (2, "code"), (2, "behavior")})
        self.assertEqual(([r["card_id"] for r in out[(2, "code")]], out[(2, "behavior")]), (["t_v2"], []))


if __name__ == "__main__":
    unittest.main()
