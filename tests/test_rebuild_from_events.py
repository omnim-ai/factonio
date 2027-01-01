"""Everything a screen, a report or a command shows comes out of the ledger. Written by the reviewer: do not edit.

Step 4 of the ledger plan: "a rebuild from events gives exactly what the screens show". Real work is played through, every page is
read, then the old Trail and every cache are taken away and every page is read again.
"""

from __future__ import annotations

import unittest
from typing import Any, ClassVar

from factonio import ledger
from tests._promise_world import REVIEWERS, World, world

PAGES = ("/status", "/trail/audit", "/v2/events", "/v2/trail",
         "/v2/insights?range=24h", "/v2/workstreams", "/v2/inbox", "/v2/repos", "/v2/policy")
COMMANDS = (("status",), ("trail",), ("report",), ("metrics",))
CLOCK = frozenset({"generated_at", "generated_ms", "as_of", "now", "age_s", "checked_at", "elapsed_seconds", "cursor"})  # when the page was made, not what it says


def said(answer: Any) -> Any:
    if isinstance(answer, dict):
        return {k: said(v) for k, v in answer.items() if k not in CLOCK}
    return [said(v) for v in answer] if isinstance(answer, list) else answer


def differences(a: Any, b: Any, where: str = "") -> set[str]:
    """Each place once, without its value: the list of what still comes from somewhere else."""
    if isinstance(a, dict) and isinstance(b, dict):
        return {d for k in a.keys() | b.keys() for d in (differences(a[k], b[k], f"{where}.{k}") if k in a and k in b else {f"{where}.{k}"})}
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return {d for x, y in zip(a, b, strict=True) for d in differences(x, y, f"{where}[]")}
    return set() if a == b else {where or "everything"}


class TestTheScreens(unittest.TestCase):
    w: ClassVar[World]
    before: ClassVar[dict[Any, Any]]
    after: ClassVar[dict[Any, Any]]
    names: ClassVar[list[str]]

    @classmethod
    def setUpClass(cls) -> None:
        from factonio.projections import memo

        w = cls.w = cls.enterClassContext(world(hosted=True, merge_policy="auto", publish_policy="auto", max_retries="2"))
        landed = w.start(mode="feature", title="Landed")
        assert landed.define(9, goal="app.VALUE is 9.")["ok"] and landed.spawn_build(unit="value")["ok"]
        assert landed.build(9, opens_pr=True)["ok"] and landed.verify(unit="value")["ok"]
        assert all(landed.report(reviewer)["ok"] for reviewer in REVIEWERS)
        w.tick()
        assert landed.agent("land")["merged"]
        rejected = w.start(title="Rejected")
        assert rejected.build(3, opens_pr=True, files={"b.py": "B = 1\n"})["ok"]
        rejected.review(code="reject")
        built = w.start(title="Built")
        assert built.build(opens_pr=True, files={"c.py": "C = 1\n"})["ok"]
        repaired = w.start(title="Repaired")
        assert repaired.build(3, opens_pr=True, files={"d.py": "D = 1\n"})["ok"]
        repaired.review(code="reject")
        w.tick()
        assert repaired.repair(2)["ok"]
        paused = w.start(title="Paused")
        assert w.owner("pause", paused.id)["paused"]
        w.tick()
        cls.names = [j.id for j in (landed, rejected, built, repaired, paused)]
        cls.before = cls.shown()
        for file in w.home.rglob("trail.db*"):
            file.unlink()
        memo.clear()
        cls.after = cls.shown()

    @classmethod
    def shown(cls) -> dict[Any, Any]:
        pages = {page: cls.w.api("GET", page) for page in (*PAGES, *(f"/v2/workstreams/{name}" for name in cls.names))}
        return {**{page: {"status": status, "body": said(body)} for page, (status, body) in pages.items()},
                **{command: said(cls.w.owner(*command)) for command in COMMANDS}}

    def test_every_page_and_command_says_the_same_without_the_old_trail(self) -> None:
        for place, was in self.before.items():
            with self.subTest(place=place):
                self.assertEqual(sorted(differences(was, self.after[place])), [])

    def test_every_page_opens(self) -> None:
        for answers in (self.before, self.after):
            self.assertEqual({p: a["status"] for p, a in answers.items() if isinstance(p, str) and a["status"] != 200}, {})

    def test_nothing_is_written_to_the_old_trail(self) -> None:
        w = self.w
        j = w.start(title="Later")
        self.assertTrue(j.build(opens_pr=True, files={"e.py": "E = 1\n"})["ok"])
        j.review()
        w.tick()
        self.assertTrue(ledger.read(j.id))
        self.assertEqual([file.name for file in w.home.rglob("trail.db")], [])


if __name__ == "__main__":
    unittest.main()
