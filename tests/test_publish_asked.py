"""Where the owner decides about publishing, an agent asks and the answer publishes.

Written by the reviewer: do not edit. `S10`, `R13` to `R17` and `R21` of `docs/PROMISES.md`. Nothing here depends on a prompt
that reaches the owner at that moment: the question waits in chat, the Inbox and a terminal until it is answered.
"""

from __future__ import annotations

import json
import subprocess
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import Work, World, world

BODY = "Sets the value.\n\nIt was 1."


class AskedCase(unittest.TestCase):
    maxDiff = 4000

    def reviewed(self, **settings: str) -> tuple[World, Work]:
        w: World = self.enterContext(world(hosted=True, **settings))
        j = w.start()
        j.build()
        j.review()
        return w, j

    def asked(self) -> tuple[World, Work, dict[str, Any]]:
        """An agent wants to publish a reviewed change, and the owner decides about publishing."""
        w, j = self.reviewed()
        return w, j, j.agent("publish", body=BODY)

    def nothing_sent(self, w: World, j: Work) -> None:
        assert w.forge is not None
        self.assertEqual((w.forge.opened(), w.forge.pushes(j.branch, sent=True)), ([], 0))

    def publishing_items(self, w: World) -> list[dict[str, Any]]:
        """What offers to publish, whether as a question or as the owner's own button."""
        return [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["needs_you"] and any(
            a["kind"] == "publish_change" or a["pins"].get("option") == "publish" for a in i["actions"])]


class TestAsking(AskedCase):
    def test_the_agent_gets_a_question_to_show_and_nothing_is_sent(self) -> None:
        w, j, said = self.asked()
        self.assertIs(said.get("published"), False, said)
        self.assertEqual(said["directive"], f'::decision{{question="{said["question_id"]}"}}')
        w.tick()
        self.nothing_sent(w, j)
        [item] = self.publishing_items(w)
        shown = json.dumps(item)
        for text in (j.branch, j.head[:7], "feat: value", "Sets the value.", "main"):
            self.assertIn(text, shown, "the owner sees exactly what would be published")
        self.assertEqual({a["pins"]["option"] for a in item["actions"]}, {"publish", "not_now"})

    def test_it_is_one_question_however_often_the_agent_asks(self) -> None:
        w, j, said = self.asked()
        self.assertEqual(j.agent("publish", body=BODY)["question_id"], said["question_id"])
        self.assertEqual(len(self.publishing_items(w)), 1, "and no second button for the same commit")

    def test_other_words_replace_the_question(self) -> None:
        w, j, said = self.asked()
        other = j.agent("publish", body="Better words.")
        self.assertNotEqual(other["question_id"], said["question_id"])
        [item] = self.publishing_items(w)
        self.assertIn("Better words.", json.dumps(item))

    def test_what_may_not_be_published_is_refused_and_not_asked(self) -> None:
        w: World = self.enterContext(world(hosted=True))
        j = w.start()
        j.build()
        self.assertFalse(j.agent("publish").get("ok"))
        self.assertEqual(self.publishing_items(w), [])
        j.review(code="reject")
        self.assertFalse(j.agent("publish").get("ok"))
        self.assertEqual(self.publishing_items(w), [])

    def test_a_terminal_that_may_be_an_agents_asks_too(self) -> None:
        w, j = self.reviewed()
        said = w.owner(*j.publishing())
        self.assertNotEqual(said["exit"], 0)
        self.assertIn("question_id", said)
        w.tick()
        self.nothing_sent(w, j)
        self.assertEqual(len(self.publishing_items(w)), 1)

    def test_an_interactive_terminal_that_an_agent_opened_asks_too(self) -> None:
        w, j = self.reviewed()
        said = w.agent_types(*j.publishing())
        self.assertNotEqual(said["exit"], 0)
        self.assertIn("question_id", said)
        self.assertNotEqual(w.agent_types("decide", said["question_id"], "--option", "publish")["exit"], 0)
        w.tick()
        self.nothing_sent(w, j)

    def test_a_session_whose_question_another_one_replaced_hears_it(self) -> None:
        w, j, said = self.asked()
        with w.messages() as told:
            other = w.tool_from("local-another", "factonio_publish_change", repo=w.name, branch=j.branch, expected_head_sha=j.head,
                                title="feat: value", workstream=j.id, body="Better words.")
            self.assertNotEqual(other["question_id"], said["question_id"])
            for _ in range(2):
                w.tick()
        self.assertEqual([said["question_id"] in m["content"] for m in told], [True], told)

    def test_the_owners_own_terminal_publishes(self) -> None:
        w, j = self.reviewed()
        self.assertTrue(w.owner_types(*j.publishing())["published"])
        self.assertEqual([e.actor for e in ledger.read(j.id) if e.type == "decision.made"], ["owner"])

    def test_where_factonio_may_publish_nobody_is_asked(self) -> None:
        w, j = self.reviewed(publish_policy="auto")
        self.assertTrue(j.agent("publish")["published"])
        self.assertEqual([e for e in ledger.read(j.id) if e.type.startswith("decision.")], [])


