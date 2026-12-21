"""Unit `round-budget` regression selection `round_charge_evidence`: which evidence a repair round's charge reads
(`verification.rounds.unit_charges` through `summarize_unit_retries`). Checks, Panels and required specialists are
bound to the preceding Build's governing target and revision before any selection; only a run completed inside the
round by the successor's creation governs, under the existing Verdict resolution; each Mechanical Verification
receipt belongs to exactly one round, and its supersession is resolved as of each transition."""

from __future__ import annotations

import json
import sys
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import rounds  # noqa: E402
from factonio.verification.panel import explicit_verify_verdict, summarize_unit_retries  # noqa: E402

WS, REPO = "acme-svc-evidence", "acme/svc"
SHA1, SHA2 = "1" * 40, "2" * 40
TARGET = {"repo": REPO, "pr_number": 1, "head_sha": SHA1}
SKILLS = {"build": "factonio:build", "code": "factonio:verify-code", "behavior": "factonio:verify-behavior",
          "specialist": "factonio:verify-specialist"}
REQUIRED = "- Specialist reviewer: `sec` (role=`required`, policy=`none`, brief=`" + "a" * 64 + "`)\n"


def card(cid: str, kind: str, at: float, *, header: str = "", status: str = "done", **extra: Any) -> dict[str, Any]:
    return {"id": cid, "title": f"[{kind}] {cid}", "status": status, "workstream": WS, "created_at": at,
            "skills": json.dumps([SKILLS[kind]]), "body": f"## Factonio Card\n- Unit: `u1`\n{header}\n## Unit\nwork\n",
            **extra}


def run(verdict: Optional[str] = None, *, end: Optional[float] = None, outcome: Optional[str] = "completed",
        **meta: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"outcome": outcome,
                           "metadata": json.dumps({**({"verdict": verdict} if verdict else {}), **meta})}
    return {**out, "ended_at": end} if end is not None or outcome is None else out


def verdict_of(kind: str, verdict: str, **target: Any) -> dict[str, Any]:
    """A completed check run of ``kind`` recording ``verdict`` at ``target`` (a specialist's full own result)."""
    meta = {**TARGET, **target}
    if kind == "specialist":
        return run(verdict, reviewer_id="sec", reason="checked", findings=[], **meta)
    return run(verdict, **meta)


def receipt(rid: str, at: float, status: str, *, card_id: str = "", supersedes: Optional[str] = None,
            **target: Any) -> dict[str, Any]:
    evidence = {"status": status, "unit": "u1", "target_mode": "pr", **TARGET, **target}
    return {"id": rid, "decision": "mechanical_verify", "workstream": WS, "card_id": card_id, "ts": at,
            "supersedes_id": supersedes, "evidence": evidence}


def used(cards: list[dict[str, Any]], runs: dict[str, Any], receipts: Any = ()) -> int:
    entry = summarize_unit_retries(cards, runs, implicit_unit=True, receipts=list(receipts))["by_unit"].get("u1")
    return int(entry["retries"]) if entry else 0


def three_builds() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    return [card(i, "build", at) for i, at in (("a", 100), ("b", 110), ("c", 120))], \
        {"a": [run(**TARGET)], "b": [run(**TARGET)]}


