"""Issue #639 Unit 1: a standard review's current failing set can combine a fresh rejection in one phase with an older
surviving rejection in the other. Its round starts at its newest failure, so only a Build created after every failure
in that set retires it: a retry created between them never disables or removes the fresh rejection, a later one does
in every state, a fresh pass alone never revives the old failure, and an explicitly linked panel counts as one failure
dated by its earliest lane. The persisted decision, Inbox, item detail, status and Workstreams must agree."""

from __future__ import annotations

import json
import unittest
from typing import Any, Optional

from tests import test_rejection_retry_fresh as fresh
from tests import test_v2_rejection_retirement as rt
from tests import test_v2_workstreams as fx
from tests._repo_fixtures import seed_check

T0, SHA = fx.T0, fx.SHA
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


def _record(code: str, behavior: str, *, pending: str | None = None) -> None:
    from hermes_cli.kanban_db_connect import connect_closing
    from tests._repo_fixtures import seed_review
    from factonio.trail import log_decision
    cards = {"code": code, "behavior": behavior}
    with connect_closing() as conn:
        votes = {lane: json.loads(conn.execute("SELECT metadata FROM task_runs WHERE task_id=?", (cid,)).fetchone()[0])["verdict"]
                 for lane, cid in cards.items() if cid != pending}
    seed_review(fresh.WS, cards, repository=fresh.REPO, head=fresh.HEAD, change=634, unit=fresh.UNIT, verdicts=votes)
    log_decision("spawn_verify", workstream=fresh.WS, repo_slug=fresh.SLUG, result="spawned",
                 evidence={**fresh.TARGET, "unit": fresh.UNIT, "reviewed_base_branch": "main",
                           "verify_code_task_id": code, "verify_behavior_task_id": behavior})


class TestMixedAgeFailingSet(unittest.TestCase):
    def observe(self, cards: list[dict[str, Any]]) -> tuple[Optional[dict[str, Any]], int]:
        from tests._repo_fixtures import _set_repo_field
        board = fresh._PanelBoard()
        board.setUp()
        try:
            _set_repo_field(fresh.SLUG, max_retries=3)
            lanes: dict[str, str] = {}
            ordered = sorted(cards, key=lambda c: (c["created_at"], c["seq"]))
            last = next(c for c in reversed(ordered) if c["phase"] != "build")
            # A late pass finishes the earlier round; it does not start a review of the retry.
            late = last["id"] if last["verdict"] == "pass" and last["id"].startswith("t_f_") else None
            for card in ordered:
                phase, cid = card["phase"], card["id"]
                if phase == "build":
                    if late and lanes:
                        assigned = {**lanes, last["phase"]: late}
                        _record(assigned["verify-code"], assigned["verify-behavior"], pending=late)
                    board.card(cid, fresh.BUILD, phase, int(card["created_at"]), fresh.TARGET if cid == "t_b" else None)
                    board.status(cid, card["status"])
                else:
                    lanes[phase] = cid
                    board.card(cid, _verify(phase), phase, int(card["created_at"]), {**fresh.TARGET, "verdict": card["verdict"]})
                if cid == late:
                    seed_check(fresh.WS, cid, card["verdict"])
                elif cid == last["id"]:
                    _record(lanes["verify-code"], lanes["verify-behavior"])
            board.gate()
            return board.read()
        finally:
            board.doCleanups()

    def expected_pins(self, phase: str, other: str) -> list[str]:
        return sorted([_fresh(phase)["id"], *([_old_id(PHASES[phase])] if other == "reject" else [])])

    def assert_actionable(self, cards: list[dict[str, Any]], pins: list[str]) -> None:
        item, count = self.observe(cards)
        assert item is not None
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"], item["facts"]["review"]["verify_card_ids"],
                          count), ("needs_you", True, True, pins, 1))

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
                            item, count = self.observe([*_cards(phase, other), rt._retry(early, seq=10), _fresh(phase), later])
                            if status not in PENDING:
                                self.assertEqual((item, count), (None, 0))
                                continue
                            assert item is not None
                            sign = item["sign"]
                            self.assertEqual((item["lane"], item["needs_you"], sign["enabled"], sign["disabled_reason"],
                                              item["facts"]["review"]["verify_card_ids"], count),
                                             ("handled", False, False, "Retry 3 of 4 is running",
                                              self.expected_pins(phase, other), 0))

    def test_a_same_second_tie_with_the_fresh_rejection_follows_board_order(self):
        for phase in PHASES:
            for status in STATES:
                with self.subTest(phase, status=status):
                    base = [*_cards(phase, "reject"), rt._retry("done", seq=10), _fresh(phase, seq=20)]
                    before = rt._retry(status, at=T0 + 200, cid="t_r3", seq=19)
                    self.assert_actionable([*base, before], self.expected_pins(phase, "reject"))
                    after = rt._retry(status, at=T0 + 200, cid="t_r3", seq=21)
                    item, _ = self.observe([*base, after])
                    self.assertEqual(item["lane"] if item else None,
                                     "handled" if status in PENDING else None)

    def test_a_fresh_pass_alone_never_revives_the_old_failure(self):
        for phase in PHASES:
            with self.subTest(phase):
                self.assertEqual(self.observe([*_cards(phase, "reject"), rt._retry("done", seq=10), _fresh(phase, "pass")]), (None, 0))
                late = {**_cards(phase, "reject")[2], "id": "t_late", "created_at": T0 + 12, "seq": 3}
                self.assertEqual(self.observe([*_cards(phase, "reject"), late, rt._retry("done", seq=10)]), (None, 0))

    def test_a_panel_is_one_failure_dated_by_its_earliest_lane_and_unknown_order_never_retires(self):
        from factonio.orchestrator.review_questions import failure_order

        order = {"t_a": 10, "t_lane": 50, "t_b": 20, "t_first": 5}
        self.assertEqual(failure_order(["t_a", "t_b"], order), 20)
        panel = failure_order(["t_first", "t_lane"], order, panel=True)
        self.assertEqual(panel, 5)
        assert panel is not None
        self.assertEqual(failure_order(["t_a", "vp_1"], {**order, "vp_1": panel}), 10)
        self.assertEqual(failure_order(["t_b", "vp_1"], {**order, "vp_1": panel}), 20)
        for ids in ([], ["t_a", "t_gone"], ["t_a", "vp_gone"], ["t_a", "7"]):
            self.assertIsNone(failure_order(ids, order), ids)
        self.assertEqual(failure_order([c for c in ["t_a", "t_b", "t_gone"] if c in order], order, panel=True), 10)


