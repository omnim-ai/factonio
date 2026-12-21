"""Issue #639 Unit 1: a standard review's current failing set can combine a fresh rejection in one phase with an older
surviving rejection in the other. Its round starts at its newest failure, so only a Build created after every failure
in that set retires it: a retry created between them never disables or removes the fresh rejection, a later one does
in every state, a fresh pass alone never revives the old failure, and an explicitly linked panel counts as one failure
dated by its earliest lane. Pure `workstreams.project_view` + `inbox.workstream_items`, then the same matrix over HTTP
(`GET /v2/inbox`, item detail, `GET /status`, `GET /v2/workstreams` list and detail agree)."""

from __future__ import annotations

import json
import unittest
from typing import Any, Optional

from tests import test_rejection_retry_fresh as fresh
from tests import test_v2_rejection_retirement as rt
from tests import test_v2_workstreams as fx

T0, SHA, KEY7 = fx.T0, fx.SHA, rt.KEY7
PR = {"repo": "acme/api", "number": 7, "head_sha": SHA}
STATES = ("todo", "ready", "running", "done", "blocked", "archived")
PENDING = frozenset({"todo", "ready", "running"})
PHASES = {"verify-code": "verify-behavior", "verify-behavior": "verify-code"}  # fresh phase -> the other phase


def _cards(fresh_phase: str, other: str) -> list[dict[str, Any]]:
    """Build ``t_b`` of Change #7, its Code ``t_vc`` and Behavior ``t_vb`` (``seq``: board order): the fresh phase's
    old Card rejects, the other phase's old Card has verdict ``other``."""
    verdicts = {fresh_phase: "reject", PHASES[fresh_phase]: other}
    return [{**c, "seq": i, "verdict": verdicts.get(c["phase"], c["verdict"])} for i, c in enumerate(rt._rejected())]


def _fresh(phase: str, verdict: str = "reject", at: float = T0 + 200, seq: int = 20) -> dict[str, Any]:
    return fx._card(f"t_f_{phase[7]}", phase, "done", at, pr=PR, verdict=verdict, unit="u1", seq=seq)


def _old_id(phase: str) -> str:
    return "t_vc" if phase == "verify-code" else "t_vb"


class TestMixedAgeFailingSet(unittest.TestCase):
    def expected_pins(self, phase: str, other: str) -> list[str]:
        return sorted([_fresh(phase)["id"], *([_old_id(PHASES[phase])] if other == "reject" else [])])

    def assert_actionable(self, cards: list[dict[str, Any]], pins: list[str]) -> None:
        view = rt._view(cards)
        item = rt._rejections(view)[KEY7]
        sign = rt._sign(item)
        self.assertEqual((item["lane"], item["needs_you"], sign["enabled"], sign["pins"]["verify_card_ids"],
                          view[0]["needs_you_count"]), ("needs_you", True, True, pins, 1))

    def test_a_retry_older_than_the_fresh_rejection_never_retires_it(self):
        for phase in PHASES:
            for other in ("reject", "pass"):
                for status in STATES:
                    with self.subTest(phase, other=other, status=status):
                        cards = [*_cards(phase, other), rt._retry(status, seq=10), _fresh(phase)]
                        self.assert_actionable(cards, self.expected_pins(phase, other))

    def test_a_retry_newer_than_every_failure_retires_it_in_every_state(self):
        for phase in PHASES:
            for other in ("reject", "pass"):
                for early in ("done", "running"):
                    for status in STATES:
                        with self.subTest(phase, other=other, early=early, status=status):
                            later = rt._retry(status, at=T0 + 300, cid="t_r3", seq=30)
                            view = rt._view([*_cards(phase, other), rt._retry(early, seq=10), _fresh(phase), later])
                            items = rt._rejections(view)
                            if status not in PENDING:
                                self.assertEqual((items, view[0]["needs_you_count"]), ({}, 0))
                                continue
                            sign = rt._sign(items[KEY7])
                            self.assertEqual((items[KEY7]["lane"], items[KEY7]["needs_you"], sign["enabled"],
                                              sign["disabled_reason"], sign["pins"]["verify_card_ids"],
                                              view[0]["needs_you_count"]),
                                             ("handled", False, False,
                                              f"Retry 2 of 3 is {'running' if status == 'running' else 'queued'}",
                                              self.expected_pins(phase, other), 0))

    def test_a_same_second_tie_with_the_fresh_rejection_follows_board_order(self):
        for phase in PHASES:
            for status in STATES:
                with self.subTest(phase, status=status):
                    base = [*_cards(phase, "reject"), rt._retry("done", seq=10), _fresh(phase, seq=20)]
                    before = rt._retry(status, at=T0 + 200, cid="t_r3", seq=19)
                    self.assert_actionable([*base, before], self.expected_pins(phase, "reject"))
                    after = rt._retry(status, at=T0 + 200, cid="t_r3", seq=21)
                    items = rt._rejections(rt._view([*base, after]))
                    self.assertEqual(items[KEY7]["lane"] if items else None,
                                     "handled" if status in PENDING else None)

    def test_a_fresh_pass_alone_never_revives_the_old_failure(self):
        for phase in PHASES:
            with self.subTest(phase):
                view = rt._view([*_cards(phase, "reject"), rt._retry("done", seq=10), _fresh(phase, "pass")])
                self.assertEqual((rt._rejections(view), view[0]["needs_you_count"]), ({}, 0))
                late = {**_cards(phase, "reject")[2], "id": "t_late", "created_at": T0 + 12, "seq": 3}
                view = rt._view([*_cards(phase, "reject"), late, rt._retry("done", seq=10)])
                self.assertEqual((rt._rejections(view), view[0]["needs_you_count"]), ({}, 0))  # a late old lane

    def test_a_panel_is_one_failure_dated_by_its_earliest_lane_and_unknown_order_never_retires(self):
        from factonio.projections.workstream_actions import Retirements

        def at(t: float) -> tuple[float, float, str]:
            return (t, 0.0, "")

        index = Retirements({}, {}, {"t_a": at(10), "t_lane": at(50), "t_b": at(20)}, {"vp_1": at(5)})
        self.assertEqual(index.failing_start(["t_a", "t_b"]), at(20))
        self.assertEqual(index.failing_start(["t_a"], "vp_1"), at(10))  # the panel's late lane never dates it
        self.assertEqual(index.failing_start(["t_b"], "vp_1"), at(20))
        for ids, panel in (([], None), (["t_a", "t_gone"], None), (["t_a"], "vp_gone"), (["t_a"], 7)):
            self.assertIsNone(index.failing_start(ids, panel), (ids, panel))
        self.assertEqual(index.round_start(["t_a", "t_b", "t_gone"]), at(10))  # a specialist roster: its first Card


