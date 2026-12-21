"""Unit `round-budget` regression selection `round_charge_evidence`: which evidence a repair round's charge reads
(`verification.rounds.unit_charges` through `summarize_unit_retries`) under owner refinement d_705c6b4dc0fc.

Within a round a rejection, a governing required specialist rejection or a failed Mechanical Verification receipt
stands unless a later completed pass for the same Build Card, recorded target (repository plus PR or local branch)
and head replaces it before the successor's creation; a fresh recorded Verify round on that same Build, target and
head replaces its predecessor's roster. Missing, conflicting or unbindable evidence never clears a failure: the
successor is charged (an accepted over-charge). Each result belongs to at most one round, explicit owner first."""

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
from factonio.verification.panel import summarize_unit_retries  # noqa: E402

WS, REPO, SLUG = "acme-svc-evidence", "acme/svc", "acme-svc"
SHA1, SHA2 = "1" * 40, "2" * 40
PR1 = {"repo": REPO, "pr_number": 1, "head_sha": SHA1}
SKILLS = {"build": "factonio:build", "code": "factonio:verify-code", "behavior": "factonio:verify-behavior",
          "specialist": "factonio:verify-specialist"}
ROLE = "- Specialist reviewer: `sec` (role=`{role}`, policy=`none`, brief=`" + "a" * 64 + "`)\n"


def pins(pr: int = 1, head: str = SHA1, repo: str = REPO) -> str:
    """A PR Verify Card's trusted header pins (`orchestrator.verify_cards`)."""
    return f"- Pull Request: `{repo}#{pr}`\n- Expected HEAD SHA: `{head}`\n"


def card(cid: str, kind: str, at: float, *, unit: str = "u1", header: str = "", parents: tuple[str, ...] = (),
         status: str = "done") -> dict[str, Any]:
    return {"id": cid, "title": f"[{kind}] {cid}", "status": status, "workstream": WS, "created_at": at,
            "skills": json.dumps([SKILLS[kind]]), "parents": list(parents),
            "body": f"## Factonio Card\n- Unit: `{unit}`\n{header}\n## Unit\nwork\n"}


def check(cid: str, kind: str, at: float, *, build: str = "a", role: Optional[str] = None, pr: int = 1,
          head: str = SHA1) -> dict[str, Any]:
    """A Verify Card of ``build`` pinned to PR ``pr`` at ``head`` (a specialist one with ``role``)."""
    header = pins(pr, head) + (ROLE.format(role=role or "required") if kind == "specialist" else "")
    return card(cid, kind, at, header=header, parents=(build,))


def run(verdict: Optional[str] = None, *, end: Optional[float], kind: str = "code", **meta: Any) -> dict[str, Any]:
    """A completed run recording ``verdict`` at ``meta`` (a specialist's full own result)."""
    if kind == "specialist":
        meta = {"reviewer_id": "sec", "reason": "checked", "findings": [], **meta}
    data = {**({"verdict": verdict} if verdict else {}), **meta}
    return {"outcome": "completed", "ended_at": end, "metadata": json.dumps(data)}


def bound(verdict: str, end: float, kind: str = "code", **target: Any) -> dict[str, Any]:
    return run(verdict, end=end, kind=kind, **{**PR1, **target})


def receipt(rid: str, at: float, status: str, *, card_id: str = "a", **target: Any) -> dict[str, Any]:
    evidence = {"status": status, "unit": "u1", "target_mode": "pr", **PR1, **target}
    return {"id": rid, "decision": "mechanical_verify", "workstream": WS, "repo_slug": SLUG, "card_id": card_id,
            "ts": at, "evidence": {k: v for k, v in evidence.items() if v is not None}}


def spawn(rid: str, at: float, reviewers: list[tuple[str, str]], *, card_id: str = "a", head: str = SHA1
          ) -> dict[str, Any]:
    """A recorded ``spawn_verify`` round of Build ``card_id`` with a specialist roster of ``(card id, role)``."""
    roster = {"schema_version": 1, "policy_revision": "f" * 64, "base_branch": "main",
              "reviewers": [{"id": "sec", "role": role, "card_id": cid} for cid, role in reviewers]}
    return {"id": rid, "decision": "spawn_verify", "workstream": WS, "repo_slug": SLUG, "card_id": card_id, "ts": at,
            "evidence": {"pr_number": 1, "target_mode": "pr", "head_sha": head, "specialists": roster}}


def used(cards: list[dict[str, Any]], runs: dict[str, Any], receipts: Any = (), unit: str = "u1") -> int:
    entry = summarize_unit_retries(cards, runs, implicit_unit=True, receipts=list(receipts))["by_unit"].get(unit)
    return int(entry["retries"]) if entry else 0


