"""Publishing and landing use the whole change, the actual request and live evidence."""

from __future__ import annotations

import json
import subprocess
import unittest
from unittest.mock import patch

from factonio import ledger
from factonio.ledger.landings import landings
from tests._promise_world import Work, World, world


class TestDelivery(unittest.TestCase):
    def change(self) -> tuple[World, Work]:
        w: World = self.enterContext(world(hosted=True))
        j = w.start()
        self.assertTrue(j.build()["ok"])
        j.review()
        self.assertTrue(j.publish()["published"])
        return w, j

    def shared(self) -> tuple[World, Work]:
        w: World = self.enterContext(world(hosted=True))
        j = w.start(mode="feature")
        self.assertTrue(j.define(units=("value", "other"))["ok"])
        self.assertTrue(j.spawn_build(unit="other")["ok"])
        self.assertTrue(j.build()["ok"])
        branch = j.branch
        self.assertTrue(j.spawn_build("Value", "Set value.", unit="value")["ok"])
        self.assertTrue(j.build(same_as=j.head, branch=branch)["ok"])
        j.branch = branch
        return w, j

    def test_unreviewed_branch(self) -> None:
        w, j = self.shared()
        j.review(unit="value")
        assert w.forge
        self.assertFalse(j.publish().get("published"), w.forge.opened())
        self.assertEqual(w.forge.pushes(j.branch), 0)

    def test_shared_branch(self) -> None:
        w, j = self.shared()
        branch = j.branch
        j.review(unit="other", code="reject")
        j.review(unit="value")
        assert w.forge
        published = j.publish().get("published")
        self.assertEqual((published, w.forge.opened()), (False, []))
        self.assertNotIn("question_id", j.agent("publish"))
        self.assertFalse(j.publish(None, "--draft").get("published"))
        self.assertEqual(w.forge.pushes(branch), 0)
        w.tick()
        self.assertNotIn("publish_change", [a["kind"] for a in w.asks(j.id)])
        self.assertTrue(w.offers(j.id, "rejection")["accept"].press("Known and harmless.").taken)
        asked = j.agent("publish")["question_id"]
        question = next(e.data for e in ledger.read(j.id) if e.id == asked)
        self.assertNotIn("Local review passed", question["why"])
        self.assertNotIn(j.head, question["why"])
        self.assertEqual(w.press(w.ask("decide", j.id, option="publish"))[0], 201)
        self.assertEqual(w.forge.opened(), [41])

    def test_missing_review(self) -> None:
        w: World = self.enterContext(world(hosted=True, publish_policy="auto"))
        j = w.start(mode="feature")
        self.assertTrue(j.define(units=("value", "other"))["ok"])
        self.assertTrue(j.spawn_build(unit="other")["ok"])
        self.assertTrue(j.build(opens_pr=True)["ok"])
        self.assertTrue(j.spawn_build("Value", "Set value.", unit="value", change_id=j.change)["ok"])
        self.assertTrue(j.build(files={"more.py": "MORE = 1\n"})["ok"])
        j.review(unit="value")
        w.tick()
        self.assertNotIn("land_change", [a["kind"] for a in w.asks(j.id)])
        self.assertFalse(j.land().get("merged"))
        j.review(unit="other")
        w.tick()
        self.assertTrue(j.land()["merged"])

    def test_queue_exit(self) -> None:
        w, j = self.change()
        assert w.forge
        w.forge.set(ignore_merge=True)
        self.assertTrue(j.land()["queued"])
        w.forge.set(ignore_merge=False)
        # The fake accepts the merge without moving main, but supplies neither queue field.
        self.assertTrue(j.land()["queued"])
        with w.later(hours=30), patch("factonio.repos.publish_merge._github_queued", return_value=False):
            again = j.land()
        self.assertTrue(again.get("refused"), (again.get("queued"), w.forge.did("pr", "merge")))
        self.assertIn("left the merge queue without landing", again["error"])
        self.assertEqual(landings()[0]["result"], "refused")
        self.assertTrue(j.land()["merged"])
        self.assertEqual(w.forge.did("pr", "merge"), 2)

    def test_options(self) -> None:
        w, j = self.change()
        assert w.forge
        w.forge.set(ignore_merge=True, lose_reply=True)
        self.assertFalse(j.land(None, "--method", "squash")["merged"])
        w.forge.set(ignore_merge=False, lose_reply=False)
        again = j.land(None, "--method", "merge", "--keep-branch")
        self.assertTrue(again.get("refused"), (again.get("merged"), again.get("method"), again.get("delete_branch")))
        self.assertIn("squash instead of merge", again["error"])
        self.assertIn("release the local source branch", again["error"])
        for flag, text in (("--keep-branch", "local source branch"), ("--allow-patch-continuity", "exact commit"),
                           ("--allow-stacked-merge", "parent branch")):
            with self.subTest(flag=flag):
                self.assertIn(text, j.land(None, "--method", "squash", flag)["error"])
        self.assertEqual(w.forge.did("pr", "merge"), 1)
        self.assertTrue(j.land(None, "--method", "squash")["merged"])

    def test_forbidden_method(self) -> None:
        _, j = self.change()
        failed = subprocess.CompletedProcess([], 1, "", "GraphQL: Squash merges are not allowed on this repository. (mergePullRequest)")
        with patch("factonio.repos.publish_merge._run_gh_merge", return_value=failed):
            result = j.land(None, "--method", "squash")
        self.assertTrue(result.get("refused"), landings()[0]["result"])
        self.assertTrue(j.land(None, "--method", "merge")["merged"])

    def test_pause(self) -> None:
        w, j = self.change()
        question = j.agent("land")["question_id"]
        self.assertTrue(w.owner_types("pause", j.id)["paused"])
        w.tick()
        assert w.forge
        self.assertEqual(w.forge.did("pr", "merge"), 0)
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.assertEqual([e.data["reason"] for e in ledger.read(j.id) if e.type == "decision.withdrawn"], [])
        yes = w.ask("decide", j.id, option="land")
        self.assertEqual(yes["pins"]["question"], question)
        self.assertEqual(w.press(yes, note="")[0], 201)
        self.assertEqual(w.forge.did("pr", "merge"), 1)

    def test_new_commit(self) -> None:
        w, j = self.change()
        j.agent("land")
        assert w.forge
        w.forge.commit(j.branch, "app.py", "VALUE = 9\n")
        w.tick()
        [reason] = [e.data["reason"] for e in ledger.read(j.id) if e.type == "decision.withdrawn"]
        self.assertIn("source branch now points to a different commit", reason)
        self.assertEqual(w.forge.did("pr", "merge"), 0)

    def test_unreadable(self) -> None:
        w, j = self.change()
        j.agent("land")
        yes = w.ask("decide", j.id, option="land")
        with patch("factonio.repos.publish_merge.forge_pause_refusal", return_value={"blocked_by": "state_unknown", "error": "Cannot check now."}):
            self.assertEqual(w.press(yes, note="")[0], 503)
        self.assertEqual([e.data["reason"] for e in ledger.read(j.id) if e.type == "decision.withdrawn"], [])
        self.assertEqual(w.press(yes, note="")[0], 201)


