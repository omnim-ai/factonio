"""Approving the commands a project brings, on the one decision path. Written by the reviewer: do not edit.

`S15`, `R12` to `R16` of `docs/PROMISES.md`. When work stops because the owner has not approved the project's commands, the owner is
asked about exactly those commands, where every other question is.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from factonio import ledger
from tests._promise_world import Work, World, nothing_is_asked, world
from tests.test_promises import _harness


class CommandsCase(unittest.TestCase):
    maxDiff = 4000

    def stopped(self) -> tuple[World, Work, Path]:
        """A review that could not start: the project's command was never approved."""
        w: World = self.enterContext(world())
        ran = w.home / "ran"
        _harness(w, f"touch {ran}")
        j = w.start()
        self.assertTrue(j.build()["ok"])
        self.assertFalse(j.verify()["ok"])
        self.assertFalse(ran.exists())
        return w, j, ran

    def items(self, w: World) -> list[dict[str, Any]]:
        return [i for i in w.api("GET", "/v2/inbox")[1]["items"] if i["kind"] == "approve_harness" and i["needs_you"]]

    def choices(self, w: World) -> dict[str, dict[str, Any]]:
        [item] = self.items(w)
        return {a["pins"]["option"]: a for a in item["actions"]}

    def approved(self, w: World) -> int:
        return sum(e.type == "decision.made" and e.data["option"] == "approve_commands"
                   for events in ledger.histories("decision.made").values() for e in events)


class TestCommands(CommandsCase):
    def test_the_owner_is_asked_about_exactly_these_commands_and_the_review_can_start(self) -> None:
        w, j, ran = self.stopped()
        [item] = self.items(w)
        self.assertIn("touch", json.dumps(item), "the owner sees what would run")
        self.assertNotIn("No workstream is waiting", json.dumps(item))
        actions = self.choices(w)
        self.assertEqual(set(actions), {"approve_commands", "not_now"})
        self.assertFalse(j.verify()["ok"], "asking again changes nothing")
        self.assertEqual(len(self.items(w)), 1)
        with w.messages() as told:
            self.assertEqual([w.press(actions["approve_commands"])[0], w.press(actions["approve_commands"])[0]], [201, 200])
            for _ in range(2):
                w.tick()
        self.assertEqual(len(told), 1, "the session whose review stopped is told once")
        self.assertFalse(ran.exists(), "approving runs nothing")
        self.assertEqual(self.items(w), [])
        self.assertTrue(j.verify()["ok"])
        self.assertTrue(ran.exists())

    def test_other_commands_are_another_question(self) -> None:
        w, j, ran = self.stopped()
        [item] = self.items(w)
        approve = self.choices(w)["approve_commands"]
        other = w.home / "other"
        _harness(w, f"touch {other}")
        self.assertEqual(w.press(approve)[0], 409)
        k = w.start(title="Next")
        self.assertTrue(k.build()["ok"])
        self.assertFalse(k.verify()["ok"])
        self.assertFalse(other.exists())
        [again] = self.items(w)
        self.assertIn(str(other.name), json.dumps(again))

    def test_a_terminal_that_may_be_an_agents_approves_nothing(self) -> None:
        w, j, ran = self.stopped()
        self.assertNotEqual(w.owner("harness", "approve", w.name)["exit"], 0)
        self.assertFalse(j.verify()["ok"])
        self.assertFalse(ran.exists())
        self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
        self.assertEqual(self.items(w), [], "the owner's own command answers the question")
        self.assertTrue(j.verify()["ok"])


    def test_two_sessions_wait_for_one_approval_and_each_hears_once(self) -> None:
        from tests._promise_world import SESSION

        w, j, ran = self.stopped()
        approve = self.choices(w)["approve_commands"]
        other = w.start(title="Second review")
        self.assertTrue(other.build()["ok"])
        for _ in range(2):
            self.assertFalse(w.tool_from("second-session", "factonio_spawn_verify", repo=w.name, workstream=other.id,
                                         head_sha=other.head, branch=other.branch, base_branch="main")["ok"])
        self.assertEqual(self.choices(w)["approve_commands"]["pins"], approve["pins"])
        with w.messages() as told:
            self.assertEqual([w.press(approve)[0], w.press(approve)[0]], [201, 200])
            w.tick()
            w.tick()
        self.assertCountEqual([m["session_key"] for m in told], [SESSION, "second-session"])
        self.assertFalse(ran.exists())

    def test_the_owner_is_not_told_that_all_heard_while_one_did_not(self) -> None:
        from hermes_cli.plugins_context import PluginContext

        from tests._promise_world import SESSION

        for deaf in (SESSION, "second-session"):
            with self.subTest(deaf=deaf):
                w, j, ran = self.stopped()
                other = w.start(title="Second review")
                self.assertTrue(other.build()["ok"])
                self.assertFalse(w.tool_from("second-session", "factonio_spawn_verify", repo=w.name, workstream=other.id,
                                             head_sha=other.head, branch=other.branch, base_branch="main")["ok"])
                approve = self.choices(w)["approve_commands"]
                with mock.patch.object(PluginContext, "inject_message", lambda *_, session_key="", deaf=deaf, **__: session_key != deaf):
                    code, said = w.press(approve)
                self.assertEqual((code, said["delivery"]), (201, "pending"), said)
                with w.messages():
                    w.tick()
                    self.assertEqual(w.press(approve)[1]["delivery"], "done")


