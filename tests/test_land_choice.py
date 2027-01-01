"""Landing on the one decision path: once, by whoever may, and never in doubt. Written by the reviewer: do not edit.

`S11`, `S12`, `S16`, `R13`, `R14`, `R19`, `R22`, `R24`, `R25`, `R33` and `R34` of `docs/PROMISES.md`. The crashes are real: the process that
lands is killed right before or right after the target branch moved.
"""

from __future__ import annotations

import json
import subprocess
import unittest

from factonio import ledger
from factonio.config.config.settings import repos_store_file
from factonio.ledger.landings import landings
from tests._promise_world import Work, World, world

PLACES = (False, True)
CRASHES = [(hosted, when) for hosted in PLACES for when in ("before", "after")]


class LandCase(unittest.TestCase):
    maxDiff = 4000

    def reviewed(self, hosted: bool = False, **settings: str) -> tuple[World, Work]:
        """A change whose review passed; a hosted one has its pull request."""
        w: World = self.enterContext(world(hosted=hosted, **settings))
        j = w.start()
        self.assertTrue(j.build()["ok"])
        j.review()
        if hosted:
            self.assertTrue(j.publish()["published"])
        return w, j

    def moves(self, w: World) -> int:
        """How often the target branch moved since the start."""
        where = w.repo if w.forge is None else w.forge.origin
        out = subprocess.run(["git", "-C", str(where), "rev-list", "--count", "--first-parent", "refs/heads/main"], capture_output=True, text=True, check=True)
        return int(out.stdout)

    def landed_once(self, w: World, j: Work, before: int) -> None:
        self.assertEqual(self.moves(w), before + 1)
        self.assertEqual([u["badge"] for u in j.shown()["units"]], ["Merged"])
        self.assertEqual([about for _, about in w.waiting()], [])
        again = j.land()
        self.assertEqual((again["merged"], again["exit"]), (True, 0), again)
        self.assertEqual(self.moves(w), before + 1, "asking again changes nothing")
        self.assertTrue(w.owner_types("done", j.id)["done"], "finished work can be closed")


class TestOnce(LandCase):
    def test_a_quiet_day(self) -> None:
        for hosted in PLACES:
            with self.subTest(hosted=hosted):
                w, j = self.reviewed(hosted)
                before = self.moves(w)
                self.assertTrue(j.land()["merged"])
                self.landed_once(w, j, before)

    def test_after_a_crash_the_dispatcher_finishes_what_the_owner_started(self) -> None:
        for hosted, when in CRASHES:
            with self.subTest(hosted=hosted, when=when):
                w, j = self.reviewed(hosted)
                before = self.moves(w)
                w.landing_dies(when)
                w.owner_dies(*j.landing())
                for _ in range(2):
                    w.tick()
                self.landed_once(w, j, before)

    def test_after_a_crash_the_same_command_finishes_it_too(self) -> None:
        for hosted, when in CRASHES:
            with self.subTest(hosted=hosted, when=when):
                w, j = self.reviewed(hosted)
                before = self.moves(w)
                w.landing_dies(when)
                w.owner_dies(*j.landing())
                self.assertTrue(j.land()["merged"])
                self.landed_once(w, j, before)

    def test_a_checkout_that_is_away_for_a_while_decides_nothing(self) -> None:
        """A disk that is not mounted. The change may have landed already, so it is neither refused nor shown as held."""
        for when in ("before", "after"):
            with self.subTest(when=when):
                w, j = self.reviewed()
                before = self.moves(w)
                w.landing_dies(when)
                w.owner_dies(*j.landing())
                aside = w.repo.with_name(f"{w.repo.name}.aside")
                w.repo.rename(aside)
                w.tick()
                aside.rename(w.repo)
                for _ in range(2):
                    w.tick()
                self.landed_once(w, j, before)

    def test_a_registry_that_cannot_be_read_for_a_while_decides_nothing(self) -> None:
        for hosted in PLACES:
            with self.subTest(hosted=hosted):
                w, j = self.reviewed(hosted)
                before = self.moves(w)
                w.landing_dies("after")
                w.owner_dies(*j.landing())
                registry = repos_store_file()
                kept = registry.read_bytes()
                registry.write_bytes(b"{ broken")
                w.tick()
                registry.write_bytes(kept)
                for _ in range(2):
                    w.tick()
                self.landed_once(w, j, before)

    def test_an_answer_that_got_lost_is_not_a_failure(self) -> None:
        w, j = self.reviewed(True)
        assert w.forge is not None
        before = self.moves(w)
        w.forge.set(lose_reply=True)
        j.land()
        w.forge.set(lose_reply=False)
        w.tick()
        self.landed_once(w, j, before)

    def test_a_forge_that_is_away_is_never_reported_as_landed(self) -> None:
        w, j = self.reviewed(True)
        assert w.forge is not None
        before = self.moves(w)
        w.forge.set(down=True)
        self.assertFalse(j.land().get("merged"))
        w.forge.set(down=False)
        for _ in range(2):
            w.tick()
        # Nothing was sent, so either it was refused then or it is finished now. It is never both, and never in between.
        if self.moves(w) == before:
            self.assertTrue(j.land()["merged"])
        self.landed_once(w, j, before)


