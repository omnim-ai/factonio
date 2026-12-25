"""Pure rules of the high-rigor Verification Panel (zero I/O): its recorded roster and who can pass it. The
`mutation-core` hook runs this file against changed functions of `verification/panel_parts/`."""

from __future__ import annotations

import sys
import unittest
from typing import Any, Optional

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))


def _lane(status: str, verdict: Optional[str], vendor: Optional[str], phase: Optional[str], **extra: Any) -> dict[str, Any]:
    return {"status": status, "verdict": verdict, "vendor": vendor, "phase": phase, **extra}


class TestPanelEligibility(unittest.TestCase):
    def test_only_code_checks_earn_vendor_diversity_and_a_behavior_check_is_required(self):
        from factonio.verification.panel import aggregate_panel_verdicts as agg

        code, behavior = "verify-code", "verify-behavior"
        for lanes, want, reason in (
                ([(code, "openai"), (code, "anthropic"), (behavior, "openai")], "pass", "all 3 lanes passed"),
                ([(code, "openai"), (code, "anthropic"), (behavior, "xai")], "pass", "all 3 lanes passed"),
                ([(code, "openai"), (code, "anthropic"), (behavior, None)], "pass", "all 3 lanes passed"),
                ([("verify-diff", "openai"), ("verify-blackbox", "openai"), ("verify-diff", "google"),
                  ("verify-blackbox", "google")], "pass", "all 4 lanes passed"),
                ([(code, "openai"), (code, "openai"), (behavior, "anthropic")], "inconclusive", "cover 1 known vendor family"),
                ([(code, "openai"), (code, "unknown"), (behavior, "anthropic")], "inconclusive", "cover 1 known"),
                ([(code, "openai"), (code, "anthropic")], "inconclusive", "no Behavior Check"),
                ([(None, "openai"), (code, "anthropic"), (behavior, "xai")], "inconclusive", "cover 1 known"),
                ([(code, "openai"), (code, "anthropic"), (behavior, "xai"), ("build", "xai")], "inconclusive", "neither")):
            with self.subTest(lanes=lanes):
                res = agg([_lane("done", "pass", vendor, phase) for phase, vendor in lanes])
                self.assertEqual((res["consensus"], res["merge_allowed"]), (want, want == "pass"))
                self.assertIn(reason, res["reason"])
        res = agg([_lane("done", "pass", "openai", code), _lane("done", "pass", "anthropic", code),
                        _lane("running", None, "google", behavior)])
        self.assertEqual((res["consensus"], res["merge_allowed"], res["vendors"]),
                         ("pending", False, ["anthropic", "google", "openai"]))

    def test_summarize_panel_expected_lanes(self):
        from factonio.verification.panel import summarize_panel

        lanes = [_lane("done", "pass", "openai", "verify-diff", task_id="t1", workstream="ten", seq=3, created_at=5.0,
                       pr={"number": 1}), _lane("done", "pass", "google", "verify-diff", task_id="t2", seq=4, created_at=2.0),
                 _lane("done", "pass", "google", "verify-behavior", task_id="t0", created_at=3.0)]
        ok = summarize_panel("vp_1", lanes, expected_lane_ids=["t1", "t2", "t0"])
        self.assertEqual((ok["consensus"], ok["missing_lane_ids"], ok["expected_lane_count"]), ("pass", [], 3))
        self.assertEqual((ok["workstream"], ok["pr"], ok["seq"], ok["created_at"]), ("ten", {"number": 1}, 4, 2.0))
        short = summarize_panel("vp_1", lanes[:2], expected_lane_ids=["t1", "t2", "t3", "t3"])
        self.assertEqual((short["consensus"], short["merge_allowed"], short["missing_lane_ids"]),
                         ("inconclusive", False, ["t3"]))
        self.assertEqual(short["reason"], "1 of 3 spawned panel lane(s) missing or unparseable: t3; the panel "
                                          "cannot pass without every lane")
        self.assertEqual(short["disagreement_summary"], short["reason"] + ".")
        self.assertEqual(short["disclosed_limits"][-1]["item"], "Expected panel lane t3 missing or unparseable")
        rejected = summarize_panel("vp_1", [_lane("done", "reject", "a", "verify-diff", task_id="t1"),
                                            _lane("done", "pass", "b", "verify-diff", task_id="t2")], expected_lane_ids=["t1", "t9"])
        self.assertEqual(rejected["consensus"], "reject")
        self.assertTrue(rejected["disagreement_summary"].endswith("the panel cannot pass without every lane."))
        self.assertIn(". 1 of 2 spawned", rejected["disagreement_summary"])
        bare = summarize_panel("vp_2", [])
        self.assertEqual((bare["workstream"], bare["created_at"], bare["seq"], bare["expected_lane_count"]),
                         (None, None, 0, None))


