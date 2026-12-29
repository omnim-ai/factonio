"""A reproduced acceptance miss is not a request to act on an advisory."""

import subprocess
import zipfile

from tests._gate_retry_fixtures import ADVICE, GateCase, pull
from tests._harness_fixtures import _commit_all, _git, _write
from tests.test_findings_ledger import WS, _bodies
from tests.test_non_code_findings import CODE, PANEL


class TestRetryObservation(GateCase):
    def test_existing_pass_allows_independent_validation_only(self):
        from factonio.config.config import acceptance_file_path, spec_file_path
        from factonio.foundation.git_cli import clean_git_env

        criterion = "The release ZIP includes NOTICE.txt at its root."
        contract = (f"## Goals and acceptance criteria\n\n- [ ] {criterion}\n\n## Non-goals\n\n- Signing.\n\n"
                    "## Verification commands\n\n- List the ZIP from `git archive --format=zip HEAD`.\n")
        with self.factory(max_retries=1) as home, self.github(pull()) as forge:
            repo = home / "dev" / "svc"
            _git(repo, "init", "-q")
            _write(repo, "README.md", "Sample\n")
            _commit_all(repo, "initial")
            _git(repo, "checkout", "-qb", "feat/x")
            _write(repo, "release.txt", "first\n")
            old = _commit_all(repo, "package")
            spec_file_path(WS).write_text("# Release\n\n" + contract, encoding="utf-8")
            acceptance_file_path(WS).write_text(contract, encoding="utf-8")
            forge.prs[7] = pull(head_sha=old)
            first = self.verify(self.build(head=old), head_sha=old)
            self.report(first["code"], "reject", [CODE], head_sha=old)
            self.report(first["behavior"], head_sha=old)
            _write(repo, "release.txt", "second\n")
            head = _commit_all(repo, "repair")
            forge.prs[7] = pull(head_sha=head)
            lanes = self.verify(self.build(head=head), head_sha=head, rigor="high", panel_models=PANEL)
            fixed = [{"id": first["code"] + "#1", "status": "fixed", "evidence": "checked again"}]
            for lane, card in lanes.items():
                self.report(card, findings=[{**ADVICE, "issue": "simplify formatting"}] if lane == "code" else [],
                            head_sha=head, prior_findings=fixed if lane.startswith("code") else [])
            self.assertEqual(self.unit(), (2, 1, 0))
            plain = self.refused(lanes["code"] + "#1", "")
            self.assertTrue(plain.endswith("No Build Card was created."), plain)

            archive = home / "release.zip"
            subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), head], cwd=repo,
                           check=True, env=clean_git_env())
            with zipfile.ZipFile(archive) as release:
                self.assertEqual(sorted(release.namelist()), ["README.md", "release.txt"])
            observation = {"change_id": 7, "head_sha": head, "behavior_card_id": lanes["behavior"],
                           "criterion": criterion, "input": "List the release ZIP entries",
                           "expected": "NOTICE.txt present", "observed": "Only README.md and release.txt"}
            before, builds, assessments = self.state()
            out = self.ask(acceptance_failure=observation)
            self.assertIs(out["ok"], False, out)
            self.assertTrue(out.get("validation_task_id"), f"independent validation not started: {out.get('error')}")
            check = out["validation_task_id"]
            self.assertEqual(self.state(), (before | {check}, builds, assessments))
            self.assertEqual(self.unit(), (2, 1, 0))
            self.assertIn(head, _bodies()[check])
            self.assertIn(criterion, _bodies()[check])
