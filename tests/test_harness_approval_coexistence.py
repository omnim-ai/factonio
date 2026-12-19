"""Approving a committed PR harness must not disable the registered checkout's hooks."""

import json
import unittest

from tests._env import isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _make_repo, harness_cli


class TestApprovalCoexistence(unittest.TestCase):
    def test_ref_approval_keeps_checkout_runnable(self):
        from factonio.harness import bootstrap_verify_harness
        from factonio.repos import add_repo

        with isolated_hermes_home() as home:
            repo = _make_repo(home)
            hooks = [{"name": "arch", "kind": "architecture", "command": "true"}]
            self.assertTrue(bootstrap_verify_harness(str(repo), hooks=hooks)["written"])
            main = _commit_all(repo, "main harness")
            path = repo / ".factonio" / "harness.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["hooks"].append({"name": "extra", "kind": "static_check", "command": "echo extra"})
            path.write_text(json.dumps(manifest), encoding="utf-8")
            pr = _commit_all(repo, "PR adds a check")
            _git(repo, "checkout", "-q", "--detach", main)
            add_repo("acme/svc", local_path=str(repo), clone=False, inspect_remote=False)
            run = harness_cli()

            def approve(*args):
                code, out, err = run("harness", "approve", "acme-svc", *args, "--json")
                self.assertEqual(code, 0, out + err)
                result = json.loads(out)
                self.assertTrue(result["approved"])
                return result

            checkout = approve()
            check = ("harness", "check", "acme-svc", "--run-hooks", "--json")
            code, out, err = run(*check)
            self.assertEqual(code, 0, out + err)
            self.assertTrue(json.loads(out)["hook_results"])
            change = approve("--ref", pr)
            self.assertEqual(change["commit"], pr)
            self.assertNotEqual(change["digest"], checkout["digest"])
            self.assertEqual(_git(repo, "rev-parse", "HEAD"), main)
            code, out, err = run(*check)
            self.assertEqual(code, 0, f"PR approval displaced main: {json.loads(out)['errors']} {err}")
            self.assertTrue(json.loads(out)["hook_results"])


if __name__ == "__main__":
    unittest.main()