def rejected(kind: str = "code") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build ``a`` (100) at PR 1 / SHA1, its ``kind`` check ``v`` rejecting at 105, and the repair ``b`` (120)."""
    cards = [card("a", "build", 100), check("v", kind, 101), card("b", "build", 120)]
    return cards, {"a": [run(end=102, **PR1)], "v": [bound("reject", 105, kind)]}


class TestRoundChargeEvidenceClearing(unittest.TestCase):
    """t_d1eef530#1, #2; t_87f987d5#5, #6, #8: only a pass bound to the same Build Card, target and head clears."""

    def test_a_later_pass_bound_to_the_same_build_target_and_head_clears_every_lane(self):
        for kind in ("code", "behavior", "specialist"):
            with self.subTest(kind=kind):
                cards, runs = rejected(kind)
                self.assertEqual(used(cards, runs), 1)
                runs["v"].append(bound("pass", 110, kind))  # a later run of the same Card
                self.assertEqual(used(cards, runs), 0)
                cards, runs = rejected(kind)
                cards.insert(2, check("p", kind, 106))  # a later Card replacing it
                runs["p"] = [bound("pass", 110, kind)]
                self.assertEqual(used(cards, runs), 0)

    def test_a_pass_for_another_change_head_or_build_never_clears_the_rejection(self):
        url = {"pr_number": None, "published_pr": "https://github.com/acme/svc/pull/2"}
        for name, change in (("another PR", {"pr_number": 2}), ("another repository", {"repo": "other/svc"}),
                             ("another head", {"head_sha": SHA2}), ("a malformed head", {"head_sha": "not-a-sha"}),
                             ("a local branch", {"pr_number": None, "branch": "other", "base_branch": "main"}),
                             ("a published PR URL", url)):
            with self.subTest(name):
                cards, runs = rejected()
                runs["v"].append(run("pass", end=110, **{k: v for k, v in {**PR1, **change}.items() if v is not None}))
                self.assertEqual(used(cards, runs), 1)

    def test_an_unlinked_foreign_or_contradicting_pass_never_clears_the_rejection(self):
        for name, replacement in (
                ("no Build link", card("p", "code", 106, header=pins())),
                ("another Unit's Build", check("p", "code", 106, build="x")),
                ("a header pinned to another PR", check("p", "code", 106, pr=2)),
                ("a header pinned to another head", check("p", "code", 106, head=SHA2))):
            with self.subTest(name):
                cards, runs = rejected()
                cards += [card("x", "build", 90, unit="u2"), replacement]
                runs["p"] = [bound("pass", 110)]
                self.assertEqual(used(cards, runs), 1)

    def test_a_rejection_stands_whatever_target_it_names(self):
        for change in ({}, {"repo": "other/svc"}, {"pr_number": 2}, {"head_sha": SHA2}, {"head_sha": "not-a-sha"},
                       {"pr_number": None, "branch": "other", "base_branch": "main"}):
            with self.subTest(change=change):
                cards, runs = rejected()
                runs["v"] = [run("reject", end=105, **{k: v for k, v in {**PR1, **change}.items() if v is not None})]
                self.assertEqual(used(cards, runs), 1)
        cards, runs = rejected()
        cards[1] = check("v", "code", 101, pr=2, head=SHA2)  # its header names another Change: still a rejection
        self.assertEqual(used(cards, runs), 1)

    def test_a_newer_unfinished_inconclusive_or_crashed_run_never_clears_a_rejection(self):
        for later in (run("inconclusive", end=110, **PR1), run(end=110, **PR1),
                      {"outcome": "crashed", "ended_at": 110, "metadata": None},
                      {"outcome": None, "ended_at": None, "metadata": json.dumps({"verdict": "pass", **PR1})}):
            with self.subTest(later=later):
                cards, runs = rejected()
                runs["v"].append(later)
                self.assertEqual(used(cards, runs), 1)

    def test_a_panel_lane_is_cleared_only_by_a_later_replacement_never_by_its_sibling(self):
        lane = "- Verification panel: `vp_{p}` (rigor=`high`, vendor=`{v}`, model=`m`)\n"
        cards = [card("a", "build", 100), card("b", "build", 120)]
        lanes = [card(f"l{i}", "code", 101 + i, header=pins() + lane.format(p=p, v=v), parents=("a",))
                 for i, (p, v) in enumerate((("a", "openai"), ("a", "anthropic"), ("b", "openai"), ("b", "x")))]
        runs = {"l0": [bound("reject", 105)], "l1": [bound("pass", 105)]}
        self.assertEqual(used([*cards[:1], *lanes[:2], cards[1]], runs), 1)
        runs.update({"l2": [bound("pass", 108)], "l3": [bound("pass", 108)]})
        self.assertEqual(used([*cards[:1], *lanes, cards[1]], runs), 0)
        runs["l3"] = [bound("reject", 108)]
        self.assertEqual(used([*cards[:1], *lanes, cards[1]], runs), 1)
        for name, lane3 in (("inconclusive", [bound("inconclusive", 108)]), ("not run", [])):
            with self.subTest(name):  # one passing lane never decides the later Panel, so it clears nothing
                self.assertEqual(used([*cards[:1], *lanes, cards[1]], {**runs, "l3": lane3}), 1)
        same_vendor = card("l3", "code", 104, header=pins() + lane.format(p="b", v="openai"), parents=("a",))
        runs["l3"] = [bound("pass", 108)]
        self.assertEqual(used([*cards[:1], *lanes[:3], same_vendor, cards[1]], runs), 1)

    def test_only_a_pass_completed_after_the_rejection_clears_it_whatever_the_card_order(self):
        cards, runs = rejected()
        cards.insert(2, check("p", "code", 106))
        for rejected_at, want in ((109, 0), (110, 0), (112, 1)):  # 112: the older Card rejected again after the pass
            with self.subTest(rejected_at=rejected_at):
                self.assertEqual(used(cards, {**runs, "v": [bound("reject", rejected_at)], "p": [bound("pass", 110)]}), want)


