"""Issue #639 Unit 1: a newer round of the same stamped Unit retires an older rejection even when the two rounds were
grouped apart (an untargeted retry, a new Change). While the newer Build is queued or running the old
``review_rejection`` / ``specialist_rejection`` is ``handled`` with its Countersign disabled by the retry; once that
Build stops, the old one asks for nothing. Pure `workstreams.project_view` + `inbox.workstream_items`: the detail's
``needs_you_count`` and the inbox items agree for every case."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from typing import Any

from tests import test_v2_workstreams as fx
from factonio.projections import inbox
from factonio.projections import workstreams as ws

T0, SHA = fx.T0, fx.SHA
HEAD8 = "8" * 40
KEY7 = "pr:acme/api#7"


def _gate(number: int, head: str = SHA, repo: str = "acme/api") -> dict[str, Any]:
    return {**fx._gate(head, repo=repo), "change_id": number}


def _rejected(unit: str = "u1", number: int = 7, at: float = T0, prefix: str = "t", repo: str = "acme/api",
              head: str = SHA) -> list[dict[str, Any]]:
    pr = {"repo": repo, "number": number, "head_sha": head}
    return [fx._card(f"{prefix}_b", "build", "done", at, pr=pr, unit=unit),
            fx._card(f"{prefix}_vc", "verify-code", "done", at + 10, pr=pr, parents=[f"{prefix}_b"], verdict="reject",
                     unit=unit),
            fx._card(f"{prefix}_vb", "verify-behavior", "done", at + 11, pr=pr, parents=[f"{prefix}_b"],
                     verdict="pass", unit=unit)]


def _retry(status: str = "running", at: float = T0 + 100, unit: Any = "u1", cid: str = "t_r", **kw: Any
           ) -> dict[str, Any]:
    return fx._card(cid, "build", status, at, unit=unit, **{"repo_stamp": "acme/api", **kw})


POLICIES = {"acme/api": ("ask", "squash", "acme-api"), "acme/other": ("ask", "squash", "acme-other")}


def _view(cards: list[dict[str, Any]], gates: list[dict[str, Any]] | None = None, meta: dict[str, Any] | None = None,
          **kw: Any) -> ws.WorkstreamView:
    """`project_view` with every card repository registered (`_facts` resolves ``repo_policies`` per card)."""
    meta = {"change_gates": gates if gates is not None else [_gate(7)], **(meta or {})}
    return ws.project_view(fx._facts(cards, meta=meta, **{"repo_policies": POLICIES, **kw}))


def _rejections(view: ws.WorkstreamView, kind: str = "review_rejection") -> dict[Any, dict[str, Any]]:
    items = inbox.workstream_items(view)
    assert view[0]["needs_you_count"] == sum(1 for i in items if i["needs_you"])  # list / detail / inbox agree
    return {i["unit_key"]: i for i in items if i["kind"] == kind}


def _sign(item: dict[str, Any], kind: str = "countersign") -> dict[str, Any]:
    [sign] = [a for a in item["actions"] if a["kind"] == kind]
    return sign


class TestReviewRejectionRetirement(unittest.TestCase):
    def assert_handled(self, item: dict[str, Any], reason: str, kind: str = "countersign") -> None:
        sign = _sign(item, kind)
        self.assertEqual((item["lane"], item["needs_you"], sign["enabled"], sign["disabled_reason"]),
                         ("handled", False, False, reason))
        self.assertEqual((item["lane_reason"], item["sentence"]), (f"{reason}.", f"{reason}."))

    def test_an_untargeted_queued_or_running_retry_of_the_unit_retires_the_rejection(self):
        [item] = _rejections(_view(_rejected())).values()
        self.assertEqual((item["lane"], _sign(item)["enabled"]), ("needs_you", True))
        pins = _sign(item)["pins"]
        for status in ("todo", "ready", "running"):
            with self.subTest(status):
                view = _view([*_rejected(), _retry(status)])
                item = _rejections(view)[KEY7]
                self.assert_handled(item, "Retry 2 of 4 is running")
                self.assertEqual(_sign(item)["pins"], pins)  # the exact round it would have signed
                self.assertEqual((view[0]["needs_you_count"], view[0]["status"]), (0, "attention"))

    def test_once_a_newer_round_exists_the_older_rejection_never_asks_again(self):
        stopped = {"stopped build": [_retry("blocked", block_kind="transient")],
                   "untargeted finish": [_retry("done")],
                   "archived build": [_retry("archived")]}
        for name, extra in stopped.items():
            with self.subTest(name):
                view = _view([*_rejected(), *extra])
                self.assertEqual(_rejections(view), {})
                self.assertEqual(view[0]["needs_you_count"], 0)
                [unit] = [u for u in view[0]["units"] if u["key"] == KEY7]
                self.assertEqual([a["kind"] for a in unit["actions"] if a["kind"] == "countersign"], [])
                self.assertEqual(len(unit["rounds"]), 1)  # history stays

    def test_a_new_change_retires_the_old_one_and_its_own_rejection_prompts_only_for_its_round(self):
        gates = [_gate(7), _gate(8, HEAD8)]
        new = _rejected(number=8, at=T0 + 100, prefix="t_n", head=HEAD8)
        items = _rejections(_view([*_rejected(), *new], gates))
        self.assertEqual(list(items), ["pr:acme/api#8"])
        self.assertEqual((items["pr:acme/api#8"]["lane"], _sign(items["pr:acme/api#8"])["pins"]["change_id"]),
                         ("needs_you", 8))
        passed = [*new[:2], {**new[1], "id": "t_n_vc2", "created_at": T0 + 120, "verdict": "pass"}, new[2]]
        view = _view([*_rejected(), *passed], gates)
        self.assertEqual(_rejections(view), {})  # the new review passed: the old rejection stays retired
        self.assertEqual([i["kind"] for i in inbox.workstream_items(view) if i["needs_you"]], ["land_change"])
        running = _view([*_rejected(), *new, _retry(at=T0 + 200)], gates)
        self.assertEqual({k: i["lane"] for k, i in _rejections(running).items()},
                         {KEY7: "handled", "pr:acme/api#8": "handled"})
        self.assertEqual(_sign(_rejections(running)[KEY7])["disabled_reason"], "Retry 3 of 4 is running")

    def test_other_units_and_unrelated_or_older_builds_stay_independent(self):
        other = _rejected(unit="u2", number=9, at=T0 + 50, prefix="t_o")
        gates = [_gate(7), _gate(9)]
        items = _rejections(_view([*_rejected(), *other, _retry()], gates))
        self.assertEqual({k: i["lane"] for k, i in items.items()}, {KEY7: "handled", "pr:acme/api#9": "needs_you"})
        controls = {"unstamped retry": [_retry(unit=None)], "another unit's retry": [_retry(unit="u3")],
                    "older build": [_retry(at=T0 - 100)]}
        for name, extra in controls.items():
            with self.subTest(name):
                [item] = _rejections(_view([*_rejected(), *extra])).values()
                self.assertEqual((item["lane"], _sign(item)["enabled"]), ("needs_you", True))
        conflicting = [*_rejected(), {**_rejected()[2], "id": "t_vx", "created_at": T0 + 12, "unit": "u9"}]
        [item] = _rejections(_view([*conflicting, _retry()])).values()
        self.assertEqual(item["lane"], "needs_you")  # conflicting stamps never bridge
        foreign = _rejected(repo="acme/other")
        [item] = _rejections(_view([*foreign, _retry()], [_gate(7, repo="acme/other")])).values()
        self.assertEqual(item["lane"], "needs_you")  # the untargeted retry is stamped for another Repository

    def test_an_untargeted_build_counts_only_for_its_own_stamped_repository(self):
        noise = {"none": [], "home unrelated": [_retry("done", T0 + 300, "u7", "t_x")],
                 "foreign unrelated": [_retry("done", T0 + 300, "u7", "t_x", repo_stamp="acme/other")]}
        for name, extra in noise.items():
            for home in ("acme/api", "acme/other"):  # the Workstream repository never names a card's Repository
                for status in ("running", "done"):
                    with self.subTest(name, home=home, status=status):
                        foreign = _retry(status, repo_stamp="acme/other")
                        [item] = _rejections(_view([*_rejected(), foreign, *extra], meta={"repo": home})).values()
                        self.assertEqual((item["lane"], _sign(item)["enabled"]), ("needs_you", True))
                        own = _rejections(_view([*_rejected(), _retry(), *extra], meta={"repo": home}))[KEY7]
                        self.assertEqual((own["lane"], _sign(own)["enabled"]), ("handled", False))
                        done = _view([*_rejected(), _retry("done"), *extra], meta={"repo": home})
                        self.assertEqual(_rejections(done), {})

    def test_missing_unregistered_or_conflicting_repository_identity_never_retires(self):
        cases = {"unstamped": [_retry(repo_stamp=None)], "unregistered": [_retry(repo_stamp="acme/ghost")],
                 "conflicting group": [_retry(), {**_retry(cid="t_r2", at=T0 + 101), "parents": ["t_r"],
                                                  "repo_stamp": "acme/other"}],
                 "conflicting rejection": [_retry()]}
        for name, extra in cases.items():
            with self.subTest(name):
                cards = _rejected()
                if name == "conflicting rejection":
                    cards = [*cards[:2], {**cards[2], "repo_stamp": "acme/other"}]
                [item] = _rejections(_view([*cards, *extra])).values()
                self.assertEqual((item["lane"], _sign(item)["enabled"]), ("needs_you", True))

    def test_board_insertion_order_breaks_a_same_second_tie(self):
        cards = [{**c, "seq": i} for i, c in enumerate(_rejected())]
        later = _retry(at=T0 + 10, seq=5)  # the rejection round starts with its Verify card ``t_vc`` (T0 + 10)
        self.assertEqual(_rejections(_view([*cards, later]))[KEY7]["lane"], "handled")
        cards[1]["seq"] = 6
        self.assertEqual(_rejections(_view([*cards, later]))[KEY7]["lane"], "needs_you")

    def test_only_a_build_newer_than_the_governing_round_retires_it(self):
        fresh = [fx._card("t_f_vc", "verify-code", "done", T0 + 200, pr={"repo": "acme/api", "number": 7, "head_sha": SHA},
                          verdict="reject", unit="u1")]
        for status, lane in (("done", "needs_you"), ("running", "needs_you")):
            with self.subTest(status):  # the retry predates the fresh rejection: it never retires it
                item = _rejections(_view([*_rejected(), _retry(status), *fresh]))[KEY7]
                self.assertEqual((item["lane"], _sign(item)["enabled"], _sign(item)["pins"]["verify_card_ids"]),
                                 (lane, True, ["t_f_vc"]))
        item = _rejections(_view([*_rejected(), _retry("done"), *fresh, _retry(at=T0 + 300, cid="t_r3")]))[KEY7]
        self.assert_handled(item, "Retry 3 of 4 is running")
        self.assertEqual(_sign(item)["pins"]["verify_card_ids"], ["t_f_vc"])
        late = {**_rejected()[2], "id": "t_vb_late", "created_at": T0 + 12, "verdict": "reject"}
        self.assertEqual(_rejections(_view([*_rejected(), late, _retry("done")])), {})  # late result: still retired

    def test_closed_merged_and_unconfirmed_changes_keep_their_protections(self):
        for name, gates, lane in (("closed", [{**_gate(7), "state": "closed"}], "maintenance"),
                                  ("merged", [{**_gate(7), "state": "merged"}], "maintenance"),
                                  ("unconfirmed", [], "handled")):
            with self.subTest(name):
                [item] = _rejections(_view([*_rejected(), _retry()], gates)).values()
                self.assertEqual((item["lane"], item["needs_you"]), (lane, False))


def _review_facts(at: float = T0 + 10, round_id: str = "d_r1", card_id: Any = "t_sp1") -> dict[str, Any]:
    """A required ``sec`` rejection of roster round ``round_id`` whose specialist Card is ``card_id`` (`_roster`)."""
    roster = {"id": round_id, "index": 1, "ts": datetime.fromtimestamp(at, timezone.utc).isoformat(),
              "head_sha": SHA, "policy_revision": "e" * 64, "pr_number": 7, "rostered": True}
    review = {"state": "blocked", "reason": "A required reviewer rejected.", "countersignable": True,
              "failing_reviewer_ids": ["sec"], "policy_revision": "e" * 64, "countersign_id": None, "round": roster,
              "history": [], "reviewers": [{"id": "sec", "name": "Security", "role": "required", "state": "reject",
                                            "card_id": card_id}]}
    return {KEY7: {"repo": "acme/api", "target": {"pr_number": 7}, "change_id": 7, "live_head": SHA,
                   "target_base": "main", "lifecycle": "open", "review": review}}


def _roster(at: float = T0 + 10, cid: str = "t_sp1", **kw: Any) -> dict[str, Any]:
    """The specialist Card a roster round started on the board."""
    return fx._card(cid, "verify-specialist", "done", at, pr={"repo": "acme/api", "number": 7, "head_sha": SHA}, **kw)


class TestSpecialistRejectionRetirement(unittest.TestCase):
    def test_a_required_specialist_rejection_follows_the_same_retirement(self):
        passed = [*({**c, "verdict": "pass"} for c in _rejected()), _roster()]
        reviews = _review_facts()
        [item] = _rejections(_view(passed, specialist_reviews=reviews), "specialist_rejection").values()
        self.assertEqual((item["lane"], _sign(item, "countersign_specialists")["enabled"]), ("needs_you", True))
        item = _rejections(_view([*passed, _retry("ready")], specialist_reviews=reviews), "specialist_rejection")[KEY7]
        sign = _sign(item, "countersign_specialists")
        self.assertEqual((item["lane"], item["needs_you"], sign["enabled"], sign["disabled_reason"]),
                         ("handled", False, False, "Retry 2 of 4 is running"))
        view = _view([*passed, _retry("done")], specialist_reviews=reviews)
        self.assertEqual((_rejections(view, "specialist_rejection"), view[0]["needs_you_count"]), ({}, 0))
        [unit] = [u for u in view[0]["units"] if u["key"] == KEY7]
        self.assertEqual((unit["specialist_review"]["state"], unit["specialist_review"]["actions"]), ("blocked", []))

    def test_only_a_build_newer_than_the_governing_roster_retires_it(self):
        passed = [*({**c, "verdict": "pass"} for c in _rejected()), _roster()]
        cases = {"newer roster": (_review_facts(T0 + 200, "d_r2", "t_sp2"), [_roster(T0 + 200, "t_sp2")]),
                 "roster Card not on the board": (_review_facts(card_id="t_gone"), []),
                 "roster without Cards": (_review_facts(card_id=None), [])}
        for name, (reviews, extra) in cases.items():
            for status in ("done", "running"):
                with self.subTest(name, status=status):
                    view = _view([*passed, *extra, _retry(status)], specialist_reviews=reviews)
                    item = _rejections(view, "specialist_rejection")[KEY7]
                    self.assertEqual((item["lane"], _sign(item, "countersign_specialists")["enabled"]),
                                     ("needs_you", True))
        view = _view([*passed, _roster(T0 + 200, "t_sp2"), _retry("done"), _retry(at=T0 + 300, cid="t_r3")],
                     specialist_reviews=_review_facts(T0 + 200, "d_r2", "t_sp2"))
        item = _rejections(view, "specialist_rejection")[KEY7]
        self.assertEqual((item["lane"], _sign(item, "countersign_specialists")["disabled_reason"]),
                         ("handled", "Retry 3 of 4 is running"))


class TestSameSecondBoardOrder(unittest.TestCase):
    """Integer-second ``created_at`` (as Kanban stores it) ties between a rejection round and an untargeted retry are
    decided by board insertion order (``seq``) for both kinds and every retry state."""

    STATES = (("todo", True), ("ready", True), ("running", True), ("done", False), ("blocked", False))

    def _cases(self) -> dict[str, tuple[list[dict[str, Any]], dict[str, Any], str, str]]:
        reviewed = [{**c, "seq": i} for i, c in enumerate(_rejected())]  # the round's first card: t_vc, seq 1
        passed = [*({**c, "verdict": "pass"} for c in reviewed), _roster(seq=3)]
        return {"review_rejection": (reviewed, {}, "countersign", "t_vc"),
                "specialist_rejection": (passed, {"specialist_reviews": _review_facts()}, "countersign_specialists",
                                         "t_sp1")}

    def test_a_retry_inserted_after_the_round_in_the_same_second_retires_it(self):
        for kind, (cards, kw, sign_kind, _) in self._cases().items():
            for status, pending in self.STATES:
                with self.subTest(kind, status=status):
                    view = _view([*cards, _retry(status, at=T0 + 10, seq=9)], **kw)
                    items = _rejections(view, kind)
                    if not pending:
                        self.assertEqual((items, view[0]["needs_you_count"]), ({}, 0))
                        continue
                    sign = _sign(items[KEY7], sign_kind)
                    self.assertEqual((items[KEY7]["lane"], items[KEY7]["needs_you"], sign["enabled"],
                                      sign["disabled_reason"]), ("handled", False, False, "Retry 2 of 4 is running"))

    def test_a_build_inserted_before_the_round_in_the_same_second_never_retires_it(self):
        for kind, (cards, kw, sign_kind, first) in self._cases().items():
            for status, _ in self.STATES:
                with self.subTest(kind, status=status):
                    earlier = [{**c, "seq": c["seq"] + 1} if c["seq"] >= 1 else c for c in cards]
                    self.assertTrue(any(c["id"] == first and c["created_at"] == T0 + 10 for c in earlier))
                    view = _view([*earlier, _retry(status, at=T0 + 10, seq=1)], **kw)
                    item = _rejections(view, kind)[KEY7]
                    self.assertEqual((item["lane"], item["needs_you"], _sign(item, sign_kind)["enabled"]),
                                     ("needs_you", True, True))


if __name__ == "__main__":
    unittest.main()
