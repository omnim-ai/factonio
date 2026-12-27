"""Forge Adapter conformance suite: the shared `tests/contracts/forge_contract.py` contract run against the built-in
`github`, `gitlab` and `local` adapters, plus each adapter's forge translation (scripted ``gh`` / ``glab`` runners,
real ``git`` repositories for ``local``)."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._repo_fixtures import _check, _commit, _git, _git_env, _status
from tests.contracts.forge_contract import ForgeContract

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation import git_cli  # noqa: E402
from factonio.adapters.forges import GitHubForgeAdapter, GitLabForgeAdapter, LocalForgeAdapter  # noqa: E402
from factonio.adapters.forges.gitlab import had_previous_passing_pipeline  # noqa: E402
from factonio.foundation.ports import (  # noqa: E402
    ChangeBase, ChangeCreatedError, ChangeSummary, CloseChangeReq, CreateChangeReq, ForgeError, LandReq,
)

SHA = "ab" * 20
SHA2 = "cd" * 20
# Repository-location variables a Git hook may export; fixture git commands must never follow them.
GIT_LOCATION_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                     "GIT_ALTERNATE_OBJECT_DIRECTORIES")


def setUpModule() -> None:
    unittest.enterModuleContext(isolated_hermes_home())


@contextlib.contextmanager
def _clean_git_env() -> Iterator[None]:
    """`_git_env` with inherited repository-location variables removed (restored on exit)."""
    with _git_env(), mock.patch.dict(os.environ):
        for key in GIT_LOCATION_VARS:
            os.environ.pop(key, None)
        yield


class Script:
    """A scripted ``gh`` / ``glab`` runner: each call must start with the next step's argv prefix."""

    def __init__(self, *steps: tuple[list[str], Any]) -> None:
        self.steps = list(steps)
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        self.calls.append((argv, kwargs))
        if not self.steps:
            raise AssertionError(f"unexpected call {argv!r}")
        prefix, out = self.steps.pop(0)
        if argv[:len(prefix)] != prefix:
            raise AssertionError(f"expected {prefix!r}, got {argv!r}")
        if isinstance(out, BaseException):
            raise out
        rc, text = (out if isinstance(out, tuple) else (0, out))
        stdout = text if isinstance(text, str) else json.dumps(text)
        return subprocess.CompletedProcess(argv, rc, stdout if rc == 0 else "", "" if rc == 0 else stdout)

    def run(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            with git_cli.use_runner(self):
                result = fn(*args, **kwargs)
        except ForgeError as exc:
            self._exhausted(exc)
            raise
        self._exhausted()
        return result

    def _exhausted(self, cause: Optional[BaseException] = None) -> None:
        if self.steps:
            raise AssertionError(f"unused steps {self.steps!r}") from cause


class TestGitHubContract(ForgeContract, unittest.TestCase):
    spec = "acme/svc"
    change_id = 7
    bad_change_ids = (0, -1, True, 1.5, "abc", "07", None)

    def make_adapter(self) -> Any:
        return GitHubForgeAdapter()


class TestGitLabContract(ForgeContract, unittest.TestCase):
    spec = "https://gitlab.internal:8443/grp/sub/svc.git"
    change_id = 7
    bad_change_ids = (0, -1, False, 2.0, "x1", None)

    def make_adapter(self) -> Any:
        return GitLabForgeAdapter()


class TestLocalContract(ForgeContract, unittest.TestCase):
    spec = "local/svc"
    change_id = "feat/x"
    bad_change_ids = ("", "-x", "+x", "a..b", "a:b", "a b", "HEAD", "@", "my-holdout", 5, None)

    def make_adapter(self) -> Any:
        return LocalForgeAdapter()


PR_VIEW = ["gh", "pr", "view"]
GRAPHQL = ["gh", "api", "graphql"]


def _thread(tid: str, *, resolved: bool = False, login: str = "rev", typename: str = "User") -> dict[str, Any]:
    return {"id": tid, "isResolved": resolved, "path": "a.py",
            "comments": {"nodes": [{"databaseId": 11, "body": "fix", "author": {"login": login, "__typename": typename}}]}}


def _threads(nodes: list[dict[str, Any]], cursor: Optional[str] = None) -> dict[str, Any]:
    info = {"hasNextPage": cursor is not None, "endCursor": cursor}
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {"pageInfo": info, "nodes": nodes}}}}}