class TestAnswering(AskedCase):
    def test_yes_publishes_exactly_what_was_shown_once_and_the_agent_is_told(self) -> None:
        w, j, said = self.asked()
        assert w.forge is not None
        yes = w.ask("decide", j.id, option="publish")
        with w.messages() as told:
            self.assertEqual([w.press(yes)[0], w.press(yes)[0]], [201, 200])
            for _ in range(2):
                w.tick()
        self.assertEqual((w.forge.opened(), w.forge.branch(j.branch), w.forge.pushes(j.branch)), ([41], j.head, 1))
        self.assertIn("Sets the value.", w.forge.pr(41)["body"])
        self.assertFalse(w.forge.pr(41)["draft"], "the owner was shown a request that is ready")
        self.assertEqual(len([m for m in told if "/pull/41" in m["content"]]), 1, told)
        self.assertEqual(self.publishing_items(w), [])

    def test_the_terminal_answers_the_same_question(self) -> None:
        w, j, said = self.asked()
        assert w.forge is not None
        self.assertEqual(w.owner_types("decide", said["question_id"], "--option", "publish")["exit"], 0)
        w.tick()
        self.assertEqual(w.forge.opened(), [41])

    def test_not_now_stands_for_this_commit_and_the_agent_hears_why(self) -> None:
        w, j, said = self.asked()
        with w.messages() as told:
            self.assertEqual(w.press(w.ask("decide", j.id, option="not_now"), note="After the release.")[0], 201)
            w.tick()
        self.assertEqual(len([m for m in told if "After the release." in m["content"]]), 1)
        again = j.agent("publish", body=BODY)
        self.assertIn("After the release.", json.dumps(again), "it gets the standing answer")
        self.assertNotIn((j.id, "decision"), w.waiting(), "and the owner is not asked again")
        self.nothing_sent(w, j)
        self.assertTrue(w.owner_types(*j.publishing())["published"], "the owner can change their mind")

    def test_a_branch_that_moved_on_withdraws_the_question(self) -> None:
        w, j, said = self.asked()
        yes = w.ask("decide", j.id, option="publish")
        j.advance(9)
        code, _ = w.press(yes)
        w.tick()
        self.assertEqual(code, 409)
        self.nothing_sent(w, j)
        self.assertNotIn((j.id, "decision"), w.waiting())

    def test_a_hiccup_does_not_take_the_question_away(self) -> None:
        """The dispatcher looks whether the question still holds. A Git call that fails says nothing about that."""
        import factonio.repos as repos

        w, j, said = self.asked()
        real, calls = repos._run_git, 0
        with mock.patch.object(repos, "_run_git", side_effect=real) as counted:
            w.tick()
        calls = counted.call_count
        self.assertGreater(calls, 0)
        for problem in (subprocess.TimeoutExpired("git", 30), OSError("Too many open files")):
            for nth in range(calls):
                answers = iter([True] * nth + [False])

                def git(*args: Any, answers: Any = answers, problem: Exception = problem, **kw: Any) -> Any:
                    if not next(answers, True):
                        raise problem
                    return real(*args, **kw)
                with self.subTest(problem=type(problem).__name__, nth=nth), mock.patch.object(repos, "_run_git", git):
                    w.tick()
                    self.assertEqual({a["pins"]["option"] for i in self.publishing_items(w) for a in i["actions"]}, {"publish", "not_now"})
        yes = w.ask("decide", j.id, option="publish")
        with mock.patch.object(repos, "_run_git", side_effect=subprocess.TimeoutExpired("git", 30)):
            code, said_back = w.press(yes)
        self.assertEqual(code, 503, "the owner is told to try again")
        self.assertIn("again", json.dumps(said_back).lower())
        self.assertEqual(w.press(yes)[0], 201)

    def test_a_review_that_no_longer_passes_withdraws_the_question_and_the_agent_hears_it(self) -> None:
        w, j, said = self.asked()
        with w.messages() as told:
            j.review(code="reject")
            for _ in range(2):
                w.tick()
        self.assertNotIn((j.id, "decision"), w.waiting())
        self.nothing_sent(w, j)
        self.assertEqual(len([m for m in told if said["question_id"] in m["content"]]), 1, "it was waiting for an answer that will not come")

    def test_the_agent_hears_the_end_also_when_the_owner_had_to_look(self) -> None:
        """The reply got lost and someone rewrote the pull request, so the owner is asked whose it is."""
        w, j, said = self.asked()
        assert w.forge is not None
        w.forge.set(lose_reply=True, hidden=[41])
        with w.messages() as told:
            self.assertEqual(w.press(w.ask("decide", j.id, option="publish"))[0], 201)
            w.forge.set(lose_reply=False, hidden=[])
            w.forge.pr(41, title="Something", body="Written from scratch.")
            w.tick()
            self.assertEqual(w.press(w.ask("decide", j.id, option="use"))[0], 201)
            for _ in range(2):
                w.tick()
        self.assertEqual(len([m for m in told if "Published" in m["content"] and "/pull/41" in m["content"]]), 1, told)

    def test_two_answers_in_a_row_are_told_as_the_last_one(self) -> None:
        w, j, said = self.asked()
        assert w.forge is not None
        w.forge.set(lose_reply=True, hidden=[41])
        with w.messages() as told:
            self.assertEqual(w.press(w.ask("decide", j.id, option="publish"), note="Go ahead.")[0], 201)
            w.forge.set(lose_reply=False, hidden=[])
            w.forge.pr(41, title="Something", body="Written from scratch.")
            w.tick()
            self.assertEqual(w.press(w.ask("decide", j.id, option="leave"), note="That one is mine.")[0], 201)
            for _ in range(3):
                w.tick()
        [last] = [m["content"] for m in told]
        self.assertIn("That one is mine.", last)
        for old in ("Go ahead.", "Waiting for the owner"):
            self.assertNotIn(old, last)

    def test_a_question_about_finished_work_is_closed_wherever_it_is_kept(self) -> None:
        """The owner published without naming the Workstream, and has to say whose pull request it is."""
        w, j = self.reviewed()
        assert w.forge is not None
        w.forge.set(lose_reply=True, hidden=[41])
        w.owner_types("publish-change", w.name, j.branch, "--expected-head-sha", j.head, "--title", "feat: value")
        w.forge.set(lose_reply=False, hidden=[])
        w.forge.pr(41, title="Something", body="Written from scratch.")
        w.tick()
        [use] = [a for a in w.asks() if a["kind"] == "decide" and a["pins"]["option"] == "use"]
        j.archive()
        self.assertEqual(w.press(use)[0], 409)

    def test_a_pause_keeps_the_answer_until_it_ends(self) -> None:
        w, j, said = self.asked()
        assert w.forge is not None
        yes = w.ask("decide", j.id, option="publish")
        self.assertTrue(w.owner("pause", j.id)["paused"])
        self.assertEqual(w.press(yes)[0], 201)
        w.tick()
        self.nothing_sent(w, j)
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.assertEqual(w.forge.opened(), [41])

    def test_the_answer_outlives_a_crash_right_after_it(self) -> None:
        """The answer is what counts: whoever comes next publishes it, as often as it takes, once."""
        w, j, said = self.asked()
        assert w.forge is not None
        w.forge.set(down=True)
        self.assertEqual(w.press(w.ask("decide", j.id, option="publish"))[0], 201)
        w.tick()
        self.assertEqual(w.forge.opened(), [])
        w.forge.set(down=False)
        w.tick()
        self.assertEqual((w.forge.opened(), w.forge.did("pr", "create")), ([41], 1))

    def test_it_allows_nothing_else(self) -> None:
        w, j, said = self.asked()
        assert w.forge is not None
        self.assertEqual(w.press(w.ask("decide", j.id, option="publish"))[0], 201)
        w.tick()
        j.change = 41
        self.assertFalse(j.agent("land").get("merged"), "publishing is not landing")
        self.assertEqual(w.forge.pr(41)["state"], "OPEN")


if __name__ == "__main__":
    unittest.main()
