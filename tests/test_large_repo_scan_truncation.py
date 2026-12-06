"""Large-repository scans: the uncapped Git inventory, bounded non-git `walk_files` truncation reporting and
truncation-aware dead feature_map globs in `harness check` / `harness audit` (non-git suppression)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.harness import runtime  # noqa: E402  (sys.path bootstrap above)
from factonio.harness.schema import MAX_SCAN_FILES  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
         "-c", "init.defaultBranch=main", *args],
        cwd=str(repo), capture_output=True, text=True, check=True,
    ).stdout


def _touch(root: Path, rel: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")


def _bulk(root: Path, count: int, prefix: str = "a/f") -> None:
    (root / prefix).parent.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        (root / f"{prefix}{i:05d}.txt").write_text("", encoding="utf-8")


def _harness_repo(home: Path, *, git: bool, bulk: int, globs: dict[str, str]) -> Path:
    """A repo with a bootstrapped harness whose feature_map is exactly ``globs`` (id -> glob), ``bulk`` filler
    files sorting before ``zz/late.py`` and (for ``git``) one commit of the harness."""
    from factonio.harness import bootstrap_verify_harness

    repo = home / "big"
    repo.mkdir()
    if git:
        _git(repo, "init", "-q")
    _touch(repo, "app.py")
    bootstrap_verify_harness(str(repo))
    hj = repo / ".factonio" / "harness.json"
    manifest = json.loads(hj.read_text(encoding="utf-8"))
    manifest["feature_map"] = [{"id": fid, "paths": [g]} for fid, g in globs.items()]
    hj.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if git:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "harness")
    _bulk(repo, bulk)
    _touch(repo, "zz/late.py")
    return repo


class TestWalkFilesTruncation(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = isolated_hermes_home()
        self.root = self.ctx.__enter__() / "tree"
        self.root.mkdir()

    def tearDown(self) -> None:
        self.ctx.__exit__(None, None, None)

    def test_exact_file_cap_is_not_truncated_and_one_more_is(self) -> None:
        with mock.patch.object(runtime, "MAX_SCAN_FILES", 3):
            _bulk(self.root, 3)
            self.assertEqual(runtime.walk_files(self.root), ([f"a/f{i:05d}.txt" for i in range(3)], False))
            _touch(self.root, "b.txt")
            files, truncated = runtime.walk_files(self.root)
            self.assertEqual((len(files), truncated), (3, True))

    def test_depth_cap_reports_truncation_only_for_pruned_eligible_dirs(self) -> None:
        with mock.patch.object(runtime, "MAX_DEPTH", 2):
            _touch(self.root, "a/b/leaf.txt")
            self.assertEqual(runtime.walk_files(self.root), (["a/b/leaf.txt"], False))
            (self.root / "a/b/node_modules").mkdir()
            (self.root / "a/b/pkg.egg-info").mkdir()
            _touch(self.root, "a/b/node_modules/x.js")
            self.assertEqual(runtime.walk_files(self.root), (["a/b/leaf.txt"], False))
            _touch(self.root, "a/b/c/deep.txt")
            self.assertEqual(runtime.walk_files(self.root), (["a/b/leaf.txt"], True))


class TestLargeGitRepository(unittest.TestCase):
    def test_check_and_audit_verify_late_globs_and_keep_real_dead_globs_fail_closed(self) -> None:
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, git=True, bulk=MAX_SCAN_FILES + 50,
                                 globs={"late": "zz/**", "filler": "a/**", "ghost": "ghost/**"})
            index = (repo / ".git" / "index").read_bytes()
            status = _git(repo, "status", "--porcelain", "-uall")
            self.assertEqual(runtime.list_repo_files(repo)[0][-3:], [f"a/f{MAX_SCAN_FILES + 49:05d}.txt", "app.py", "zz/late.py"])

            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["dead_globs"], [{"feature": "ghost", "glob": "ghost/**"}])
            self.assertIn("feature_map `ghost` glob `ghost/**` matches no files", chk["errors"])
            self.assertFalse(any("zz/**" in e for e in chk["errors"]))
            self.assertEqual((chk["scan_truncated"], chk["unverified_globs"]), (False, []))

            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual(audit["orphaned_globs"], ["ghost/**"])
            self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
            self.assertEqual((audit["scan_truncated"], audit["unverified_globs"]), (False, []))

            self.assertEqual((repo / ".git" / "index").read_bytes(), index)
            self.assertEqual(_git(repo, "status", "--porcelain", "-uall"), status)

    def test_live_globs_past_the_cap_leave_check_valid_and_audit_clean_of_orphans(self) -> None:
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, git=True, bulk=MAX_SCAN_FILES + 5, globs={"late": "zz/*.py", "app": "app.py"})
            chk = check_harness(str(repo))
            self.assertEqual(chk["dead_globs"], [], chk["errors"])
            self.assertFalse(any("matches no files" in e for e in chk["errors"]))
            self.assertFalse(chk["scan_truncated"])
            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual((audit["orphaned_globs"], audit["unverified_globs"]), ([], []))

    def test_unreadable_git_inventory_suppresses_instead_of_failing(self) -> None:
        with isolated_hermes_home() as home:
            repo = _harness_repo(home, git=True, bulk=MAX_SCAN_FILES + 5, globs={"late": "zz/**"})
            manifest = json.loads((repo / ".factonio" / "harness.json").read_text(encoding="utf-8"))
            with mock.patch.object(runtime, "list_repo_files", return_value=([], True)), mock.patch.object(
                    runtime, "verify_unmatched_globs_git", return_value=(set(), False)):
                verdict = runtime.find_dead_globs(repo, manifest)
            self.assertEqual(verdict["dead"], [])
            self.assertEqual((verdict["unverified"], verdict["scan_truncated"]), ([{"feature": "late", "glob": "zz/**"}], True))

    def test_git_verification_skips_ignored_deleted_and_skip_dir_paths(self) -> None:
        with isolated_hermes_home() as home:
            repo = home / "r"
            repo.mkdir()
            _git(repo, "init", "-q")
            for rel in ("keep/a.py", "gone/b.py", "node_modules/c/d.py", "ign/e.py"):
                _touch(repo, rel)
            (repo / ".gitignore").write_text("ign/\n", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "x")
            (repo / "gone" / "b.py").unlink()
            matched, ok = runtime.verify_unmatched_globs_git(
                repo, ["keep/**", "gone/**", "node_modules/**", "**/d.py", "ign/**", "keep/**"])
            self.assertEqual((matched, ok), ({"keep/**"}, True))
            self.assertEqual(runtime.verify_unmatched_globs_git(home, ["x"]), (set(), False))


class TestNonGitTruncation(unittest.TestCase):
    def test_truncated_walk_suppresses_unverifiable_globs_with_a_warning(self) -> None:
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, git=False, bulk=MAX_SCAN_FILES + 5, globs={"late": "zz/**", "app": "app.py"})
            chk = check_harness(str(repo))
            self.assertEqual(chk["dead_globs"], [])
            self.assertTrue(chk["scan_truncated"])
            self.assertEqual(chk["unverified_globs"], [{"feature": "late", "glob": "zz/**"}])
            self.assertFalse(any("zz/**" in e for e in chk["errors"]), chk["errors"])
            self.assertTrue(any("dead_globs / orphaned_globs" in w and "`zz/**`" in w for w in chk["warnings"]))
            self.assertTrue(chk["valid"], chk["errors"])

            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual(audit["orphaned_globs"], [])
            self.assertEqual(audit["unverified_globs"], [{"feature": "late", "glob": "zz/**"}])
            self.assertTrue(audit["scan_truncated"])
            self.assertTrue(any("orphaned_globs" in w and "`zz/**`" in w for w in audit["warnings"]))
            self.assertEqual((audit["drifted"], audit["severity"]), (False, "clean"), audit)

    def test_complete_inventory_keeps_dead_globs_fail_closed(self) -> None:
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, git=False, bulk=10, globs={"ghost": "ghost/**", "app": "app.py"})
            chk = check_harness(str(repo))
            self.assertFalse(chk["valid"])
            self.assertEqual(chk["dead_globs"], [{"feature": "ghost", "glob": "ghost/**"}])
            self.assertEqual((chk["scan_truncated"], chk["unverified_globs"]), (False, []))
            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual(audit["orphaned_globs"], ["ghost/**"])
            self.assertEqual((audit["drifted"], audit["severity"]), (True, "stale"))
            self.assertEqual((audit["scan_truncated"], audit["unverified_globs"]), (False, []))

    def test_missing_manifest_reports_untruncated_defaults(self) -> None:
        from factonio.harness import audit_harness, check_harness

        with isolated_hermes_home() as home:
            repo = _harness_repo(home, git=False, bulk=3, globs={"app": "app.py"})
            (repo / ".factonio" / "harness.json").unlink()
            chk = check_harness(str(repo))
            self.assertEqual((chk["dead_globs"], chk["scan_truncated"], chk["unverified_globs"]), ([], False, []))
            shutil.rmtree(repo / ".factonio")
            audit = audit_harness(str(repo), record_trail=False)
            self.assertEqual((audit["scan_truncated"], audit["unverified_globs"]), (False, []))


if __name__ == "__main__":
    unittest.main()