class TestGitHubAdapter(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = GitHubForgeAdapter()
        self.repo = self.gh.parse_spec("acme/svc")
        self.ghes = self.gh.parse_spec("https://ghe.corp.io:8443/acme/svc.git")

    def test_parse_spec_hosts_and_urls(self) -> None:
        self.assertEqual((self.repo.path, self.repo.slug, self.repo.host), ("acme/svc", "acme-svc", None))
        self.assertEqual(self.ghes.host, "ghe.corp.io:8443")
        self.assertEqual(self.gh.parse_spec("acme/svc", host="github.com").host, None)
        self.assertEqual(self.gh.change_url(self.ghes, 3), "https://ghe.corp.io:8443/acme/svc/pull/3")
        self.assertEqual(self.gh.issue_url(self.repo, 4), "https://github.com/acme/svc/issues/4")
        for bad in ("a/b/c", "local/x", "LOCAL/x"):
            with self.subTest(spec=bad), self.assertRaises(ValueError):
                self.gh.parse_spec(bad)
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.gh.parse_spec("https://ghe.corp.io/a/b", host="other.corp.io")

    def test_parse_origin_url_skips_other_forges(self) -> None:
        self.assertEqual(self.gh.parse_origin_url("git@github.com:acme/svc.git"), self.repo)
        self.assertEqual(self.gh.parse_origin_url(" https://ghe.corp.io:8443/acme/svc "), self.ghes)
        for url in ("https://gitlab.com/acme/svc", "https://h.io/a/b/c", "/srv/acme/svc.git"):
            self.assertIsNone(self.gh.parse_origin_url(url))

    def test_inspect_change_normalizes_checks_threads_and_pages(self) -> None:
        view = {"number": 7, "state": "OPEN", "isDraft": True, "headRefOid": SHA.upper(), "headRefName": "feat",
                "baseRefName": "main", "mergeable": "CONFLICTING", "reviewDecision": "APPROVED", "url": "",
                "statusCheckRollup": [_check("unit"), _check("lint", "FAILURE"), _check("e2e", None, "IN_PROGRESS"),
                                      _check("opt", "SKIPPED"), _status("ci/x", "PENDING"), _status("ci/y", "ERROR"),
                                      "junk"]}
        script = Script((PR_VIEW, view), (GRAPHQL, _threads([_thread("t1"), _thread("t2", resolved=True)], "c1")),
                        (GRAPHQL, _threads([_thread("t3", login="ci[bot]")])))
        state = script.run(self.gh.inspect_change, self.ghes, "7")
        self.assertEqual((state.change_id, state.state, state.head_sha, state.draft, state.mergeable, state.approved),
                         (7, "open", SHA, True, False, True))
        self.assertEqual([(c.name, c.status) for c in state.checks],
                         [("unit", "pass"), ("lint", "fail"), ("e2e", "pending"), ("opt", "skipped"),
                          ("ci/x", "pending"), ("ci/y", "fail")])
        self.assertEqual([(t.thread_id, t.is_review_bot, t.comment_id) for t in state.review_threads],
                         [("t1", False, 11), ("t3", True, 11)])
        self.assertEqual(state.url, "https://ghe.corp.io:8443/acme/svc/pull/7")
        self.assertIn("cursor=c1", script.calls[2][0])
        self.assertNotIn("-f", script.calls[1][0][-2:])
        self.assertIn("ghe.corp.io:8443/acme/svc", script.calls[0][0])
        self.assertTrue(all(kw["env"]["GH_HOST"] == "ghe.corp.io:8443" for _, kw in script.calls))

    def test_inspect_change_base_reads_the_live_base_branch_tip(self) -> None:
        def pull(**over: Any) -> dict[str, Any]:
            node = {"headRefOid": SHA.upper(), "baseRefName": "main", "baseRef": {"target": {"oid": SHA2}}, **over}
            return {"data": {"repository": {"pullRequest": node}}}

        script = Script((GRAPHQL, pull()))
        self.assertEqual(script.run(self.gh.inspect_change_base, self.ghes, 7), ChangeBase("main", SHA2, SHA))
        argv, kwargs = script.calls[0]
        self.assertIn("baseRef{target{oid}}", " ".join(argv))
        self.assertNotIn("baseRefOid", " ".join(argv))
        self.assertEqual(kwargs["env"]["GH_HOST"], "ghe.corp.io:8443")
        for bad in (pull(baseRef=None), pull(baseRef={"target": {"oid": SHA2[:12]}}), pull(headRefOid=None),
                    {"data": {"repository": None}}, {**pull(), "errors": [{"message": "x"}]}, "not json", (1, "offline")):
            with self.subTest(bad=bad), self.assertRaises(ForgeError):
                Script((GRAPHQL, bad)).run(self.gh.inspect_change_base, self.repo, 7)

    def test_inspect_merge_is_one_command_that_keeps_to_the_limit_it_is_given(self) -> None:
        view = {"number": 7, "state": "OPEN", "headRefOid": SHA, "headRefName": "feat", "baseRefName": "main"}
        for adapter, repo, step, own in ((self.gh, self.repo, (PR_VIEW, view), 30),
                                         (GitLabForgeAdapter(), GitLabForgeAdapter().parse_spec("grp/svc"),
                                          (GLAB_API, _mr(target_branch="main")), 60)):
            for given, limit in (({}, own), ({"timeout": 2.5}, 2.5)):
                with self.subTest(adapter.id, **given):
                    script = Script(step)
                    live = script.run(adapter.inspect_merge, repo, 7, **given)
                    self.assertEqual((live.state, live.head_sha, live.base_branch), ("open", SHA, "main"))
                    self.assertEqual([kw["timeout"] for _, kw in script.calls], [limit])

    def test_inspect_change_fails_closed_on_bad_payloads(self) -> None:
        ok = {"state": "OPEN", "headRefOid": SHA}
        cases = [
            Script((PR_VIEW, {"state": "DRAFT", "headRefOid": SHA})),
            Script((PR_VIEW, {"state": "OPEN", "headRefOid": "abc"})),
            Script((PR_VIEW, (1, "HTTP 404"))),
            Script((PR_VIEW, "not json")),
            Script((PR_VIEW, ok), (GRAPHQL, {"errors": [{"message": "boom"}]})),
            Script((PR_VIEW, ok), (GRAPHQL, {"data": {"repository": {"pullRequest": None}}})),
        ]
        for script in cases:
            with self.subTest(steps=script.steps), self.assertRaises(ForgeError):
                script.run(self.gh.inspect_change, self.repo, 7)
        endless = Script((PR_VIEW, ok), *[(GRAPHQL, _threads([], "c"))] * 50)
        with self.assertRaisesRegex(ForgeError, "exceed 50 pages"):
            endless.run(self.gh.inspect_change, self.repo, 7)

    def test_create_change_reads_back_the_exact_head(self) -> None:
        req = CreateChangeReq(self.repo, "feat", "main", SHA, "Title", "Body", draft=True)
        row = {"number": 9, "headRefName": "feat", "baseRefName": "main", "headRefOid": SHA, "title": "Title",
               "url": "https://github.com/acme/svc/pull/9", "isDraft": True, "headRepository": {"nameWithOwner": "acme/svc"}}
        created = (["gh", "pr", "create"], "https://github.com/acme/svc/pull/9\n")
        script = Script(created, (PR_VIEW + ["9"], row))
        summary = script.run(self.gh.create_change, req)
        self.assertEqual((summary.change_id, summary.head_sha, summary.draft), (9, SHA, True))
        self.assertEqual(script.calls[0][0][-1], "--draft")
        with self.assertRaisesRegex(ForgeError, "readback mismatch"):
            Script(created, (PR_VIEW + ["9"], {**row, "headRefOid": SHA2})).run(self.gh.create_change, req)
        numeric = CreateChangeReq(self.repo, "123", "main", SHA, "Title")
        self.assertEqual(Script(created, (PR_VIEW + ["9"], {**row, "headRefName": "123"})).run(
            self.gh.create_change, numeric).head_branch, "123")
        for out in ("", "https://github.com/acme/svc/pull/0", "https://github.com/acme/svc/issues/9"):
            with self.subTest(out=out), self.assertRaisesRegex(ForgeError, "printed no pull request URL"):
                Script((["gh", "pr", "create"], out)).run(self.gh.create_change, req)
        with self.assertRaises(ValueError):
            self.gh.create_change(CreateChangeReq(self.repo, "feat", "main", SHA, "  "))

    def test_land_change_pins_the_head_and_reads_back(self) -> None:
        req = LandReq(self.repo, 7, SHA, "squash", delete_branch=True, commit_title="T")
        script = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "merge", "7"], ""),
                        (PR_VIEW, {"state": "MERGED", "headRefOid": SHA, "mergeCommit": {"oid": SHA2.upper()}}))
        res = script.run(self.gh.land_change, req)
        self.assertEqual((res.ok, res.merged, res.landed_sha, res.error), (True, True, SHA2, None))
        self.assertEqual(script.calls[2][0][-1], "state,mergeCommit,headRefOid")
        other = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "merge"], (1, "head moved")),
                       (PR_VIEW, {"state": "MERGED", "headRefOid": SHA2, "mergeCommit": {"oid": SHA2}}))
        res = other.run(self.gh.land_change, req)
        self.assertEqual((res.ok, res.merged, res.landed_sha), (False, False, None))
        self.assertEqual(res.error, f"#7 was merged at {SHA2}, not the requested {SHA}")
        self.assertEqual(script.calls[1][0][4:], ["--repo", "acme/svc", "--squash", "--match-head-commit", SHA,
                                                    "--delete-branch", "--subject", "T"])

    def test_a_merge_that_landed_before_the_command_failed_reports_merged(self) -> None:
        req = LandReq(self.repo, 7, SHA, "merge", delete_branch=True)
        merged = (PR_VIEW, {"state": "MERGED", "headRefOid": SHA, "mergeCommit": {"oid": SHA2}})
        script = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "merge"], (1, "branch delete")),
                        merged)
        res = script.run(self.gh.land_change, req)
        self.assertEqual((res.ok, res.merged, res.landed_sha), (True, True, SHA2))
        self.assertEqual(res.error, "merged, but gh pr merge failed: branch delete")
        timeout = subprocess.TimeoutExpired(["gh", "pr", "merge"], 120)
        res = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "merge"], timeout),
                     merged).run(self.gh.land_change, req)
        self.assertEqual((res.ok, res.merged, res.landed_sha), (True, True, SHA2))
        self.assertEqual(res.error, "merged, but gh pr merge failed: Command '['gh', 'pr', 'merge']' timed out after 120 seconds")
        res = Script((PR_VIEW, FileNotFoundError("gh not found"))).run(self.gh.land_change, req)
        self.assertEqual((res.ok, res.error), (False, "gh pr view failed: gh not found"))
        self.assertEqual(self.gh.land_change(LandReq(self.repo, 7, SHA, "fast-forward")).error,
                         "method must be one of squash, merge, rebase; got 'fast-forward'")

    def test_an_unreadable_merge_state_is_reported_unverified(self) -> None:
        req = LandReq(self.repo, 7, SHA, "merge")
        for merge_out, prefix in (("", ""), ((1, "down"), "gh pr merge failed: down; ")):
            with self.subTest(prefix=prefix):
                res = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "merge"], merge_out),
                             (PR_VIEW, (1, "503"))).run(self.gh.land_change, req)
                self.assertEqual((res.ok, res.merged, res.unconfirmed), (False, False, True))
                self.assertTrue(res.error.startswith(
                    f"{prefix}merge state unverified, check #7 before retrying: gh pr view failed"), res.error)

    def test_land_change_refusals(self) -> None:
        req = LandReq(self.repo, 7, SHA, "merge")
        cases = {
            "not open": Script((PR_VIEW, {"state": "CLOSED", "headRefOid": SHA})),
            "HEAD drift": Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA2})),
            "gh pr merge failed: nope": Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}),
                                               (["gh", "pr", "merge"], (1, "nope")), (PR_VIEW, {"state": "OPEN"})),
            "gh pr merge failed: down": Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}),
                                               (["gh", "pr", "merge"], (1, "down")), (PR_VIEW, (1, "503"))),
            "is not merged": Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "merge"], ""),
                                    (PR_VIEW, {"state": "OPEN"})),
            "gh pr view failed": Script((PR_VIEW, (1, "boom"))),
        }
        for needle, script in cases.items():
            with self.subTest(needle=needle):
                res = script.run(self.gh.land_change, req)
                self.assertFalse(res.ok or res.merged)
                self.assertIn(needle, res.error)

    def test_close_change_paths(self) -> None:
        req = CloseChangeReq(self.repo, 7, "superseded", comment="bye", delete_branch=True, expected_head_sha=SHA)
        done = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "close", "7"], ""),
                      (PR_VIEW, {"state": "CLOSED"}))
        res = done.run(self.gh.close_change, req)
        self.assertEqual((res.ok, res.closed, res.head_sha), (True, True, SHA))
        self.assertEqual(done.calls[1][0][-3:], ["--comment", "bye", "--delete-branch"])
        already = Script((PR_VIEW, {"state": "CLOSED", "headRefOid": SHA})).run(self.gh.close_change, req)
        self.assertEqual((already.ok, already.closed, already.already_closed), (True, False, True))
        merged = Script((PR_VIEW, {"state": "MERGED", "headRefOid": SHA})).run(self.gh.close_change, req)
        self.assertEqual((merged.ok, merged.already_closed), (False, False))
        drift = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA2})).run(self.gh.close_change, req)
        self.assertIn("HEAD drift", drift.error)
        stuck = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "close"], ""),
                       (PR_VIEW, {"state": "OPEN"})).run(self.gh.close_change, req)
        self.assertEqual((stuck.ok, stuck.closed, stuck.error), (False, False, "gh pr close readback: #7 is not closed"))
        partial = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "close"], (1, "no branch")),
                         (PR_VIEW, {"state": "CLOSED"})).run(self.gh.close_change, req)
        self.assertEqual((partial.ok, partial.closed, partial.error), (True, True, "closed, but gh pr close failed: no branch"))
        failed = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "close"], (1, "403")),
                        (PR_VIEW, {"state": "OPEN"})).run(self.gh.close_change, req)
        self.assertEqual((failed.ok, failed.closed, failed.error), (False, False, "gh pr close failed: 403"))
        for close_out, prefix in (("", ""), ((1, "403"), "gh pr close failed: 403; ")):
            unknown = Script((PR_VIEW, {"state": "OPEN", "headRefOid": SHA}), (["gh", "pr", "close"], close_out),
                             (PR_VIEW, (1, "503"))).run(self.gh.close_change, req)
            self.assertEqual((unknown.ok, unknown.closed, unknown.head_sha), (False, False, SHA))
            self.assertTrue(unknown.error.startswith(f"{prefix}close state unverified, check #7: gh pr view failed"),
                            unknown.error)

    def test_repo_lists_retarget_and_snippets(self) -> None:
        meta = Script((["gh", "repo", "view"], {"defaultBranchRef": {"name": "trunk"}, "visibility": "PRIVATE"}),
                      (["gh", "api", "--paginate", "--slurp", "repos/acme/svc/rules/branches/trunk"],
                       [[{"type": "pull_request"}], [{"type": "required_status_checks"}]])
                      ).run(self.gh.inspect_repo, self.repo)
        self.assertEqual((meta.default_branch, meta.visibility, meta.has_required_checks), ("trunk", "private", True))
        for pages, expected in (([[{"type": "pull_request"}], []], False), ([{"type": "required_status_checks"}], None)):
            with self.subTest(pages=pages):
                got = Script((["gh", "repo", "view"], {"defaultBranchRef": {"name": "main"}}), (["gh", "api"], pages)
                             ).run(self.gh.inspect_repo, self.repo)
                self.assertIs(got.has_required_checks, expected)
        unknown = Script((["gh", "repo", "view"], {"defaultBranchRef": {"name": "main"}}), (["gh", "api"], (1, "403"))
                         ).run(self.gh.inspect_repo, self.repo)
        self.assertIsNone(unknown.has_required_checks)
        with self.assertRaises(ForgeError):
            Script((["gh", "repo", "view"], {"defaultBranchRef": None})).run(self.gh.inspect_repo, self.repo)
        rows = [{"number": 1, "headRefName": "a", "baseRefName": "main", "headRefOid": SHA},
                {"number": 2, "headRefName": "b", "baseRefName": "a", "headRefOid": SHA2}]
        script = Script((["gh", "pr", "list"], rows))
        listed = script.run(self.gh.list_open_changes, self.repo, base_branch="a")
        self.assertEqual([c.change_id for c in listed], [2])
        argv = script.calls[0][0]
        self.assertEqual((argv[argv.index("--limit") + 1], argv[-2:]), ("1001", ["--base", "a"]))
        with self.assertRaisesRegex(ForgeError, "without its base branch"):
            Script((["gh", "pr", "list"], [{**rows[1], "baseRefName": None}])).run(
                self.gh.list_open_changes, self.repo, base_branch="a")
        for pull, exists in (({"headRef": None}, False), ({"headRef": {"name": "a"}}, True), ({}, None)):
            script = Script((["gh", "api", "graphql"], {"data": {"repository": {"pullRequest": pull}}}))
            self.assertIs(script.run(self.gh.source_branch_exists, self.repo, 7), exists)
        plain = {"branchProtectionRule": None, "refUpdateRule": None, "rules": {"totalCount": 0}}
        for ref, protected in (
            (plain, False), ({**plain, "branchProtectionRule": {"id": "x"}}, True),
            ({**plain, "refUpdateRule": {"pattern": "release"}}, True), ({**plain, "rules": {"totalCount": 1}}, True),
            ({**plain, "rules": None}, None), ({**plain, "rules": {"totalCount": True}}, None),
            ({"rules": {"totalCount": 0}}, None), (None, None), ("release", None),
        ):
            with self.subTest(ref=ref):
                script = Script((["gh", "api", "graphql"], {"data": {"repository": {"pullRequest": {"headRef": ref}}}}))
                self.assertIs(script.run(self.gh.source_branch_protected, self.repo, 7), protected)
        for pull in ({}, None):
            script = Script((["gh", "api", "graphql"], {"data": {"repository": {"pullRequest": pull}}}))
            self.assertIsNone(script.run(self.gh.source_branch_protected, self.repo, 7))
        with self.assertRaises(ForgeError):
            Script((["gh", "api", "graphql"], {"errors": [{"type": "FORBIDDEN"}], "data": {"repository": {
                "pullRequest": {"headRef": plain}}}})).run(self.gh.source_branch_protected, self.repo, 7)
        with self.assertRaisesRegex(ForgeError, "more than 1000 open pull requests"):
            Script((["gh", "pr", "list"], rows * 501)).run(self.gh.list_open_changes, self.repo)
        every = [{**rows[0], "state": "MERGED", "isCrossRepository": False},
                 {**rows[1], "state": "CLOSED", "isCrossRepository": "no"}, {**rows[1], "number": 3, "state": "X"}]
        script = Script((["gh", "pr", "list"], every))
        listed = script.run(self.gh.list_changes, self.repo)
        self.assertEqual([(c.change_id, c.state, c.is_cross_repository, c.head_sha) for c in listed],
                         [(1, "merged", False, SHA), (2, "closed", None, SHA2), (3, "open", None, SHA2)])
        argv = script.calls[0][0]
        self.assertEqual((argv[argv.index("--state") + 1], argv[argv.index("--json") + 1].split(",")[-2:]),
                         ("all", ["state", "isCrossRepository"]))
        with self.assertRaisesRegex(ForgeError, "more than 1000 pull requests"):
            Script((["gh", "pr", "list"], every * 334)).run(self.gh.list_changes, self.repo)
        self.assertNotIn("--head", argv)
        script = Script((["gh", "pr", "list"], every))
        script.run(self.gh.list_changes, self.repo, head_branch="feat/x")
        argv = script.calls[0][0]
        self.assertEqual((argv[argv.index("--head") + 1], argv[argv.index("--state") + 1]), ("feat/x", "all"))
        with self.assertRaises(ValueError):
            Script().run(self.gh.list_changes, self.repo, head_branch="--web")
        issues = Script((["gh", "issue", "list"], [{"number": 5, "title": "t", "labels": [{"name": "bug"}, 3]}])
                        ).run(self.gh.list_open_issues, self.repo, limit=10)
        self.assertEqual((issues[0].number, issues[0].labels), (5, ("bug",)))
        Script((["gh", "pr", "edit", "7"], ""), (PR_VIEW, {"baseRefName": "main"})).run(
            self.gh.retarget_change, self.repo, 7, "main")
        with self.assertRaisesRegex(ForgeError, "does not target"):
            Script((["gh", "pr", "edit"], ""), (PR_VIEW, {"baseRefName": "x"})).run(
                self.gh.retarget_change, self.repo, 7, "main")
        clone = Script((["gh", "repo", "clone", "ghe.corp.io:8443/acme/svc", "/tmp/x"], ""))
        clone.run(self.gh.clone_repo, self.ghes, Path("/tmp/x"))
        snippets = self.gh.card_snippets(self.ghes, change_id=7, branch="feat", base_branch="main")
        self.assertEqual(snippets.checkout, "GH_HOST=ghe.corp.io:8443 gh pr checkout 7 --repo ghe.corp.io:8443/acme/svc")
        self.assertTrue(snippets.create_change.endswith("--base main --head feat --fill"))
        self.assertEqual(self.gh.card_snippets(self.repo, change_id=7).checkout,
                         "GH_HOST=github.com gh pr checkout 7 --repo acme/svc")
        self.assertIsNone(self.gh.parse_origin_url("https://gitlab.com:443/acme/svc"))
        self.assertEqual(self.gh.fetch_change_refspec(self.repo, 7), "+refs/pull/7/head:refs/factonio/change/7/head")


GLAB_API = ["glab", "api", "--method", "GET"]
MR = "projects/grp%2Fsub%2Fsvc/merge_requests/7"
PIPELINES = (GLAB_API + [MR + "/pipelines?per_page=100&page=1"], [])


def _mr(state: str = "opened", sha: str = SHA, **extra: Any) -> dict[str, Any]:
    return {"iid": 7, "state": state, "sha": sha, "source_branch": "feat", "target_branch": "main",
            "source_project_id": 10, "target_project_id": 10, "web_url": "https://gitlab.internal:8443/grp/sub/svc/-/merge_requests/7", **extra}


