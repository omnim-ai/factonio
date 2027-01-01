"""Moving a branch onto a newer main is a recorded action. Written by the reviewer: do not edit.

`R6`, `R27` and `R35` of `docs/PROMISES.md`. A push that nobody recorded would leave a reviewed change at a commit that nobody can explain.
"""

from __future__ import annotations

import unittest
from contextlib import AbstractContextManager
from dataclasses import replace
from typing import Any, Callable
from unittest import mock

from factonio import ledger
from factonio.ledger.moves import moves as recorded_moves
from factonio.repos import moves
from tests._promise_gh import _git
from tests._promise_world import Work, World, world
from tests.test_any_finished_card import EVERY_WAY, disturb


def the_end_is_not_recorded() -> AbstractContextManager[Any]:
    """The process goes on, but how an action ended cannot be written."""
    real = ledger.append

    def append(stream: str, write: Callable[[list[Any]], list[Any]], *args: Any, **kw: Any) -> Any:
        def checked(events: list[Any]) -> list[Any]:
            new = write(events)
            if any(e.type == "action.settled" for e in new):
                raise ledger.LedgerUnavailable("The record is gone.")
            return new
        return real(stream, checked, *args, **kw)

    return mock.patch.object(ledger, "append", side_effect=append)


class TestRestacking(unittest.TestCase):
    def behind(self) -> tuple[World, Work]:
        """A reviewed pull request, and a main that moved on elsewhere."""
        w: World = self.enterContext(world(hosted=True, merge_policy="auto", publish_policy="auto"))
        j = w.start(mode="feature")
        self.assertTrue(j.define()["ok"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(opens_pr=True)["ok"])
        j.review(unit="value")
        w.tick()
        assert w.forge is not None
        w.forge.commit("main", "elsewhere.txt", "moved on\n")
        return w, j

    def restack(self, w: World, j: Work) -> dict[str, Any]:
        return w.tool("factonio_restack_change", repo=w.name, change_id=j.change, workstream=j.id)

    def pushes(self, w: World, j: Work) -> int:
        assert w.forge is not None
        return w.forge.pushes(j.branch)

    def recorded(self, j: Work) -> list[tuple[str, str]]:
        """Each restack that was asked for and how it ended."""
        events = ledger.read(j.id)
        asked = [e for e in events if e.type == "action.requested" and "restack" in e.data["kind"]]
        ends = {e.cause: e.data["outcome"] for e in events if e.type == "action.settled"}
        return [(str(e.data.get("old_head")), ends.get(e.id, "open")) for e in asked]

    def lands_as_the_same_change(self, j: Work, head: str) -> bool:
        j.head = head
        self.assertFalse(j.agent("land").get("merged"), "the review was for the commit before")
        return bool(j.agent("land", allow_patch_continuity=True).get("merged"))

    def test_it_is_recorded_and_the_same_change_keeps_its_review(self) -> None:
        for how in (None, *EVERY_WAY):
            with self.subTest(how=how):
                w, j = self.behind()
                old = j.head
                moved = self.restack(w, j)
                self.assertTrue(moved["ok"] and moved["pushed"], moved)
                self.assertEqual(self.recorded(j), [(old, "done")])
                finished = [c.id for c in j.cards() if c.status == "done"]
                for card in (finished[:-1] if how == "archived" else finished) if how else ():
                    disturb(card, str(how))
                self.assertTrue(self.lands_as_the_same_change(j, moved["new_head_sha"]))

    def test_what_cannot_be_recorded_is_not_pushed(self) -> None:
        w, j = self.behind()
        before = self.pushes(w, j)
        with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("The record is gone.")):
            self.assertFalse(self.restack(w, j).get("ok"))
        self.assertEqual((self.pushes(w, j), self.recorded(j)), (before, []))
        self.assertTrue(self.restack(w, j)["ok"])

    def test_one_that_was_pushed_is_found_again_and_never_pushed_twice(self) -> None:
        w, j = self.behind()
        before = self.pushes(w, j)
        with the_end_is_not_recorded():
            self.restack(w, j)
        self.assertEqual(self.pushes(w, j), before + 1)
        self.assertEqual([end for _, end in self.recorded(j)], ["open"], "it was asked for, and nobody knows yet how it ended")
        w.tick()
        again = self.restack(w, j)
        self.assertTrue(again["ok"], again)
        self.assertEqual(self.pushes(w, j), before + 1)
        self.assertEqual([end for _, end in self.recorded(j)][0], "done")
        self.assertTrue(self.lands_as_the_same_change(j, again["new_head_sha"]))

    def test_while_nobody_can_see_the_branch_no_second_move_starts(self) -> None:
        """Whoever asks: this Workstream, or somebody who names none."""
        for asks in ("the same Workstream", "nobody in particular"):
            with self.subTest(asks=asks):
                w, j = self.behind()
                with the_end_is_not_recorded():
                    self.restack(w, j)
                assert w.forge is not None
                w.forge.commit("main", "again.txt", "moved on again\n")
                before = self.pushes(w, j)
                args = {"repo": w.name, "change_id": j.change, **({"workstream": j.id} if asks == "the same Workstream" else {})}
                with mock.patch.object(moves, "remote_branch_commit", return_value=None):
                    w.tick()
                    self.assertEqual([end for _, end in self.recorded(j)], ["open"], "not seeing it proves nothing")
                    refused = w.tool("factonio_restack_change", **args)
                self.assertFalse(refused.get("ok"), refused)
                self.assertIn("An earlier branch move is not confirmed", refused["error"])
                self.assertEqual(self.pushes(w, j), before)
                moved = w.tool("factonio_restack_change", **args)
                self.assertTrue(moved["ok"], moved)
                self.assertEqual(self.pushes(w, j), before + 1)
                self.assertTrue(self.lands_as_the_same_change(j, moved["new_head_sha"]), "both moves carry the review")

    def test_the_same_patch_can_still_need_a_new_review(self) -> None:
        """A generated file that both sides changed, for example. What the receipt says counts, not that the patch is the same."""
        w, j = self.behind()
        self.assertTrue(self.restack(w, j)["ok"])
        events = ledger.read(j.id)
        [end] = [e for e in events if e.type == "action.settled" and "same_patch" in e.data]
        self.assertTrue(end.data["same_patch"])
        for carries, result in ((True, "continuous"), (False, "reverify_required")):
            said = replace(end, data={**end.data, "result": {**end.data["result"], "verdict_continuous": carries}})
            [row] = recorded_moves([[said if e == end else e for e in events]])
            self.assertEqual(row["result"], result)

    def test_a_base_that_did_not_change_is_not_called_changed(self) -> None:
        """The push arrived and the process ended before GitHub moved the pull request onto its new base."""
        w, j = self.behind()
        with the_end_is_not_recorded():
            self.restack(w, j)
        [asked] = [e for e in ledger.read(j.id) if e.type == "action.requested" and e.data["kind"] == "restack"]
        w.tick()
        assert w.forge is not None
        _git(str(w.forge.origin), "branch", "release", "main")
        for there, end in (("main", "refused"), ("release", "done")):
            w.forge.pr(j.change, base=there)
            onto = {**asked.data, "retarget": True, "proposal": {**asked.data["proposal"], "target_base": "release"}}
            ledger.append(j.id, lambda _, onto=onto: [ledger.New("action.requested", "system", onto)])
            w.tick()
            self.assertEqual([end for _, end in self.recorded(j)][-1], end, there)

    def test_a_later_commit_ends_an_unconfirmed_move_and_gets_its_own_review(self) -> None:
        """Somebody pushed on top before anybody looked. Whatever the move did, it is over: it carries no review and blocks nothing."""
        w, j = self.behind()
        with the_end_is_not_recorded():
            self.restack(w, j)
        assert w.forge is not None
        later = w.forge.commit(j.branch, "more.txt", "on top\n")
        w.tick()
        self.assertEqual([end for _, end in self.recorded(j)], ["refused"], "the branch is not where the move would have left it")
        j.head = later
        self.assertFalse(j.agent("land", allow_patch_continuity=True).get("merged"), "nobody reviewed the later commit")
        w.forge.commit("main", "again.txt", "moved on again\n")
        moved = self.restack(w, j)
        self.assertTrue(moved.get("ok"), moved)
        j.head = moved["new_head_sha"]
        j.review(unit="value")
        w.tick()
        self.assertTrue(j.agent("land")["merged"])

    def test_a_damaged_or_unconfirmed_move_stops_no_other_workstream(self) -> None:
        for state in ("unconfirmed", "damaged"):
            with self.subTest(state=state):
                w, j = self.behind()
                k = w.start(mode="quick", title="Elsewhere")
                self.assertTrue(k.build(opens_pr=True, files={"k.py": "K = 1\n"})["ok"])
                k.review()
                w.tick()
                assert w.forge is not None
                w.forge.commit("main", "again.txt", "moved on again\n")
                if state == "unconfirmed":
                    with the_end_is_not_recorded():
                        self.restack(w, j)
                else:
                    ledger.append(j.id, lambda _: [ledger.New("action.requested", "system", {"kind": "restack"})])
                    w.tick()
                moved = self.restack(w, k)
                self.assertTrue(moved.get("ok"), moved)
                for path in ("/v2/workstreams", "/v2/inbox", f"/v2/workstreams/{k.id}"):
                    self.assertEqual(w.api("GET", path)[0], 200, path)
                k.head = moved["new_head_sha"]
                self.assertTrue(k.agent("land", allow_patch_continuity=True).get("merged"))
                if state == "damaged":
                    self.assertFalse(self.restack(w, j).get("ok"), "what happened to its branch is not known")


if __name__ == "__main__":
    unittest.main()