class TestItIsStillAllowed(LandCase):
    def crashed(self, hosted: bool) -> tuple[World, Work, int]:
        w, j = self.reviewed(hosted)
        before = self.moves(w)
        w.landing_dies("before")
        w.owner_dies(*j.landing())
        return w, j, before

    def test_a_pause_holds_it_and_resuming_lets_it_finish(self) -> None:
        for hosted in PLACES:
            with self.subTest(hosted=hosted):
                w, j, before = self.crashed(hosted)
                self.assertTrue(w.owner_types("pause", j.id)["paused"])
                w.tick()
                self.assertEqual(self.moves(w), before)
                self.assertEqual(w.owner_types("resume", j.id)["exit"], 0)
                w.tick()
                self.landed_once(w, j, before)

    def test_what_changed_since_ends_it(self) -> None:
        for hosted in PLACES:
            for what in ("new work", "a rejection"):
                with self.subTest(hosted=hosted, what=what):
                    w, j, before = self.crashed(hosted)
                    if what == "a rejection":
                        j.review(code="reject")
                    elif w.forge is None:
                        j.advance(9)
                    else:
                        w.forge.commit(j.branch, "app.py", "VALUE = 9\n")
                    for _ in range(2):
                        w.tick()
                    self.assertEqual(self.moves(w), before)
                    [end] = [e for e in ledger.read(j.id) if e.type == "action.settled" and "merged" in json.dumps(e.data)]
                    self.assertEqual(end.data["outcome"], "refused")