class TestGitLabAdapter(unittest.TestCase):
    def setUp(self) -> None:
        self.gl = GitLabForgeAdapter()
        self.repo = self.gl.parse_spec("https://gitlab.internal:8443/grp/sub/svc.git")

    def test_parse_spec_nested_paths_hosts_and_urls(self) -> None:
        self.assertEqual((self.repo.path, self.repo.slug, self.repo.host),
                         ("grp/sub/svc", "grp-sub-svc", "gitlab.internal:8443"))
        saas = self.gl.parse_spec("git@gitlab.com:a/b/c/d.git")
        self.assertEqual((saas.path, saas.host), ("a/b/c/d", None))
        self.assertEqual(self.gl.change_url(saas, 3), "https://gitlab.com/a/b/c/d/-/merge_requests/3")
        self.assertEqual(self.gl.issue_url(self.repo, 2), "https://gitlab.internal:8443/grp/sub/svc/-/issues/2")
        self.assertEqual(self.gl.parse_origin_url("ssh://git@gitlab.internal:8443/grp/sub/svc.git"), self.repo)
        self.assertIsNone(self.gl.parse_origin_url("https://github.com/a/b"))
        self.assertIsNone(self.gl.parse_origin_url("https://h.io/x"))
        with self.assertRaises(ValueError):
            self.gl.parse_spec("local/x/y")

    def test_inspect_change_reads_mr_pipeline_discussions_and_approvals(self) -> None:
        mr = _mr(draft=True, detailed_merge_status="conflict", head_pipeline={"id": 9, "sha": SHA})
        jobs = [{"name": "unit", "status": "success", "duration": 61.25}, {"name": "lint", "status": "failed",
                                                                             "duration": float("nan")},
                {"name": "flaky", "status": "failed", "allow_failure": True, "duration": -1},
                {"name": "e2e", "status": "running", "duration": None, "allow_failure": "true"},
                {"name": "deploy", "status": "manual"}, {"name": "opt-deploy", "status": "manual", "allow_failure": True},
                {"name": "gate", "status": "manual", "allow_failure": False}]
        discussions = [{"id": "d1", "notes": [{"id": 3, "resolvable": True, "resolved": False, "body": "fix",
                                               "author": {"username": "rev"}, "position": {"new_path": "a.py"}}]},
                       {"id": "d2", "notes": [{"id": 4, "resolvable": True, "resolved": True}]},
                       {"id": "d3", "notes": [{"id": 5, "resolvable": False}, "junk"]}]
        script = Script((GLAB_API + [MR], mr), (GLAB_API + [MR + "/approvals"], {"approved": False}),
                        (GLAB_API + ["projects/grp%2Fsub%2Fsvc/pipelines/9/jobs?per_page=100&page=1"], jobs),
                        (GLAB_API + [MR + "/discussions?per_page=100&page=1"], discussions), PIPELINES)
        state = script.run(self.gl.inspect_change, self.repo, 7)
        self.assertEqual((state.state, state.draft, state.mergeable, state.approved, state.head_branch,
                          state.is_cross_repository), ("open", True, False, False, "feat", False))
        self.assertEqual([(c.name, c.status) for c in state.checks],
                         [("unit", "pass"), ("lint", "fail"), ("flaky", "skipped"), ("e2e", "pending"),
                          ("deploy", "pending"), ("opt-deploy", "skipped"), ("gate", "pending")])
        self.assertEqual([(c.optional, c.duration_s) for c in state.checks],
                         [(False, 61.25), (False, None), (True, None), (False, None), (False, None), (True, None),
                          (False, None)])
        self.assertEqual([(t.thread_id, t.path, t.comment_id) for t in state.review_threads], [("d1", "a.py", 3)])
        self.assertTrue(all(kw["env"]["GITLAB_HOST"] == "gitlab.internal:8443" for _, kw in script.calls))

    def test_inspect_change_base_reads_the_target_tip_and_the_stored_diff_base(self) -> None:
        refs = {"head_sha": SHA, "base_sha": "ef" * 20}
        branch = GLAB_API + ["projects/grp%2Fsub%2Fsvc/repository/branches/rel%2F1"]
        mr = _mr(target_branch="rel/1", diff_refs=refs)
        script = Script((GLAB_API + [MR], mr), (branch, {"commit": {"id": SHA2}}))
        self.assertEqual(script.run(self.gl.inspect_change_base, self.repo, 7),
                         ChangeBase("rel/1", SHA2, SHA, "ef" * 20))
        for steps in (((GLAB_API + [MR], (1, "offline")),),
                      ((GLAB_API + [MR], {**mr, "diff_refs": None}),),
                      ((GLAB_API + [MR], {**mr, "diff_refs": {**refs, "head_sha": SHA2}}),),
                      ((GLAB_API + [MR], {**mr, "diff_refs": {**refs, "base_sha": None}}), (branch, {"commit": {"id": SHA2}})),
                      ((GLAB_API + [MR], mr), (branch, {"commit": None})), ((GLAB_API + [MR], mr), (branch, (1, "404")))):
            with self.subTest(steps=steps), self.assertRaises(ForgeError):
                Script(*steps).run(self.gl.inspect_change_base, self.repo, 7)

    def test_inspect_change_without_pipeline_and_bad_payloads(self) -> None:
        script = Script((GLAB_API + [MR], _mr("locked", detailed_merge_status="mergeable")),
                        (GLAB_API + [MR + "/approvals"], {"approved": "yes"}),
                        (GLAB_API + [MR + "/discussions?per_page=100&page=1"], []), PIPELINES)
        state = script.run(self.gl.inspect_change, self.repo, 7)
        self.assertEqual((state.state, state.mergeable, state.approved, state.checks), ("closed", True, None, ()))
        self.assertIsNone(state.diff_base_sha)
        base, refs = "ef" * 20, {"head_sha": SHA, "base_sha": "ef" * 20}
        for told, want in ((refs, base), ({**refs, "head_sha": SHA2}, None), ({**refs, "base_sha": "ef"}, None)):  # its diff at this head
            with self.subTest(told=told):
                script = Script((GLAB_API + [MR], _mr(diff_refs=told)), (GLAB_API + [MR + "/approvals"], {"approved": True}),
                                (GLAB_API + [MR + "/discussions?per_page=100&page=1"], []), PIPELINES)
                self.assertEqual(script.run(self.gl.inspect_change, self.repo, 7).diff_base_sha, want)
        for mr in (_mr("weird"), _mr(sha="abc")):
            with self.subTest(mr=mr), self.assertRaises(ForgeError):
                Script((GLAB_API + [MR], mr)).run(self.gl.inspect_change, self.repo, 7)

    def test_had_previous_passing_pipeline_needs_a_successful_earlier_commit(self) -> None:
        prior = {"sha": SHA2, "status": "success"}
        cases = {"prior success": ([prior], True), "prior success upper-case": ([{**prior, "sha": SHA2.upper()}], True),
                 "none": ([], False), "head only": ([{"sha": SHA, "status": "success"}], False),
                 "head upper-case": ([{"sha": SHA.upper(), "status": "success"}], False),
                 "malformed then prior": (["junk", {}, {"sha": None, "status": "success"}, prior], True)}
        for status in ("failed", "canceled", "running", "pending", "skipped", "manual", "SUCCESS", None, ["success"]):
            cases[f"status {status!r}"] = ([{"sha": SHA2, "status": status}], False)
        for sha in (None, "abc", 7, SHA2[:12], f" {SHA2}"):
            cases[f"sha {sha!r}"] = ([{"sha": sha, "status": "success"}], False)
        cases["junk rows"] = (["junk", {}, 7, None], False)
        for name, (rows, expected) in cases.items():
            with self.subTest(name):
                self.assertIs(had_previous_passing_pipeline(rows, SHA), expected)

    def test_inspect_change_reports_previous_passing_ci_and_degrades_to_false(self) -> None:
        steps = ((GLAB_API + [MR], _mr()), (GLAB_API + [MR + "/approvals"], {"approved": True}),
                 (GLAB_API + [MR + "/discussions?per_page=100&page=1"], []))
        pipelines = GLAB_API + [MR + "/pipelines?per_page=100&page=1"]
        cases = {"prior success": ([{"sha": SHA, "status": "running"}, {"sha": SHA2, "status": "success"}], True),
                 "head only": ([{"sha": SHA, "status": "success"}], False), "HTTP 403": ((1, "HTTP 403"), False),
                 "not a list": ({"sha": SHA2, "status": "success"}, False), "not JSON": ("<html>", False)}
        for name, (out, expected) in cases.items():
            with self.subTest(name):
                script = Script(*steps, (pipelines, out))
                state = script.run(self.gl.inspect_change, self.repo, 7)
                self.assertIs(state.had_previous_passing_ci, expected)
                self.assertEqual(script.calls[-1][0][-1], MR + "/pipelines?per_page=100&page=1")
        full = [{"sha": SHA, "status": "success"}] * 100
        state = Script(*steps, *[(pipelines[:-1], full)] * 50).run(self.gl.inspect_change, self.repo, 7)
        self.assertFalse(state.had_previous_passing_ci)

    def test_aggregate_pipeline_status_is_never_hidden_by_green_jobs(self) -> None:
        green = [{"name": "unit", "status": "success"}, {"name": "opt", "status": "manual", "allow_failure": True}]
        jobs_path = GLAB_API + ["projects/grp%2Fsub%2Fsvc/pipelines/9/jobs?per_page=100&page=1"]
        cases = {"failed": ("fail", green), "canceled": ("fail", green), "running": ("pending", green),
                 "manual": ("pending", green), "success": (None, green), "skipped": (None, green),
                 "": (None, green), "created": (None, [*green, {"name": "e2e", "status": "pending"}]),
                 "canceling": (None, [*green, {"name": "lint", "status": "failed"}])}
        for status, (expected, jobs) in cases.items():
            with self.subTest(status=status):
                pipeline = {"id": 9, "sha": SHA, "status": status, "web_url": "https://p/9"}
                script = Script((GLAB_API + [MR], _mr(head_pipeline=pipeline)), (GLAB_API, {"approved": True}),
                                (jobs_path, jobs), (GLAB_API, []), PIPELINES)
                checks = script.run(self.gl.inspect_change, self.repo, 7).checks
                aggregate = [(c.status, c.url) for c in checks if c.name == "pipeline"]
                self.assertEqual(aggregate, [] if expected is None else [(expected, "https://p/9")])

    def test_pipeline_jobs_are_read_from_the_project_owning_head_pipeline(self) -> None:
        jobs = [{"name": "unit", "status": "success"}]
        cases = {"fork-owned": (99, "projects/99/pipelines/42/jobs"),
                 "parent-owned": (10, "projects/10/pipelines/42/jobs"),
                 "omitted": (None, "projects/grp%2Fsub%2Fsvc/pipelines/42/jobs")}
        for name, (project_id, endpoint) in cases.items():
            with self.subTest(name):
                pipeline = {"id": 42, "sha": SHA, "status": "success", **({} if project_id is None else {"project_id": project_id})}
                mr = _mr(source_project_id=99, target_project_id=10, head_pipeline=pipeline)
                script = Script((GLAB_API + [MR], mr), (GLAB_API + [MR + "/approvals"], {"approved": True}),
                                (GLAB_API + [endpoint + "?per_page=100&page=1"], jobs),
                                (GLAB_API + [MR + "/discussions?per_page=100&page=1"], []), PIPELINES,
                                (GLAB_API + ["projects/99"], {"id": 99, "path_with_namespace": "me/svc"}))
                state = script.run(self.gl.inspect_change, self.repo, 7)
                self.assertEqual([(c.name, c.status) for c in state.checks], [("unit", "pass")])
                self.assertIs(state.is_cross_repository, True)  # a fork MR's head is never a same-named local branch
                self.assertTrue(all(kw["env"]["GITLAB_HOST"] == "gitlab.internal:8443" for _, kw in script.calls))
        mr = _mr(head_pipeline={"id": 42, "sha": SHA, "project_id": None})
        script = Script((GLAB_API + [MR], mr), (GLAB_API + [MR + "/approvals"], {"approved": True}),
                        (GLAB_API + ["projects/grp%2Fsub%2Fsvc/pipelines/42/jobs?per_page=100&page=1"], []),
                        (GLAB_API + [MR + "/discussions?per_page=100&page=1"], []), PIPELINES)
        self.assertEqual(script.run(self.gl.inspect_change, self.repo, 7).checks, ())
        for bad in (True, False, "99", 0, -1, 99.0, [99]):
            with self.subTest(project_id=bad), self.assertRaisesRegex(ForgeError, "head_pipeline.project_id"):
                Script((GLAB_API + [MR], _mr(head_pipeline={"id": 42, "sha": SHA, "project_id": bad})),
                       (GLAB_API + [MR + "/approvals"], {"approved": True})).run(self.gl.inspect_change, self.repo, 7)

    def test_pipeline_evidence_must_be_for_the_exact_mr_head(self) -> None:
        jobs_path = GLAB_API + ["projects/99/pipelines/42/jobs?per_page=100&page=1"]
        jobs = [{"name": "unit", "status": "success", "commit": {"id": SHA.upper()}},
                {"name": "lint", "status": "success"}, {"name": "stale", "status": "success", "commit": {"id": SHA2}},
                {"name": "bad", "status": "success", "commit": {"id": "abc"}},
                {"name": "opt", "status": "failed", "allow_failure": True, "commit": {"id": SHA2}}]
        pipeline = {"id": 42, "project_id": 99, "sha": SHA.upper(), "status": "success"}
        script = Script((GLAB_API + [MR], _mr(sha=SHA.upper(), head_pipeline=pipeline)), (GLAB_API, {"approved": True}),
                        (jobs_path, jobs), (GLAB_API, []), PIPELINES)
        state = script.run(self.gl.inspect_change, self.repo, 7)
        self.assertEqual((state.head_sha, [(c.name, c.status) for c in state.checks]),
                         (SHA, [("unit", "pass"), ("lint", "pass"), ("stale", "pending"), ("bad", "pending"),
                                ("opt", "pending")]))
        for sha in (SHA2, None, "", "abc", SHA[:12], 7, f" {SHA}", "missing"):
            with self.subTest(sha=sha):
                stale = {"id": 42, "project_id": 99, "status": "success", "web_url": "https://p/42",
                         **({} if sha == "missing" else {"sha": sha})}
                script = Script((GLAB_API + [MR], _mr(head_pipeline=stale)), (GLAB_API, {"approved": True}),
                                (GLAB_API + [MR + "/discussions?per_page=100&page=1"], []), PIPELINES)
                checks = script.run(self.gl.inspect_change, self.repo, 7).checks
                self.assertEqual([(c.name, c.status, c.url) for c in checks], [("pipeline", "pending", "https://p/42")])
                self.assertFalse(any("/jobs" in argv[-1] for argv, _ in script.calls))

    def test_pagination_reads_every_page_and_is_bounded(self) -> None:
        full = [{"iid": i, "sha": SHA, "source_branch": f"b{i}", "target_branch": "main"} for i in range(1, 101)]
        mrs = "projects/grp%2Fsub%2Fsvc/merge_requests?state=opened&target_branch=main&per_page=100&page="
        last = {"iid": 101, "sha": SHA, "source_branch": "b101", "target_branch": "main"}
        listed = Script((GLAB_API + [mrs + "1"], full), (GLAB_API + [mrs + "2"], [last])).run(
            self.gl.list_open_changes, self.repo, base_branch="main")
        self.assertEqual([c.change_id for c in listed], list(range(1, 102)))
        with self.assertRaisesRegex(ForgeError, "exceeds 50 pages"):
            Script(*[(GLAB_API, full)] * 50).run(self.gl.list_open_changes, self.repo)
        every = "projects/grp%2Fsub%2Fsvc/merge_requests?state=all&per_page=100&page=1"
        ids = {"source_project_id": 4, "target_project_id": 4}
        mrs_all = [{"iid": 1, "state": "merged", "sha": SHA.upper(), "source_branch": "a", **ids},
                   {"iid": 2, "state": "closed", "diff_refs": {"head_sha": SHA}, **ids},
                   {"iid": 3, "state": "locked", "sha": SHA, **ids},
                   {"iid": 4, "state": "closed", "sha": SHA, "diff_refs": {"head_sha": SHA2}, **ids},
                   {"iid": 5, "state": "closed", "sha": SHA[:12], **ids},
                   {"iid": 6, "state": "merged", "sha": SHA, "source_project_id": 5, "target_project_id": 4},
                   {"iid": 7, "state": "merged", "sha": SHA, "source_project_id": "4", "target_project_id": "4"},
                   {"iid": 8, "state": "opened", "sha": SHA}]
        listed = Script((GLAB_API + [every], mrs_all)).run(self.gl.list_changes, self.repo)
        self.assertEqual([(c.change_id, c.state, c.head_sha, c.is_cross_repository) for c in listed], [
            (1, "merged", SHA, False), (2, "closed", SHA, False), (3, "open", SHA, False), (4, "closed", "", False),
            (5, "closed", "", False), (6, "merged", SHA, True), (7, "merged", SHA, True), (8, "open", SHA, True)])
        self.assertEqual(listed[0].head_branch, "a")
        one = "projects/grp%2Fsub%2Fsvc/merge_requests?state=all&source_branch=feat%2Fx&per_page=100&page=1"
        self.assertEqual(len(Script((GLAB_API + [one], mrs_all[:1])).run(self.gl.list_changes, self.repo, head_branch="feat/x")), 1)
        with self.assertRaisesRegex(ForgeError, "exceeds 50 pages"):
            Script(*[(GLAB_API, full)] * 50).run(self.gl.list_changes, self.repo, head_branch="feat/x")
        with self.assertRaisesRegex(ValueError, "change state must be one of"):
            ChangeSummary(1, "a", "main", SHA, state="locked")
        issues = Script((GLAB_API, [{"iid": i, "title": "t", "labels": ["bug", 1]} for i in range(1, 101)])).run(
            self.gl.list_open_issues, self.repo, limit=3)
        self.assertEqual([(i.number, i.labels) for i in issues], [(1, ("bug",)), (2, ("bug",)), (3, ("bug",))])

    def test_create_change_reads_back_the_mr(self) -> None:
        body = "Secret-ish body\nline two"
        req = CreateChangeReq(self.repo, "feat", "main", SHA, "T", body)
        script = Script((["glab", "mr", "create"], ""), (GLAB_API, [_mr()]))
        found = script.run(self.gl.create_change, req)
        self.assertEqual((found.change_id, found.head_sha), (7, SHA))
        argv, kwargs = script.calls[0]
        self.assertFalse(any(body in arg or "Secret" in arg for arg in argv), argv)
        self.assertEqual((argv[argv.index("--description-file") + 1], kwargs["input"]), ("-", body))
        url = "https://gitlab.internal:8443/grp/sub/svc/-/merge_requests/7"
        for rows in ([], [_mr(), _mr()], [_mr(sha=SHA2)], (1, "503")):
            with self.subTest(rows=rows), self.assertRaises(ChangeCreatedError) as caught:
                Script((["glab", "mr", "create"], f"!7 T\n{url}\n"), (GLAB_API, rows)).run(self.gl.create_change, req)
            self.assertTrue(str(caught.exception).startswith("glab mr create succeeded, but glab"), caught.exception)
            self.assertEqual(caught.exception.url, url)
        with self.assertRaises(ForgeError) as refused:
            Script((["glab", "mr", "create"], (1, "403 forbidden"))).run(self.gl.create_change, req)
        self.assertNotIsInstance(refused.exception, ChangeCreatedError)
        with self.assertRaises(ChangeCreatedError) as unlinked:
            Script((["glab", "mr", "create"], "created"), (GLAB_API, [])).run(self.gl.create_change, req)
        self.assertIsNone(unlinked.exception.url)

    def test_land_change_exact_head_merge(self) -> None:
        req = LandReq(self.repo, 7, SHA, "squash", delete_branch=True, commit_title="T")
        put = ["glab", "api", "--method", "PUT", MR + "/merge"]
        script = Script((GLAB_API + [MR], _mr()), (put, {}), (GLAB_API + [MR], _mr("merged", squash_commit_sha=SHA2)))
        res = script.run(self.gl.land_change, req)
        self.assertEqual((res.ok, res.landed_sha), (True, SHA2))
        self.assertEqual(script.calls[1][0][5:], ["-f", f"sha={SHA}", "-F", "squash=true", "-F",
                                                  "should_remove_source_branch=true", "-f", "squash_commit_message=T"])
        late = Script((GLAB_API + [MR], _mr()), (put, OSError("reset")), (GLAB_API + [MR], _mr("merged")))
        res = late.run(self.gl.land_change, LandReq(self.repo, 7, SHA, "merge"))
        self.assertEqual((res.ok, res.merged, res.error), (True, True, "merged, but glab api merge failed: reset"))
        rebase = LandReq(self.repo, 7, SHA, "rebase")
        ok = Script((GLAB_API + [MR], _mr()), (GLAB_API, {"default_branch": "main", "merge_method": "ff"}), (put, {}),
                    (GLAB_API + [MR], _mr("merged"))).run(self.gl.land_change, rebase)
        self.assertEqual((ok.ok, ok.landed_sha), (True, SHA))

    def test_land_change_refusals(self) -> None:
        put = ["glab", "api", "--method", "PUT"]
        cases = {
            "not open": (LandReq(self.repo, 7, SHA, "merge"), [(GLAB_API, _mr("merged"))]),
            "HEAD drift": (LandReq(self.repo, 7, SHA, "merge"), [(GLAB_API, _mr(sha=SHA2))]),
            "cannot land a rebase": (LandReq(self.repo, 7, SHA, "rebase"),
                                     [(GLAB_API, _mr()), (GLAB_API, {"default_branch": "main", "merge_method": "merge"})]),
            "'rebase_merge' cannot land a rebase": (
                LandReq(self.repo, 7, SHA, "rebase"),
                [(GLAB_API, _mr()), (GLAB_API, {"default_branch": "main", "merge_method": "rebase_merge"})]),
            "glab api merge failed: 405": (LandReq(self.repo, 7, SHA, "merge"),
                                           [(GLAB_API, _mr()), (put, (1, "405")), (GLAB_API, _mr())]),
            "glab api merge failed: Command 'glab' timed out": (
                LandReq(self.repo, 7, SHA, "merge"),
                [(GLAB_API, _mr()), (put, subprocess.TimeoutExpired("glab", 60)), (GLAB_API, (1, "503"))]),
            f"!7 was merged at {SHA2}, not the requested {SHA}": (
                LandReq(self.repo, 7, SHA, "merge"), [(GLAB_API, _mr()), (put, (1, "409")), (GLAB_API, _mr("merged", sha=SHA2))]),
            "is not merged": (LandReq(self.repo, 7, SHA, "merge"), [(GLAB_API, _mr()), (put, {}), (GLAB_API, _mr())]),
        }
        for needle, (req, steps) in cases.items():
            with self.subTest(needle=needle):
                res = Script(*steps).run(self.gl.land_change, req)
                self.assertFalse(res.ok)
                self.assertIn(needle, res.error)
                self.assertEqual(res.unconfirmed, "timed out" in needle)  # sent, and its outcome could not be read back

    def test_close_deletes_a_fork_mr_branch_in_its_source_project(self) -> None:
        req = CloseChangeReq(self.repo, 7, "abandoned", delete_branch=True)
        fork = _mr(source_project_id=99, target_project_id=10, source_branch="release")
        script = Script((GLAB_API, fork), (["glab", "api", "--method", "PUT", MR, "-f", "state_event=close"], {}),
                        (["glab", "api", "--method", "DELETE", "projects/99/repository/branches/release"], ""),
                        (GLAB_API, _mr("closed")))
        self.assertEqual(script.run(self.gl.close_change, req).closed, True)
        self.assertFalse(any("grp%2Fsub%2Fsvc/repository" in " ".join(argv) for argv, _ in script.calls))
        for bad in (None, "99", True, 0):
            with self.subTest(source_project_id=bad):
                res = Script((GLAB_API, _mr(source_project_id=bad))).run(self.gl.close_change, req)
                self.assertEqual((res.ok, res.closed), (False, False))
                self.assertIn("refusing to delete", res.error)
        res = Script((GLAB_API, _mr(source_branch=""))).run(self.gl.close_change, req)
        self.assertIn("refusing to delete", res.error)
        partial = Script((GLAB_API, fork), (["glab", "api", "--method", "PUT"], {}),
                         (["glab", "api", "--method", "DELETE"], (1, "403 protected")),
                         (GLAB_API, _mr("closed"))).run(self.gl.close_change, req)
        self.assertEqual((partial.ok, partial.closed, partial.error),
                         (True, True, "closed, but glab api branch failed: 403 protected"))
        kept = Script((GLAB_API, _mr(source_project_id=None)), (["glab", "api", "--method", "PUT", MR], {}),
                      (GLAB_API, _mr("closed"))).run(self.gl.close_change, CloseChangeReq(self.repo, 7, "abandoned"))
        self.assertEqual((kept.ok, kept.closed), (True, True))
        put = (["glab", "api", "--method", "PUT", MR], subprocess.TimeoutExpired("glab", 60))
        late = Script((GLAB_API, fork), put, (GLAB_API, _mr("closed"))).run(self.gl.close_change, req)
        self.assertEqual((late.ok, late.closed), (True, True))
        self.assertEqual(late.error, "closed, but glab api close failed: Command 'glab' timed out after 60 seconds")
        unknown = Script((GLAB_API, fork), put, (GLAB_API, (1, "503"))).run(self.gl.close_change, req)
        self.assertEqual((unknown.ok, unknown.closed), (False, False))
        self.assertIn("close state unverified, check !7: glab api merge_requests failed: 503", unknown.error)

    def test_close_retarget_repo_and_snippets(self) -> None:
        req = CloseChangeReq(self.repo, 7, "abandoned", comment="bye", delete_branch=True)
        script = Script((GLAB_API, _mr()), (["glab", "api", "--method", "POST", MR + "/notes", "-f", "body=bye"], {}),
                        (["glab", "api", "--method", "PUT", MR, "-f", "state_event=close"], {}),
                        (["glab", "api", "--method", "DELETE", "projects/10/repository/branches/feat"], ""),
                        (GLAB_API, _mr("closed")))
        self.assertEqual(script.run(self.gl.close_change, req).closed, True)
        probe = ["glab", "api", "--method", "GET", "projects/10/repository/branches/feat"]
        gone = Script((GLAB_API, _mr("closed")), (probe, (1, "glab: 404 Branch Not Found (HTTP 404)")))
        already = gone.run(self.gl.close_change, req)
        self.assertEqual((already.ok, already.closed, already.already_closed, already.error), (True, False, True, None))
        self.assertFalse(any("DELETE" in argv for argv, _ in gone.calls))
        refusals = {
            "": "already closed, but cannot safely delete branch 'feat' on an already-closed MR without an atomic "
                "head-SHA pin; delete it manually or retry with delete_branch=False",
            "glab: 403 Forbidden (HTTP 403)": "already closed, but cannot confirm branch 'feat' is gone: "
                                              "glab api branch failed: glab: 403 Forbidden (HTTP 403)",
        }
        for err, error in refusals.items():
            with self.subTest(err=err):
                kept = Script((GLAB_API, _mr("closed")), (probe, (1, err) if err else {}))
                res = kept.run(self.gl.close_change, req)
                self.assertEqual((res.ok, res.closed, res.already_closed, res.error), (True, False, True, error))
                self.assertFalse(any("DELETE" in argv for argv, _ in kept.calls))
        unknown = Script((GLAB_API, _mr("closed", source_project_id=None))).run(self.gl.close_change, req)
        self.assertIn("already closed, but !7 has no valid source_project_id", unknown.error)
        untouched = Script((GLAB_API, _mr("closed"))).run(self.gl.close_change, CloseChangeReq(self.repo, 7, "abandoned"))
        self.assertEqual((untouched.ok, untouched.already_closed, untouched.error), (True, True, None))
        merged = Script((GLAB_API, _mr("merged"))).run(self.gl.close_change, req)
        self.assertFalse(merged.ok)
        drift = Script((GLAB_API, _mr(sha=SHA2))).run(
            self.gl.close_change, CloseChangeReq(self.repo, 7, "abandoned", expected_head_sha=SHA))
        self.assertIn("HEAD drift", drift.error)
        Script((["glab", "api", "--method", "PUT", MR, "-f", "target_branch=dev"], {}),
               (GLAB_API, _mr(target_branch="dev"))).run(self.gl.retarget_change, self.repo, 7, "dev")
        with self.assertRaises(ForgeError):
            Script((["glab", "api"], {}), (GLAB_API, _mr())).run(self.gl.retarget_change, self.repo, 7, "dev")
        for answer, exists in (({}, True), ((1, "HTTP 404"), False), ((1, "HTTP 500"), None)):
            script = Script((GLAB_API, _mr()), (["glab", "api", "--method", "GET"], answer))
            self.assertIs(script.run(self.gl.source_branch_exists, self.repo, 7), exists)
            self.assertIn("/repository/branches/", script.calls[1][0][4])
        for answer, protected in (({"protected": True}, True), ({"protected": False}, False), ({}, None)):
            script = Script((GLAB_API, _mr()), (["glab", "api", "--method", "GET"], answer))
            self.assertIs(script.run(self.gl.source_branch_protected, self.repo, 7), protected)
        meta = Script((GLAB_API + ["projects/grp%2Fsub%2Fsvc"], {
            "default_branch": "main", "visibility": "internal", "only_allow_merge_if_pipeline_succeeds": True,
            "merge_method": "rebase_merge"})).run(self.gl.inspect_repo, self.repo)
        self.assertEqual((meta.has_required_checks, meta.merge_method), (True, "rebase_merge"))
        with self.assertRaises(ForgeError):
            Script((GLAB_API, {"default_branch": ""})).run(self.gl.inspect_repo, self.repo)
        Script((["glab", "repo", "clone", "grp/sub/svc", "/tmp/x"], "")).run(self.gl.clone_repo, self.repo, Path("/tmp/x"))
        snippets = self.gl.card_snippets(self.repo, change_id=7, branch="feat", base_branch="main")
        self.assertEqual(snippets.view_diff, "GITLAB_HOST=gitlab.internal:8443 glab mr diff 7 --repo grp/sub/svc")
        saas = self.gl.parse_spec("a/b")
        self.assertEqual(self.gl.card_snippets(saas, change_id=7).checkout, "GITLAB_HOST=gitlab.com glab mr checkout 7 --repo a/b")
        Script((GLAB_API, {"default_branch": "main"})).run(self.gl.inspect_repo, saas)
        self.assertEqual(self.gl.fetch_change_refspec(self.repo, 7),
                         "+refs/merge-requests/7/head:refs/factonio/change/7/head")
        self.assertEqual([c.tool for c in self.gl.doctor_checks()], ["glab", "glab"])


