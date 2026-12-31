"""Publishing takes effect once, however it is interrupted (#949, promise R24).

Written by the reviewer: do not edit. A crash here is a real one: the server or `gh` kills the publishing process before
or after its own step took effect. What must hold is read from the forge: which commits arrived, which pull requests exist.
"""

from __future__ import annotations

import subprocess
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import Work, World, commit_on, world

CRASHES = (("push", "before"), ("push", "after"), ("create", "before"), ("create", "after"))


class PublishCase(unittest.TestCase):
    def reviewed(self, **settings: str) -> tuple[World, Work]:
        """A change whose review passed, on a hosted Repository."""
        w: World = self.enterContext(world(hosted=True, **settings))
        j = w.start()
        j.build()
        j.review()
        return w, j

    def published(self, w: World, j: Work, number: int = 41, draft: bool = False, before: int = 0) -> None:
        """Exactly pull request ``number`` and one push after the ``before`` ones came of it, and Factonio knows it without sending
        anything again."""
        assert w.forge is not None
        self.assertEqual((w.forge.opened(), w.forge.pushes(j.branch), w.forge.branch(j.branch)), ([number], before + 1, j.head))
        self.assertEqual((w.forge.pr(number)["state"], w.forge.pr(number)["draft"]), ("OPEN", draft))
        sent = w.forge.did("pr", "create"), w.forge.pushes(j.branch, sent=True)
        again = j.publish()
        self.assertEqual((again["published"], again["change_id"], again["exit"]), (True, number, 0), again)
        self.assertIs(again["draft"], draft, "the receipt says what is there")
        self.assertEqual((w.forge.did("pr", "create"), w.forge.pushes(j.branch, sent=True)), sent, "asking again sends nothing")

    def crashed(self, step: str, when: str, **settings: str) -> tuple[World, Work]:
        w, j = self.reviewed(**settings)
        assert w.forge is not None
        w.forge.dies(step, when)
        w.owner_dies(*j.publishing())
        return w, j


