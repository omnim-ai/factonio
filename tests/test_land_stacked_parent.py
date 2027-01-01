"""#737: exercise public land_change against a disposable, stateful gh fixture."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests._env import PLUGIN_ROOT, init_land_stores

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

REPO = "acme/sample"
PARENT = "stack/parent"


def pull(number: int, branch: str, base: str, sha: str) -> dict[str, Any]:
    page = {"hasNextPage": False, "endCursor": None}
    check = {"__typename": "CheckRun", "name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}
    rollup = {"state": "SUCCESS", "contexts": {"pageInfo": page, "nodes": [check]}}
    return {
        "number": number, "url": f"https://github.com/{REPO}/pull/{number}", "title": f"PR {number}",
        "state": "OPEN", "isDraft": False, "isCrossRepository": False,
        "headRepository": {"nameWithOwner": REPO, "name": "sample"}, "headRepositoryOwner": {"login": "acme"},
        "headRefName": branch, "baseRefName": base, "headRefOid": sha,
        "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "APPROVED",
        "reviewThreads": {"pageInfo": page, "nodes": []},
        "commits": {"nodes": [{"commit": {"oid": sha, "statusCheckRollup": rollup}}]},
    }


class TestLandStackedParent(unittest.TestCase):
    def test_725_lands_without_closing_730_or_731(self) -> None:
        from factonio.foundation.git_cli import use_runner
        from factonio.foundation.store_kanban import resolve_kanban_db_path
        from factonio.repos import land_change
        from factonio.trail.store import resolve_db_path

        prs = {725: pull(725, PARENT, "main", "a" * 40),
               730: pull(730, "stack/one", PARENT, "b" * 40),
               731: pull(731, "stack/two", PARENT, "c" * 40)}
        closed: list[int] = []

        def gh(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
            self.assertEqual(argv[0], "gh")
            args = argv[1:]
            data: Any = None
            if args[:2] == ["api", "graphql"]:
                number = next(int(a.split("=")[1]) for a in args if a.startswith("number="))
                repo = {"defaultBranchRef": {"name": "main"}, "pullRequest": prs[number]}
                data = {"data": {"repository": repo}}
            elif args[:2] == ["pr", "merge"]:
                self.assertEqual(args[2], "725")
                self.assertEqual(args[args.index("--match-head-commit") + 1], prs[725]["headRefOid"])
                self.assertEqual(prs[725]["state"], "OPEN")
                prs[725].update(state="MERGED", mergedAt="2026-12-23T12:00:00Z", mergeCommit={"oid": "d" * 40})
                if "--delete-branch" in args:
                    # The reported forge behavior: removing a base closes every still-open dependent PR.
                    for n, pr in prs.items():
                        if pr["state"] == "OPEN" and pr["baseRefName"] == PARENT:
                            pr["state"] = "CLOSED"
                            closed.append(n)
            elif args[:2] == ["pr", "list"]:
                base = args[args.index("--base") + 1] if "--base" in args else None
                data = [pr for pr in prs.values() if pr["state"] == "OPEN" and base in (None, pr["baseRefName"])]
            elif args[:2] == ["pr", "view"]:
                data = prs[int(args[2])]
            elif args[:2] == ["pr", "edit"]:
                child = prs[int(args[2])]
                self.assertEqual(child["state"], "OPEN")
                child["baseRefName"] = args[args.index("--base") + 1]
            else:
                self.fail(f"unexpected forge command: {argv}")
            return subprocess.CompletedProcess(argv, 0, "" if data is None else json.dumps(data), "")

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / ".hermes"
            home.mkdir()
            with patch.dict(os.environ, HOME=tmp, HERMES_HOME=str(home), HERMES_KANBAN_BOARD="default",
                            HERMES_KANBAN_DB=str(home / "kanban.db"), XDG_CACHE_HOME=str(home / "cache"),
                            HERMES_KANBAN_WORKSPACES_ROOT=str(home / "workspaces")):
                self.assertTrue(resolve_db_path(None).is_relative_to(home))
                self.assertTrue(resolve_kanban_db_path().is_relative_to(home))
                init_land_stores()  # No Cards for either child: only the forge knows about them.
                from tests.test_merge_method_and_ask_defaults import _register
                from tests._repo_fixtures import seed_review
                _register(home, REPO, checkout=False)
                seed_review("t-parent", {"code": "t_c", "behavior": "t_b"}, repository=REPO, change=725,
                            head="a" * 40, verdicts={"code": "pass", "behavior": "pass"})
                with use_runner(gh):
                    result = land_change(REPO, 725, expected_head_sha="a" * 40, delete_branch=True)
        self.assertTrue(result["merged"], result)
        self.assertEqual(prs[725]["state"], "MERGED")
        self.assertEqual(closed, [], f"landing #725 closed open stacked children: {closed}")
        self.assertEqual({n: (prs[n]["state"], prs[n]["baseRefName"]) for n in (730, 731)},
                         {730: ("OPEN", "main"), 731: ("OPEN", "main")})


if __name__ == "__main__":
    unittest.main()
