"""Fast boundary tests for same-head round selection (`verify_rounds`, `round_outcome`) and the local status's round
history; `tests.test_mutation_hardening` re-exports them for mutation-core."""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any, Optional

from tests._env import isolated_hermes_home

SHA, SHA2 = "a" * 40, "b" * 40
DIFF, BB = ["factonio:verify-diff"], ["factonio:verify-blackbox"]


def _hard() -> Any:
    """`tests.test_mutation_hardening`'s board helpers, imported late: that module re-exports this suite."""
    import tests.test_mutation_hardening as hard

    return hard


def _row(rid: str, head: Optional[str] = SHA, **ev: Any) -> dict[str, Any]:
    return {"id": rid, "evidence": {"head_sha": head, **ev}}


def _spawn(code: Optional[str], behavior: Optional[str], *, branch: str = "feat", base: str = "main",
           head: str = SHA, decision: str = "spawn_verify", **extra: Any) -> None:
    from factonio import trail

    ev = {"branch": branch, "base_branch": base, "head_sha": head, "verify_code_task_id": code,
          "verify_behavior_task_id": behavior, **extra}
    trail.log_decision(decision, workstream="ten", repo_slug="acme-svc", phase="verify", why="spawned", evidence=ev,
                       result="spawned")


def _board(home: Path, cards: list[tuple[str, list[str], str, Optional[str]]], body: Optional[str] = None) -> Path:
    db = home / "kanban.db"
    _hard()._make_board(db, [{"id": t, "skills": s, "status": st, "body": body or _hard()._local_body()} for t, s, st, _ in cards],
                [(t, {"verdict": v} if v else {}, "completed") for t, _, _, v in cards])
    return db