def _pr(repo: str = "acme/svc", source: str = "acme/svc", host: str = "github.com", **over: Any) -> dict[str, Any]:
    owner, name = source.split("/")
    return {"number": 9, "state": "OPEN", "headRefName": "feat", "baseRefName": "main", "headRefOid": SHA, "title": "T",
            "url": f"https://{host}/{repo}/pull/9", "isDraft": False, "isCrossRepository": repo != source,
            "headRepository": {"name": name, "nameWithOwner": source}, "headRepositoryOwner": {"login": owner}, **over}


class _ForgeAddressing(unittest.TestCase):
    """An upstream and its fork on each forge, both on a named host with a port."""

    def setUp(self) -> None:
        self.gh, self.gl = GitHubForgeAdapter(), GitLabForgeAdapter()
        self.gh_up, self.gh_fork = (self.gh.parse_spec(p, host="ghe.corp.io:8443") for p in ("acme/svc", "me/svc-fork"))
        self.gl_up, self.gl_fork = (self.gl.parse_spec(p, host="gitlab.internal:8443")
                                    for p in ("grp/sub/svc", "me/team/svc"))

    def gh_pr(self, repo: str = "acme/svc", source: str = "me/svc-fork", **over: Any) -> dict[str, Any]:
        return _pr(repo, source, "ghe.corp.io:8443", **over)

    def gh_created(self, repo: str = "acme/svc") -> tuple[list[str], str]:
        return ["gh", "pr", "create", "--repo", f"ghe.corp.io:8443/{repo}"], f"https://ghe.corp.io:8443/{repo}/pull/9\n"

    def gl_cross_steps(self, readback: Any, created: Any = None) -> tuple[tuple[list[str], Any], ...]:
        """Resolve source (id 20) and target (id 10), create on the source, read back on the target."""
        return ((GLAB_API + ["projects/me%2Fteam%2Fsvc"], {"id": 20, "path_with_namespace": "me/team/svc"}),
                (GLAB_API + ["projects/grp%2Fsub%2Fsvc"], {"id": 10, "path_with_namespace": "Grp/Sub/svc"}),
                (["glab", "api", "--method", "POST", "projects/20/merge_requests"],
                 _mr(source_project_id=20) if created is None else created),
                *(() if readback is None else ((GLAB_API + [MR], readback),)))

    def gl_cross_req(self, **over: Any) -> CreateChangeReq:
        return CreateChangeReq(self.gl_up, "feat", "main", SHA, "T", "Private body\n/merge",
                               **{"source_repo": self.gl_fork, **over})