class TestPanelRoster(unittest.TestCase):
    """`panel_roster`: whole new rows (one Card each) or whole historical pairs; anything else names its problem."""

    NEW = [{"verify_code_task_id": "c1", "verify_behavior_task_id": None}, {"verify_code_task_id": "c2", "verify_behavior_task_id": None},
           {"verify_code_task_id": None, "verify_behavior_task_id": "b1"}]
    PAIRS = [{"verify_code_task_id": "c1", "verify_behavior_task_id": "b1"},
             {"verify_diff_task_id": "c2", "verify_blackbox_task_id": "b2"}]

    def _roster(self, rows: Any, **evidence: Any) -> tuple[list[str], Optional[str]]:
        from factonio.verification.panel import panel_roster

        roster = panel_roster({"panel_lanes": rows, **evidence})
        return list(roster.lane_ids), roster.problem

    def test_both_whole_shapes_are_accepted(self):
        self.assertEqual(self._roster(self.NEW, expected_lane_ids=["c1", "c2", "b1"]), (["c1", "c2", "b1"], None))
        self.assertEqual(self._roster(self.PAIRS), (["c1", "b1", "c2", "b2"], None))
        both = {**self.PAIRS[0], "verify_diff_task_id": "c1", "verify_blackbox_task_id": "b1"}
        self.assertEqual(self._roster([both, self.PAIRS[1]]), (["c1", "b1", "c2", "b2"], None))

    def test_a_partial_corrupted_or_mixed_roster_names_its_problem_and_keeps_every_id(self):
        new, pairs = self.NEW, self.PAIRS
        self.assertEqual(self._roster(new)[0], ["c1", "c2", "b1"])
        self.assertIsNotNone(self._roster(new)[1], "nothing recorded confirms that no Code Check row was lost")
        lost = {"verify_code_task_id": "c1"}  # an old pair that lost its Behavior id: the key is absent, never null
        for rows, ids in (
                (None, []), ([], []), ("junk", []), ([*new, "junk"], ["c1", "c2", "b1"]), (new[:2], ["c1", "c2"]),
                (new[1:], ["c2", "b1"]), ([*new, new[2] | {"verify_behavior_task_id": "b2"}], ["c1", "c2", "b1", "b2"]),
                ([*new, new[0]], ["c1", "c2", "b1"]), ([lost, pairs[1]], ["c1", "c2", "b2"]), ([lost, *new[1:]], ["c1", "c2", "b1"]),
                (pairs[:1], ["c1", "b1"]), ([pairs[0], pairs[0]], ["c1", "b1"]), ([pairs[1], new[0], new[2]], ["c2", "b2", "c1", "b1"]),
                ([{**pairs[0], "verify_diff_task_id": "cX"}, pairs[1]], ["c1", "cX", "b1", "c2", "b2"]),
                ([new[0], {**new[1], "verify_code_task_id": 7}, new[2]], ["c1", "b1"]),
                ([new[0], {**new[1], "behavior_model": {"model": "m"}}, new[2]], ["c1", "c2", "b1"]),
                ([new[0], {**new[1], "verify_code_task_id": "c1"}, new[2]], ["c1", "b1"])):
            with self.subTest(rows=rows):
                got, problem = self._roster(rows, **({"expected_lane_ids": ids} if ids else {}))
                self.assertEqual((got, isinstance(problem, str)), (ids, True))
        for expected in (["c1", "c2"], ["c1", "c2", "b1", "b2"], ["c1", "c2", "bX"], ["c1", "c2", "c2"], None, "c1", ["c1", "c2", 3]):
            with self.subTest(expected=expected):
                self.assertIsNotNone(self._roster(new, expected_lane_ids=expected)[1])

    def test_a_broken_roster_never_passes_and_never_hides_a_reject(self):
        from factonio.verification.panel import PanelRoster, summarize_panel

        lanes = [_lane("done", "pass", "openai", "verify-code", task_id="c1"), _lane("done", "pass", "xai", "verify-code", task_id="c2"),
                 _lane("done", "pass", "xai", "verify-behavior", task_id="b1")]
        ids = ["c1", "c2", "b1"]
        self.assertTrue(summarize_panel("vp_1", lanes, roster=PanelRoster(tuple(ids), None))["merge_allowed"])
        res = summarize_panel("vp_1", lanes, roster=PanelRoster(tuple(ids), "it names no lanes"))
        self.assertEqual((res["consensus"], res["merge_allowed"]), ("inconclusive", False))
        self.assertIn("it names no lanes", res["reason"])
        lanes[0]["verdict"] = "reject"
        res = summarize_panel("vp_1", lanes, roster=PanelRoster((*ids, "b2"), "it names no lanes"))
        self.assertEqual((res["consensus"], res["merge_allowed"], res["missing_lane_ids"]), ("reject", False, ["b2"]))
        self.assertIn("verify-code/openai", res["disagreement_summary"])


