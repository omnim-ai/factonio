"""A failed read of an open PR must not cause another push and create (#949)."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import PublishFixture, _cli, _git_env, _trail_rows


class TestDirectPublishReadback(unittest.TestCase):
    def test_retry_after_first_readback_fails(self) -> None:
        from factonio import repos

        with isolated_hermes_home(stores=True) as home, _git_env():
            fx = PublishFixture(home)
            argv = ("publish-change", "acme/sample", "feat/x", "--expected-head-sha", fx.sha,
                    "--title", "Add x", "--body", "Why", "--workstream", "t-pub", "--json")
            url = "https://github.com/acme/sample/pull/42"
            opened: list[dict[str, Any]] = []
            creates: list[str] = []
            reading_fails = True

            def github(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                if args[:2] == ["pr", "create"]:
                    creates.append(args[args.index("--head") + 1])
                    if opened:
                        return subprocess.CompletedProcess(args, 1, "", "pull request already exists")
                    self.assertEqual(fx.origin_ref("feat/x"), fx.sha)
                    opened.append({
                        "number": 42, "url": url, "state": "OPEN", "isDraft": "--draft" in args,
                        "baseRefName": args[args.index("--base") + 1], "headRefName": creates[0],
                        "headRefOid": fx.sha, "isCrossRepository": False,
                        "headRepository": {"name": "sample", "nameWithOwner": "acme/sample"},
                        "headRepositoryOwner": {"login": "acme"}, "title": args[args.index("--title") + 1],
                        "body": Path(args[args.index("--body-file") + 1]).read_text(encoding="utf-8"),
                    })
                    return subprocess.CompletedProcess(args, 0, url + "\n", "")
                if args[:2] == ["pr", "list"]:
                    return subprocess.CompletedProcess(args, 0, json.dumps(opened), "")
                if args[:2] == ["pr", "view"]:
                    if reading_fails or not opened:
                        return subprocess.CompletedProcess(args, 1, "", "readback unavailable")
                    return subprocess.CompletedProcess(args, 0, json.dumps(opened[0]), "")
                raise AssertionError(f"unexpected forge command: {args}")

            with mock.patch.object(repos, "_run_gh", github), mock.patch.object(
                repos, "_run_git", wraps=repos._run_git,
            ) as git:
                code, out, err = _cli()(*argv)
                self.assertEqual(code, 1, (out, err))
                self.assertEqual(json.loads(out)["check"], "readback_failed")
                self.assertEqual(len(opened), 1)
                first, = _trail_rows("publish_change", "t-pub")
                self.assertEqual(first["result"], "error")
                reading_fails = False
                code, out, err = _cli()(*argv)

            rows = _trail_rows("publish_change", "t-pub")
            published = [r["evidence"]["change_id"] for r in rows if r["result"] == "published"]
            pushes = sum(call.args[0][0] == "push" for call in git.call_args_list)
            result = json.loads(out)
            self.assertEqual((pushes, creates, code, published), (1, ["feat/x"], 0, [42]), result.get("check"))
            self.assertEqual((result["published"], result["change_id"], result["url"]), (True, 42, url))
            self.assertIn(first, rows)