class TestForgeReplies(unittest.TestCase):
    def test_github_queue(self) -> None:
        from factonio.repos.publish_merge import _github_queued

        target = dict(repo="acme/app", head="a" * 40, change_id=41)
        live = dict(state="OPEN", headRefOid=target["head"])
        for fields, want in (({}, None), ({"mergeQueueEntry": None}, None),
                             ({"mergeQueueEntry": {}, "autoMergeRequest": None}, True),
                             ({"mergeQueueEntry": None, "autoMergeRequest": {}}, True),
                             ({"mergeQueueEntry": None, "autoMergeRequest": None}, False)):
            payload = json.dumps({"data": {"repository": {"pullRequest": {**live, **fields}}}})
            with patch("factonio.repos._run_gh", return_value=subprocess.CompletedProcess([], 0, payload)) as read:
                self.assertIs(_github_queued(target, "example.org"), want)
                self.assertIn("--hostname", read.call_args.args[0])

    def test_gitlab_queue_and_lost_reply(self) -> None:
        from factonio.adapters.forges import GitLabForgeAdapter
        from factonio.foundation.ports import LandReq
        from tests.test_forge_contracts import GLAB_API, SHA, Script, _mr

        gl = GitLabForgeAdapter()
        repo = gl.parse_spec("https://gitlab.internal:8443/grp/sub/svc.git")
        req = LandReq(repo, 7, SHA, "merge")
        put = ["glab", "api", "--method", "PUT"]
        for read in ((1, "503"), _mr()):
            lost = Script((GLAB_API, _mr()), (put, OSError("reset")), (GLAB_API, read)).run(gl.land_change, req)
            self.assertFalse(lost.refused or lost.merged or lost.ok)
        queued = Script((GLAB_API, _mr()), (put, {}), (GLAB_API, _mr(merge_when_pipeline_succeeds=True))).run(gl.land_change, req)
        self.assertEqual(queued.state, "QUEUED")
        for train, want in (([], False), ([{"merge_request": {"iid": 7}}], True), ([{}], None), ((1, "503"), None)):
            state = Script((GLAB_API, _mr(merge_when_pipeline_succeeds=False)), (GLAB_API, train)).run(gl.inspect_landing, repo, 7)
            self.assertIs(state.queued, want)
