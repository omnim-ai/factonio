"""A carried blocker can repeat on the replacement PR without repeating across PRs."""

from __future__ import annotations

import contextlib
import unittest
from typing import Any

from tests._env import isolated_hermes_home
from tests.test_findings_ledger import REPO, SHA1, SHA2, SHA3, WS, _register, _seed, card, run
from tests.test_orchestrator_unit_guards import _call_tool, _tools
from tests.test_retry_limit import _cards, _complete, _db, _rows

FID = "t_v1#1"
BLOCKER = {"kind": "code", "severity": "blocking", "rule": "reject empty names", "location": "names.py:5",
           "issue": "empty names saved", "cause": "missing validation", "attribution": "introduced by the PR",
           "repro": "python3 -m unittest tests.test_names.TestNames.test_empty",
           "repro_detail": {"mode": "checkout", "inputs": "empty name", "observed": "ValueError not raised"},
           "fix": "validate before saving", "regression": "save('') raises ValueError"}


def history(heads: tuple[str, ...]) -> None:
    """One Unit, a rejected PR #7 and then PR #8, with both later checks pinned to the original finding run."""
    source = "none"
    for n, head in enumerate(heads, 1):
        pr = 7 if n == 1 else 8
        build_id, check_id = f"t_b{n}", f"t_v{n}"
        prior = [] if n == 1 else [{"id": FID, "status": "open", "evidence": "save('') still succeeds"}]
        required = f"`{FID}`" if prior else "none"
        build = card(build_id, "build", 4 * n, header=f"- Mandatory findings: {required}\n")
        check = card(check_id, "code", 4 * n + 2, header=(
            f"- Pull Request: `{REPO}#{pr}`\n- Expected HEAD SHA: `{head}`\n"
            f"- Prior findings: {required + '=code/blocking' if prior else 'none'}\n"
            f"- Prior finding sources: {source}\n- Verdict report contract: `repro_detail`\n"
            "- Review contract: `coverage.checked`, `cause`, `regression`\n"))
        check["parents"] = (build_id,)
        built: dict[str, Any] = {"repo": REPO, "pr_number": pr, "head_sha": head}
        if prior:
            built["corrections"] = [{"finding_ids": [FID], "scope": "name validation", "proof": "name tests pass"}]
        review = run("reject", [] if prior else [BLOCKER], head_sha=head, prior_findings=prior,
                     coverage={"checked": ["empty name probe failed"], "unchecked": []})
        _seed([build, check], {build_id: [run(**built)], check_id: [review]})
        if n == 1:
            with contextlib.closing(_db()) as conn:
                rid = conn.execute("SELECT id FROM task_runs WHERE task_id = ?", (check_id,)).fetchone()[0]
            source = f"`{FID}`=`{rid}`@`{head}`"


class TestReplacementRepeat(unittest.TestCase):
    def test_second_replacement_rejection_stops_before_another_charge(self) -> None:
        tools = _tools()

        def request() -> dict[str, Any]:
            return _call_tool(tools, "factonio_spawn_build", repo=REPO, workstream=WS, unit="u1",
                              title="Retry", body="Repair empty name handling")

        for heads in ((SHA1, SHA2), (SHA1, SHA2, SHA2)):
            with self.subTest(heads=heads), isolated_hermes_home() as home:
                _register(home, max_retries=3)
                history(heads)
                before = set(_cards())
                allowed = request()
                self.assertIs(allowed["ok"], True, allowed)
                self.assertEqual(set(_cards()) - before, {allowed["task_id"]})
                self.assertEqual(_rows("spawn_assessment"), [])

        with isolated_hermes_home() as home:
            _register(home, max_retries=2)
            history((SHA1, SHA2, SHA3))
            spent = request()
            self.assertIs(spent["ok"], False, spent)
            self.assertIn("Retry budget exhausted: 2 of 2", spent["error"])
            self.assertEqual(len(_rows("spawn_assessment")), 1)

        with isolated_hermes_home() as home:
            _register(home, max_retries=3)
            history((SHA1, SHA2, SHA3))
            before = set(_cards())
            first = request()
            self.assertIs(first["ok"], False, "another Build allowed after two PR #8 rejects of t_v1#1")
            assessment = first["retry_limit"]["assessment_task_id"]
            for response in (first, request()):
                self.assertIs(response["ok"], False, response)
                self.assertIn(FID, response["error"])
                self.assertEqual(response["retry_limit"], {"unit": "u1", "retries_used": 2, "max_retries": 3,
                                 "assessment_task_id": assessment, "decision_id": None, "awaiting": "assessment"})
            self.assertIn(f"- Repeated blockers: `{FID}`", _cards()[assessment]["body"])
            _complete(assessment, {"outcome": "verification_problem", "why": "check spec", "recommendation": "review"})
            pending = request()
            self.assertIs(pending["ok"], False, pending)
            self.assertEqual(pending["retry_limit"], {**first["retry_limit"], "awaiting": "owner_decision"})
            self.assertEqual(set(_cards()) - before, {assessment})
            self.assertEqual(len(_rows("spawn_assessment")), 1)
            self.assertEqual(_rows("spawn_build"), [])


if __name__ == "__main__":
    unittest.main()