class TestForgeAddressingFlow(_ForgeAddressing):
    def test_github_same_repository_creation_uses_a_bare_head_on_the_destination(self) -> None:
        for repo, source in ((self.gh_up, None), (self.gh_fork, None), (self.gh_fork, self.gh_fork)):
            with self.subTest(repo=repo.path, source=source):
                script = Script(self.gh_created(repo.path), (PR_VIEW + ["9", "--repo", f"ghe.corp.io:8443/{repo.path}"],
                                                             self.gh_pr(repo.path, repo.path)))
                found = script.run(self.gh.create_change,
                                   CreateChangeReq(repo, "feat", "main", SHA, "T", source_repo=source))
                argv = script.calls[0][0]
                self.assertEqual(argv[5:9], ["--base", "main", "--head", "feat"])
                self.assertEqual((found.source_repo, found.target_repo, found.is_cross_repository),
                                 (repo.path, repo.path, False))
                self.assertTrue(all(kw["env"]["GH_HOST"] == "ghe.corp.io:8443" for _, kw in script.calls))

    def test_github_cross_repository_creation_qualifies_the_head_with_the_fork_owner(self) -> None:
        script = Script(self.gh_created(), (PR_VIEW + ["9", "--repo", "ghe.corp.io:8443/acme/svc"], self.gh_pr()))
        found = script.run(self.gh.create_change,
                           CreateChangeReq(self.gh_up, "feat", "main", SHA.upper(), "T", source_repo=self.gh_fork))
        self.assertEqual(script.calls[0][0][5:9], ["--base", "main", "--head", "me:feat"])
        self.assertEqual(found, ChangeSummary(
            9, "feat", "main", SHA, "T", url="https://ghe.corp.io:8443/acme/svc/pull/9", is_cross_repository=True,
            source_repo="me/svc-fork", target_repo="acme/svc"))

    def test_gitlab_same_project_creation_stays_on_the_destination(self) -> None:
        for source in (None, self.gl_fork):
            with self.subTest(source=source):
                mr = _mr(web_url="https://gitlab.internal:8443/me/team/svc/-/merge_requests/7")
                script = Script((["glab", "mr", "create", "--repo", "https://gitlab.internal:8443/me/team/svc",
                                  "--source-branch", "feat", "--target-branch", "main"], ""), (GLAB_API, [mr]))
                found = script.run(self.gl.create_change,
                                   CreateChangeReq(self.gl_fork, "feat", "main", SHA, "T", source_repo=source))
                self.assertTrue(script.calls[1][0][4].startswith("projects/me%2Fteam%2Fsvc/merge_requests?"))
                self.assertEqual((found.source_repo, found.target_repo, found.source_project_id,
                                  found.target_project_id, found.is_cross_repository),
                                 ("me/team/svc", "me/team/svc", 10, 10, False))

    def test_gitlab_cross_project_creation_posts_from_the_source_and_reads_the_target(self) -> None:
        script = Script(*self.gl_cross_steps(_mr(source_project_id=20)))
        found = script.run(self.gl.create_change, self.gl_cross_req())
        argv, kwargs = script.calls[2]
        self.assertEqual(json.loads(kwargs["input"]), {
            "source_branch": "feat", "target_project_id": 10, "target_branch": "main", "title": "T",
            "description": "Private body\n/merge"})
        self.assertFalse(any("Private" in arg for arg in argv), argv)
        self.assertEqual((found.change_id, found.head_sha, found.head_branch, found.base_branch, found.source_repo,
                          found.target_repo, found.source_project_id, found.target_project_id,
                          found.is_cross_repository),
                         (7, SHA, "feat", "main", "me/team/svc", "grp/sub/svc", 20, 10, True))
        self.assertTrue(all(kw["env"]["GITLAB_HOST"] == "gitlab.internal:8443" for _, kw in script.calls))

    def test_gitlab_cross_project_draft_prefixes_the_title_once(self) -> None:
        for title, sent in (("T", "Draft: T"), ("draft: T", "draft: T"), ("Drafting T", "Draft: Drafting T")):
            with self.subTest(title=title):
                script = Script(*self.gl_cross_steps(_mr(source_project_id=20, draft=True)))
                script.run(self.gl.create_change, CreateChangeReq(self.gl_up, "feat", "main", SHA, title, draft=True,
                                                                  source_repo=self.gl_fork))
                self.assertEqual(json.loads(script.calls[2][1]["input"])["title"], sent)

    def test_github_live_readback_names_both_repositories(self) -> None:
        state = Script((PR_VIEW, self.gh_pr()), (GRAPHQL, _threads([]))).run(self.gh.inspect_change, self.gh_up, 9)
        self.assertEqual((state.source_repo, state.target_repo, state.is_cross_repository, state.head_branch,
                          state.base_branch, state.head_sha), ("me/svc-fork", "acme/svc", True, "feat", "main", SHA))
        script = Script((["gh", "pr", "list"], [self.gh_pr()]))
        (row,) = script.run(self.gh.list_open_changes, self.gh_up)
        self.assertEqual((row.source_repo, row.target_repo), ("me/svc-fork", "acme/svc"))
        self.assertTrue({"headRepository", "headRepositoryOwner"} <= set(script.calls[0][0][-1].split(",")))

    def test_gitlab_live_readback_resolves_the_source_project(self) -> None:
        def inspect(source_id: int, *project: Any) -> Any:
            return Script((GLAB_API + [MR], _mr(source_project_id=source_id)), (GLAB_API + [MR + "/approvals"], {}),
                          (GLAB_API, []), PIPELINES, *((GLAB_API + ["projects/20"], p) for p in project)).run(
                              self.gl.inspect_change, self.gl_up, 7)

        state = inspect(20, {"id": 20, "path_with_namespace": "me/team/svc"})
        self.assertEqual((state.source_repo, state.target_repo, state.source_project_id, state.target_project_id),
                         ("me/team/svc", "grp/sub/svc", 20, 10))
        self.assertEqual(inspect(10).source_repo, "grp/sub/svc")
        for unreadable in ((1, "HTTP 404"), {"id": 21, "path_with_namespace": "other/svc"}, {"id": 20}):
            with self.subTest(unreadable=unreadable):
                hidden = inspect(20, unreadable)
                self.assertEqual((hidden.source_repo, hidden.source_project_id, hidden.is_cross_repository),
                                 (None, 20, True))