class TestWhoMayLand(LandCase):
    def test_an_agents_unfinished_landing_ends_when_the_owner_wants_to_be_asked(self) -> None:
        w, j = self.reviewed(True, merge_policy="auto")
        assert w.forge is not None
        before = self.moves(w)
        w.forge.set(ignore_merge=True, lose_reply=True)  # it was sent, nothing happened and no answer came
        self.assertFalse(j.agent("land").get("merged"))
        self.assertEqual([e.data["kind"] for e in ledger.outstanding(ledger.read(j.id))], ["land"])
        self.assertEqual(w.owner_types("update", w.name, "--merge-policy", "ask")["exit"], 0)
        w.forge.set(ignore_merge=False, lose_reply=False)
        for _ in range(2):
            w.tick()
        self.assertEqual(self.moves(w), before, "it was allowed when it was asked for, not any more")
        self.assertIn("question_id", j.agent("land"))
        self.assertTrue(j.land()["merged"], "the owner can")

    def test_a_target_that_moved_is_looked_at_again(self) -> None:
        """The owner saw this change against that target. Something else landed there since."""
        for how in ("crash", "answer"):
            with self.subTest(how=how):
                w, j = self.reviewed(True)
                assert w.forge is not None
                if how == "crash":
                    w.landing_dies("before")
                    w.owner_dies(*j.landing())
                else:
                    w.agent_types(*j.landing())
                    yes = w.ask("decide", j.id, option="land")
                w.forge.commit("main", "other.py", "OTHER = 1\n")
                before = self.moves(w)
                if how == "answer":
                    self.assertEqual(w.press(yes, note="")[0], 409)
                for _ in range(2):
                    w.tick()
                self.assertEqual(self.moves(w), before)
                self.assertTrue(j.land()["merged"], "asked again, it lands")

    def test_an_earlier_landing_answers_for_its_own_commit_only(self) -> None:
        for hosted in PLACES:
            with self.subTest(hosted=hosted):
                w, j = self.reviewed(hosted)
                self.assertTrue(j.land()["merged"])
                other = j.land("b" * 40)
                self.assertFalse(other.get("merged"), other)
                self.assertNotEqual(other["exit"], 0)

    def test_where_landing_waits_an_agent_asks_and_the_answer_lands_it(self) -> None:
        w, j = self.reviewed(True)
        before = self.moves(w)
        said = [j.agent("land"), j.agent("land")]
        self.assertEqual(self.moves(w), before)
        self.assertEqual(len({s["question_id"] for s in said}), 1, "one question however often it asks")
        [question] = w.owner("questions")["questions"]
        self.assertIn("#41", json.dumps(question))
        self.assertIn(j.head, json.dumps(question), "the owner sees exactly what would land")
        self.assertIn(j.head[:8], question["question"])
        self.assertNotRegex(question["question"], r"[0-9a-f]{40}", "short enough to read")
        with w.messages() as told:
            self.assertEqual(w.press(w.ask("decide", j.id, option="land"))[0], 201)
            for _ in range(2):
                w.tick()
        self.landed_once(w, j, before)
        self.assertEqual(len([m for m in told if said[0]["question_id"] in m["content"]]), 1)

    def test_not_now_stands_for_this_commit_and_the_owner_can_still_land_it(self) -> None:
        w, j = self.reviewed(True)
        before = self.moves(w)
        j.agent("land")
        self.assertEqual(w.press(w.ask("decide", j.id, option="not_now"), note="After the release.")[0], 201)
        self.assertNotIn("question_id", {k: v for k, v in j.agent("land").items() if k == "directive"})
        self.assertEqual(w.owner("questions")["questions"], [])
        self.assertTrue(j.land()["merged"])
        self.landed_once(w, j, before)

    def test_where_factonio_may_land_nobody_is_asked(self) -> None:
        w, j = self.reviewed(True, merge_policy="auto")
        before = self.moves(w)
        self.assertTrue(j.agent("land")["merged"])
        self.landed_once(w, j, before)
        self.assertEqual([e for e in ledger.read(j.id) if e.actor == "owner" and e.data["kind"] != "done" and "merge" in json.dumps(e.data)], [],
                         "it does not say that the owner landed it")

    def test_a_terminal_that_may_be_an_agents_asks_too(self) -> None:
        for hosted in PLACES:
            with self.subTest(hosted=hosted):
                w, j = self.reviewed(hosted)
                before = self.moves(w)
                for said in (w.owner(*j.landing()), w.agent_types(*j.landing())):
                    self.assertNotEqual(said["exit"], 0)
                    self.assertIn("question_id", said)
                self.assertEqual(self.moves(w), before)

    def test_one_landing_is_one_thing_to_answer(self) -> None:
        """The open question replaces the general "ready to land" item, and "Not now" is an answer to both."""
        for hosted in PLACES:
            with self.subTest(hosted=hosted):
                w, j = self.reviewed(hosted)
                w.agent_types(*j.landing())
                w.tick()
                self.assertEqual(w.waiting(), [(j.id, "decision")])
                [no] = [a for a in w.asks(j.id) if a["pins"].get("option") == "not_now"]
                self.assertEqual(w.press(no, note="")[0], 201)
                w.tick()
                self.assertEqual(w.waiting(), [], "it said that it does not ask again for this commit")
                self.assertTrue(j.land()["merged"], "the owner can still do it")

    def test_a_question_about_an_older_commit_lands_nothing(self) -> None:
        w, j = self.reviewed(True)
        before = self.moves(w)
        w.agent_types(*j.landing())
        [yes] = [a for a in w.asks(j.id) if a["pins"].get("option") == "land"]
        assert w.forge is not None
        ref, git = f"refs/heads/{j.branch}", ["git", "-C", str(w.forge.origin), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        pushed = subprocess.run([*git, "commit-tree", f"{ref}^{{tree}}", "-p", ref, "-m", "Pushed later."], capture_output=True, text=True, check=True)
        subprocess.run([*git, "update-ref", ref, pushed.stdout.strip()], check=True)
        code, said = w.press(yes, note="")
        self.assertEqual(code, 409, said)
        self.assertNotRegex(json.dumps(said), r"[0-9a-f]{40}", "no full digest in what the owner reads")
        w.tick()
        self.assertEqual(self.moves(w), before)
        self.assertNotIn("land", [a["pins"].get("option") for a in w.asks(j.id)])

    def test_what_somebody_merged_by_hand_is_landed_and_nobody_is_credited(self) -> None:
        """Also for a local branch. Factonio did not do it, and running the command afterwards does not make it so."""
        for hosted in (False, True):
            for who in ("agent", "owner"):
                with self.subTest(hosted=hosted, who=who):
                    w, j = self.reviewed(hosted)
                    if hosted:
                        assert w.forge is not None
                        w.forge.merged_by_hand(int(j.change or 41))
                    else:
                        for args in (("checkout", "-q", "main"), ("merge", "-q", "--no-ff", "-m", "By hand.", str(j.branch))):
                            subprocess.run(["git", *args], cwd=w.repo, check=True, capture_output=True)
                    done = j.land() if who == "owner" else w.tool("factonio_land_change", repo=w.name, change_id=j.change or j.branch,
                                                                  expected_head_sha=j.head, workstream=j.id)
                    self.assertTrue(done.get("merged"), done)
                    w.tick()
                    self.assertEqual([u["merge_state"] for u in j.shown()["units"]], ["merged"])
                    self.assertEqual(w.waiting(), [], "nobody is asked to land it")
                    [row] = [r for r in landings() if r["workstream"] == j.id]
                    self.assertEqual(row["actor"], "system", row)
                    self.assertIn("already merged", row["why"])


if __name__ == "__main__":
    unittest.main()