class TestRoundChargeEvidenceSpecialists(unittest.TestCase):
    """t_87f987d5#2, #3, #4; t_d1eef530#6: required specialist rejections and recorded roster replacement."""

    def test_a_required_rejection_stands_when_the_build_never_recorded_its_head(self):
        cards, runs = rejected("specialist")
        runs["a"] = [run(end=102, repo=REPO, pr_number=1)]  # a legacy Build handoff without its head
        self.assertEqual(used(cards, runs), 1)

    def test_an_advisory_or_malformed_specialist_result_is_no_rejection(self):
        cards, runs = rejected("specialist")
        cards[1] = check("v", "specialist", 101, role="advisory")
        self.assertEqual(used(cards, runs), 0)
        cards, runs = rejected("specialist")
        runs["v"] = [run("reject", end=105, **PR1)]  # no reviewer id, reason or findings
        self.assertEqual(used(cards, runs), 0)

    def test_the_same_reviewers_pass_for_another_pr_never_clears_its_rejection(self):
        cards, runs = rejected("specialist")
        cards.insert(2, check("s2", "specialist", 106, pr=2))
        runs["s2"] = [bound("pass", 110, "specialist", pr_number=2)]
        self.assertEqual(used(cards, runs), 1)

    def test_a_fresh_recorded_verify_round_without_the_reviewer_replaces_the_roster(self):
        cards, runs = rejected("specialist")
        own = spawn("d0", 100.5, [("v", "required")])
        for name, rows, want in (("no fresh round", [own], 1),
                                 ("a fresh round without the reviewer", [own, spawn("d1", 107, [])], 0),
                                 ("a fresh round with it advisory", [own, spawn("d1", 107, [("s2", "advisory")])], 0),
                                 ("a fresh round still requiring it", [own, spawn("d1", 107, [("s2", "required")])], 1),
                                 ("a fresh round on another head", [own, spawn("d1", 107, [], head=SHA2)], 1),
                                 ("a fresh round of another Build", [own, spawn("d1", 107, [], card_id="x")], 1),
                                 ("a fresh round after the repair", [own, spawn("d1", 120, [])], 1),
                                 ("no recorded round of the rejecting Card", [spawn("d1", 107, [])], 1)):
            with self.subTest(name):
                self.assertEqual(used(cards, runs, rows), want)