class TestForgeAddressingGuard(_ForgeAddressing):
    def test_unaddressable_sources_are_refused_before_any_call(self) -> None:
        sibling = self.gh.parse_spec("ACME/other", host="ghe.corp.io:8443")
        cases = [(self.gh, self.gh_up, sibling, "same owner"),
                 (self.gh, self.gh_up, self.gh.parse_spec("me/svc-fork"), "forge and host"),
                 (self.gh, self.gh_up, self.gl.parse_spec("me/svc-fork", host="ghe.corp.io:8443"), "forge and host"),
                 (self.gl, self.gl_up, self.gl.parse_spec("me/team/svc"), "forge and host"),
                 (LocalForgeAdapter(), LocalForgeAdapter().parse_spec("local/svc"),
                  LocalForgeAdapter().parse_spec("local/fork"), "no cross-repository")]
        for adapter, repo, source, why in cases:
            with self.subTest(source=source), self.assertRaisesRegex((ValueError, ForgeError), why):
                Script().run(adapter.create_change, CreateChangeReq(repo, "feat", "main", SHA, "T", source_repo=source))
        with self.assertRaisesRegex(ValueError, "head_branch"):
            self.gh.create_change(CreateChangeReq(self.gh_up, "me:feat", "main", SHA, "T"))

    def test_github_refuses_every_mismatched_or_unknown_readback_but_keeps_the_created_change(self) -> None:
        req = CreateChangeReq(self.gh_up, "feat", "main", SHA, "T", source_repo=self.gh_fork)
        for readback in (self.gh_pr(headRefOid=SHA2), self.gh_pr(headRefOid=SHA[:12]), self.gh_pr(headRefName="other"),
                         self.gh_pr(baseRefName="dev"), self.gh_pr(source="me/other"), self.gh_pr(source="acme/svc"),
                         self.gh_pr(headRepository=None), self.gh_pr(isCrossRepository=False), self.gh_pr(number=8),
                         self.gh_pr(repo="acme/moved"), self.gh_pr(url=""), self.gh_pr(state="CLOSED"),
                         self.gh_pr(url="https://github.com/acme/svc/pull/9"), (1, "HTTP 503"), "not json"):
            with self.subTest(readback=readback), self.assertRaises(ChangeCreatedError) as caught:
                Script(self.gh_created(), (PR_VIEW, readback)).run(self.gh.create_change, req)
            self.assertEqual((caught.exception.url, caught.exception.change_id),
                             ("https://ghe.corp.io:8443/acme/svc/pull/9", 9))
        with self.assertRaisesRegex(ChangeCreatedError, "not a draft"):
            Script(self.gh_created(), (PR_VIEW, self.gh_pr())).run(self.gh.create_change, replace(req, draft=True))

    def test_github_ordinary_creation_never_confirms_a_fork_head(self) -> None:
        with self.assertRaisesRegex(ChangeCreatedError, "source repository 'me/svc-fork', expected 'acme/svc'"):
            Script(self.gh_created(), (PR_VIEW, self.gh_pr())).run(
                self.gh.create_change, CreateChangeReq(self.gh_up, "feat", "main", SHA, "T"))

    def test_github_creation_failures_keep_what_gh_already_opened(self) -> None:
        req = CreateChangeReq(self.gh_up, "feat", "main", SHA, "T", source_repo=self.gh_fork)
        prefix, url = self.gh_created()
        with self.assertRaisesRegex(ForgeError, "Head ref must be a branch") as refused:
            Script((prefix, (1, "Head ref must be a branch"))).run(self.gh.create_change, req)
        self.assertNotIsInstance(refused.exception, ChangeCreatedError)
        partial = subprocess.CompletedProcess(prefix, 1, url, "pull request update failed")
        with mock.patch.object(self.gh, "_gh", return_value=partial), self.assertRaises(ChangeCreatedError) as caught:
            self.gh.create_change(req)
        self.assertEqual((caught.exception.url, caught.exception.change_id), (url.strip(), 9))
        self.assertIn("update failed", str(caught.exception))
        with self.assertRaisesRegex(ChangeCreatedError, "is not on https://ghe.corp.io:8443/acme/svc"):
            Script((prefix, "https://ghe.corp.io:8443/me/svc-fork/pull/9")).run(self.gh.create_change, req)

    def test_gitlab_cross_project_refuses_every_mismatched_or_unknown_readback(self) -> None:
        def mr(**over: Any) -> dict[str, Any]:
            return _mr(**{"source_project_id": 20, **over})

        for readback in (mr(sha=SHA2), mr(sha=None), mr(source_branch="other"), mr(target_branch="dev"),
                         mr(source_project_id=21), mr(source_project_id="20"), mr(target_project_id=11),
                         mr(target_project_id=None), mr(iid=8), mr(state="closed"), mr(web_url=None),
                         mr(references={"full": "other/svc!7"}), (1, "HTTP 503"), "not json"):
            with self.subTest(readback=readback), self.assertRaises(ChangeCreatedError) as caught:
                Script(*self.gl_cross_steps(readback)).run(self.gl.create_change, self.gl_cross_req())
            self.assertEqual((caught.exception.url, caught.exception.change_id), (_mr()["web_url"], 7))
        for created, url in (("not json", None), ({"web_url": "u"}, "u")):
            with self.subTest(created=created), self.assertRaises(ChangeCreatedError) as unread:
                Script(*self.gl_cross_steps(None, created)).run(self.gl.create_change, self.gl_cross_req())
            self.assertEqual((unread.exception.url, unread.exception.change_id), (url, None))
        with self.assertRaises(ForgeError) as refused:
            Script(*self.gl_cross_steps(None, (1, "HTTP 403"))).run(self.gl.create_change, self.gl_cross_req())
        self.assertNotIsInstance(refused.exception, ChangeCreatedError)

    def test_gitlab_unresolved_projects_create_nothing(self) -> None:
        source, target = (GLAB_API + [f"projects/{p}"] for p in ("me%2Fteam%2Fsvc", "grp%2Fsub%2Fsvc"))
        fork = {"id": 20, "path_with_namespace": "me/team/svc"}
        for steps in (((source, (1, "HTTP 404")),), ((source, {**fork, "path_with_namespace": "grp/sub/svc"}),),
                      ((source, {**fork, "id": True}),), ((source, {"id": 20}),),
                      ((source, fork), (target, {"id": 20, "path_with_namespace": "grp/sub/svc"}))):
            with self.subTest(steps=steps), self.assertRaises(ForgeError) as caught:
                Script(*steps).run(self.gl.create_change, self.gl_cross_req())
            self.assertNotIsInstance(caught.exception, ChangeCreatedError)

    def test_gitlab_ordinary_creation_never_confirms_another_project(self) -> None:
        req = CreateChangeReq(self.gl_up, "feat", "main", SHA, "T")
        for row in (_mr(source_project_id=20), _mr(source_project_id=None), _mr(references={"full": "me/team/svc!7"}),
                    _mr(source_branch="other")):
            with self.subTest(row=row), self.assertRaisesRegex(ChangeCreatedError, "readback mismatch"):
                Script((["glab", "mr", "create"], ""), (GLAB_API, [row])).run(self.gl.create_change, req)


