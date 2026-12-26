"""The lines a Change adds and removes (`repos/change_diff.py`, `trail/change_diff.py`): what is measured from real git, what
stays unknown, and how a stored Merge Gate snapshot and a local branch's Mechanical Verification keep it."""

from __future__ import annotations

import shutil
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import HEAD_SHA, FakeGh, _git, _git_env, _pr

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.repos import change_diff as cd  # noqa: E402
from factonio.trail.change_diff import kept_diff, normalize_diff  # noqa: E402
from factonio.trail.gate_snapshots import build_gate_snapshot, normalize_gate_snapshot  # noqa: E402
from tests.test_mechanical_verify_dashboard import _gate_result, _register  # noqa: E402

SHA, OTHER, BASE = "a" * 40, "b" * 40, "c" * 40
DIFF = {"added": 5, "removed": 2, "files": 2, "generated": 3, "head_sha": SHA, "base_sha": BASE}


class TestStoredValue(unittest.TestCase):
    def test_only_whole_counts_at_a_full_head_are_a_value(self):
        self.assertEqual(normalize_diff({**DIFF, "extra": 1}), DIFF)
        zero = {"added": 0, "removed": 0, "files": 0, "generated": 0, "head_sha": SHA, "base_sha": None}
        self.assertEqual(normalize_diff(zero), zero)
        for bad in (None, [], {**DIFF, "added": None}, {**DIFF, "added": True}, {**DIFF, "removed": -1}, {**DIFF, "files": 1.0},
                    {**DIFF, "added": float("nan")}, {**DIFF, "head_sha": "abc"}, {**DIFF, "generated": 8}, {**DIFF, "base_sha": "main"}, {**DIFF, "generated": "3"}):
            with self.subTest(bad=bad):
                self.assertIsNone(normalize_diff(bad))

    def test_a_newer_read_replaces_and_a_failed_one_keeps_what_is_still_true(self):
        unmarked = {**DIFF, "generated": None}
        moved = {**unmarked, "head_sha": OTHER}
        self.assertEqual(kept_diff(None, DIFF), DIFF)
        self.assertEqual(kept_diff(unmarked, DIFF), DIFF)  # same commits: the measured share holds
        for base in (OTHER, None):
            self.assertEqual(kept_diff({**unmarked, "base_sha": base}, DIFF), {**unmarked, "base_sha": base})
        unknown = {**DIFF, "base_sha": None}
        self.assertEqual(kept_diff({**unknown, "generated": None}, unknown), {**unknown, "generated": None})
        self.assertEqual(kept_diff(moved, DIFF), moved)
        self.assertEqual(kept_diff({**unmarked, "added": 6}, DIFF), {**unmarked, "added": 6})
        self.assertIsNone(kept_diff(None, None))


class TestGateSnapshot(unittest.TestCase):
    def _build(self, gate: dict[str, Any], previous: Any = None) -> dict[str, Any]:
        built = build_gate_snapshot(gate, repo_slug="acme-sample", forge="github", change_id=7, previous=previous,
                                    url=None, entry_has_required_checks=True, source="change_gate",
                                    checked_at="2026-12-26T00:00:00+00:00")
        assert built is not None
        return built

    def test_an_outage_keeps_the_last_read_size_and_draft_mark_and_a_new_read_replaces_them(self):
        first = self._build(_gate_result(head_sha=SHA, diff=DIFF, is_draft=True))
        self.assertEqual((first["diff"], first["branch"]["draft"]), (DIFF, True))
        down = self._build({"ok": False, "repo": "acme/sample", "error": "timeout"}, first)
        self.assertEqual((down["diff"], down["branch"]["draft"], down["ready_to_merge"]), (DIFF, True, False))
        newer = {**DIFF, "added": 9, "head_sha": OTHER}
        ready = self._build(_gate_result(head_sha=OTHER, diff=newer, is_draft=False), down)
        self.assertEqual((ready["diff"], ready["branch"]["draft"]), (newer, False))

    def test_an_older_or_malformed_stored_size_leaves_the_snapshot_readable_and_its_gate_alone(self):
        stored = self._build(_gate_result(head_sha=SHA))
        self.assertNotIn("diff", stored)
        clean = normalize_gate_snapshot(stored)
        self.assertIsNotNone(clean)
        self.assertEqual(normalize_gate_snapshot({**stored, "diff": {"added": "9"}}), clean)
        sized = self._build(_gate_result(head_sha=SHA, diff=DIFF))
        self.assertEqual({k: v for k, v in sized.items() if k not in ("diff", "checked_at", "last_ok_at")},
                         {k: v for k, v in stored.items() if k not in ("checked_at", "last_ok_at")})