class TestItHoldsWhenThingsGoWrong(CommandsCase):
    def test_a_forge_outage_keeps_the_same_question_open(self) -> None:
        w = self.enterContext(world(hosted=True, publish_policy="auto"))
        assert w.forge is not None
        _harness(w, "echo ready")
        j = w.start()
        self.assertTrue(j.build(opens_pr=True)["ok"])
        self.assertFalse(j.verify()["ok"])
        approve = self.choices(w)["approve_commands"]
        w.forge.set(down=True)
        w.tick()
        code, result = w.press(approve)
        self.assertEqual(code, 503)
        self.assertIn("try again", result["detail"]["message"].lower())
        self.assertEqual(self.approved(w), 0)
        self.assertEqual(self.choices(w)["approve_commands"]["pins"], approve["pins"])
        w.forge.set(down=False)
        self.assertEqual(w.press(approve)[0], 201)

    def test_a_hiccup_does_not_take_the_question_away(self) -> None:
        """Git fails for a moment: with its own error code, by taking too long, or because it cannot start."""
        import factonio.repos as repos
        from factonio.harness import approval
        from factonio.repos import journey_acceptance

        w, j, ran = self.stopped()
        approve = self.choices(w)["approve_commands"]
        for problem in (None, subprocess.TimeoutExpired("git", 30), OSError("Too many open files")):
            def git(argv: Any, *_: Any, problem: Any = problem, **kw: Any) -> Any:
                if problem is not None:
                    raise problem
                said = "fatal: unable to read"
                raw = kw.get("text") is False
                return subprocess.CompletedProcess(argv, 128, b"" if raw else "", said.encode() if raw else said)
            with self.subTest(problem=str(problem)):
                seams = [mock.patch.object(m, n, git) for m in (repos, approval, journey_acceptance) for n in ("_run_git", "run_git", "run_git_ro") if hasattr(m, n)]
                self.assertTrue(seams)
                with contextlib.ExitStack() as broken:
                    for seam in seams:
                        broken.enter_context(seam)
                    w.tick()
                    code = w.press(approve)[0]
                self.assertEqual(code, 503, "the owner is told to try again")
                self.assertEqual(self.choices(w)["approve_commands"]["pins"], approve["pins"])
        self.assertEqual(w.press(approve)[0], 201)

    def test_new_work_or_an_edit_ends_the_question(self) -> None:
        for what in ("a commit on the branch", "an edit in the checkout"):
            for noticed in ("when the owner answers", "by the next turn"):
                with self.subTest(what=what, noticed=noticed):
                    w, j, ran = self.stopped()
                    approve = self.choices(w)["approve_commands"]
                    if what == "a commit on the branch":
                        j.advance(9)
                    else:
                        path = w.repo / ".factonio" / "harness.json"
                        path.write_text(path.read_text(encoding="utf-8").replace("touch ", "touch -a "), encoding="utf-8")
                    if noticed == "by the next turn":
                        w.tick()
                        self.assertEqual(self.items(w), [])
                    self.assertEqual(w.press(approve)[0], 409)
                    self.assertEqual((self.approved(w), ran.exists()), (0, False))

    def test_a_remote_that_is_away_keeps_the_question(self) -> None:
        w: World = self.enterContext(world(hosted=True, publish_policy="auto"))
        assert w.forge is not None
        _harness(w, "echo ready")
        w.git("push", "-q", "origin", "main")
        j = w.start()
        self.assertTrue(j.build(opens_pr=True)["ok"])
        self.assertFalse(j.verify()["ok"])
        approve, origin = self.choices(w)["approve_commands"], w.forge.origin
        origin.rename(origin.with_name("away.git"))
        try:
            w.tick()
            self.assertEqual(w.press(approve)[0], 503)
        finally:
            origin.with_name("away.git").rename(origin)
        self.assertEqual(w.press(approve)[0], 201)

    def test_only_a_remote_that_answered_can_say_that_a_branch_is_gone(self) -> None:
        from factonio import repos
        from factonio.repos.git_ops import read_remote_branch

        for code, said in ((2, None), (128, OSError), (1, OSError)):
            with self.subTest(code=code), mock.patch.object(repos, "_run_git", lambda *a, code=code, **k: subprocess.CompletedProcess(a, code, "", "")):
                if said is None:
                    self.assertIsNone(read_remote_branch(Path("."), "origin", "main"))
                else:
                    self.assertRaises(said, read_remote_branch, Path("."), "origin", "main")

    def test_not_now_is_not_asked_again_for_the_same_review(self) -> None:
        w, j, ran = self.stopped()
        self.assertEqual(w.press(self.choices(w)["not_now"])[0], 201)
        self.assertFalse(j.verify()["ok"])
        for _ in range(2):
            w.tick()
        self.assertEqual((self.items(w), ran.exists()), ([], False))
        self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0, "the owner can still change their mind")
        self.assertTrue(j.verify()["ok"])

    def test_what_the_owner_approved_meanwhile_is_not_asked(self) -> None:
        with nothing_is_asked():
            w, j, ran = self.stopped()
        self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
        for _ in range(2):
            w.tick()
        self.assertEqual(self.items(w), [])
        self.assertTrue(j.verify()["ok"])

    def test_a_crash_at_any_moment_approves_once_or_not_at_all(self) -> None:
        real = ledger.append
        for nth in range(1, 5):
            with self.subTest(nth=nth):
                w, j, ran = self.stopped()
                approve, done = self.choices(w)["approve_commands"], 0

                def append(*args: Any, nth: int = nth, **kw: Any) -> Any:
                    nonlocal done
                    done += 1
                    if done >= nth:
                        raise ledger.LedgerUnavailable("The process is gone.")
                    return real(*args, **kw)
                with w.messages() as told:
                    with mock.patch.object(ledger, "append", append):
                        w.press(approve)
                        w.tick()
                    for _ in range(2):
                        w.tick()
                self.assertEqual(j.verify()["ok"], self.approved(w) == 1)
                self.assertEqual(bool(told), self.approved(w) == 1, "whoever waits hears it also after a crash")
                if not self.approved(w):
                    self.assertEqual(w.press(self.choices(w)["approve_commands"])[0], 201)

    def test_the_same_approval_from_two_places_at_once_is_one(self) -> None:
        """The terminal looked before the question was there, so both record it. Reviews must go on."""
        from factonio.orchestrator import command_owner

        w, j, ran = self.stopped()
        approve = self.choices(w)["approve_commands"]
        with mock.patch.object(command_owner, "questions", lambda events: {}):
            self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
        self.assertIn(w.press(approve)[0], (200, 201, 409))
        w.tick()
        self.assertTrue(j.verify()["ok"])
        self.assertEqual(w.owner_types("harness", "approve", w.name, "--revoke")["exit"], 0)
        later = w.start(title="Later work")
        self.assertTrue(later.build()["ok"])
        self.assertFalse(later.verify().get("ok"), "and taking it back takes back both")

    def test_a_question_that_could_not_be_asked_is_asked_later(self) -> None:
        with nothing_is_asked():
            w, j, ran = self.stopped()
        for _ in range(2):
            w.tick()
        self.assertEqual(set(self.choices(w)), {"approve_commands", "not_now"})

    def test_a_stop_that_was_asked_about_is_not_looked_at_again(self) -> None:
        from factonio.orchestrator import command_questions

        w, j, ran = self.stopped()
        w.tick()
        self.assertEqual(len(self.items(w)), 1)
        with mock.patch.object(command_questions, "stopped") as again:
            w.tick()
        again.assert_not_called()

    def test_a_ledger_that_cannot_be_read_runs_nothing(self) -> None:
        w, j, ran = self.stopped()
        self.assertEqual(w.press(self.choices(w)["approve_commands"])[0], 201)
        with mock.patch.object(ledger, "read", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            self.assertFalse(j.verify().get("ok"))
        self.assertFalse(ran.exists())
        self.assertTrue(j.verify()["ok"])


class TestWhatTheOwnerReads(CommandsCase):
    def test_the_local_command_names_the_same_folder_as_the_dry_run(self) -> None:
        w, j, ran = self.stopped()
        [item] = self.items(w)
        why = item["intervention"]["why"]
        self.assertIn(f"touch {ran}", why)
        self.assertNotIn("Some details are hidden", why)
        full = w.owner_types("harness", "approve", w.name, "--dry-run")
        self.assertIn(f"touch {ran}", json.dumps(full))
        self.assertEqual(self.approved(w), 0)

    def test_a_shortened_command_still_points_to_the_dry_run(self) -> None:
        with world() as w:
            command = "echo " + "a" * 40
            _harness(w, command)
            j = w.start()
            self.assertTrue(j.build()["ok"])
            self.assertFalse(j.verify()["ok"])
            [item] = self.items(w)
            why = item["intervention"]["why"]
            self.assertNotIn(command, why)
            self.assertIn("Some details are hidden", why)
            self.assertIn("hermes factonio harness approve", why)
            self.assertIn("--dry-run", why)
            self.assertIn(command, json.dumps(w.owner_types("harness", "approve", w.name, "--dry-run")))
            self.assertEqual(self.approved(w), 0)

    def test_it_is_written_for_a_person(self) -> None:
        w, j, ran = self.stopped()
        [item] = self.items(w)
        self.assertNotRegex(item["intervention"]["why"], r"[0-9a-f]{40}", "no codes")
        code, opened = w.api("GET", f"/v2/questions/{self.choices(w)['not_now']['pins']['question']}")
        self.assertEqual((code, opened["sentence"]), (200, item["sentence"]))


if __name__ == "__main__":
    unittest.main()
