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
        with patch("factonio.repos.publish_merge._github_queued", return_value=None):
            w.tick()
        self.assertEqual(w.forge.did("pr", "merge"), 1, "an unreadable queue is not an empty queue")
        with patch("factonio.repos.publish_merge._github_queued", return_value=False):
            self.assertTrue(j.land(None, "--method", "squash")["merged"])
        self.assertEqual(w.forge.did("pr", "merge"), 2)

    def test_refusal_reaches_owner_and_waits_for_a_new_request(self) -> None:
        w, j = self.change()
        reason = "Resource not accessible by personal access token"
        error = f"GraphQL: {reason} (mergePullRequest)\n/home/ann/build {'a' * 40} " + "extra " * 100
        failed = subprocess.CompletedProcess([], 1, "", error)
        with patch("factonio.repos.publish_merge._run_gh_merge", return_value=failed) as send:
            result = j.land()
            w.tick()
        self.assertIn(reason, result["error"])
        self.assertTrue(result["refused"])
        self.assertLess(len(result["error"]), 400)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(landings()[0]["result"], "refused")
        for shown in (result["error"], landings()[0]["why"], str(w.api("GET", "/v2/inbox"))):
            self.assertIn(reason, shown)
            self.assertIn("/home/ann/build", shown)
            self.assertNotIn("a" * 40, shown)
        self.assertTrue(j.land()["merged"])
        self.assertNotIn(reason, str(w.api("GET", "/v2/inbox")))

    def test_a_refusal_is_shown_only_while_that_commit_waits(self) -> None:
        reason = "base branch policy prohibits the merge"
        refused = subprocess.CompletedProcess([], 1, "", reason)
        for end in ("archived", "merged elsewhere", "closed elsewhere"):
            with self.subTest(end=end):
                w, j = self.change()
                assert w.forge
                with patch("factonio.repos.publish_merge._run_gh_merge", return_value=refused):
                    self.assertTrue(j.land()["refused"])
                self.assertIn(reason, str(w.api("GET", "/v2/inbox")))
                if end == "archived":
                    self.assertEqual(w.owner("archive", j.id)["exit"], 0)
                else:
                    w.forge.pr(41, state=end.split()[0].upper())
                    self.assertEqual(w.api("POST", f"/changes/{w.slug}/41/refresh-gate", {"confirmed": True, "workstream": j.id})[0], 200)
                self.assertNotIn(reason, str(w.api("GET", "/v2/inbox")))

    def test_unfamiliar_refusal_ends_only_after_three_matching_replies(self) -> None:
        w, j = self.change()
        reason = "GraphQL: Only the blue team may advance this branch"
        replies = [reason, reason, "A different answer", reason, reason, reason]
        with patch("factonio.repos.publish_merge._run_gh_merge", side_effect=[
                subprocess.CompletedProcess([], 1, "", m) for m in replies]) as send:
            for i in range(len(replies)):
                self.assertEqual(j.land()["refused"], i == len(replies) - 1, i)
            w.tick()
        self.assertEqual(send.call_count, len(replies))
        self.assertEqual(landings()[0]["result"], "refused")
        self.assertIn(reason, str(w.api("GET", "/v2/inbox")))
        self.assertTrue(j.land()["merged"])

    def test_identical_wait_is_not_an_hourly_event(self) -> None:
        w, j = self.change()
        failed = subprocess.CompletedProcess([], 1, "", "HTTP 503: Service unavailable")
        before = len(ledger.read(j.id))
        with patch("factonio.repos.publish_merge._run_gh_merge", return_value=failed) as send, \
                patch("factonio.repos.publish_merge._github_queued", return_value=False):
            j.land()
            for hour in range(1, 49):
                with w.later(hours=hour):
                    w.tick()
        self.assertGreater(send.call_count, 3)
        self.assertEqual(landings()[0]["result"], "unconfirmed")
        self.assertLessEqual(len(ledger.read(j.id)) - before, 5)

    def test_refusal_waits_for_readback_without_another_send(self) -> None:
        w, j = self.change()
        assert w.forge
        reason = "Pull request is closed"
        def fail(*args: object) -> subprocess.CompletedProcess[str]:
            assert w.forge
            w.forge.set(down=True)
            return subprocess.CompletedProcess([], 1, "", reason)
        with patch("factonio.repos.publish_merge._run_gh_merge", side_effect=fail) as send:
            self.assertFalse(j.land()["refused"])
            w.tick()
            w.forge.set(down=False)
            w.tick()
            send.assert_called_once()
        self.assertIn(reason, landings()[0]["why"])
        self.assertEqual(landings()[0]["result"], "refused")

    def test_a_merge_beats_even_an_apparent_refusal(self) -> None:
        w, j = self.change()
        assert w.forge
        with patch("factonio.repos.publish_merge._run_gh_merge") as send:
            def merge(*args: object) -> subprocess.CompletedProcess[str]:
                assert w.forge
                w.forge.merged_by_hand(41)
                return subprocess.CompletedProcess([], 1, "", "Pull request is closed")
            send.side_effect = merge
            self.assertTrue(j.land()["merged"])
            w.tick()
            send.assert_called_once()
        self.assertEqual(landings()[0]["result"], "merged")

    def test_a_rate_limit_passes_by_itself(self) -> None:
        w, j = self.change()
        limited = subprocess.CompletedProcess([], 1, "", "HTTP 403: API rate limit exceeded")
        with patch("factonio.repos.publish_merge._run_gh_merge", return_value=limited):
            self.assertFalse(j.land()["refused"])
        w.tick()
        self.assertEqual(landings()[0]["result"], "merged")

    def test_unclear_reply_is_shown_and_checked_before_retry(self) -> None:
        w, j = self.change()
        assert w.forge
        reason = "HTTP 503: base branch policy prohibits the merge"
        failed = subprocess.CompletedProcess([], 1, "", reason)
        with patch("factonio.repos.publish_merge._run_gh_merge", return_value=failed):
            result = j.land()
        self.assertIn(reason, result["error"])
        self.assertFalse(result["refused"])
        self.assertIn(reason, str(w.api("GET", "/v2/inbox")))
        w.forge.merged_by_hand(41)
        w.tick()
        self.assertEqual(landings()[0]["result"], "merged")
        self.assertEqual(w.forge.did("pr", "merge"), 0)
        self.assertNotIn(reason, str(w.api("GET", "/v2/inbox")))

    def test_lost_reply_with_a_live_queue_is_not_sent_again(self) -> None:
        w, j = self.change()
        assert w.forge
        w.forge.set(ignore_merge=True, lose_reply=True)
        self.assertFalse(j.land()["merged"])
        w.forge.set(ignore_merge=False, lose_reply=False)
        with patch("factonio.repos.publish_merge._github_queued", return_value=True):
            w.tick()
        self.assertEqual(w.forge.did("pr", "merge"), 1)
        self.assertTrue(ledger.outstanding(ledger.read(j.id)))

    def test_decision_receipt_names_the_forge_refusal(self) -> None:
        w, j = self.change()
        j.agent("land")
        yes = w.ask("decide", j.id, option="land")
        reason = "The base branch policy prohibits the merge"
        with patch("factonio.repos.publish_merge._run_gh_merge", return_value=subprocess.CompletedProcess([], 1, "", reason)):
            status, body = w.press(yes, note="")
        self.assertEqual(status, 201, body)
        self.assertIn(reason, str(body))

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
    def test_github_refusals(self) -> None:
        from factonio.repos.publish_merge import _merge_refused

        for reply in ("Resource not accessible by personal access token", "HTTP 403: Forbidden", "HTTP 401",
                      "HTTP 404", "HTTP 405: Merge not allowed", "Permission denied", "HTTP 409: Conflict",
                      "base branch policy prohibits the merge", "Pull request is closed", "head commit does not match",
                      "GraphQL: Head branch was modified. Review and try the merge again. (mergePullRequest)",
                      "Pull request is not mergeable", "Pull request is not open",
                      "Squash merges are not allowed on this repository", "Merge commits are not allowed on this repository",
                      "Rebase merges are not allowed on this repository"):
            with self.subTest(reply=reply):
                self.assertTrue(_merge_refused(1, reply))
                self.assertFalse(_merge_refused(1, "HTTP 503: " + reply))
                self.assertFalse(_merge_refused(1, reply + ": connection reset"))
        for reply in ("", "timeout", "HTTP 429", "HTTP 403: API rate limit exceeded", "HTTP 408", "HTTP 500", "unclear", "unknown policy", "permission check incomplete",
                      "GraphQL: Resource not accessible by integration (mergePullRequest.pullRequest)"):
            with self.subTest(unclear=reply):
                self.assertFalse(_merge_refused(1, reply))

    def test_a_number_or_a_name_in_the_reply_is_no_outage(self) -> None:
        """The refusal of PR #512 was read as a server error and sent again without end."""
        from factonio.repos.publish_merge import _merge_refused
        for reply in ("Pull request acme/app#512 is not mergeable: the base branch policy prohibits the merge.",
                      "Pull request acme/network#12 is not mergeable: the base branch policy prohibits the merge.",
                      "Pull request my.org/connection-pool#3 is not mergeable: the merge commit cannot be cleanly created.",
                      "Pull request acme/app#408 is not mergeable: the merge commit cannot be cleanly created.",
                      "GraphQL: 2 of 512 required status checks have not succeeded. (mergePullRequest)",
                      'GraphQL: Required status check "network-tests" is expected. (mergePullRequest)',
                      "GraphQL: Required status check 'connection timeout' is failing. (mergePullRequest)"):
            with self.subTest(reply=reply):
                self.assertTrue(_merge_refused(1, reply, repeats=3))
        for reply in ("HTTP 502 (https://api.github.com/graphql)", "non-200 OK status code: 502", "gh: 504 Gateway Timeout", "HTTP 408",
                      "GraphQL: Something went wrong while executing your query. Please include `ABCD:512:77`.", "unexpected EOF",
                      'Post "https://api.github.com/graphql": dial tcp: lookup api.github.com: no such host'):
            with self.subTest(reply=reply):
                self.assertFalse(_merge_refused(1, reply, repeats=9))

    def test_transient_or_lost_reply_is_never_a_refusal(self) -> None:
        from factonio.repos.publish_merge import _merge_refused
        for reply in ("", "timeout", "HTTP 429", "HTTP 403: API rate limit exceeded", "HTTP 408", "HTTP 500",
                      "server error", "TLS handshake failed", "network down", "dial tcp: no such host", "connection reset",
                      "GraphQL: Resource not accessible by integration (mergePullRequest.pullRequest)"):
            with self.subTest(reply=reply):
                self.assertFalse(_merge_refused(1, reply, repeats=9))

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