class TestAdjudicatedRoundsHardening(unittest.TestCase):
    def test_round_tier_head_and_selection(self) -> None:
        from factonio.verification.verify_rounds import deciding_rounds, round_head, round_tier

        self.assertEqual([round_tier(e) for e in ({"panel_id": "vp_1"}, {"panel_id": " "}, {"panel_id": 3},
                                                  {"rigor": "high"}, {"panel_lanes": [1]}, {"rigor": "standard"}, {})],
                         ["high", "malformed", "malformed", "malformed", "malformed", "standard", "standard"])
        self.assertEqual([round_head(e) for e in ({"head_sha": " AB "}, {"head_sha": " "}, {"head_sha": 7}, {})],
                         ["ab", None, None, None])
        self.assertEqual(deciding_rounds([]), [])
        rows = [_row("o", SHA2), _row("s2"), _row("m", rigor="high"), _row("s1"), _row("p", panel_id="vp_1")]
        self.assertEqual([r["id"] for r in deciding_rounds(rows)], ["o"], "the newest recorded head decides")
        self.assertEqual([r["id"] for r in deciding_rounds(rows[1:])], ["m", "s2"])
        self.assertEqual([r["id"] for r in deciding_rounds([_row("h", None), _row("x", SHA2, panel_id="vp_2")])],
                         ["x", "h"])
        self.assertEqual([r["id"] for r in deciding_rounds([_row("a", None), _row("b", None)])], ["a"])

    def test_superseded_round_cards(self) -> None:
        from factonio.verification.verify_rounds import superseded_round_card_ids

        def ids(ev: dict[str, Any]) -> list[str]:
            return list(ev.get("cards", []))

        self.assertEqual(superseded_round_card_ids([_row("a", cards=["x"])], ids), frozenset())
        rows = [_row("n", cards=["c", "k"]), _row("p", panel_id="vp", cards=["p1"]), _row("o", cards=["k", "o"]),
                _row("q", cards=["q"])]
        self.assertEqual(superseded_round_card_ids(rows, ids), frozenset({"o", "q"}))
        self.assertEqual(superseded_round_card_ids(rows[1:3], ids), frozenset())

    def test_combine_and_label(self) -> None:
        from factonio.verification.land_gate import VerifyOutcome
        from factonio.verification.round_outcome import combine_tier_outcomes, failing_set_label, \
            malformed_round_outcome

        panel = VerifyOutcome("P", panel_id="vp", panel_consensus="inconclusive", panel_round="inconclusive",
                              workstreams=("w2",), round_head_sha=SHA)
        cards = VerifyOutcome("C", verdicts={"t_b": "reject", "t_a": "inconclusive"}, workstreams=("w1", "w2"))
        both = combine_tier_outcomes([panel, cards])
        self.assertEqual((both.refusal, both.panel_id, both.panel_consensus, both.failing_card_ids, both.workstreams,
                          both.round_head_sha, both.panel_round),
                         ("P; C", "vp", "inconclusive", ["t_a", "t_b"], ("w1", "w2"), SHA, "inconclusive"))
        self.assertEqual(failing_set_label(both), "panel vp; Card(s) t_a, t_b")
        only = combine_tier_outcomes([VerifyOutcome(None, panel_round="pass"), cards])
        self.assertEqual((only.panel_id, only.panel_consensus, only.failing_card_ids, only.panel_round),
                         (None, None, ["t_a", "t_b"], "pass"))
        self.assertEqual((failing_set_label(only), failing_set_label(VerifyOutcome("x"))), ("Card(s) t_a, t_b", ""))
        self.assertEqual(failing_set_label(VerifyOutcome("x", panel_id="vp")), "panel vp")
        held = combine_tier_outcomes([cards, VerifyOutcome("H", hold="mv")])
        self.assertEqual((held.refusal, held.countersignable), ("C; H", False))
        self.assertFalse(combine_tier_outcomes([VerifyOutcome("C", verdicts={"t": "reject"}, hold="mv")]).countersignable)
        clear = combine_tier_outcomes([VerifyOutcome(None)])
        self.assertEqual((clear.refusal, clear.panel_round, clear.countersignable), (None, None, False))
        bad = malformed_round_outcome(_row("d_9", " " + SHA.upper()))
        self.assertEqual((bad.round_head_sha, bad.countersignable), (SHA, False))
        self.assertIn("round d_9 records high rigor without a valid panel id", str(bad.refusal))

    def test_local_status_supersedes_only_settled_older_rostered_standard_rounds(self) -> None:
        cards = [("c1", DIFF, "done", "pass"), ("b1", BB, "done", "inconclusive"),
                 ("c2", DIFF, "done", "pass"), ("b2", BB, "done", "pass")]
        with isolated_hermes_home() as home:
            db = _board(home, cards)
            self.assertFalse(_hard()._status(db)["verified"], "unrostered cards keep the all-card check")
            _spawn("c1", "b1")
            _spawn("c2", "b2", decision="spawn_build")
            _spawn("c2", "b2", head=SHA2)
            _spawn("c2", "b2", base="dev")
            _spawn("c2", "b2", branch="other")
            self.assertFalse(_hard()._status(db)["verified"], "a non-matching round supersedes nothing")
            _spawn("c2", "b2")
            res = _hard()._status(db)
            self.assertEqual((res["verified"], res["consensus"]), (True, "pass"), res)
            self.assertEqual({lane["task_id"]: lane.get("superseded") for lane in res["lanes"]},
                             {"c1": True, "b1": True, "c2": None, "b2": None})

    def test_local_status_keeps_unsettled_history_and_requires_the_whole_newest_round(self) -> None:
        with isolated_hermes_home() as home:
            db = _board(home, [("c1", DIFF, "done", "pass"), ("b1", BB, "done", None),
                               ("c2", DIFF, "done", "pass"), ("b2", BB, "done", "pass")])
            _spawn("c1", "b1")
            _spawn("c2", "b2")
            res = _hard()._status(db)
            self.assertFalse(res["verified"], "a verdict-less older card still holds")
            self.assertEqual({lane["task_id"]: lane.get("superseded") for lane in res["lanes"]},
                             {"c1": True, "b1": None, "c2": None, "b2": None})
        with isolated_hermes_home() as home:
            db = _board(home, [("c1", DIFF, "done", "pass"), ("b1", BB, "done", "pass"), ("c2", DIFF, "done", "pass")])
            _spawn("c1", "b1")
            _spawn("c2", "t_gone")
            res = _hard()._status(db)
            self.assertEqual((res["verified"], res["reason"]), (False, "Local verification incomplete: the newest "
                                                                       "round's card(s) t_gone were not found."))
            _spawn(None, None)
            self.assertFalse(_hard()._status(db)["verified"], "a newest round naming no card never borrows older ones")

    def test_a_superseded_round_row_never_replaces_history(self) -> None:
        from factonio import trail

        with isolated_hermes_home() as home:
            db = _board(home, [("c1", DIFF, "done", "pass"), ("b1", BB, "done", "reject"),
                               ("c2", DIFF, "done", "pass"), ("b2", BB, "done", "pass")])
            _spawn("c1", "b1")
            _spawn("c2", "b2")
            self.assertTrue(_hard()._status(db)["verified"])
            newest = next(r for r in trail.query_decisions(limit=5) if r["decision"] == "spawn_verify")
            trail.log_decision("note", why="withdrawn round", supersedes_id=newest["id"])
            self.assertFalse(_hard()._status(db)["verified"])

    def test_local_panel_beside_a_failing_standard_round_marks_the_panel_passed(self) -> None:
        with isolated_hermes_home() as home:
            panel = [(f"p{i}", skills, "done", "pass") for i, skills in enumerate((DIFF, BB, DIFF, BB))]
            db = home / "kanban.db"
            vendors = ("openai", "openai", "anthropic", "anthropic")
            tasks = [{"id": t, "skills": s, "status": st, "body": _hard()._local_body() + _hard()._panel_body("vp_1", v)}
                     for (t, s, st, _), v in zip(panel, vendors, strict=True)]
            tasks += [{"id": "c1", "skills": DIFF, "body": _hard()._local_body()}, {"id": "b1", "skills": BB, "body": _hard()._local_body()}]
            _hard()._make_board(db, tasks, [(t["id"], {"verdict": "reject" if t["id"] == "b1" else "pass"}, "completed")
                                    for t in tasks])
            _spawn("p0", "p1", panel_id="vp_1", rigor="high", panel_lanes=[
                {"verify_code_task_id": "p0", "verify_behavior_task_id": "p1", "vendor": "openai"},
                {"verify_code_task_id": "p2", "verify_behavior_task_id": "p3", "vendor": "anthropic"}])
            res = _hard()._status(db)
            self.assertEqual((res["verified"], res["mode"], res["consensus"], res.get("panel_passed")),
                             (False, "panel", "pass", True), res)
            self.assertIn("b1", res["reason"])
            _hard()._make_board(home / "k2.db", [t for t in tasks if t["id"] not in ("c1", "b1")],
                        [(t["id"], {"verdict": "pass"}, "completed") for t in tasks if t["id"] not in ("c1", "b1")])
            clean = _hard()._status(home / "k2.db")
            self.assertEqual((clean["verified"], clean.get("panel_passed")), (True, None))


if __name__ == "__main__":
    unittest.main()