REF, URL = "demo/app#42", "https://github.com/demo/app/pull/42"


class TestCardChangeIdentity(unittest.TestCase):
    """Which Change a Card is on (`card_targets`): trusted records only, never a mention."""

    def _pr(self, runs: Any = (), **task: Any) -> Optional[str]:
        from factonio.verification.panel import card_targets

        pr, local = card_targets({"title": "[build] x", **task}, [{"metadata": m} for m in runs])
        self.assertIsNone(local)
        return pr and f"{pr['repo']}#{pr['number']}"

    def test_generated_fields_and_historical_formats_name_a_change(self):
        header = "## Card\n- Repository: `acme/svc` (`/r`)\n"
        quoted = f"\n## Request\n{URL}\n"
        for want, task in (
            ("acme/svc#7", {"title": "[verify:code] x", "body": f"{header}- Pull Request: `acme/svc#7`\n{quoted}"}),
            ("acme/svc#7", {"title": "[verify:diff] acme/svc#7", "body": quoted}),
            ("a/b/c#7", {"title": "[verify:behavior] a/b/c!7 [panel:openai]"}),
            ("acme/svc#7", {"title": "[review] sec", "skills": '["factonio:verify-specialist"]',
                            "body": f"{header}- Pull Request: `acme/svc#7`\n"}),
            ("acme/svc#7", {"body": f"{header}- Change: `acme/svc#7`\n{quoted}"}),
            ("acme/svc#42", {"title": "[implement] x", "body": f"{header}- GitHub Issue: acme/svc#42\n"}),
            ("acme/svc#42", {"skills": '["factonio:implement"]', "body": f"{header}- GitHub Issue: acme/svc#42\n"}),
            ("acme/svc#7", {"title": "[verify:code] x", "body": f"{header}- Change: `acme/svc#7`\n"}),
            ("demo/app#42", {"title": "[verify:code] x", "body": f"- Unit: `u1`\n{URL}\n"}),
            ("acme/svc#5", {"title": "x", "body": "acme/svc#5"}),
            (None, {"body": REF}), (None, {"title": "x", "body": f"See {REF}"}), (None, {"title": "x", "body": URL}),
            (None, {"title": "[verify:code] x", "body": f"- Unit: `u1`\n{URL}\nacme/svc#7\n"}),
            (None, {"title": "[verify:code] x", "body": f"- Unit: `u1`\nSee {URL}\n"}),
            (None, {"body": f"{header}- GitHub Issue: acme/svc#42\n"}),
            (None, {"body": f"{header}- Stack parent Change: `acme/svc#6`\n"}),
            (None, {"title": "[verify:code] x", "body": f"{header}- Pull Request: `demo/app#7`\n"}),
            (None, {"title": "[verify:code] acme/svc#7",
                    "body": f"{header}- Pull Request: `acme/svc#7`\n- Pull Request: `acme/svc#8`\n"}),
            (None, {"title": "[verify:code] about acme/svc#7", "body": quoted, "result": URL}),
            (None, {"title": f"[build] {REF}", "body": quoted, "result": URL}),
        ):
            with self.subTest(task=task):
                self.assertEqual(self._pr(**task), want)

    def test_the_newest_consistent_handoff_wins_over_the_cards_own_field_but_not_over_a_review_stamp(self):
        url = "https://github.com/acme/svc/pull/7"
        body = "- Repository: `acme/svc`\n- Change: `acme/svc#6`\n"
        for want, runs in (
            ("acme/svc#7", [{"pr_number": 6, "repo": "acme/svc"}, {"published_pr": url, "pr_number": 7}]),
            ("acme/svc#7", [{"published_pr": url, "pr_number": "7", "repo": "https://github.com/acme/svc"}]),
            ("acme/svc#7", [{"pr_url": url, "repo": "acme-svc"}]),
            ("acme/svc#7", [{"published_pr": url}, {"pr_number": 7}]),
            ("acme/svc#7", [{"published_pr": url}, {"published_pr": "see the Change"}]),
            (None, [{"published_pr": url}, {"pr_number": 8}]),
            (None, [{"published_pr": url, "pr_url": "https://github.com/acme/svc/pull/8"}]),
            (None, [{"published_pr": url, "repo": "demo/app"}]),
            (None, [{"pr_number": 7, "repo": "demo/app"}]),
        ):
            with self.subTest(runs=runs):
                self.assertEqual(self._pr(runs, body=body), want)
        stamped = {"title": "[verify:code] x", "body": "- Pull Request: `acme/svc#7`\n"}
        self.assertEqual(self._pr([{"pr_number": 8, "repo": "acme/svc"}], **stamped), "acme/svc#7")


if __name__ == "__main__":
    unittest.main()