class TestRoundChargeEvidenceBinding(unittest.TestCase):
    """t_9ef186e5#1, #2: only the governing target's rejection or failed receipt counts."""

    def test_a_check_rejecting_another_repository_pr_or_head_spends_nothing_in_every_lane(self):
        builds = [card("b", "build", 100), card("c", "build", 130)]
        for kind in ("code", "behavior", "specialist"):
            check = card("v", kind, 105, header=REQUIRED if kind == "specialist" else "")
            for change, want in (({}, 1), ({"repo": "other/svc"}, 0), ({"pr_number": 2}, 0), ({"head_sha": SHA2}, 0)):
                with self.subTest(kind=kind, change=change):
                    runs = {"b": [run(**TARGET)], "v": [verdict_of(kind, "reject", **change)]}
                    self.assertEqual(used([builds[0], check, builds[1]], runs), want)

    def test_an_unrelated_newer_check_never_displaces_the_governing_one(self):
        cards = [card("b", "build", 100), card("v1", "code", 105), card("v2", "code", 106), card("c", "build", 130)]
        runs = {"b": [run(**TARGET)], "v1": [verdict_of("code", "reject")], "v2": [verdict_of("code", "pass",
                                                                                             head_sha=SHA2)]}
        self.assertEqual(used(cards, runs), 1)
        runs["v2"] = [verdict_of("code", "pass")]  # a compatible newer pass does replace it
        self.assertEqual(used(cards, runs), 0)

    def test_legacy_checks_without_a_recorded_target_still_govern(self):
        cards = [card("b", "build", 100), card("v", "code", 105), card("c", "build", 130)]
        self.assertEqual(used(cards, {"b": [run(**TARGET)], "v": [run("reject")]}), 1)
        malformed = {"b": [run(**TARGET)], "v": [run("reject", head_sha="not-a-sha")]}  # a malformed head is unrecorded
        self.assertEqual(used(cards, malformed), 1)

    def test_a_check_linked_to_its_build_stays_in_its_round_even_when_stamped_earlier(self):
        cards = [card("b", "build", 100), card("v", "code", 99, parents=["b"]), card("c", "build", 130)]
        self.assertEqual(used(cards, {"b": [run(**TARGET)], "v": [run("reject", end=105)]}), 1)

    def test_a_rejection_settled_at_either_edge_of_its_round_counts(self):
        """Inclusive edges: a run ending at its round's start, or within the successor's whole creation second."""
        for v_end, successor_at in ((100, 130), (110.5, 110), (110.5, 110.5)):
            with self.subTest(v_end=v_end, successor_at=successor_at):
                cards = [card("b", "build", 100), card("v", "code", 100, parents=["b"]),
                         card("c", "build", successor_at)]
                self.assertEqual(used(cards, {"b": [run(**TARGET, end=100)], "v": [run("reject", end=v_end)]}), 1)

    def test_a_receipt_naming_another_target_or_a_stale_build_head_never_charges(self):
        builds, runs = three_builds()
        for change, want in (({}, 1), ({"repo": "other/svc"}, 0), ({"pr_number": 2}, 0), ({"head_sha": SHA2}, 0)):
            with self.subTest(change=change):
                self.assertEqual(used(builds, runs, [receipt("d", 105, "fail", card_id="a", **change)]), want)
        runs["a"] = [run(**{**TARGET, "head_sha": SHA2}), run(**TARGET)]  # SHA2 is a stale run head of a
        self.assertEqual(used(builds[:2], runs, [receipt("d", 105, "fail", head_sha=SHA2)]), 0)
        self.assertEqual(used(builds[:2], runs, [receipt("d", 105, "fail")]), 1)
        bare = {**receipt("d", 105, "fail", card_id="a"), "repo_slug": "other/svc"}
        bare["evidence"] = {k: v for k, v in bare["evidence"].items() if k != "repo"}  # the row alone names its repo
        self.assertEqual(used(builds[:2], runs, [bare]), 0)

    def test_a_failure_recorded_after_the_repair_was_created_never_charges_it(self):
        builds, runs = three_builds()
        self.assertEqual(used(builds[:2], runs, [receipt("d", 115, "fail", card_id="a")]), 0)

    def test_receipts_given_out_of_time_order_are_read_newest_last(self):
        builds, runs = three_builds()
        self.assertEqual(used(builds[:2], runs, [receipt("d2", 108, "pass"), receipt("d1", 105, "fail")]), 0)
        self.assertEqual(used(builds[:2], runs, [receipt("d2", 105, "pass"), receipt("d1", 108, "fail")]), 1)