def _verify(phase: str) -> str:
    """A standard (non-panel) Verify Card body of `fresh.UNIT` on Change #634 at `fresh.HEAD`."""
    lane = "Code" if phase == "verify-code" else "Behavior"
    return (f"## Factonio {lane} Check Card\n- Repository: `{fresh.REPO}`\n- Pull Request: `{fresh.REPO}#634`\n"
            f"- Expected HEAD SHA: `{fresh.HEAD}`\n- Workstream: `{fresh.WS}`\n- Unit: `{fresh.UNIT}`\n")


class TestMixedAgeFailingSetOverHttp(fresh._PanelBoard):
    """Change #634: Build, then Code and Behavior both reject; an untargeted retry; a fresh rejection in one phase."""

    def verdict(self, cid: str, phase: str, at: int, verdict: str) -> None:
        self.card(cid, _verify(phase), phase, at, {**fresh.TARGET, "verdict": verdict})

    def board(self, phase: str) -> tuple[str, str]:
        self.card("t_654ee448", fresh.BUILD, "build", 1797710271, fresh.TARGET)
        self.verdict("t_old_code", "verify-code", 1797713173, "reject")
        self.verdict("t_old_beh", "verify-behavior", 1797713174, "reject")
        self.gate()
        item, count = self.read()
        assert item is not None
        self.assertEqual((item["lane"], sorted(item["sign"]["pins"]["verify_card_ids"]), count),
                         ("needs_you", ["t_old_beh", "t_old_code"], 1))
        self.card("t_retry", fresh.BUILD, "build", 1797713610, None)
        self.status("t_retry", "done")
        self.assertEqual(self.read(), (None, 0))
        fresh_id = f"t_new_{phase[7:]}"
        self.verdict(fresh_id, phase, 1797714000, "reject")
        return fresh_id, "t_old_beh" if phase == "verify-code" else "t_old_code"

    def walk(self, phase: str) -> None:
        fresh_id, old_other = self.board(phase)
        pins: Optional[dict[str, Any]] = None
        for status in STATES:  # the retry created between the old and the fresh failure, in every state
            with self.subTest(phase, early=status):
                self.status("t_retry", status)
                item, count = self.read()
                assert item is not None
                self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"],
                                  sorted(item["sign"]["pins"]["verify_card_ids"]), count),
                                 ("needs_you", True, True, sorted([fresh_id, old_other]), 1))
                pins = pins or item["sign"]["pins"]
                self.assertEqual(item["sign"]["pins"], pins)
        self.status("t_retry", "done")
        self.card("t_r3", fresh.BUILD, "build", 1797714100, None)
        for status in STATES:  # a retry newer than every failure in the set
            with self.subTest(phase, later=status):
                self.status("t_r3", status)
                item, count = self.read()
                if status not in PENDING:
                    self.assertEqual((item, count), (None, 0))
                    continue
                assert item is not None
                self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], item["sign"]["pins"],
                                  count), ("handled", False, False, pins, 0))

    def test_a_fresh_code_rejection_with_an_older_behavior_rejection(self):
        self.walk("verify-code")

    def test_a_fresh_behavior_rejection_with_an_older_code_rejection(self):
        self.walk("verify-behavior")

    def test_a_fresh_pass_alone_never_revives_the_older_failure(self):
        self.board("verify-code")
        self.db.execute("UPDATE task_runs SET metadata=? WHERE task_id='t_new_code'",
                        (json.dumps({**fresh.TARGET, "verdict": "pass"}),))
        self.db.commit()
        self.assertEqual(self.read(), (None, 0))


if __name__ == "__main__":
    unittest.main()