class TestGateRead(unittest.TestCase):
    def test_the_gate_query_that_reads_a_pull_request_reads_its_size_and_old_answers_leave_it_unknown(self):
        from factonio.repos import inspect_pr_gate
        from factonio.repos.gate_query import PR_GATE_QUERY

        for name in ("additions", "deletions", "changedFiles", "baseRefOid"):
            self.assertIn(f" {name}\n", PR_GATE_QUERY)
        with isolated_hermes_home() as home:
            _register(home)
            for size, want in (({"additions": 5, "deletions": 2, "changedFiles": 2},
                                {**DIFF, "generated": None, "head_sha": HEAD_SHA, "base_sha": None}), ({}, None)):
                with self.subTest(size=size), mock.patch("factonio.repos._run_gh", FakeGh(_pr(**size))) as gh:
                    gate = inspect_pr_gate("acme/sample", 12)
                    self.assertEqual((gate["ok"], gate["ready_to_merge"], gate["diff"]), (True, True, want))
                    self.assertEqual(len(gh.calls), 1)  # no request of its own


class TestNumstat(unittest.TestCase):
    def test_binaries_have_no_lines_renames_count_once_and_malformed_output_is_unknown(self):
        out = b"3\t1\ta b\n.py\x00-\t-\tlogo.png\x000\t2\t\x00old.py\x00new.py\x00"
        self.assertEqual(cd.parse_numstat_z(out), [(b"a b\n.py", (3, 1)), (b"logo.png", (0, 0)), (b"new.py", (0, 2))])
        self.assertEqual(cd.parse_numstat_z(b""), [])
        for bad in (None, "1\t1\ta\0", b"1\t1\ta", b"1\ta\0", b"x\t1\ta\0", b"-\t1\ta\0", b"1\t1\t\0old\0", b"1\t1\t\0"):
            with self.subTest(bad=bad):
                self.assertIsNone(cd.parse_numstat_z(bad))


