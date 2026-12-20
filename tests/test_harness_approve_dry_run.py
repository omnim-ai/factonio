"""`harness approve --dry-run` (#679): a preview of the owner's approval or revocation reports the same result plus
``dry_run: true`` and writes nothing, and every harness action without a dry run refuses the flag."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._harness_fixtures import _git, _write, harness_cli
from tests.test_harness_approval import _harness_repo, _store_path


def _snapshot(home: Path, repo: Path) -> dict[str, bytes]:
    """Every file under the Hermes home (approvals store, trail.db and its WAL, ...) outside the Repository checkout;
    take it after `_trail_rows`, whose first read creates the WAL files."""
    return {str(p.relative_to(home)): p.read_bytes() for p in sorted(home.rglob("*"))
            if p.is_file() and repo not in p.parents}


def _trail_rows() -> list[dict[str, Any]]:
    from factonio import trail

    return list(trail.query_decisions(limit=500))


class TestApproveDryRunWritesNothing(unittest.TestCase):
    def _approve(self, *args: str) -> dict[str, Any]:
        code, out, err = harness_cli()("harness", "approve", *args, "--json")
        self.assertEqual(code, 0, out + err)
        return json.loads(out)

    def assert_dry_run_unwritten(self, home: Path, repo: Path, *args: str) -> dict[str, Any]:
        rows = _trail_rows()
        before = _snapshot(home, repo)
        res = self._approve(str(repo), *args, "--dry-run")
        self.assertEqual(_snapshot(home, repo), before, "a dry run wrote under the Hermes home")
        self.assertEqual(_trail_rows(), rows, "a dry run wrote a Trail row")
        self.assertIs(res["dry_run"], True)
        self.assertEqual(_git(repo, "status", "--porcelain", "--untracked-files=all"), "")
        return res

    def test_new_and_already_approved_digests_and_revoke_are_byte_identical(self):
        with isolated_hermes_home() as home:
            repo = _harness_repo(home, home / "m")
            store = _store_path(home)
            fresh = self.assert_dry_run_unwritten(home, repo)
            self.assertFalse(store.exists())
            real = self._approve(str(repo))
            self.assertEqual({k: v for k, v in fresh.items() if k not in ("dry_run", "approved_at")},
                             {k: v for k, v in real.items() if k != "approved_at"}, "same result shape")
            self.assertEqual(real["approval_change"], "added")
            before = store.read_bytes()

            unchanged = self.assert_dry_run_unwritten(home, repo)
            self.assertEqual(unchanged["approval_change"], "unchanged")
            head = _git(repo, "rev-parse", "HEAD")
            pinned = self.assert_dry_run_unwritten(home, repo, "--ref", head)  # a real run appends grant[1]
            self.assertEqual((pinned["approval_change"], pinned["commit"]), ("extended", head))
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            manifest["phases"]["doctor"].append("true")
            _write(repo, ".factonio/harness.json", json.dumps(manifest))
            _git(repo, "commit", "-qam", "edit doctor")
            edited = self.assert_dry_run_unwritten(home, repo)
            self.assertEqual((edited["approval_change"], edited["previous_digest"]), ("added", real["digest"]))
            self.assertEqual(store.read_bytes(), before)

            revoked = self.assert_dry_run_unwritten(home, repo, "--revoke")
            self.assertEqual((revoked["revoked"], revoked["approval_change"], revoked["revoked_digests"]),
                             (True, "revoked", [real["digest"]]))
            self.assertEqual(store.read_bytes(), before)
            self.assertEqual(self._approve(str(repo), "--revoke")["approval_change"], "revoked")
            self.assertEqual(json.loads(store.read_text(encoding="utf-8"))["approvals"], {})
            after = store.read_bytes()
            self.assertEqual(self.assert_dry_run_unwritten(home, repo, "--revoke")["approval_change"], "unchanged")
            self.assertEqual(store.read_bytes(), after)

    def test_text_output_names_the_dry_run(self):
        with isolated_hermes_home() as home:
            repo = _harness_repo(home, home / "m")
            code, out, err = harness_cli()("harness", "approve", str(repo), "--dry-run")
            self.assertEqual(code, 0, out + err)
            self.assertTrue(out.startswith("DRY RUN: nothing was written"), out)
            self.assertFalse(_store_path(home).exists())

    def test_worker_dry_run_is_still_refused_owner_only(self):
        from factonio.harness import HarnessApprovalError, approve_harness

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, home / "m")
            for kw in ({}, {"revoke": True}):
                with self.subTest(kw=kw), mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_1"}), \
                        self.assertRaises(HarnessApprovalError) as ctx:
                    approve_harness(str(repo), dry_run=True, **kw)
                self.assertIn("owner-only", str(ctx.exception))
            with self.assertRaises(ValueError):
                approve_harness(str(repo), dry_run="yes")  # type: ignore[arg-type]  # a non-bool is refused
            self.assertFalse(_store_path(home).exists())


class TestActionsWithoutDryRunRefuseIt(unittest.TestCase):
    def test_cli_refuses_dry_run_where_it_cannot_be_honored(self):
        with isolated_hermes_home() as home:
            repo = _harness_repo(home, home / "m")
            head = _git(repo, "rev-parse", "HEAD")
            rows = _trail_rows()
            before = _snapshot(home, repo)
            for argv in (["audit"], ["check"], ["setup"], ["run-mechanical-checks"],
                         ["approve", "--accept-journey-loosening", "--ref", head, "--base", head, "--why", "x"]):
                with self.subTest(argv=argv):
                    code, out, _ = harness_cli()("harness", argv[0], str(repo), *argv[1:], "--dry-run", "--json")
                    self.assertEqual(code, 1, out)
                    self.assertIn("no dry run", json.loads(out)["error"])
            self.assertEqual(_snapshot(home, repo), before)
            self.assertEqual(_trail_rows(), rows)
            self.assertEqual(sorted(p.name for p in (home / "m").iterdir()), [])

    def test_bootstrap_verify_tool_refuses_dry_run_outside_init_and_migrate(self):
        from factonio.entrypoints.agent_tools import _tool_bootstrap_verify

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, home / "m")
            rows = _trail_rows()
            for action in ("audit", "check", "show"):
                with self.subTest(action=action), self.assertRaises(ValueError) as ctx:
                    _tool_bootstrap_verify({"action": action, "repo": str(repo), "dry_run": True})
                self.assertIn("no dry run", str(ctx.exception))
            self.assertEqual(_trail_rows(), rows)
            self.assertTrue(_tool_bootstrap_verify({"action": "init", "repo": str(repo), "force": True,
                                                    "dry_run": True})["dry_run"])


if __name__ == "__main__":
    unittest.main()
