"""A quick start must supply the document both Verify Cards point to."""

import json
import unittest
from pathlib import Path

from tests._env import isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _register_repo
from tests._repo_fixtures import _cli, _get_task


class TestDirectBuildSpec(unittest.TestCase):
    def test_quick_verify_links_spec_present_at_start(self) -> None:
        with isolated_hermes_home(stores=True) as home:
            repo, _, head = _feature_repo(home, harness=False)
            _register_repo(repo)
            run = _cli()
            request = "Keep the last line when exporting a report."
            code, out, err = run("start", "acme/svc", request, "--mode", "quick", "--json")
            self.assertEqual(code, 0, (out, err))
            start = json.loads(out)
            self.assertEqual(start["phase"], "build")
            spec = Path(start["spec_path"])
            at_start = spec.read_text(encoding="utf-8") if spec.is_file() else None

            code, out, err = run("verify", "acme/svc", "--workstream", start["workstream"],
                                 "--branch", "feat", "--base-branch", "main", "--head-sha", head,
                                 "--rigor", "standard", "--json")
            self.assertEqual(code, 0, (out, err))
            result = json.loads(out)
            self.assertIn(f"Specification: `{spec}`", _get_task(result["verify_code_task_id"]).body)
            self.assertIn(f"Acceptance Contract: `{spec}`", _get_task(result["verify_behavior_task_id"]).body)
            self.assertIsNotNone(at_start, "Quick Verify linked spec.md on both Cards but start created no file")
            self.assertIn(request, at_start)
            self.assertEqual(spec.read_text(encoding="utf-8"), at_start)


if __name__ == "__main__":
    unittest.main()