def _verify(phase: str) -> str:
    """A standard (non-panel) Verify Card body of `fresh.UNIT` on Change #634 at `fresh.HEAD`."""
    lane = "Code" if phase == "verify-code" else "Behavior"
    return (f"## Factonio {lane} Check Card\n- Repository: `{fresh.REPO}`\n- Pull Request: `{fresh.REPO}#634`\n"
            f"- Expected HEAD SHA: `{fresh.HEAD}`\n- Workstream: `{fresh.WS}`\n- Unit: `{fresh.UNIT}`\n")


class TestMixedAgeFailingSetOverHttp(fresh._PanelBoard):
    """Change #634: Build, then Code and Behavior both reject; an untargeted retry; a fresh rejection in one phase."""

    def verdict(self, cid: str, phase: str, at: int, verdict: str) -> None:
        self.card(cid, _verify(phase), phase, at, {**fresh.TARGET, "verdict": verdict})

    def board(self, phase: str, verdict: str = "reject") -> tuple[str, str]:
        self.card("t_654ee448", fresh.BUILD, "build", 1797710271, fresh.TARGET)
        self.verdict("t_old_code", "verify-code", 1797713173, "reject")
        self.verdict("t_old_beh", "verify-behavior", 1797713174, "reject")
        _record("t_old_code", "t_old_beh")
        self.gate()
        item, count = self.read()
        assert item is not None
        self.assertEqual((item["lane"], sorted(item["facts"]["review"]["verify_card_ids"]), count),
                         ("needs_you", ["t_old_beh", "t_old_code"], 1))
        fresh_id = f"t_new_{phase[7:]}"
        other = "verify-behavior" if phase == "verify-code" else "verify-code"
        peer = f"t_peer_{other[7:]}"
        self.verdict(peer, other, 1797713175, "reject")
        pair = (fresh_id, peer) if phase == "verify-code" else (peer, fresh_id)
        if verdict == "pass":
            _record(*pair, pending=fresh_id)
        self.card("t_retry", fresh.BUILD, "build", 1797713610, None)
        self.status("t_retry", "done")
        self.assertEqual(self.read(), (None, 0))
        self.verdict(fresh_id, phase, 1797714000, verdict)
        if verdict == "pass":
            seed_check(fresh.WS, fresh_id, verdict)
        else:
            _record(*pair)
        return fresh_id, peer

    def walk(self, phase: str) -> None:
        fresh_id, old_other = self.board(phase)
        pins: Optional[dict[str, Any]] = None
        for status in STATES:  # the retry created between the old and the fresh failure, in every state
            with self.subTest(phase, early=status):
                self.status("t_retry", status)
                item, count = self.read()
                assert item is not None
                self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"],
                                  sorted(item["facts"]["review"]["verify_card_ids"]), count),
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
        self.board("verify-code", "pass")
        self.assertEqual(self.read(), (None, 0))


if __name__ == "__main__":
    unittest.main()