class TestOnce(PublishCase):
    def test_a_quiet_day(self) -> None:
        w, j = self.reviewed()
        made = j.publish(None, "--body", "Sets the value.")
        self.assertEqual((made["published"], made["change_id"]), (True, 41), made)
        assert w.forge is not None
        self.assertEqual(w.forge.did("pr", "create"), 1)
        self.published(w, j)
        body = w.forge.pr(41)["body"]
        self.assertIn("Sets the value.", body)
        for private in (j.id, str(w.home), "local", "ledger"):
            self.assertNotIn(private, body, "whatever marks it as ours says nothing about this machine")

    def test_after_a_crash_the_dispatcher_finishes_what_the_owner_started(self) -> None:
        for step, when in CRASHES:
            with self.subTest(step=step, when=when):
                w, j = self.crashed(step, when)
                w.tick()
                self.published(w, j)

    def test_after_a_crash_the_same_command_finishes_it_too(self) -> None:
        for step, when in CRASHES:
            with self.subTest(step=step, when=when):
                w, j = self.crashed(step, when)
                made = j.publish()
                self.assertTrue(made["published"], made)
                self.published(w, j)

    def test_two_at_the_same_time_are_one(self) -> None:
        w, j = self.reviewed()
        both = [w.separately(*j.publishing()) for _ in range(2)]
        said = [p.communicate(timeout=90) for p in both]
        self.assertEqual([p.returncode for p in both], [0, 0], said)
        w.tick()
        self.published(w, j)
        assert w.forge is not None
        self.assertEqual(w.forge.did("pr", "create"), 1)

    def test_an_answer_that_got_lost_is_not_a_failure(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        w.forge.set(lose_reply=True)
        j.publish()
        w.forge.set(lose_reply=False)
        w.tick()
        self.published(w, j)
        self.assertEqual(w.forge.did("pr", "create"), 1)

    def test_an_agent_that_may_publish_gets_the_same_care(self) -> None:
        for step, when in CRASHES:
            with self.subTest(step=step, when=when):
                w, j = self.crashed(step, when, publish_policy="auto")
                made = j.agent("publish")
                self.assertTrue(made.get("published"), made)
                self.published(w, j)


class TestNothingIsGuessed(PublishCase):
    def test_a_pull_request_that_someone_edited_is_still_ours(self) -> None:
        w, j = self.crashed("create", "after")
        assert w.forge is not None
        w.forge.pr(41, title="A better title", body=w.forge.pr(41)["body"] + "\n\nAnd a better description.")
        w.tick()
        self.published(w, j)

    def test_one_that_may_be_someone_elses_is_asked_about_once(self) -> None:
        for option, taken in (("use", True), ("leave", False)):
            with self.subTest(option=option):
                w, j = self.crashed("create", "after")
                assert w.forge is not None
                w.forge.pr(41, title="Something", body="Written from scratch.")
                for _ in range(3):
                    w.tick()
                self.assertEqual(w.waiting(), [(j.id, "decision")], "it asks this, and does not offer to publish again meanwhile")
                self.assertIn("#41", w.screens(j.id))
                self.assertEqual((w.forge.opened(), w.forge.did("pr", "create")), ([41], 1), "it does not open another")
                self.assertEqual(w.press(w.ask("decide", j.id, option=option))[0], 201)
                w.tick()
                self.assertNotIn((j.id, "decision"), w.waiting())
                self.assertEqual((w.forge.opened(), w.forge.did("pr", "create")), ([41], 1))
                if taken:
                    self.published(w, j)

    def test_after_leaving_it_the_owner_can_still_publish_once_it_is_gone(self) -> None:
        w, j = self.crashed("create", "after")
        assert w.forge is not None
        w.forge.pr(41, title="Something", body="Written from scratch.")
        w.tick()
        self.assertEqual(w.press(w.ask("decide", j.id, option="leave"))[0], 201)
        w.tick()
        w.forge.pr(41, state="CLOSED", head_sha=j.head)
        made = j.publish()
        self.assertEqual((made["published"], made["change_id"]), (True, 42), made)

    def test_a_request_that_never_arrived_is_sent_without_asking_anyone(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        w.forge.set(lose_reply=True, ignore_create=True)
        made = j.publish()
        self.assertFalse(made["published"], made)
        self.assertNotIn((j.id, "decision"), w.waiting())
        w.forge.set(lose_reply=False, ignore_create=False)
        w.tick()
        w.tick()
        self.published(w, j)

    def test_one_the_forge_does_not_show_yet_is_not_opened_twice(self) -> None:
        w, j = self.crashed("create", "after")
        assert w.forge is not None
        w.forge.set(hidden=[41])
        w.tick()
        w.tick()
        self.assertEqual(w.forge.opened(), [41])
        self.assertNotIn((j.id, "decision"), w.waiting())
        w.forge.set(hidden=[])
        w.tick()
        self.published(w, j)

    def test_one_from_a_fork_with_the_same_branch_name_is_not_in_the_way(self) -> None:
        w, j = self.reviewed()
        self.other(w, j, fork="stranger", state="OPEN", head_sha=w.tip())
        made = j.publish()
        self.assertEqual((made["published"], made["change_id"]), (True, 78), made)
        assert w.forge is not None
        self.assertEqual((w.forge.pr(77)["state"], w.forge.pr(77)["body"]), ("OPEN", "Theirs."))

    def test_an_old_closed_one_is_not_in_the_way(self) -> None:
        for state in ("CLOSED", "MERGED"):
            with self.subTest(state=state):
                w, j = self.reviewed()
                self.other(w, j, state=state, head_sha=w.tip())
                made = j.publish()
                self.assertEqual((made["published"], made["change_id"]), (True, 78), made)

    def test_new_work_after_a_closed_one_is_a_new_request(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        self.assertTrue(j.publish()["published"])
        w.forge.pr(41, state="CLOSED", head_sha=j.head)
        j.change, j.head = None, j.advance(3)
        j.review()
        made = j.publish()
        self.assertEqual((made["published"], made["change_id"], w.forge.branch(j.branch)), (True, 42, j.head), made)

    def test_an_outage_delays_it_and_does_not_end_it(self) -> None:
        w, j = self.crashed("push", "before")
        assert w.forge is not None
        away = w.forge.origin.with_name("away.git")
        w.forge.origin.rename(away)
        w.forge.set(down=True)
        for _ in range(2):
            w.tick()
        away.rename(w.forge.origin)
        w.forge.set(down=False)
        w.tick()
        self.published(w, j)

    def test_a_hiccup_at_any_moment_delays_it_and_does_not_end_it(self) -> None:
        """One Git call fails: while looking, between looking and sending, or in the last checks."""
        import factonio.repos as repos

        real = repos._run_git
        timeout, full = subprocess.TimeoutExpired("git", 30), OSError("Too many open files")
        for verb, nth, problem in (("ls-remote", 1, None), ("ls-remote", 2, None), ("ls-remote", 3, None), ("ls-remote", 3, timeout),
                                   ("for-each-ref", 1, timeout), ("for-each-ref", 1, full)):
            with self.subTest(verb=verb, nth=nth, problem=str(problem)):
                w, j = self.crashed("push", "before")
                assert w.forge is not None
                seen: list[str] = []

                def git(argv: list[str], *args: Any, seen: list[str] = seen, fails: tuple[Any, ...] = (verb, nth, problem), **kw: Any) -> Any:
                    seen.append(argv[0])
                    if (argv[0], seen.count(argv[0])) != fails[:2]:
                        return real(argv, *args, **kw)
                    if fails[2] is not None:
                        raise fails[2]
                    return subprocess.CompletedProcess(argv, 128, "", "fatal: unable to access")
                with mock.patch.object(repos, "_run_git", git):
                    w.tick()
                self.assertGreaterEqual(seen.count(verb), nth, "it got that far")
                self.assertEqual((w.forge.opened(), w.forge.pushes(j.branch)), ([], 0), "what cannot be checked is not sent")
                w.tick()
                self.published(w, j)

    def test_one_that_someone_turned_into_a_draft_is_still_ours(self) -> None:
        w, j = self.crashed("create", "after")
        assert w.forge is not None
        w.forge.pr(41, draft=True)
        w.tick()
        self.published(w, j, draft=True)

    def test_git_failing_at_any_call_delays_it_and_does_not_end_it(self) -> None:
        """Each Git call in turn fails: with Git's own error code, by taking too long, or because it cannot start."""
        import factonio.repos as repos

        real = repos._run_git
        for problem in (None, subprocess.TimeoutExpired("git", 30), OSError("Too many open files")):
            with self.subTest(problem=str(problem)):
                w, j = self.crashed("push", "before")
                w.git("push", "-q", "origin", f"main:refs/heads/{j.branch}")  # so that it also has to compare the two
                for nth in range(1, 80):
                    seen: list[list[str]] = []

                    def git(argv: list[str], *args: Any, seen: list[list[str]] = seen, nth: int = nth, problem: Any = problem, **kw: Any) -> Any:
                        seen.append(argv)
                        if len(seen) != nth:
                            return real(argv, *args, **kw)
                        if problem is not None:
                            raise problem
                        return subprocess.CompletedProcess(argv, 128, "", "fatal: unable to read")
                    with mock.patch.object(repos, "_run_git", git):
                        w.tick()
                    ended = [e.data for e in ledger.read(j.id) if e.type == "action.settled" and e.data["outcome"] != "done"]
                    self.assertEqual(ended, [], (nth, seen[nth - 1:]))
                    if len(seen) < nth:
                        break
                w.tick()
                self.published(w, j, before=1)

    def test_asking_again_shows_it_as_it_is_now(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        self.assertFalse(j.publish()["draft"])
        w.forge.pr(41, draft=True)
        again = j.publish()
        self.assertEqual((again["published"], again["change_id"], again["draft"]), (True, 41, True))

    def test_one_that_someone_sent_to_another_branch_ends_it(self) -> None:
        for state in ("OPEN", "MERGED"):
            with self.subTest(state=state):
                w, j = self.crashed("create", "after")
                assert w.forge is not None
                w.git("push", "-q", "origin", "main:refs/heads/release")
                w.forge.pr(41, base="release", state=state, head_sha=j.head)
                w.tick()
                [end] = [e for e in ledger.read(j.id) if e.type == "action.settled"]
                self.assertEqual(end.data["outcome"], "refused")
                self.assertIn("release", end.data["result"]["error"])
                self.assertEqual("merged" in end.data["result"]["error"], state == "MERGED")
                self.assertEqual((w.forge.opened(), w.forge.did("pr", "create")), ([41], 1))
                self.assertNotIn((j.id, "decision"), w.waiting(), "there is nothing to choose")

    def test_it_never_says_that_nothing_was_pushed_when_something_was(self) -> None:
        w, j = self.crashed("push", "after")
        assert w.forge is not None
        subprocess.run(["git", "-C", str(w.forge.origin), "update-ref", "-d", "refs/heads/main"], check=True)
        w.tick()
        self.assertEqual(w.forge.pushes(j.branch), 1)
        [end] = [e.data["result"]["error"] for e in ledger.read(j.id) if e.type == "action.settled"]
        self.assertNotIn("Nothing was pushed", end)
        self.assertIn("does not exist", end)

    def test_a_remote_that_is_away_after_the_push_does_not_say_that_nothing_was_pushed(self) -> None:
        w, j = self.crashed("push", "after")
        assert w.forge is not None
        away = w.forge.origin.with_name("away")
        w.forge.origin.rename(away)
        w.tick()
        said = [e.data["progress"]["error"] for e in ledger.read(j.id) if e.type == "observation.recorded" and e.data.get("progress", {}).get("error")]
        self.assertTrue(said)
        self.assertNotIn("Nothing was pushed", said[-1])
        away.rename(w.forge.origin)
        w.tick()
        self.published(w, j)

    def test_someone_elses_work_on_the_branch_is_left_alone(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        w.git("push", "-q", "origin", f"main:refs/heads/{j.branch}")
        theirs = commit_on(str(w.forge.origin), j.branch, "other.py", "1\n")
        self.other(w, j)
        made = j.publish()
        w.tick()
        self.assertFalse(made.get("published"), made)
        self.assertEqual((w.forge.branch(j.branch), w.forge.opened()), (theirs, [77]))
        self.assertEqual(w.forge.did("pr", "create"), 0)

    def other(self, w: World, j: Work, **fields: Any) -> None:
        """Someone opened pull request 77 from our branch."""
        assert w.forge is not None
        state = w.forge.load()
        state["prs"]["77"] = {"head": j.branch, "base": "main", "title": "Theirs", "body": "Theirs.", "draft": False, "state": "OPEN",
                              "checks": {"ci": "SUCCESS"}, "review": "APPROVED", "threads": [], "merged_sha": None, "head_sha": None, **fields}
        w.forge.save(state)

    def test_one_into_another_branch_is_not_in_the_way(self) -> None:
        w, j = self.crashed("push", "after")
        assert w.forge is not None
        w.git("push", "-q", "origin", "main:refs/heads/release")
        self.other(w, j, base="release")
        w.tick()
        self.assertEqual((w.forge.opened(), w.forge.did("pr", "create"), w.forge.pushes(j.branch)), ([77, 78], 1, 1))
        self.assertEqual((w.forge.pr(77)["body"], w.forge.pr(78)["base"]), ("Theirs.", "main"))

    def test_a_forge_that_cannot_be_read_is_not_an_empty_one(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        w.forge.set(blind=True)
        made = j.publish()
        self.assertFalse(made.get("published"), made)
        self.assertNotEqual(made["exit"], 0)
        w.tick()
        self.assertEqual((w.forge.opened(), w.forge.did("pr", "create"), w.forge.pushes(j.branch, sent=True)), ([], 0, 0))
        w.forge.set(blind=False)
        w.tick()
        self.published(w, j)

    def test_one_that_was_closed_is_not_opened_again(self) -> None:
        w, j = self.crashed("create", "after")
        assert w.forge is not None
        w.forge.pr(41, state="CLOSED")
        for _ in range(2):
            w.tick()
        self.assertEqual((w.forge.opened(), w.forge.did("pr", "create")), ([41], 1))
        self.assertIn("closed", w.screens(j.id).lower())
        self.assertNotIn((j.id, "decision"), w.waiting(), "there is nothing to choose")

    def test_a_record_that_cannot_be_kept_stops_it_before_it_starts(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        w.tool("factonio_ask_owner", workstream=j.id, question="Anything?", why="To have a record.", recommended="a",
               options=[{"id": i, "label": i, "consequence": i} for i in "ab"])
        path = ledger.ledger_path()
        for extra in ("-wal", "-shm"):
            path.with_name(path.name + extra).unlink(missing_ok=True)
        path.write_bytes(b"not a database" * 400)
        made = j.publish()
        self.assertFalse(made.get("published"), made)
        self.assertEqual((w.forge.opened(), w.forge.pushes(j.branch, sent=True)), ([], 0))

    def test_an_older_record_put_back_does_not_publish_again(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        w.forge.dies("push", "before")
        w.owner_dies(*j.publishing())
        self.assertEqual(w.owner("ledger", "backup")["exit"], 0)
        [backup] = (ledger.ledger_path().parent / "backups").glob("ledger-*.db")
        w.tick()
        self.assertEqual(w.forge.opened(), [41])
        self.assertEqual(w.owner_types("ledger", "restore", str(backup))["exit"], 0)
        w.tick()
        self.published(w, j)


class TestItIsStillAllowed(PublishCase):
    """An interrupted publish is no permission by itself: what allowed it must still be true when it goes on."""

    def test_a_pause_holds_it_and_resuming_lets_it_finish(self) -> None:
        w, j = self.crashed("push", "after")
        assert w.forge is not None
        self.assertTrue(w.owner("pause", j.id)["paused"])
        w.tick()
        self.assertEqual(w.forge.opened(), [])
        self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
        w.tick()
        self.published(w, j)

    def test_new_work_on_the_branch_ends_it(self) -> None:
        w, j = self.crashed("push", "after")
        assert w.forge is not None
        old = j.head
        j.advance(3)
        for _ in range(2):
            w.tick()
        self.assertEqual((w.forge.opened(), w.forge.branch(j.branch)), ([], old))
        w.git("update-ref", f"refs/heads/{j.branch}", old)
        w.tick()
        self.assertEqual(w.forge.opened(), [], "it ended, so it does not start again when the branch comes back")

    def test_a_review_that_no_longer_passes_ends_it(self) -> None:
        w, j = self.crashed("push", "after")
        assert w.forge is not None
        j.review(code="reject")
        for _ in range(2):
            w.tick()
        self.assertEqual(w.forge.opened(), [])

    def test_asking_again_after_the_merge_says_so_and_does_nothing(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        self.assertTrue(j.publish()["published"])
        w.forge.pr(41, state="MERGED", head_sha=j.head, merged_sha=w.tip())
        sent = w.forge.did("pr", "create"), w.forge.pushes(j.branch, sent=True)
        again = w.owner_types(*j.publishing())
        self.assertFalse(again.get("published"), again)
        self.assertIn("merged", str(again["error"]).lower())
        self.assertEqual((w.forge.did("pr", "create"), w.forge.pushes(j.branch, sent=True), w.forge.opened()), (*sent, [41]))
        self.assertNotIn((j.id, "decision"), w.waiting())

    def test_a_draft_is_not_taken_for_the_request_without_one(self) -> None:
        w, j = self.reviewed()
        assert w.forge is not None
        self.assertTrue(j.publish(None, "--draft")["published"])
        again = j.publish()
        self.assertFalse(again.get("published"), again)
        self.assertIn("draft", str(again["error"]).lower())
        self.assertEqual((w.forge.opened(), w.forge.pr(41)["draft"]), ([41], True))

    def test_who_published_is_recorded_only_as_far_as_it_is_known(self) -> None:
        """Where Factonio may publish, a terminal that may be an agent's can too, but it is not written down as the owner."""
        def decided(j: Work) -> list[str]:
            return [e.actor for e in ledger.read(j.id) if e.type == "decision.made"]
        w, j = self.reviewed(publish_policy="auto")
        self.assertTrue(w.owner(*j.publishing())["published"])
        self.assertEqual(decided(j), [])
        w, j = self.reviewed()
        self.assertTrue(j.publish()["published"])
        self.assertEqual(decided(j), ["owner"])
        w, j = self.reviewed()
        self.assertEqual(w.press(w.ask("publish_change", j.id))[0], 200)
        self.assertEqual(decided(j), ["owner"])

    def test_what_is_done_is_told_once(self) -> None:
        w, j = self.crashed("create", "after")
        for _ in range(3):
            w.tick()
        told = [text for _, text in w.history(j.id) if "#41" in text or "/pull/41" in text]
        self.assertEqual(len(told), 1, told)


if __name__ == "__main__":
    unittest.main()