class TestLocalAdapter(unittest.TestCase):
    def setUp(self) -> None:
        env = _clean_git_env()
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory(prefix="factonio-local-forge-")
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name) / "svc"
        self.cwd.mkdir()
        _git(self.cwd, "init", "-q", "-b", "main")
        self.base = _commit(self.cwd, {"a.txt": "a\n", "b.txt": "b\n"}, "init")
        _git(self.cwd, "switch", "-q", "-c", "feat/x")
        self.head = _commit(self.cwd, {"a.txt": "a2\n"}, "feat")
        _git(self.cwd, "switch", "-q", "main")
        self.local = LocalForgeAdapter()
        self.repo = self.local.parse_spec("local/svc")

    def _land(self, method: str, sha: Optional[str] = None, **kw: Any) -> Any:
        return self.local.land_change(LandReq(self.repo, "feat/x", sha or self.head, method, base_branch="main",
                                              checkout=self.cwd, **kw))

    def _advance_main(self) -> str:
        return _commit(self.cwd, {"b.txt": "b2\n"}, "main moves")

    def test_a_local_branch_has_no_forge_diff_base(self) -> None:
        self.assertRaises(ForgeError, self.local.inspect_change_base, self.repo, "feat/x")

    def test_identity_repo_and_inspect(self) -> None:
        self.assertEqual((self.repo.path, self.repo.slug, self.repo.local_only), ("local/svc", "local-svc", True))
        with self.assertRaises(ValueError):
            self.local.parse_spec("local/svc", host="h.io")
        self.assertEqual(self.local.inspect_repo(self.repo, checkout=self.cwd).default_branch, "main")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.cwd.parent / "nowhere")}):
            self.assertEqual(self.local.inspect_repo(self.repo, checkout=self.cwd).default_branch, "main")
        with self.assertRaisesRegex(ValueError, "is not a git checkout"):
            self.local.inspect_repo(self.repo, checkout=self.cwd.parent)
        with self.assertRaises(ForgeError):
            self.local.clone_repo(self.repo, self.cwd)
        state = self.local.inspect_change(self.repo, "feat/x", checkout=self.cwd)
        self.assertEqual((state.state, state.head_sha, state.base_branch, state.mergeable), ("open", self.head, "main", True))
        with self.assertRaises(ValueError):
            self.local.inspect_change(self.repo, "feat/x")
        with self.assertRaisesRegex(ForgeError, "does not exist"):
            self.local.inspect_change(self.repo, "nope", checkout=self.cwd)
        self.assertEqual([c.change_id for c in self.local.list_open_changes(self.repo, checkout=self.cwd)], ["feat/x"])
        self.assertEqual([(c.change_id, c.state, c.is_cross_repository)
                          for c in self.local.list_changes(self.repo, checkout=self.cwd)], [("feat/x", "open", False)])
        self.assertEqual([len(self.local.list_changes(self.repo, checkout=self.cwd, head_branch=b)) for b in ("feat/x", "feat")],
                         [1, 0])
        self.assertEqual(self.local.create_change(CreateChangeReq(self.repo, "feat/x", "main", self.head, "T",
                                                                  checkout=self.cwd)).head_sha, self.head)
        with self.assertRaisesRegex(ForgeError, "HEAD drift"):
            self.local.create_change(CreateChangeReq(self.repo, "feat/x", "main", SHA, "T", checkout=self.cwd))
        snippets = self.local.card_snippets(self.repo, change_id="feat/x", base_branch="main")
        self.assertEqual((snippets.view_diff, snippets.checkout), ("git diff main...feat/x", "git switch feat/x"))

    def test_conflicting_branch_is_not_mergeable_and_never_lands(self) -> None:
        _commit(self.cwd, {"a.txt": "conflict\n"}, "main conflicts")
        self.assertIs(self.local.inspect_change(self.repo, "feat/x", checkout=self.cwd).mergeable, False)
        before = _git(self.cwd, "rev-parse", "HEAD")
        res = self._land("merge")
        self.assertIn("does not merge cleanly", res.error)
        self.assertEqual(_git(self.cwd, "rev-parse", "HEAD"), before)

    def test_land_methods_produce_the_verified_tree(self) -> None:
        for method, advance in (("merge", True), ("squash", False), ("rebase", False), ("rebase", True)):
            with self.subTest(method=method, advance=advance):
                self.setUp()
                base = self._advance_main() if advance else self.base
                res = self._land(method, delete_branch=True)
                self.assertTrue(res.ok, res.error)
                self.assertEqual(res.landed_sha, _git(self.cwd, "rev-parse", "HEAD"))
                self.assertEqual(_git(self.cwd, "show", "HEAD:a.txt"), "a2")
                self.assertEqual(_git(self.cwd, "show", "HEAD:b.txt"), "b2" if advance else "b")
                parents = _git(self.cwd, "rev-list", "--parents", "-n", "1", "HEAD").split()[1:]
                expected = {"merge": [base, self.head], "squash": [base]}.get(method)
                if expected is not None:
                    self.assertEqual(parents, expected)
                if method == "rebase" and not advance:
                    self.assertEqual(res.landed_sha, self.head)
                self.assertEqual(_git(self.cwd, "branch", "--list", "feat/x"), "")
                self.assertEqual(self.local.list_open_changes(self.repo, checkout=self.cwd), ())

    def test_land_from_a_clean_feature_or_other_branch_checkout(self) -> None:
        for method, start in (("squash", "feat/x"), ("merge", "feat/x"), ("rebase", "feat/x"),
                              ("fast-forward", "feat/x"), ("merge", "other")):
            with self.subTest(method=method, start=start):
                self.setUp()
                _git(self.cwd, "switch", "-q", *(["-c"] if start == "other" else []), start)
                res = self._land(method, delete_branch=True)
                self.assertEqual((res.ok, res.merged, res.error), (True, True, None))
                self.assertEqual(_git(self.cwd, "branch", "--show-current"), "main")
                self.assertEqual(_git(self.cwd, "rev-parse", "main"), res.landed_sha)
                self.assertEqual(_git(self.cwd, "show", "main:a.txt"), "a2")
                self.assertEqual(_git(self.cwd, "status", "--porcelain"), "")
                self.assertEqual(_git(self.cwd, "branch", "--list", "feat/x"), "")
                if method in ("fast-forward", "rebase"):
                    self.assertEqual(res.landed_sha, self.head)

    def test_branch_names_shadowed_by_tags_and_compare_and_delete(self) -> None:
        for tag in ("main", "feat/x"):
            _git(self.cwd, "tag", tag, self.base)
        self.assertEqual([c.change_id for c in self.local.list_open_changes(self.repo, checkout=self.cwd)], ["feat/x"])
        self.assertEqual(self.local.inspect_repo(self.repo, checkout=self.cwd).default_branch, "main")
        real = sys.modules["factonio.adapters.forges.local"]._git

        def advancing_apply(cwd: Path, args: list[str], what: str) -> str:
            out = real(cwd, args, what)
            if args[0] == "merge":
                real(cwd, ["update-ref", "refs/heads/feat/x", self.base], "move")
            return out

        with mock.patch("factonio.adapters.forges.local._git", advancing_apply):
            res = self._land("merge", delete_branch=True)
        self.assertEqual((res.ok, res.merged), (True, True))
        self.assertIn("landed, but git update-ref -d failed", res.error)
        self.assertEqual(_git(self.cwd, "rev-parse", "refs/heads/feat/x"), self.base)
        _git(self.cwd, "switch", "-q", "-c", "wip")
        res = self.local.close_change(CloseChangeReq(self.repo, "wip", "abandoned", delete_branch=True, checkout=self.cwd))
        self.assertEqual((res.ok, res.error), (False, "branch 'wip' is checked out in a worktree"))

    def test_a_concurrent_base_writer_is_never_overwritten_or_reset(self) -> None:
        mod = sys.modules["factonio.adapters.forges.local"]
        real_precheck, real_apply = mod.LocalForgeAdapter._land_precheck, mod.LocalForgeAdapter._apply
        foreign: list[str] = []

        def precheck_then_writer(adapter: Any, *args: Any) -> Any:
            out = real_precheck(adapter, *args)
            foreign.append(_commit(self.cwd, {"other.txt": "other writer\n"}, "external writer"))
            return out

        def apply_then_writer(adapter: Any, *args: Any) -> None:
            real_apply(adapter, *args)
            foreign.append(_commit(self.cwd, {"other.txt": "other writer\n"}, "external writer"))

        for name, patch in (("_land_precheck", precheck_then_writer), ("_apply", apply_then_writer)):
            for method in ("merge", "squash", "rebase", "fast-forward"):
                with self.subTest(after=name, method=method), mock.patch.object(mod.LocalForgeAdapter, name, patch):
                    self.setUp()
                    res = self._land(method, delete_branch=True)
                    self.assertEqual((res.ok, res.merged, res.landed_sha), (False, False, None))
                    self.assertIn(f"'main' moved from {self.base} during the landing", res.error)
                    self.assertEqual(_git(self.cwd, "rev-parse", "main"), foreign[-1])
                    self.assertEqual((self.cwd / "other.txt").read_text(encoding="utf-8"), "other writer\n")
                    self.assertEqual(_git(self.cwd, "show", "main:a.txt"), "a")
                    self.assertEqual(_git(self.cwd, "rev-parse", "feat/x"), self.head)
                    self.assertEqual((_git(self.cwd, "status", "--porcelain"), _git(self.cwd, "worktree", "list",
                                                                                     "--porcelain").count("worktree ")), ("", 1))

    def test_inherited_git_location_variables_never_touch_the_caller_checkout(self) -> None:
        mod = sys.modules["factonio.adapters.forges.local"]
        real_apply = mod.LocalForgeAdapter._apply

        writers: list[str] = []

        def apply_then_writer(adapter: Any, *args: Any) -> None:
            real_apply(adapter, *args)
            writers.append(_git(self.cwd, "commit-tree", "-p", self.base, "-m", "x", f"{self.base}^{{tree}}"))
            _git(self.cwd, "update-ref", "refs/heads/main", writers[-1])

        for method in ("merge", "squash", "rebase", "fast-forward"):
            with self.subTest(method=method):
                self.setUp()
                hook_env = {"GIT_WORK_TREE": str(self.cwd), "GIT_INDEX_FILE": str(self.cwd / ".git" / "index")}
                with mock.patch.dict(os.environ, hook_env), mock.patch.object(mod.LocalForgeAdapter, "_apply",
                                                                              apply_then_writer):
                    res = self._land(method)
                self.assertEqual((res.ok, res.merged), (False, False))
                self.assertEqual(_git(self.cwd, "rev-parse", "main"), writers[-1])
                self.assertIn(f"'main' moved from {self.base} during the landing (now {writers[-1]})", res.error)
                self.assertEqual((_git(self.cwd, "diff", "--cached", "--name-only", "HEAD"),
                                  (self.cwd / "a.txt").read_text(encoding="utf-8")), ("", "a\n"))

    def test_a_failed_update_ref_is_read_back_not_inferred(self) -> None:
        mod = sys.modules["factonio.adapters.forges.local"]
        real = mod.run_git

        def update_ref(effect: bool) -> Any:
            def run(args: list[str], **kw: Any) -> subprocess.CompletedProcess:
                if args[0] != "update-ref" or args[1] == "-d":
                    return real(args, **kw)
                if effect:
                    real(args, **kw)
                return subprocess.CompletedProcess(args, 128, "", "timed out after 30 seconds")
            return run

        for effect in (True, False):
            with self.subTest(effect=effect), mock.patch.object(mod, "run_git", update_ref(effect)):
                self.setUp()
                res = self._land("merge", delete_branch=True)
                if effect:
                    self.assertEqual((res.ok, res.merged, res.error), (True, True, None))
                    self.assertEqual(_git(self.cwd, "rev-parse", "main"), res.landed_sha)
                    self.assertEqual(_git(self.cwd, "branch", "--list", "feat/x"), "")
                else:
                    self.assertEqual((res.ok, res.merged), (False, False))
                    self.assertIn(f"git update-ref failed and 'main' stayed at {self.base}, so nothing was published",
                                  res.error)
                    self.assertEqual(_git(self.cwd, "rev-parse", "main"), self.base)
                self.assertEqual(_git(self.cwd, "status", "--porcelain"), "")

    def test_a_base_advanced_during_the_checkout_sync_is_reported(self) -> None:
        mod = sys.modules["factonio.adapters.forges.local"]
        real = mod._git
        tips: list[str] = []

        def racing_sync(cwd: Path, args: list[str], what: str) -> str:
            if args[0] == "read-tree":
                tips.append(real(cwd, ["commit-tree", "-p", "main", "-m", "racer", "main^{tree}"], "commit-tree").strip())
                real(cwd, ["update-ref", "refs/heads/main", tips[-1]], "update-ref")
            return real(cwd, args, what)

        with mock.patch.object(mod, "_git", racing_sync):
            res = self._land("merge")
        self.assertEqual((res.ok, res.merged), (True, True))
        self.assertIn(f"landed, but the checkout was not moved onto 'main': 'main' moved on to {tips[0]}", res.error)

    def test_landing_never_moves_a_base_checked_out_elsewhere_and_reports_an_unsynced_checkout(self) -> None:
        other = self.cwd.parent / "other"
        _git(self.cwd, "switch", "-q", "feat/x")
        _git(self.cwd, "worktree", "add", "-q", str(other), "main")
        self.assertIn("'main' is checked out in another worktree", self._land("merge").error)
        self.assertEqual(_git(self.cwd, "rev-parse", "main"), self.base)
        _git(self.cwd, "worktree", "remove", str(other))
        mod = sys.modules["factonio.adapters.forges.local"]
        real = mod._git

        def failing_sync(cwd: Path, args: list[str], what: str) -> str:
            if args[0] in ("read-tree", "switch"):
                raise ForgeError(f"{what} failed: locked")
            if args[:2] == ["update-ref", "-d"]:
                raise subprocess.TimeoutExpired(args, 120)
            return real(cwd, args, what)

        for start in ("main", "feat/x"):
            with self.subTest(start=start), mock.patch.object(mod, "_git", failing_sync):
                self.setUp()
                _git(self.cwd, "switch", "-q", start)
                res = self._land("merge", delete_branch=True)
                self.assertEqual((res.ok, res.merged), (True, True))
                self.assertEqual(_git(self.cwd, "rev-parse", "main"), res.landed_sha)
                self.assertIn("landed, but the checkout was not moved onto 'main'", res.error)
                self.assertIn("timed out after 120 seconds" if start == "main" else "is checked out in a worktree",
                              res.error)
                self.assertEqual(_git(self.cwd, "branch", "--show-current"), start)
        self.setUp()
        res = self._land("squash", commit_title="bad\0title")
        self.assertEqual((res.ok, res.merged), (False, False))
        self.assertEqual((_git(self.cwd, "branch", "--show-current"), _git(self.cwd, "rev-parse", "main")),
                         ("main", self.base))
        self.assertEqual((_git(self.cwd, "status", "--porcelain"), _git(self.cwd, "worktree", "list",
                                                                         "--porcelain").count("worktree ")), ("", 1))

    def test_a_failed_branch_probe_after_publishing_never_switches(self) -> None:
        mod = sys.modules["factonio.adapters.forges.local"]
        real = mod.run_git_ro
        probes: list[str] = []

        def second_probe_fails(args: list[str], **kw: Any) -> subprocess.CompletedProcess:
            if args[0] == "symbolic-ref":
                probes.append(args[0])
                if len(probes) > 1:
                    return subprocess.CompletedProcess(args, 128, "", "timed out after 30 seconds")
            return real(args, **kw)

        with mock.patch.object(mod, "run_git_ro", second_probe_fails):
            res = self._land("merge")
        self.assertEqual((res.ok, res.merged, _git(self.cwd, "rev-parse", "main")), (True, True, res.landed_sha))
        self.assertTrue(res.error.startswith("landed, but could not determine checkout branch: git symbolic-ref "
                                             "failed: timed out after 30 seconds"), res.error)
        self.assertEqual(_git(self.cwd, "branch", "--show-current"), "main")

    def _feature_adds(self, files: dict[str, str]) -> None:
        _git(self.cwd, "switch", "-q", "feat/x")
        self.head = _commit(self.cwd, files, "feature adds paths")
        _git(self.cwd, "switch", "-q", "main")

    def test_ignored_paths_the_landing_would_overwrite_refuse_before_publishing(self) -> None:
        cases = {  # ignored operator entry -> path the feature newly tracks
            "secret.env": {"secret.env": "tracked feature\n"},
            "cache/data.bin": {"cache": "now a file\n"},
            "conf": {"conf/app.ini": "now a directory\n"},
        }
        for start in ("main", "other"):
            for ignored, files in cases.items():
                with self.subTest(start=start, ignored=ignored):
                    self.setUp()
                    self._feature_adds(files)
                    if start == "other":
                        _git(self.cwd, "switch", "-q", "-c", "other")
                    (self.cwd / ".git" / "info" / "exclude").write_text(ignored.split("/")[0] + "\n", encoding="utf-8")
                    (self.cwd / ignored).parent.mkdir(exist_ok=True)
                    (self.cwd / ignored).write_text("operator secret\n", encoding="utf-8")
                    head = _git(self.cwd, "rev-parse", "HEAD")
                    res = self._land("merge", delete_branch=True)
                    self.assertEqual((res.ok, res.merged, res.refused, res.landed_sha), (False, False, True, None))
                    self.assertIn(f"would overwrite the untracked or ignored path {ignored.split('/')[0]!r}", res.error)
                    self.assertEqual((_git(self.cwd, "rev-parse", "main"), _git(self.cwd, "rev-parse", "HEAD"),
                                      _git(self.cwd, "rev-parse", "feat/x")), (self.base, head, self.head))
                    self.assertEqual((_git(self.cwd, "branch", "--show-current"),
                                      _git(self.cwd, "diff", "--cached", "--name-only")), (start, ""))
                    self.assertEqual((self.cwd / ignored).read_text(encoding="utf-8"), "operator secret\n")

    def test_harmless_ignored_files_still_land_cleanly(self) -> None:
        for start in ("main", "other"):
            with self.subTest(start=start):
                self.setUp()
                self._feature_adds({"new.txt": "verified feature\n", "pkg/mod.py": "x = 1\n"})
                if start == "other":
                    _git(self.cwd, "switch", "-q", "-c", "other")
                (self.cwd / ".git" / "info" / "exclude").write_text("*.log\n.venv/\n", encoding="utf-8")
                (self.cwd / "scratch.log").write_text("ignored\n", encoding="utf-8")
                (self.cwd / ".venv").mkdir()
                (self.cwd / ".venv" / "cfg").write_text("venv\n", encoding="utf-8")
                res = self._land("merge")
                self.assertEqual((res.ok, res.merged, res.error), (True, True, None))
                self.assertEqual((_git(self.cwd, "rev-parse", "HEAD"), _git(self.cwd, "status", "--porcelain")),
                                 (res.landed_sha, ""))
                self.assertEqual(((self.cwd / "scratch.log").read_text(encoding="utf-8"),
                                  (self.cwd / ".venv" / "cfg").read_text(encoding="utf-8")), ("ignored\n", "venv\n"))

    def test_feature_checkout_refusals_restore_the_checkout(self) -> None:
        _git(self.cwd, "switch", "-q", "feat/x")
        (self.cwd / "a.txt").write_text("dirty\n", encoding="utf-8")
        self.assertIn("uncommitted changes", self._land("merge").error)
        _git(self.cwd, "checkout", "--", "a.txt")
        self.assertIn("HEAD drift", self._land("merge", sha=SHA).error)
        self.assertIn("does not exist", self.local.land_change(LandReq(
            self.repo, "feat/x", self.head, "merge", base_branch="nope", checkout=self.cwd)).error)
        real = sys.modules["factonio.adapters.forges.local"]._git

        def failing_commit(cwd: Path, args: list[str], what: str) -> str:
            if args[0] == "commit":
                raise ForgeError("git commit failed: hook rejected")
            return real(cwd, args, what)

        with mock.patch("factonio.adapters.forges.local._git", failing_commit):
            res = self._land("squash", delete_branch=True)
        self.assertIn("'main' and the checkout were left untouched", res.error)
        self.assertEqual((_git(self.cwd, "branch", "--show-current"), _git(self.cwd, "rev-parse", "main")),
                         ("feat/x", self.base))
        self.assertEqual((_git(self.cwd, "rev-parse", "feat/x"), _git(self.cwd, "status", "--porcelain")),
                         (self.head, ""))
        _git(self.cwd, "switch", "-q", "main")
        _commit(self.cwd, {"a.txt": "conflict\n"}, "main conflicts")
        moved = _git(self.cwd, "rev-parse", "main")
        _git(self.cwd, "switch", "-q", "feat/x")
        self.assertIn("does not merge cleanly", self._land("merge").error)
        self.assertEqual((_git(self.cwd, "branch", "--show-current"), _git(self.cwd, "rev-parse", "HEAD")),
                         ("feat/x", self.head))
        self.assertEqual(_git(self.cwd, "rev-parse", "main"), moved)
        self.assertEqual(_git(self.cwd, "status", "--porcelain"), "")

    def test_land_refusals_leave_the_checkout_untouched(self) -> None:
        (self.cwd / "a.txt").write_text("dirty\n", encoding="utf-8")
        self.assertIn("uncommitted changes", self._land("merge").error)
        _git(self.cwd, "checkout", "--", "a.txt")
        self.assertIn("HEAD drift", self._land("merge", sha=SHA).error)
        self.assertIn("base_branch is required", self.local.land_change(
            LandReq(self.repo, "feat/x", self.head, "merge", checkout=self.cwd)).error)
        self.assertIn("onto itself", self.local.land_change(
            LandReq(self.repo, "main", self.base, "merge", base_branch="main", checkout=self.cwd)).error)
        self._advance_main()
        self.assertIn("not a fast-forward", self._land("fast-forward").error)
        _git(self.cwd, "reset", "-q", "--hard", self.base)
        self.assertIn("method must be one of", self._land("octopus").error)
        self.assertEqual(_git(self.cwd, "rev-parse", "HEAD"), self.base)
        self.assertTrue(self._land("merge").ok)
        self.assertIn("already merged", self._land("merge").error)
        self.assertEqual(self.local.inspect_change(self.repo, "feat/x", checkout=self.cwd).state, "merged")

    def test_a_squash_or_cherry_pick_copy_already_on_base_lands_as_a_no_op(self) -> None:
        self._advance_main()
        landed = self._land("squash")
        self.assertTrue(landed.ok, landed.error)
        for method in ("squash", "rebase"):  # the replay publishes nothing and reports the current base tip
            again = self._land(method)
            self.assertEqual((again.ok, again.merged, again.landed_sha, again.error),
                             (True, True, landed.landed_sha, None))
            self.assertEqual(_git(self.cwd, "rev-parse", "main"), landed.landed_sha)
        merged = self._land("merge")  # a merge commit records ancestry, so it is never a no-op
        self.assertTrue(merged.ok, merged.error)
        self.assertEqual(_git(self.cwd, "rev-parse", "main^2"), self.head)

    def test_a_landed_copy_replay_honors_delete_branch(self) -> None:
        self._advance_main()
        self.assertTrue(self._land("squash").ok)
        wt = self.cwd.parent / "wt"
        _git(self.cwd, "worktree", "add", "-q", str(wt), "feat/x")
        held = self._land("squash", delete_branch=True)  # guarded compare-and-delete: a checked-out branch stays
        self.assertEqual((held.ok, held.merged, held.error),
                         (True, True, "landed, but branch 'feat/x' is checked out in a worktree"))
        self.assertEqual(_git(self.cwd, "rev-parse", "feat/x"), self.head)
        _git(self.cwd, "worktree", "remove", str(wt))
        kept = self._land("squash")
        self.assertEqual((kept.ok, kept.error, _git(self.cwd, "rev-parse", "feat/x")), (True, None, self.head))
        done = self._land("squash", delete_branch=True)
        self.assertEqual((done.ok, done.merged, done.error), (True, True, None))
        self.assertEqual(_git(self.cwd, "for-each-ref", "refs/heads/feat/x"), "")

    def test_a_landed_copy_replay_moves_a_checkout_still_on_the_branch_then_deletes_it(self) -> None:
        _commit(self.cwd, {"new.txt": "main\n"}, "main adds new.txt")
        landed = self._land("squash")
        self.assertTrue(landed.ok, landed.error)
        _git(self.cwd, "switch", "-q", "feat/x")
        (self.cwd / ".git" / "info" / "exclude").write_text("new.txt\n", encoding="utf-8")
        (self.cwd / "new.txt").write_text("local only\n", encoding="utf-8")  # ignored: the precheck sees no edit
        held = self._land("squash", delete_branch=True)  # the switch would overwrite new.txt: collision first
        self.assertEqual((held.ok, held.merged), (True, True), held.error)
        self.assertEqual(held.error, "landed, but the checkout was not moved onto 'main': untracked or ignored path "
                                     "'new.txt' is in the way; branch 'feat/x' is checked out in a worktree")
        self.assertEqual((self.cwd / "new.txt").read_text(encoding="utf-8"), "local only\n")
        self.assertEqual((_git(self.cwd, "branch", "--show-current"), _git(self.cwd, "rev-parse", "feat/x")),
                         ("feat/x", self.head))
        kept = self._land("squash")  # without deletion the checkout is left on the branch
        self.assertEqual((kept.ok, kept.error, _git(self.cwd, "branch", "--show-current")), (True, None, "feat/x"))
        (self.cwd / "new.txt").unlink()
        done = self._land("squash", delete_branch=True)
        self.assertEqual((done.ok, done.merged, done.landed_sha, done.error), (True, True, landed.landed_sha, None))
        self.assertEqual((_git(self.cwd, "branch", "--show-current"), _git(self.cwd, "rev-parse", "main")),
                         ("main", landed.landed_sha))
        self.assertEqual((self.cwd / "new.txt").read_text(encoding="utf-8"), "main\n")
        self.assertEqual(_git(self.cwd, "status", "--porcelain"), "")
        self.assertEqual(_git(self.cwd, "for-each-ref", "refs/heads/feat/x"), "")

    def test_a_branch_without_changes_of_its_own_is_never_a_landed_copy(self) -> None:
        _git(self.cwd, "switch", "-q", "feat/x")
        _git(self.cwd, "reset", "-q", "--hard", self.base)
        _git(self.cwd, "commit", "-q", "--allow-empty", "-m", "empty")
        self.head = _git(self.cwd, "rev-parse", "HEAD")
        _git(self.cwd, "switch", "-q", "main")
        self._advance_main()
        self.assertIn("git commit failed", self._land("squash").error)
        self.assertIn("cherry-pick", self._land("rebase").error)
        _git(self.cwd, "reset", "-q", "--hard", self.base)
        ff = self._land("rebase")  # a fast-forward still moves the base onto the branch
        self.assertEqual((ff.ok, ff.landed_sha), (True, self.head))

    def test_an_untracked_file_colliding_with_the_change_refuses_before_publishing(self) -> None:
        _git(self.cwd, "switch", "-q", "feat/x")
        self.head = _commit(self.cwd, {"new.txt": "verified feature\n"}, "add new.txt")
        _git(self.cwd, "switch", "-q", "main")
        (self.cwd / "new.txt").write_text("operator untracked work\n", encoding="utf-8")
        res = self._land("merge", delete_branch=True)
        self.assertEqual((res.ok, res.merged, res.landed_sha), (False, False, None))
        self.assertIn("uncommitted changes", res.error)
        self.assertEqual((_git(self.cwd, "rev-parse", "main"), _git(self.cwd, "rev-parse", "feat/x")),
                         (self.base, self.head))
        self.assertEqual(_git(self.cwd, "status", "--porcelain"), "?? new.txt")
        self.assertEqual((self.cwd / "new.txt").read_text(encoding="utf-8"), "operator untracked work\n")
        (self.cwd / "new.txt").unlink()
        (self.cwd / ".git" / "info" / "exclude").write_text("*.log\n", encoding="utf-8")
        (self.cwd / "scratch.log").write_text("ignored\n", encoding="utf-8")
        res = self._land("merge")
        self.assertEqual((res.ok, res.merged, res.error), (True, True, None))
        self.assertEqual((_git(self.cwd, "show", "main:new.txt"), _git(self.cwd, "status", "--porcelain")),
                         ("verified feature", ""))
        self.assertEqual((self.cwd / "scratch.log").read_text(encoding="utf-8"), "ignored\n")

    def test_the_untracked_collision_guard_ignores_status_show_untracked_files(self) -> None:
        _git(self.cwd, "switch", "-q", "feat/x")
        self.head = _commit(self.cwd, {"new.txt": "verified feature\n"}, "add new.txt")
        _git(self.cwd, "switch", "-q", "main")
        _git(self.cwd, "config", "status.showUntrackedFiles", "no")
        (self.cwd / "new.txt").write_text("operator untracked work\n", encoding="utf-8")
        res = self._land("merge")
        self.assertEqual((res.ok, res.merged, res.refused, res.state), (False, False, True, "REFUSED"))
        self.assertIn("uncommitted changes", res.error)
        self.assertEqual((_git(self.cwd, "rev-parse", "main"), _git(self.cwd, "rev-parse", "HEAD"),
                          _git(self.cwd, "rev-parse", "feat/x")), (self.base, self.base, self.head))
        self.assertEqual(_git(self.cwd, "status", "--porcelain=v1", "--untracked-files=all"), "?? new.txt")
        self.assertEqual(_git(self.cwd, "diff", "--cached", "--name-only"), "")
        self.assertEqual((self.cwd / "new.txt").read_text(encoding="utf-8"), "operator untracked work\n")

    def test_a_failed_landing_leaves_the_base_untouched(self) -> None:
        real = sys.modules["factonio.adapters.forges.local"]._git

        def failing_commit(cwd: Path, args: list[str], what: str) -> str:
            if args[0] == "commit":
                raise ForgeError("git commit failed: hook rejected")
            return real(cwd, args, what)

        with mock.patch("factonio.adapters.forges.local._git", failing_commit):
            res = self._land("squash")
        self.assertFalse(res.ok)
        self.assertIn("'main' and the checkout were left untouched", res.error)
        self.assertEqual(_git(self.cwd, "rev-parse", "HEAD"), self.base)
        self.assertEqual(_git(self.cwd, "status", "--porcelain", "--untracked-files=no"), "")

    def test_close_deletes_only_on_request(self) -> None:
        def close(**kw: Any) -> Any:
            return self.local.close_change(CloseChangeReq(self.repo, "feat/x", "abandoned", checkout=self.cwd, **kw))

        self.assertIn("pass delete_branch=True", close().error)
        self.assertIn("HEAD drift", close(delete_branch=True, expected_head_sha=SHA).error)
        res = close(delete_branch=True, expected_head_sha=self.head)
        self.assertEqual((res.ok, res.closed, res.head_sha), (True, True, self.head))
        again = close(delete_branch=True)
        self.assertEqual((again.ok, again.already_closed), (True, True))
        _git(self.cwd, "branch", "feat/y", self.head)
        mod = sys.modules["factonio.adapters.forges.local"]
        real = mod.run_git_ro

        def failing_rev_parse(args: list[str], **kw: Any) -> subprocess.CompletedProcess:
            if "--verify" in args:
                return subprocess.CompletedProcess(args, 128, "", "timed out after 30 seconds")
            return real(args, **kw)

        with mock.patch.object(mod, "run_git_ro", failing_rev_parse):
            res = self.local.close_change(CloseChangeReq(self.repo, "feat/y", "abandoned", checkout=self.cwd,
                                                         delete_branch=True))
        self.assertEqual((res.ok, res.closed, res.already_closed), (False, False, False))
        self.assertIn("timed out after 30 seconds", res.error)
        self.assertEqual(_git(self.cwd, "rev-parse", "feat/y"), self.head)
        self.assertIsNone(self.local.retarget_change(self.repo, "feat/x", "main"))
        self.assertEqual([self.local.source_branch_exists(self.repo, b, checkout=self.cwd) for b in ("main", "gone")],
                         [True, False])
        self.assertIsNone(self.local.source_branch_protected(self.repo, "main"))
        with self.assertRaises(ValueError):
            self.local.retarget_change(self.repo, "feat/x", "-x")


    def test_untracked_managed_worktrees_never_block_landing(self) -> None:
        _git(self.cwd, "worktree", "add", "-q", "-b", "card/t_abc", str(self.cwd / ".worktrees" / "t_abc"), "main")
        (self.cwd / ".worktrees" / "t_abc" / "wip.txt").write_text("card work\n", encoding="utf-8")
        (self.cwd / ".worktrees" / "stray.txt").write_text("stray\n", encoding="utf-8")
        res = self._land("merge", delete_branch=True)
        self.assertEqual((res.ok, res.merged, res.error), (True, True, None))
        self.assertEqual((_git(self.cwd, "rev-parse", "main"), _git(self.cwd, "show", "main:a.txt")),
                         (res.landed_sha, "a2"))
        self.assertEqual(_git(self.cwd, "status", "--porcelain"), "?? .worktrees/")
        self.assertEqual((self.cwd / ".worktrees" / "t_abc" / "wip.txt").read_text(encoding="utf-8"), "card work\n")
        self.assertIn(str(self.cwd / ".worktrees" / "t_abc"), _git(self.cwd, "worktree", "list"))

    def test_only_untracked_top_level_worktrees_are_tolerated(self) -> None:
        for rel, stage in ((".worktreesx", False), (".worktrees-old/f", False), ("sub/.worktrees/f", False),
                           (".worktrees/f", True)):
            with self.subTest(rel=rel, stage=stage):
                (self.cwd / ".worktrees" / "t_abc").mkdir(parents=True, exist_ok=True)
                (self.cwd / ".worktrees" / "t_abc" / "x").write_text("x\n", encoding="utf-8")
                path = self.cwd / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("operator work\n", encoding="utf-8")
                if stage:
                    _git(self.cwd, "add", "--", rel)
                res = self._land("merge")
                self.assertEqual((res.ok, res.merged, res.landed_sha), (False, False, None))
                self.assertIn("the checkout has uncommitted changes", res.error)
                self.assertEqual((_git(self.cwd, "rev-parse", "main"), _git(self.cwd, "rev-parse", "feat/x")),
                                 (self.base, self.head))
                self.assertEqual(path.read_text(encoding="utf-8"), "operator work\n")
                if stage:
                    _git(self.cwd, "rm", "-q", "--cached", "--", rel)
                path.unlink()
                if "/" in rel and not rel.startswith(".worktrees/"):
                    shutil.rmtree(self.cwd / rel.split("/")[0])
        self.assertEqual(self._land("merge").ok, True)

    def test_incoming_worktrees_path_still_collides_with_untracked_files(self) -> None:
        _git(self.cwd, "switch", "-q", "feat/x")
        self.head = _commit(self.cwd, {".worktrees/keep.txt": "verified\n"}, "track a .worktrees file")
        _git(self.cwd, "switch", "-q", "main")
        (self.cwd / ".worktrees").mkdir()
        (self.cwd / ".worktrees" / "keep.txt").write_text("operator untracked\n", encoding="utf-8")
        res = self._land("merge")
        self.assertEqual((res.ok, res.merged), (False, False))
        self.assertIn("would overwrite the untracked or ignored path '.worktrees/keep.txt'", res.error)
        self.assertEqual(_git(self.cwd, "rev-parse", "main"), self.base)
        self.assertEqual((self.cwd / ".worktrees" / "keep.txt").read_text(encoding="utf-8"), "operator untracked\n")


if __name__ == "__main__":
    unittest.main()
