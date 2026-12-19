"""A child merged into the verified parent is delivered by the parent squash (#620)."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from tests._env import isolated_hermes_home
from tests._repo_fixtures import _cli, _commit, _complete, _git, _git_env, _proc, known_workstream
from tests.test_stacked_prs import StackFixture, StackGh, _pr_node, _register
from tests.test_workstream_done import _client

REPO = "acme/sample"
WS = "acme-sample-absorption"


def _cards(parent: str, child: str) -> None:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio import trail

    known_workstream(WS)
    header = f"- Repository: `{REPO}`\n"

    def card(title: str, body: str, phase: str) -> str:
        with connect_closing() as conn:
            return kb.create_task(conn, title=title, body=header + body, assignee="factonio", tenant=WS,
                                  skills=[f"factonio:{phase}"])

    _complete(card("[define] Plan", "", "define"), None, planned_units=2)
    for unit, number, sha, base in (("parent", 5, parent, "main"), ("child", 7, child, "feat/parent")):
        body = f"- Unit: `{unit}`\n- Target base branch: `{base}`\n"
        if unit == "child":
            body += f"- Stack parent Change: `{REPO}#5`\n"
        _complete(card(f"[build] {unit}", body, "build"), None, repo=REPO, unit=unit, branch=f"feat/{unit}",
                  base_branch=base, head_sha=sha, pr_number=number, published_pr=f"https://github.com/{REPO}/pull/{number}")
    checks = {}
    for kind in ("code", "behavior"):
        check = card(f"[verify:{kind}] {REPO}#5", f"- Unit: `parent`\n- Expected HEAD SHA: `{parent}`\n", f"verify-{kind}")
        _complete(check, "pass", head_sha=parent)
        checks[f"verify_{kind}_task_id"] = check
    trail.log_decision("spawn_verify", workstream=WS, repo_slug="acme-sample", phase="verify", why="spawned",
                       evidence={"pr_number": 5, "head_sha": parent, **checks}, result="spawned")


class TestAbsorbedStack(unittest.TestCase):
    def test_parent_squash_delivers_both_units(self) -> None:
        with isolated_hermes_home(stores=True) as home, _git_env():
            fx = StackFixture(home)
            _register(fx.local)
            _git(fx.seed, "checkout", "-q", "feat/parent")
            _git(fx.seed, "merge", "-q", "--no-ff", "-m", "Merge #7", "feat/child")
            merge = _git(fx.seed, "rev-parse", "HEAD")
            head = _commit(fx.seed, {"last.txt": "parent follow-up\n"}, "after child")
            _git(fx.seed, "push", "-q", "origin", "feat/parent")
            _git(fx.local, "fetch", "-q", "origin")
            _git(fx.local, "merge-base", "--is-ancestor", merge, head)
            _cards(head, fx.child_sha)
            parent = _pr_node(5, "feat/parent", head, "main")
            child = _pr_node(7, "feat/child", fx.child_sha, "feat/parent", "MERGED")
            parent.update(isCrossRepository=False)
            child.update(isCrossRepository=False, mergedAt="2026-12-17T10:00:00Z", mergeCommit={"oid": merge})
            gh = StackGh({5: parent, 7: child}, views={5: parent, 7: child}, children=[child])

            def forge(args, **kwargs):
                if args[:2] == ["pr", "merge"]:
                    self.assertEqual(args[2], "5")
                    self.assertIn(head, args)
                    fx.squash_merge_parent()
                    squash = _git(fx.seed, "rev-parse", "main~1")
                    self.assertEqual(_git(fx.seed, "rev-parse", squash + "^{tree}"),
                                     _git(fx.seed, "rev-parse", head + "^{tree}"))
                    gh.views[5] = dict(parent, state="MERGED", mergedAt="2026-12-17T11:00:00Z",
                                       mergeCommit={"oid": squash})
                    gh.prs[5] = gh.views[5]
                if args[:2] == ["pr", "list"] and "open" in args:
                    return _proc("[]")
                return gh(args, **kwargs)

            with mock.patch("factonio.repos._run_gh", forge), mock.patch("factonio.adapters.forges.github.run_gh", forge):
                cli = _cli()
                rc, out, err = cli("land-change", REPO, "5", "--expected-head-sha", head, "--method", "squash",
                                   "--workstream", WS, "--json")
                self.assertEqual(rc, 0, (out, err))
                self.assertTrue(json.loads(out)["merged"], out)
                rc, out, err = cli("trail", "--workstream", WS, "--json")
                self.assertEqual(rc, 0, (out, err))
                landed = [d["evidence"]["change_id"] for d in json.loads(out)["decisions"]
                          if d["decision"] == "land_change" and d["result"] == "merged"]
                self.assertIn(5, landed)
                with _client() as client:
                    result = client.get(f"/api/plugins/factonio/v2/workstreams/{WS}")
                self.assertEqual(result.status_code, 200, result.text)
                detail = result.json()
                self.assertEqual((detail["status"], detail["done_units"]), ("done", 2))
                self.assertEqual([u["state"] for u in detail["units"]], ["merged", "merged"])
                self.assertCountEqual(landed, [5, 7])