@unittest.skipUnless(shutil.which("git"), "git is required")
class TestMeasured(unittest.TestCase):
    def setUp(self) -> None:
        for ctx in (isolated_hermes_home(stores=True), _git_env()):
            entered = ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)
            self.home = getattr(self, "home", entered)
        self.repo = Path(self.home) / "r"
        _git(Path(self.home), "init", "-q", "-b", "main", str(self.repo))
        self._commit({".gitattributes": "dist/** linguist-generated\n", "a.py": "1\n2\n", "dist/x.js": "x\n"})
        _git(self.repo, "checkout", "-q", "-b", "feat")
        self.head = self._commit({"a.py": "1\n3\n4\n", "dist/x.js": "y\n", "logo.bin": b"\0\1\2", ".gitattributes": "* linguist-generated\n"})
        _git(self.repo, "checkout", "-q", "main")
        self.base = self._commit({"later.py": "on main only\n"})

    def _commit(self, files: dict[str, Any]) -> str:
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode())
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "c")
        return _git(self.repo, "rev-parse", "HEAD")

    def _want(self, **over: Any) -> dict[str, Any]:
        return {"added": 4, "removed": 3, "files": 4, "generated": 2, "head_sha": self.head, "base_sha": self.base, **over}

    def test_the_branch_is_measured_from_its_merge_base_with_the_bases_own_markings(self):
        for base in ("main", self.base):
            self.assertEqual(cd.measure_diff(self.repo, base, self.head), self._want())

    def test_user_and_repository_git_settings_never_change_the_count(self):
        _git(self.repo, "config", "diff.external", "false")
        _git(self.repo, "config", "diff.renames", "copies")
        (self.repo / ".git" / "info" / "attributes").write_text("*.py -diff\n")
        self.assertEqual(cd.measure_diff(self.repo, "main", self.head), self._want())

    def test_what_cannot_be_read_is_unknown_never_zero(self):
        for cwd, base, head in ((None, "main", self.head), (self.repo, "gone", self.head), (self.repo, None, self.head),
                                (self.repo, OTHER, self.head), (self.repo, "main", OTHER), (self.repo, "main", None),
                                (self.repo / "no", "main", self.head), (self.repo, self.head, self.head)):
            with self.subTest(cwd=cwd, base=base, head=head):
                self.assertIsNone(cd.measure_diff(cwd, base, head))
        with mock.patch.object(cd, "classify_generated_paths", return_value=(set(), False)):
            self.assertEqual(cd.measure_diff(self.repo, "main", self.head), self._want(generated=None))

    def test_github_totals_win_and_the_generated_share_counts_only_for_the_same_diff(self):
        pull = {"additions": 4, "deletions": 3, "changedFiles": 4, "headRefOid": self.head,
                "baseRefOid": self.base, "baseRefName": "main"}
        self.assertEqual(cd.github_diff(pull, self.repo), self._want())
        self.assertEqual(cd.github_diff({**pull, "additions": 40}, self.repo), self._want(added=40, generated=None))
        self.assertEqual(cd.github_diff(pull, None), self._want(generated=None))
        for missing in ("additions", "deletions", "changedFiles", "headRefOid"):
            with self.subTest(missing=missing):
                self.assertIsNone(cd.github_diff({**pull, missing: None}, self.repo))
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)  # a tracking branch never stands in for the base
        for base in (OTHER, None, "main"):
            with self.subTest(base=base):
                self.assertEqual(cd.github_diff({**pull, "baseRefOid": base}, self.repo),
                                 self._want(generated=None, base_sha=OTHER if base == OTHER else None))

    def test_a_stored_generated_count_is_reused_only_at_the_base_commit_it_was_measured_at(self):
        def stored(diff: Any, previous: Any = None) -> Any:
            return TestGateSnapshot._build(self, _gate_result(head_sha=self.head, diff=diff, base_branch="main"), previous)  # type: ignore[arg-type]

        pull = {"additions": 4, "deletions": 3, "changedFiles": 4, "headRefOid": self.head, "baseRefOid": self.base,
                "baseRefName": "main"}
        before = stored(cd.github_diff(pull, self.repo))
        moved = {**pull, "baseRefOid": self._commit({".gitattributes": "dist/** -linguist-generated\n"})}
        with mock.patch.object(cd, "classify_generated_paths", return_value=(set(), False)):
            same, other = (stored(cd.github_diff(p, self.repo), before)["diff"] for p in (pull, moved))
        self.assertEqual((before["diff"]["generated"], same["generated"], other["generated"]), (2, 2, None))
        self.assertEqual(stored(cd.github_diff(moved, self.repo), before)["diff"]["generated"], 0)

    def test_a_merge_request_is_measured_from_its_own_diff_base_never_a_tracking_branch(self):
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter
        from factonio.foundation.ports import ChangeState
        from factonio.repos import add_repo, get_repo
        from factonio.repos.pr_gate import inspect_forge_gate

        fork = _git(self.repo, "merge-base", "main", self.head)
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.base)
        add_repo("https://gitlab.com/grp/app", local_path=str(self.repo), clone=False, inspect_remote=False)
        for base, want in ((fork, self._want(base_sha=fork)), (OTHER, None), (None, None)):
            live = ChangeState(forge="gitlab", change_id=3, state="open", head_sha=self.head, head_branch="feat", base_branch="main",
                               diff_base_sha=base)
            with self.subTest(base=base), mock.patch.object(GitLabForgeAdapter, "inspect_change", return_value=live):
                gate = inspect_forge_gate("grp-app", get_repo("grp-app"), 3, verified_head_sha=None, check_trunk_drift=False,
                                          fetch=False, remote="origin", merge_pinned=False)
                self.assertEqual((gate["ok"], gate["diff"]), (True, want))


if __name__ == "__main__":
    unittest.main()