class TestRoundChargeEvidenceReceipts(unittest.TestCase):
    """t_87f987d5#7, #8; t_d1eef530#3, #4, #5: each receipt in at most one round, cleared only by a bound pass."""

    def builds(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return [card("a", "build", 100), card("b", "build", 120)], {"a": [run(end=102, **PR1)]}

    def test_a_failed_receipt_charges_until_a_bound_pass_replaces_it(self):
        cards, runs = self.builds()
        fail = receipt("d1", 105, "fail")
        self.assertEqual(used(cards, runs, [fail]), 1)
        self.assertEqual(used(cards, runs, [fail, receipt("d2", 110, "pass")]), 0)
        for name, other in (("another Build", receipt("d2", 110, "pass", card_id="x")),
                            ("no Build", receipt("d2", 110, "pass", card_id="")),
                            ("another PR", receipt("d2", 110, "pass", pr_number=2)),
                            ("another head", receipt("d2", 110, "pass", head_sha=SHA2)),
                            ("a local branch", receipt("d2", 110, "pass", target_mode="local", pr_number=None,
                                                       branch="other")),
                            ("after the repair", receipt("d2", 120.5, "pass"))):
            with self.subTest(name):
                self.assertEqual(used([*cards, card("x", "build", 90, unit="u2")], runs, [fail, other]), 1)

    def test_a_failure_recorded_with_only_its_registered_slug_still_charges(self):
        cards, runs = self.builds()
        row = receipt("d1", 105, "fail", repo=None)
        self.assertEqual(used(cards, runs, [row]), 1)

    def test_a_receipt_naming_another_units_build_belongs_to_that_unit(self):
        cards, runs = self.builds()
        cards += [card("z", "build", 101, unit="u2"), card("z2", "build", 121, unit="u2")]
        named = receipt("d1", 105, "fail", card_id="z")
        self.assertEqual((used(cards, runs, [named]), used(cards, runs, [named], unit="u2")), (0, 1))

    def test_a_receipt_before_its_named_build_existed_or_after_the_repair_never_charges(self):
        cards, runs = self.builds()
        for at, want in ((99, 0), (105, 1), (120, 1), (121, 0)):
            with self.subTest(at=at):
                self.assertEqual(used(cards, runs, [receipt("d1", at, "fail")]), want)

    def test_an_unnamed_receipt_goes_to_the_round_whose_window_holds_it(self):
        cards, runs = self.builds()
        cards.append(card("c", "build", 140))
        for at, want in ((105, 1), (120, 1), (125, 1)):  # 120: an exact boundary opens b's round
            with self.subTest(at=at):
                rows = [receipt("d1", at, "fail", card_id="")]
                entry = summarize_unit_retries(cards, runs, receipts=rows)["by_unit"]["u1"]
                self.assertEqual((entry["retries"], entry["charged_ids"]), (want, ["b"] if at < 120 else ["c"]))

    def test_a_replacement_after_the_repair_never_refunds_and_charges_once(self):
        cards, runs = self.builds()
        rows = [receipt("d1", 105, "fail"), receipt("d2", 125, "pass"), receipt("d3", 126, "fail")]
        self.assertEqual(used(cards, runs, rows), 1)


class TestRoundChargeEvidenceTime(unittest.TestCase):
    """t_d1eef530#4: full time precision; a failure that may have preceded the repair counts, a pass only clears
    when it certainly preceded it."""

    def test_whole_second_creation_counts_a_same_second_rejection_but_no_same_second_pass(self):
        for v_end, want in ((110.8, 1), (111.0, 0)):
            with self.subTest(v_end=v_end):
                cards = [card("a", "build", 100), check("v", "code", 101), card("b", "build", 110)]
                self.assertEqual(used(cards, {"v": [bound("reject", v_end)]}), want)
        cards = [card("a", "build", 100), check("v", "code", 101), card("b", "build", 110)]
        runs = {"v": [bound("reject", 105), bound("pass", 110.5)]}
        self.assertEqual(used(cards, runs), 1)
        runs["v"][1] = bound("pass", 109.9)
        self.assertEqual(used(cards, runs), 0)

    def test_a_run_settled_before_its_round_opened_or_still_live_never_charges(self):
        for start, end, want in ((95, 96, 0), (105, None, 0), (105, 106, 1)):
            with self.subTest(start=start, end=end):
                cards = [card("a", "build", 100), card("v", "code", start), card("b", "build", 120)]
                live = {"outcome": None, "ended_at": None, "metadata": json.dumps({"verdict": "reject"})}
                self.assertEqual(used(cards, {"v": [live if end is None else run("reject", end=end)]}), want)

    def test_bindings_grow_linearly_with_the_history(self):
        counts = []
        for n in (16, 32):
            cards = [c for i in range(n) for c in (card(f"b{i}", "build", 100 + 3 * i),
                                                    check(f"v{i}", "code", 101 + 3 * i, build=f"b{i}"))]
            runs = {f"v{i}": [bound("pass", 101.5 + 3 * i)] for i in range(n)}
            rows = [receipt(f"d{i}", 101 + 3 * i, "pass", card_id=f"b{i}") for i in range(n)]
            with mock.patch.object(rounds, "bind_identity", wraps=rounds.bind_identity) as spy:
                self.assertEqual(used(cards, runs, rows), 0)
            counts.append(spy.call_count)
        self.assertLessEqual(counts[1], 2.2 * counts[0], counts)


if __name__ == "__main__":
    unittest.main()
