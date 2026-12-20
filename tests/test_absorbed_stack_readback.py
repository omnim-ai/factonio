"""Missing parent merge evidence must not confer a second landing (#652)."""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest import mock

from tests._repo_fixtures import _cli
from tests.test_absorbed_stack import REPO, WS, _seed, _Stack, _world


class TestParentReadback(unittest.TestCase):
    def test_merged_without_parent_commit_lands_only_the_parent(self) -> None:
        with _world() as home:
            stack = _Stack(self, home)
            _seed(stack.head, [("child", 7, stack.fx.child_sha, "feat/parent")])

            def forge(args: list[str], **kwargs: Any) -> Any:
                response = stack.forge(args, **kwargs)
                if args[:3] == ["pr", "merge", "5"]:
                    # The merge succeeded, but the subsequent MERGED readback has no commit.
                    stack.nodes[5]["mergeCommit"] = None
                return response

            cli = _cli()
            with mock.patch("factonio.repos._run_gh", forge), mock.patch("factonio.adapters.forges.github.run_gh", forge):
                rc, out, err = cli("land-change", REPO, "5", "--expected-head-sha", stack.head, "--method", "squash",
                                   "--workstream", WS, "--json")
                self.assertEqual(rc, 0, (out, err))
                result = json.loads(out)
                self.assertTrue(result["merged"], result)
                self.assertEqual(result["verified_head_sha"], stack.head)
                self.assertIsNone(result["landed_sha"])
                rc, out, err = cli("trail", "--workstream", WS, "--json")
                self.assertEqual(rc, 0, (out, err))
                landed = sorted(d["evidence"]["change_id"] for d in json.loads(out)["decisions"]
                                if d["decision"] == "land_change" and d["result"] == "merged")
                self.assertIn(5, landed)
                self.assertEqual(landed, [5])
                self.assertFalse(result.get("absorbed_changes"))
                detail = stack.detail()
                self.assertEqual((detail["status"], detail["done_units"]), ("waiting", 1))