class TestRoundChargeEvidenceOwnership(unittest.TestCase):
    """t_9ef186e5#3, #4, #15: one owner per receipt, supersession as of each transition, indexed once."""

    def test_one_receipt_is_consumed_once_including_at_a_creation_tie(self):
        builds, runs = three_builds()
        for at, card_id in ((105, "a"), (110, "a"), (110.75, "a"), (110, ""), (110.75, "")):
            with self.subTest(at=at, card_id=card_id):
                two, three = (used(builds[:n], runs, [receipt("d", at, "fail", card_id=card_id)]) for n in (2, 3))
                self.assertLessEqual(three, 1)
                self.assertEqual(three - two, 0 if card_id else 1)  # without an owner the tie opens b's round

    def test_a_replacement_before_the_repair_prevents_a_charge_and_one_after_never_refunds_it(self):
        builds, runs = three_builds()
        fail = receipt("d1", 105, "fail")
        self.assertEqual(used(builds[:2], runs, [fail, receipt("d2", 108, "pass", supersedes="d1")]), 0)
        self.assertEqual(used(builds[:2], runs, [fail, receipt("d2", 115, "pass", supersedes="d1")]), 1)
        self.assertEqual(used(builds[:2], runs, [fail, receipt("d2", 115, "fail", supersedes="d1",
                                                               card_id="a")]), 1)  # never a second charge

    def test_receipt_inspections_grow_linearly_with_the_history(self):
        counts = []
        for n in (16, 32):
            cards = [card(str(i), "build", 100 + 3 * i) for i in range(n)]
            runs = {c["id"]: [run(**TARGET)] for c in cards}
            rows = [receipt(f"d{i}", 101 + 3 * i, "pass") for i in range(n)]
            with mock.patch.object(rounds, "recorded_target", wraps=rounds.recorded_target) as spy:
                self.assertEqual(used(cards, runs, rows), 0)
            counts.append(spy.call_count)
        self.assertLessEqual(counts[1], 2.2 * counts[0], counts)


class TestRoundChargeEvidenceSettlement(unittest.TestCase):
    """t_9ef186e5#5, #6: the existing Verdict resolution of the run completed inside the round by the cutoff."""

    def test_the_newest_completed_run_decides_under_the_existing_verdict_rules(self):
        cards = [card("a", "build", 100), card("v", "code", 101), card("b", "build", 120)]
        for first, last, want in (("reject", run("pass", end=105), 0),
                                  ("pass", {**run(end=105), "outcome": "changes_requested"}, 1),
                                  ("reject", run(end=105), 0),
                                  ("reject", {**run(end=105), "outcome": "inconclusive"}, 0)):
            with self.subTest(first=first, last=last["outcome"]):
                runs = {"v": [run(first, end=102), last]}
                self.assertEqual((explicit_verify_verdict(runs["v"]) in ("reject",), used(cards, runs)),
                                 (bool(want), want))

    def test_only_a_rejection_completed_inside_the_round_by_the_successor_charges(self):
        for start, end, want in ((105, 106, 1), (105, 111, 0), (105, 110.8, 0), (105, None, 0), (95, 96, 0)):
            with self.subTest(start=start, end=end):
                check = card("v", "code", start, status="running" if end is None else "done")
                cards = [card("b", "build", 100), check, card("c", "build", 110.2)]
                rejected = run("reject", end=end, outcome=None if end is None else "completed")
                self.assertEqual(used(cards, {"v": [{**rejected, "started_at": start}]}), want)

    def test_a_whole_second_creation_keeps_its_own_second(self):
        cards = [card("b", "build", 100), card("v", "code", 105), card("c", "build", 110)]
        self.assertEqual(used(cards, {"v": [run("reject", end=110.6)]}), 1)
        self.assertEqual(used(cards, {"v": [run("reject", end=111.0)]}), 0)


if __name__ == "__main__":
    unittest.main()
