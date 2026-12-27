"""review_correction pure-core cases: the review report contract, shared causes inside one report, the Retry Build's
``corrections`` against its mandatory ids and the lane-isolated review history.

Not a ``test_*`` module: `tests.test_findings_ledger` imports these classes so the full suite runs them. The
`mutation-core` manifest runs this module first for `review_correction.py` (fail-fast kills in under a second), then
`tests.test_findings_ledger`. The Card, hook and persisted-body shells are in
`tests.test_verify_reports` (filter ``review_correction``).
"""

from __future__ import annotations

import json
import sys
import unittest
from typing import Any, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.verification import findings_ledger as fl  # noqa: E402  (sys.path set above)
from factonio.verification import review_correction as rc  # noqa: E402

CODE = {"rule": "r", "kind": "code", "severity": "blocking", "location": "a.py:1", "issue": "bad",
        "repro": "pytest -k bad -> fails", "attribution": "introduced by the PR", "fix": "check the bound"}
SKILLS = {"build": "factonio:build", "code": "factonio:verify-code", "behavior": "factonio:verify-behavior"}


def card(cid: str, kind: str, created: float, header: str = "", unit: str = "u1") -> dict[str, Any]:
    return {"id": cid, "title": f"[{kind}] {cid}", "status": "done", "created_at": created,
            "skills": json.dumps([SKILLS[kind]]), "body": f"## Factonio Card\n- Unit: `{unit}`\n{header}\n## Unit\nwork\n"}


def ran(verdict: Optional[str] = None, findings: Optional[list[Any]] = None, **meta: Any) -> dict[str, Any]:
    data = {**({"verdict": verdict} if verdict else {}), **({"findings": findings} if findings is not None else {}),
            **meta}
    return {"metadata": json.dumps(data), "outcome": "completed"}


def site(n: int, cause: str, **extra: Any) -> dict[str, Any]:
    return {**CODE, "location": f"routes.py:{n}", "issue": f"route {n} fails", "repro": f"probe {n} -> exit 1",
            "cause": cause, "regression": f"probe {n} -> exit 0", **extra}


def report(checked: Any = ("the diff -> ok",), unchecked: Any = (), findings: Any = ()) -> dict[str, Any]:
    return {"verdict": "reject" if findings else "pass", "findings": list(findings),
            "coverage": {"checked": list(checked) if isinstance(checked, tuple) else checked,
                         "unchecked": list(unchecked) if isinstance(unchecked, tuple) else unchecked}}


class TestReviewCorrectionReportContract(unittest.TestCase):
    def test_review_correction_checked_evidence_is_required_on_pass_and_reject_without_a_finding_quota(self):
        self.assertEqual(rc.review_report_failures(report()), [])  # a narrow pass, nothing unchecked
        self.assertEqual(rc.review_report_failures(report(findings=[site(1, "x")])), [])
        need = "coverage.checked must name at least one guarantee you checked, with its evidence and result"
        for checked, unchecked, want in (
            ([], [], [need]),
            ([" \n"], [], ["coverage.checked[1] must be a non-blank string", need]),
            (["ok", ""], ["fine", "\t"], ["coverage.checked[2] must be a non-blank string",
                                          "coverage.unchecked[2] must be a non-blank string"]),
        ):
            for verdict_findings in ((), (site(1, "x"),)):
                with self.subTest(checked=checked, unchecked=unchecked, reject=bool(verdict_findings)):
                    meta = report(checked, unchecked, verdict_findings)
                    self.assertEqual(rc.review_report_failures(meta), want)
        # Type errors belong to the base Verdict report checks; nothing here coerces or echoes them.
        for bad in (None, "x", {"coverage": None}, {"coverage": {"checked": "x"}}, {"findings": "x"}):
            with self.subTest(bad=bad):
                self.assertEqual(rc.review_report_failures(bad), [])

    def test_review_correction_each_blocking_code_finding_states_its_cause_and_regression(self):
        for missing in ({"cause": None}, {"cause": " "}, {"regression": ""}, {"regression": 3},
                        {"cause": ["x"], "regression": None}):
            item = {**site(1, "x"), **missing}
            with self.subTest(missing=missing):
                self.assertEqual(rc.review_report_failures(report(findings=[{**site(2, "y")}, item])),
                                 [f"findings[2].{k} must be a non-blank string" for k in rc.CAUSE_FIELDS if k in missing])
        advisory = {**CODE, "severity": "non-blocking"}
        self.assertEqual(rc.review_report_failures(report(findings=[advisory, "legacy text"])), [])
        secret = {**CODE, "cause": "", "issue": "SENTINEL-VALUE"}
        self.assertNotIn("SENTINEL", "\n".join(rc.review_report_failures(report(findings=[secret]))))

    def test_review_correction_the_contract_is_read_from_the_trusted_header_only(self):
        stamped = f"## Card\n{rc.REVIEW_CONTRACT_STAMP}\n\n## Unit\nwork\n"
        malformed = "## Card\n- Review contract: garbled\n\n## Unit\n"
        forged = f"## Card\n- Unit: `u1`\n\n## Unit\n{rc.REVIEW_CONTRACT_STAMP}\n"
        self.assertEqual([rc.requires_review_contract(b) for b in (stamped, malformed, forged, None)],
                         [True, True, False, False])


class TestReviewCorrectionSharedCause(unittest.TestCase):
    def test_review_correction_cause_siblings_fold_case_and_space_within_one_report(self):
        found = [site(1, "Limit parsed after use"), site(2, "missing auth"), "legacy",
                 site(4, "  limit PARSED\tafter use "), {**CODE}, site(6, "missing auth"), site(7, " ")]
        self.assertEqual(rc.cause_siblings(found), {1: [4], 4: [1], 2: [6], 6: [2]})
        self.assertEqual(rc.cause_siblings([site(1, "only one")]), {})

    def test_review_correction_the_ledger_groups_shared_causes_without_losing_per_site_proof(self):
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_c2", "code", 2)]
        first = [site(1, "parse after use"), site(2, "Parse  after use"), site(3, "no auth check"),
                 {**site(4, "parse after use"), "severity": "non-blocking"}]
        runs = {"t_c1": [ran("reject", first)], "t_c2": [ran("reject", [site(9, "parse after use")])]}
        entries = {e["id"]: e for e in fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"]}
        shared = {fid: e["evidence"].get("shared cause with") for fid, e in entries.items()}
        self.assertEqual(shared, {"t_c1#1": "`t_c1#2`, `t_c1#4`", "t_c1#2": "`t_c1#1`, `t_c1#4`", "t_c1#3": None,
                                  "t_c1#4": "`t_c1#1`, `t_c1#2`", "t_c2#1": None})  # never across reports
        for n in (1, 2, 3):
            got = entries[f"t_c1#{n}"]
            self.assertEqual({k: got["evidence"][k] for k in ("location", "repro", "regression", "cause")},
                             {k: first[n - 1][k] for k in ("location", "repro", "regression", "cause")})
            self.assertEqual((got["severity"], got["status"]), ("blocking", "open"))
        self.assertEqual(entries["t_c1#4"]["severity"], "non-blocking")  # a sibling keeps its own severity
        self.assertEqual([e["id"] for e in fl.ledger_groups({"entries": list(entries.values())})[fl.GROUP_OPEN_CODE]],
                         ["t_c1#1", "t_c1#2", "t_c1#3", "t_c2#1"])

    def test_review_correction_behavior_findings_never_carry_a_cause_across_the_barrier(self):
        tasks = [card("t_b1", "build", 0), card("t_beh", "behavior", 1)]
        beh = {"rule": "r", "kind": "code", "input": "GET /a", "observed": "500", "expected": "200", "cause": "same"}
        entries = fl.build_findings_ledger(tasks, {"t_beh": [ran("reject", [beh, dict(beh)])]}, [], unit="u1")["entries"]
        self.assertEqual([set(e["evidence"]) for e in entries], [{"rule", "input", "observed", "expected"}] * 2)


class TestReviewCorrectionCorrections(unittest.TestCase):
    MANDATORY = ["t_c1#1", "t_c1#2", "d_0123456789ab#1"]

    def test_review_correction_the_mandatory_stamp_round_trips_and_fails_closed(self):
        stamp = rc.mandatory_findings_stamp(self.MANDATORY)
        self.assertEqual(rc.parse_mandatory_findings(f"## B\n{stamp}\n## Unit\nx\n"), self.MANDATORY)
        self.assertEqual(rc.parse_mandatory_findings(f"## B\n{rc.mandatory_findings_stamp([])}\n## Unit\n"), [])
        self.assertIsNone(rc.parse_mandatory_findings(f"## B\n- Unit: `u1`\n\n## Unit\n{stamp}"))  # below the header
        self.assertEqual(rc.correction_section([]), "")  # nothing owed: no report asked for
        self.assertTrue(rc.correction_section(self.MANDATORY).startswith(f"\n{rc.CORRECTION_HEADING}\n"))
        for bad in ("- Mandatory findings: `t_c1#1` `t_c1#1`", "- Mandatory findings: t_c1#1",
                    "- Mandatory findings: `t_c1#1` and more", "- Mandatory findings:",
                    f"{stamp.strip()}\n{stamp.strip()}"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rc.parse_mandatory_findings(f"## B\n{bad}\n\n## Unit\n")

    def test_review_correction_corrections_cover_every_mandatory_id_and_name_only_those(self):
        one = {"finding_ids": ["t_c1#1", "t_c1#2"], "scope": "shared parser and the CLI path", "proof": "9 passed"}
        two = {"finding_ids": ["d_0123456789ab#1"], "scope": "lint", "proof": "ruff clean"}
        self.assertEqual(rc.correction_failures({"corrections": [one, two]}, self.MANDATORY), [])
        self.assertEqual(rc.correction_failures({}, []), [])  # nothing owed, nothing required
        self.assertEqual(rc.correction_failures({"corrections": []}, []), [])
        shape = ('corrections must be a list of {"finding_ids", "scope", "proof"} objects covering every id of the '
                 "Card's Mandatory findings stamp")
        for meta, want in (
            ({}, [shape]), ({"corrections": []}, [shape]), ({"corrections": "all fixed"}, [shape]),
            ("not an object", ["metadata must be a JSON object", shape]),
            ({"corrections": [one]}, ["corrections miss `d_0123456789ab#1`: give each a scope and a proof"]),
            ({"corrections": [one, {**two, "finding_ids": ["d_0123456789ab#1", "t_c1#9", "../SENTINEL"]}]},
             ["corrections[2].finding_ids lists `t_c1#9`, an id that is not a finding id, not in the Card's Mandatory "
              "findings (state earlier fixes and advisories in scope or proof)"]),
            ({"corrections": [one, {**two, "scope": " ", "proof": None}]},
             ["corrections[2].scope must be a non-blank string", "corrections[2].proof must be a non-blank string"]),
            ({"corrections": [one, {**two, "finding_ids": []}]},
             ["corrections[2].finding_ids must be a non-empty list of finding ids",
              "corrections miss `d_0123456789ab#1`: give each a scope and a proof"]),
            ({"corrections": [one, "SENTINEL"]},
             ["corrections[2] must be an object with finding_ids, scope and proof",
              "corrections miss `d_0123456789ab#1`: give each a scope and a proof"]),
        ):
            with self.subTest(meta=meta):
                got = rc.correction_failures(meta, self.MANDATORY)
                self.assertEqual(got, want)
                self.assertNotIn("SENTINEL", "\n".join(got))

    def test_review_correction_the_newest_recorded_corrections_are_read_from_a_build_run(self):
        items = [{"finding_ids": ["t_c1#1"], "scope": "s", "proof": "p"}]
        runs = [{"id": 3, "metadata": json.dumps({"corrections": items})}, {"id": 4, "metadata": "{not json"},
                {"id": 5, "metadata": json.dumps({"head_sha": "1" * 40})}]
        self.assertEqual(rc.build_corrections("t_b2", runs), {"card_id": "t_b2", "run_id": "3", "items": items})
        self.assertIsNone(rc.build_corrections("t_b2", [{"id": 1, "metadata": None}, "x"]))
        self.assertIsNone(rc.build_corrections("t_b2", None))


class TestReviewCorrectionHistory(unittest.TestCase):
    def _board(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_beh", "behavior", 2),
                 card("t_x", "code", 3, unit="u2"), card("t_b2", "build", 4),
                 card("t_c2", "code", 5, header="- Prior findings: `t_c1#1`=code/blocking `t_c1#2`=code/blocking\n")]
        beh = {"rule": "r", "kind": "code", "input": "GET /a", "observed": "500", "expected": "200"}
        runs = {"t_c1": [ran("reject", [site(1, "c"), site(2, "c")],
                             coverage={"checked": ["x"], "unchecked": ["CODE-LIMIT", " ", "see holdout/u1/x.md"]})],
                "t_beh": [ran("reject", [beh], coverage={"checked": ["y"], "unchecked": ["BEH-LIMIT"]})],
                "t_x": [ran("pass", [], coverage={"checked": ["z"], "unchecked": ["OTHER-UNIT-LIMIT"]})],
                "t_c2": [ran("reject", [], coverage={"checked": ["w"], "unchecked": []}, prior_findings=[
                    {"id": "t_c1#1", "status": "fixed", "evidence": "FIX-EVIDENCE"},
                    {"id": "t_c1#2", "status": "open", "evidence": "still"}])]}
        return tasks, runs

    def test_review_correction_history_keeps_each_lane_apart_from_its_pending_obligations(self):
        tasks, runs = self._board()
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        reports = fl.review_reports(tasks, runs, unit="u1")
        self.assertEqual([(r["card_id"], r["lane"]) for r in reports], [("t_c1", "code"), ("t_beh", "behavior"),
                                                                        ("t_c2", "code")])
        claims = {"card_id": "t_b2", "run_id": "8", "items": [
            {"finding_ids": ["t_c1#1"], "scope": "CLAIM-SCOPE", "proof": "CLAIM-PROOF"},
            {"finding_ids": ["t_c1#2", "t_beh#1"], "scope": "BEH-CLAIM", "proof": "p"}, "junk"]}
        code = rc.render_review_history("code", ledger["entries"], reports, claims, [])
        behavior = rc.render_review_history("behavior", ledger["entries"], reports, claims, [])
        self.assertTrue(code.startswith(f"\n{rc.HISTORY_HEADING}\n"))
        for needle in ('- `t_c1#1` (round 1, head `unknown`): rule "r"', '"FIX-EVIDENCE"', '"CODE-LIMIT"',
                       '- Build Card `t_b2`: `t_c1#1`: scope "CLAIM-SCOPE"; proof "CLAIM-PROOF"',
                       "- 1 correction claim(s) naming a Behavior Check finding: withheld from Code Check",
                       f'"{fl.WITHHELD_BARRIER}"'):
            self.assertIn(needle, code)
        for absent in ("t_c1#2`", "BEH-LIMIT", "OTHER-UNIT-LIMIT", "BEH-CLAIM", "t_beh", "holdout"):
            self.assertNotIn(absent, code)
        self.assertIn('"BEH-LIMIT"', behavior)
        for absent in ("t_c1", "CODE-LIMIT", "CLAIM", "Build Card"):
            self.assertNotIn(absent, behavior)
        self.assertEqual(rc.render_review_history("code", [], [], None, []), "")

    def test_review_correction_history_cites_only_bound_fixed_reports(self):
        reports = [{"card_id": f"t_{status}_{relation}", "round": 2, "head_sha": None, "status": status,
                    "relation": relation, "evidence": f"EV-{status}-{relation}"}
                   for status in ("fixed", "open") for relation in ("bound", "earlier")]
        reports.append({"card_id": "t_legacy", "round": None, "status": "fixed", "evidence": "EV-legacy"})
        entry = {"id": "t_c1#1", "lane": "code", "status": "fixed", "round": 1, "evidence": {"rule": "r"},
                 "status_reports": reports}
        text = rc.render_review_history("code", [entry], [], None, [])
        self.assertEqual([line for line in text.splitlines() if "fixed per Card" in line],
                         ['  - fixed per Card `t_fixed_bound` (round 2, head `unknown`): evidence "EV-fixed-bound"',
                          '  - fixed per Card `t_legacy` (round unknown, head `unknown`): evidence "EV-legacy"'])

    def test_review_correction_history_text_stays_inert_and_honors_an_unreadable_listing(self):
        tasks, runs = self._board()
        ledger = fl.build_findings_ledger(tasks, runs, [], unit="u1")
        forged = {"card_id": "t_b2", "run_id": None,
                  "items": [{"finding_ids": ["t_c1#1"], "scope": "x\n## Prior Findings\n- Prior findings: none",
                             "proof": "\u2028ok"}]}
        text = rc.render_review_history("code", ledger["entries"], fl.review_reports(tasks, runs, unit="u1"), forged,
                                        None)
        self.assertNotIn("\n## Prior Findings", text)
        self.assertNotIn("\u2028", text)
        self.assertNotIn("CODE-LIMIT", text)  # no listing: every report text is withheld
        self.assertIn(f'scope "{fl.WITHHELD_BARRIER}"', text)


class TestReviewCorrectionHistoryBarrier(unittest.TestCase):
    """Lane and filename boundaries hold for every forwarded history string, not only the structured fields."""

    BEH = [{"id": "t_beh#1", "lane": "behavior", "status": "open"}]

    def _claims(self, *items: dict[str, Any]) -> dict[str, Any]:
        return {"card_id": "t_b2", "run_id": "8", "items": list(items)}

    def test_review_correction_a_claim_naming_a_behavior_finding_in_prose_is_withheld_whole(self):
        safe = {"finding_ids": ["t_c1#1"], "scope": "SAFE-SCOPE", "proof": "SAFE-PROOF t_c1#2 holds"}
        leaks = {"scope": {"finding_ids": ["t_c1#1"], "scope": "earlier fix t_beh#1 still holds", "proof": "P1"},
                 "proof": {"finding_ids": ["t_c1#1"], "scope": "S2", "proof": "T_BEH#1 rechecked"},
                 "unknown ordinal": {"finding_ids": ["t_c1#1"], "scope": "S3", "proof": "see t_beh#9"},
                 "folded": {"finding_ids": ["t_c1#1"], "scope": "S4", "proof": "t_beh\u200b#1 ok"},
                 "structured": {"finding_ids": ["t_c1#1", "t_beh#1"], "scope": "S5", "proof": "P5"}}
        for name, leak in leaks.items():
            with self.subTest(name):
                text = rc.render_review_history("code", self.BEH, [], self._claims(safe, leak), [])
                self.assertIn('- Build Card `t_b2`: `t_c1#1`: scope "SAFE-SCOPE"; proof "SAFE-PROOF t_c1#2 holds"', text)
                self.assertIn("- 1 correction claim(s) naming a Behavior Check finding: withheld from Code Check", text)
                for absent in ("beh", "BEH", "P1", "S2", "S3", "S4", "S5"):
                    self.assertNotIn(absent, text)

    def test_review_correction_a_behavior_id_withholds_the_whole_claim_whatever_else_withholds_its_field(self):
        safe = {"finding_ids": ["t_c1#1"], "scope": "SAFE-SCOPE holdout/u1/x.md", "proof": "SAFE-PROOF"}
        for field in ("scope", "proof", "finding_ids"):
            for extra in (" see holdout/u1/x.md", " login.md", " /home/me/x", " token=abc", ""):
                for listing in ([], ["login.md"], None):
                    mixed = f"t_beh#1{extra}"
                    leak = {"finding_ids": ["t_c1#1"], "scope": "LEAK-SCOPE", "proof": "LEAK-PROOF",
                            field: [mixed] if field == "finding_ids" else mixed}
                    with self.subTest(field=field, extra=extra, listing=listing):
                        text = rc.render_review_history("code", self.BEH, [], self._claims(safe, leak), listing)
                        self.assertIn("- 1 correction claim(s) naming a Behavior Check finding: withheld from Code"
                                      " Check", text)
                        self.assertEqual(text.count("- Build Card `t_b2`"), 1)
                        self.assertIn('proof "SAFE-PROOF"' if listing is not None else "`t_c1#1`: scope", text)
                        for absent in ("LEAK", "beh", "BEH"):
                            self.assertNotIn(absent, text)

    def test_review_correction_a_code_only_claim_with_a_withheld_field_still_shows(self):
        claim = {"finding_ids": ["t_c1#1"], "scope": "holdout/u1/x.md t_c1#2", "proof": "KEPT-PROOF /home/me/x"}
        text = rc.render_review_history("code", self.BEH, [], self._claims(claim), [])
        self.assertIn(f'- Build Card `t_b2`: `t_c1#1`: scope "{fl.WITHHELD_BARRIER}"; proof "KEPT-PROOF '
                      f'{rc.barrier_text("/home/me/x")}"', text)
        self.assertNotIn("withheld from Code Check", text)

    def test_review_correction_a_behavior_card_known_only_from_its_report_still_marks_its_ids(self):
        reports = [{"card_id": "t_beh", "lane": "behavior", "coverage": {"unchecked": []}},
                   {"card_id": "t_c1", "lane": "code", "coverage": {"unchecked": ["LIMIT t_beh#2", "CODE-LIMIT"]}}]
        claim = {"finding_ids": ["t_c1#1"], "scope": "S", "proof": "t_beh#2 fixed"}
        code = rc.render_review_history("code", [], reports, self._claims(claim), [])
        self.assertNotIn("t_beh", code)
        self.assertIn('"CODE-LIMIT"', code)
        self.assertIn(f'did not check "{fl.WITHHELD_BARRIER}"', code)

    def test_review_correction_behavior_history_keeps_its_own_ids(self):
        reports = [{"card_id": "t_beh", "lane": "behavior", "coverage": {"unchecked": ["recheck t_beh#1 flow"]}}]
        self.assertIn('"recheck t_beh#1 flow"', rc.render_review_history("behavior", self.BEH, reports, None, []))

    def test_review_correction_a_restricted_basename_found_anywhere_in_a_report_is_hidden_in_every_entry(self):
        unchecked = ["see holdout/u1/sentinel.md", "Sentinel.MD", "plain limit"]
        for lane in ("code", "behavior"):
            for listing in ([], ["other.md"], ["sentinel.md"], None):
                with self.subTest(lane=lane, listing=listing):
                    reports = [{"card_id": "t_r", "lane": lane, "coverage": {"checked": ["x"], "unchecked": unchecked}}]
                    text = rc.render_review_history(lane, [], reports, None, listing)
                    self.assertNotIn("entinel", text)
                    self.assertNotIn("holdout", text)
                    self.assertEqual("plain limit" in text, listing is not None)

    def test_review_correction_names_from_findings_claims_and_other_reports_reach_every_projection(self):
        ledger_entry = {"id": "t_c1#1", "lane": "code", "status": "fixed", "round": 1,
                        "evidence": {"rule": "r", "issue": "sentinel.md drifts"},
                        "status_reports": [{"card_id": "t_c2", "status": "fixed", "evidence": "sentinel.md ok"}]}
        source = {"card_id": "t_c1", "lane": "code", "coverage": {"unchecked": ["sentinel.md unchecked", "SAFE"]},
                  "metadata": {"findings": [{"issue": "reads holdout/u1/sentinel.md"}]}}
        claims = self._claims({"finding_ids": ["t_c1#1"], "scope": "holdout/u1/other.md", "proof": "P"},
                              {"finding_ids": ["t_c1#1"], "scope": "other.md fixed", "proof": "sentinel.md ok"})
        for listing in ([], ["sentinel.md"]):
            with self.subTest(listing=listing):
                text = rc.render_review_history("code", [ledger_entry], [source], claims, listing)
                for absent in ("entinel", "other.md", "holdout"):
                    self.assertNotIn(absent, text)
                for needle in ('"SAFE"', 'rule "r"', 'proof "P"'):
                    self.assertIn(needle, text)

    def test_review_correction_review_reports_carry_the_whole_report_for_name_discovery(self):
        tasks = [card("t_c1", "code", 1)]
        runs = {"t_c1": [ran("pass", [], coverage={"checked": ["x"], "unchecked": ["sentinel.md"]},
                             note="holdout/u1/sentinel.md")]}
        reports = fl.review_reports(tasks, runs, unit="u1")
        self.assertEqual(reports[0]["metadata"]["note"], "holdout/u1/sentinel.md")
        self.assertNotIn("entinel", rc.render_review_history("code", [], reports, None, []))


class TestReviewCorrectionSelection(unittest.TestCase):
    """The `retry_finding_ids` contract on a Build Card: the accepted selection, its stamp and its rendered evidence."""

    def test_review_correction_selection_accepts_only_distinct_finding_ids_and_never_echoes_them(self):
        self.assertEqual(rc.parse_finding_selection(["t_c1#1", "t_s1#20"]), ["t_c1#1", "t_s1#20"])
        for bad, needle in ((None, "non-empty list"), ([], "non-empty list"), ("t_c1#1", "non-empty list"),
                            (("t_c1#1",), "non-empty list"), (["t_c1#1", "SECRET#1"], "item 2 is not"),
                            (["t_c1#0"], "item 1 is not"), (["t_c1#1\n"], "item 1 is not"), ([7], "item 1 is not"),
                            (["t_c1#1", "t_c1#1"], "listed twice")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, needle) as caught:
                rc.parse_finding_selection(bad)
            self.assertNotIn("SECRET", str(caught.exception))

    def test_review_correction_selection_stamp_is_read_from_the_header_only(self):
        stamp = rc.selected_findings_stamp(["t_c1#1", "t_s1#2"])
        self.assertEqual(rc.selected_finding_ids(f"## Card\n{stamp}\n## Unit\n- Selected findings: `t_x#1`\n"),
                         {"t_c1#1", "t_s1#2"})
        for line in ("- Mandatory findings: `t_x#1`", "- Selected findings: ", "- Selected findings: `d_x#1`",
                     "- Selected findings: `t_x#1` and more", stamp + stamp):
            with self.subTest(line=line):
                self.assertEqual(rc.selected_finding_ids(f"## Card\n{line}\n"), set())

    def test_review_correction_selection_change_refs_mark_malformed_claims(self):
        url, entry = "https://github.com/Acme/Svc/pull/7", {"repo": "acme/svc", "slug": "acme-svc"}
        same = rc.registered_repo(entry)
        self.assertEqual((same.forge, same.host, same.path), ("github", None, "acme/svc"))
        for meta, want in (({}, (set(), set())), ({"pr_url": url, "pr_number": 7, "repo": " acme/svc "}, ({same}, {7})),
                           ({"published_pr": url + "/files"}, ({None}, {None})), ({"pr_url": 7}, ({None}, {None})),
                           ({"pr_number": 0}, (set(), {None})), ({"pr_number": 1}, (set(), {1})),
                           ({"repo": 7}, ({None}, set())), ({"branch": "feat/x", "base_branch": "main"}, (set(), set())),
                           ({"branch": {}}, (set(), {None})), ({"base_branch": " "}, (set(), {None}))):
            with self.subTest(meta=meta):
                self.assertEqual(rc.change_refs(meta, entry), want)

    def test_review_correction_selection_a_claim_matches_only_the_registered_forge_host_and_path(self):
        github = {"repo": "acme/svc", "slug": "acme-svc"}
        pull, merge = "https://%s/acme/svc/pull/7", "https://%s/acme/svc/-/merge_requests/7"
        for entry, right, wrong in (
            (github, (pull % "github.com", pull % "GitHub.com" + "/"),
             (pull % "elsewhere.example", merge % "gitlab.example", merge % "github.com", pull % "github.com:8443",
              pull % "github.com.elsewhere.example", pull % "me@github.com", pull % "", "https://github.com/acme/svc.git/pull/7",
              "https://github.com/acme/svc//pull/7", "https://github.com/x/acme/svc/pull/7", "ssh://git@github.com/acme/svc/pull/7")),
            ({**github, "forge": "github", "host": "github.com"}, (pull % "github.com",), (pull % "elsewhere.example",)),
            ({**github, "forge": "github", "host": "ghe.example"}, (pull % "ghe.example",),
             (pull % "github.com", merge % "ghe.example")),
            ({**github, "forge": "gitlab"}, (merge % "gitlab.com",), (merge % "gitlab.example", pull % "gitlab.com")),
            ({**github, "forge": "gitlab", "host": "git.example:8443"}, (merge % "git.example:8443",),
             (merge % "git.example", merge % "gitlab.com", pull % "git.example:8443")),
            ({"repo": "grp/sub/svc", "slug": "grp-sub-svc", "forge": "gitlab"},
             ("https://gitlab.com/grp/sub/svc/-/merge_requests/7",), (merge % "gitlab.com",)),
            ({"repo": "local/svc", "slug": "local-svc", "local_only": True}, (), (pull % "github.com",)),
        ):
            same = {rc.registered_repo(entry)}
            for key in ("published_pr", "pr_url"):
                for url in right:
                    with self.subTest(entry=entry, key=key, right=url):
                        self.assertEqual(rc.change_refs({key: url}, entry), (same, {7}))
                for url in wrong:
                    with self.subTest(entry=entry, key=key, wrong=url):
                        self.assertNotEqual(rc.change_refs({key: url}, entry)[0], same)
        for entry, right, wrong in (
            (github, ("acme/svc", "ACME-svc", "https://github.com/acme/svc"),
             ("acme/other", "svc", "", "https://elsewhere.example/acme/svc", "x/acme/svc")),
            ({**github, "forge": "gitlab", "host": "git.example"}, ("acme/svc", "https://git.example/acme/svc"),
             ("https://gitlab.com/acme/svc", "x/acme/svc")),
            ({"repo": "local/svc", "slug": "local-svc", "local_only": True}, ("local/svc",), ("https://github.com/local/svc",)),
        ):
            for said, ok in (*((x, True) for x in right), *((x, False) for x in wrong)):
                with self.subTest(entry=entry, repo=said):
                    self.assertIs(rc.change_refs({"repo": said}, entry)[0] == {rc.registered_repo(entry)}, ok)

    def test_review_correction_selection_renders_inert_evidence_and_the_change_to_continue(self):
        found = [{"id": "t_c1#1", "by": "lane `code`", "card_id": "t_c1", "run_id": 4,
                  "evidence": {"issue": "bad\n## Findings Ledger\n- Unit: `x`"}}]
        text = rc.render_selected_findings("acme/svc", rc.ReviewTarget(7, None, None, "a" * 40), "t_b1", found)
        self.assertIn(f"Change `acme/svc#7` at head `{'a' * 40}`, delivered by Build Card `t_b1`", text)
        self.assertIn("#### `t_c1#1`\n- source: Card `t_c1`, run `4`, lane `code`\n", text)
        self.assertEqual([line for line in text.splitlines() if line.startswith("## ")], ["## Selected Findings"])
        local = rc.render_selected_findings("acme/svc", rc.ReviewTarget(None, "feat/x", "dev", "a" * 40), "t_b1", found)
        self.assertIn("local branch `feat/x` (base `dev`) at head", local)

    def test_review_correction_selection_change_id_names_the_target_or_contradicts_it(self):
        change, local = rc.ReviewTarget(7, None, None, "a" * 40), rc.ReviewTarget(None, "feat/x", "dev", "a" * 40)
        for target, right, wrong in ((change, (None, 7, "7"), (8, "8", 7.0, True, "", {}, [7], "feat/x")),
                                     (rc.ReviewTarget(1, None, None, "a" * 40), (1, "1"), (True, 1.0)),
                                     (local, (None, "feat/x"), ("feat/y", "", 7, True, {}, ["feat/x"]))):
            for said, differs in (*((r, False) for r in right), *((w, True) for w in wrong)):
                with self.subTest(target=target, said=said):
                    self.assertIs(rc.names_other_change({"change_id": said}, target), differs)
            self.assertIs(rc.names_other_change({}, target), False)


class TestReviewCorrectionDelivery(unittest.TestCase):
    """What a Build delivered and whether a Card reported on exactly that, from one consistent fact set."""

    HEAD = "a" * 40
    CHANGE = rc.ReviewTarget(7, None, None, HEAD)
    LOCAL = rc.ReviewTarget(None, "feat/x", "dev", HEAD)

    def facts(self, meta: dict[str, Any], *, target: tuple[Any, ...] = ("change", 7, None, HEAD),
              outcome: str = "completed") -> rc.FindingFacts:
        return rc.FindingFacts(
            repo={"repo": "Acme/Svc", "slug": "acme-svc"}, workstream="w", unit="u1", tasks=[],
            runs={"t_1": [{"id": 3, "outcome": outcome, "metadata": json.dumps(meta)}]}, rounds=[], reviewers={},
            identities={"t_1": {"repo": "acme/svc", "workstream": "w", "round_id": None, "target": target}},
            ledger={}, restricted_names=[])

    def card(self, *lines: str, status: str = "done") -> dict[str, Any]:
        return {"id": "t_1", "status": status, "body": "\n".join(("## Card", *(lines or ("- Unit: `u1`",)))) + "\n"}

    def test_review_correction_delivery_is_one_exact_change_or_branch(self):
        base = {"repo": "acme/svc", "head_sha": self.HEAD.upper()}
        branch = {"branch": "feat/x", "base_branch": "dev"}
        for meta, want in (({**base, "pr_number": 7}, self.CHANGE), ({**base, **branch}, self.LOCAL),
                           ({**base, "pr_number": 7, **branch}, self.CHANGE), ({**base, "branch": "feat/x"}, None),
                           ({**base, "pr_number": 0}, None), ({**base, "pr_number": 7, "head_sha": "a" * 12}, None),
                           ({**base, "pr_number": 7, "head_sha": 7}, None), (base, None),
                           ({**base, "repo": "acme/other", "pr_number": 7}, None),
                           ({**base, "repo": None, "pr_number": 7}, None),
                           ({**base, "pr_number": 7, "pr_url": "https://github.com/acme/svc/pull/8"}, None)):
            with self.subTest(meta=meta):
                self.assertEqual(rc.delivery_target(self.facts(meta), self.card()), want)
        good = self.facts({**base, "pr_number": 7})
        stamped = self.card("- Repository: `acme/svc` (`/x`)", "- Workstream: `w`", "- Unit: `u1`")
        self.assertEqual(rc.delivery_target(good, stamped), self.CHANGE)
        for lines in (("- Unit: `u2`",), ("- Unit: `u1`", "- Unit: `u1`"), ("- Unit: `u1`", "- Workstream: `x`"),
                      ("- Repository: `acme/other` (`/x`)", "- Unit: `u1`")):
            with self.subTest(lines=lines):
                self.assertIsNone(rc.delivery_target(good, self.card(*lines)))
        self.assertEqual(rc.delivery_target(good._replace(unit=None), self.card("- Workstream: `w`")), self.CHANGE)
        self.assertIsNone(rc.delivery_target(good._replace(unit=None), self.card("- Unit: BAD one")))

    def test_review_correction_delivery_counts_only_a_completed_newest_run(self):
        run = {"id": 3, "outcome": "completed", "metadata": '{"a": 1}'}
        self.assertEqual(rc.completed_run({"t_1": [run]}, self.card()), (run, {"a": 1}))
        for runs, status in (({}, "done"), ({"t_1": [run]}, "running"), ({"t_1": [run, {"outcome": "crashed"}]}, "done")):
            self.assertEqual(rc.completed_run(runs, self.card(status=status)), ({}, {}))

    def test_review_correction_delivery_a_card_reports_exactly_its_target(self):
        local = ("branch", "feat/x", "dev", self.HEAD)
        same = {"repo": "acme-svc", "pr_number": 7, "change_id": 7, "head_sha": self.HEAD.upper(), "branch": "feat/x"}
        for meta, ok in (({}, True), (same, True), ({"repo": "acme/other"}, False), ({"pr_number": 8}, False),
                         ({"change_id": 8}, False), ({"head_sha": "b" * 40}, False)):
            with self.subTest(meta=meta):
                self.assertIs(rc.reports_target(self.facts(meta), self.card(), self.CHANGE), ok)
        for meta, ok in (({}, True), ({"branch": "feat/x", "base_branch": "dev", "change_id": "feat/x"}, True),
                         ({"branch": "feat/y"}, False), ({"base_branch": "main"}, False), ({"pr_number": 7}, False)):
            with self.subTest(local=meta):
                self.assertIs(rc.reports_target(self.facts(meta, target=local), self.card(), self.LOCAL), ok)
        self.assertFalse(rc.reports_target(self.facts({}, outcome="crashed"), self.card(), self.CHANGE))
        self.assertFalse(rc.reports_target(self.facts({}), self.card("- Unit: `u2`"), self.CHANGE))
        self.assertFalse(rc.reports_target(self.facts({}, target=local), self.card(), self.CHANGE))

    def test_review_correction_delivery_a_card_contradicts_a_target_only_by_a_claim_it_makes(self):
        def says(lines: str, target: rc.ReviewTarget, title: str = "x", **said: Any) -> bool:
            card = {"id": "t_1", "title": title, "skills": '["factonio:verify-code"]', "body": f"## Card\n{lines}\n## Unit\n"}
            return rc.contradicts_target(self.facts({}), card, said, target)

        repo, local = "- Repository: `acme/svc` (`/x`)\n", "- Local branch target: `%s` (base=`%s`, head=`%s`)\n- Change: none\n"
        for lines, target, title in (("", self.CHANGE, "x"), ("", self.LOCAL, "x"), (repo, self.CHANGE, "x"),
                                     (repo + "- Pull Request: `Acme/svc#7`\n", self.CHANGE, "x"),
                                     ("", self.CHANGE, "[verify:code] acme/svc#7"),
                                     (repo + local % ("feat/x", "dev", self.HEAD), self.LOCAL, "x")):
            with self.subTest(agrees=lines, title=title):
                self.assertIs(says(lines, target, title), False)
                self.assertIs(says(lines, target, title, head_sha="b" * 40), True)
        for lines, target, title in ((repo.replace("svc", "other"), self.CHANGE, "x"), (repo + repo.replace("svc", "other"), self.CHANGE, "x"),
                                     ("- Pull Request: `acme/svc#8`\n", self.CHANGE, "x"),
                                     ("- Pull Request: `acme/other#7`\n", self.CHANGE, "x"),
                                     ("- Pull Request: `acme/svc#7`\n- Change: `acme/svc#8`\n", self.CHANGE, "x"),
                                     ("- Pull Request: ?\n", self.CHANGE, "x"), ("- Change: none\n", self.LOCAL, "x"),
                                     ("", self.CHANGE, "[verify:code] acme/svc#8"), ("- Pull Request: `acme/svc#7`\n", self.LOCAL, "x"),
                                     (local % ("feat/x", "dev", self.HEAD), self.CHANGE, "x"),
                                     (local % ("feat/y", "dev", self.HEAD), self.LOCAL, "x"),
                                     (local % ("feat/x", "main", self.HEAD), self.LOCAL, "x"),
                                     (local % ("feat/x", "dev", "b" * 40), self.LOCAL, "x")):
            with self.subTest(contradicts=lines, title=title):
                self.assertIs(says(lines, target, title), True)

    def test_review_correction_delivery_reads_a_round_and_its_lanes(self):
        row = {"head_sha": self.HEAD.upper(), "pr_number": 7}
        self.assertEqual(rc.round_target(row), self.CHANGE)
        self.assertEqual(rc.round_target({"head_sha": self.HEAD, "branch": "feat/x", "base_branch": "dev"}), self.LOCAL)
        for bad in ({**row, "branch": "feat/x"}, {"head_sha": self.HEAD}, {"pr_number": 7}):
            self.assertIsNone(rc.round_target(bad))
        pair = {"verify_code_task_id": "t_c", "verify_behavior_task_id": "t_h"}
        self.assertEqual(rc.lane_cards(pair), {"t_c": "code", "t_h": "behavior"})
        self.assertEqual(rc.lane_cards({"panel_lanes": [pair, {"verify_code_task_id": "t_c2"}]}),
                         {"t_c": "code", "t_h": "behavior", "t_c2": "code"})

    def test_review_correction_delivery_a_round_reviewed_exactly_the_newest_delivery(self):
        facts = self.facts({"repo": "acme/svc", "pr_number": 7, "head_sha": self.HEAD})
        build = self.card()
        row = {"card_id": "t_1", "repo_slug": "Acme-Svc", "evidence": {"head_sha": self.HEAD, "pr_number": 7}}
        for builds, change, ok in (([build], {}, True), ([build], {"card_id": None}, True), ([build, build], {}, True),
                                   ([build, build], {"card_id": ""}, False), ([build], {"card_id": "t_0"}, False),
                                   ([build], {"repo_slug": "acme-other"}, False), ([build], {"repo_slug": None}, False),
                                   ([build], {"evidence": {"head_sha": self.HEAD, "pr_number": 8}}, False)):
            with self.subTest(builds=len(builds), change=change):
                self.assertIs(rc.round_reviewed(facts, {**row, **change}, builds, self.CHANGE), ok)

    def test_review_correction_delivery_the_route_keeps_the_reviewed_target_and_refuses_a_contradicting_request(self):
        change, local = rc.ReviewTarget(7, None, None, self.HEAD), rc.ReviewTarget(None, "feat/x", "dev", self.HEAD)
        stacked = "## Card\n- Target base branch: `feat/p`\n- Stack parent Change: `acme/svc#5`\n"
        for target, body, want in ((change, "", ("main", None, None)), (change, stacked, ("feat/p", None, 5)),
                                   (local, "", ("dev", "feat/x", None))):
            route = rc.continuation_route(target, body, rc.RetryRoute(None, None, None), base=want[0])
            self.assertEqual(route, want)
            self.assertEqual(rc.continuation_route(target, body, route, base=want[0]), want)
        for asked, name in ((("dev", None, None), "base_branch"), ((None, "x", None), "seed_branch"),
                            ((None, None, 6), "stack_parent_pr")):
            with self.assertRaisesRegex(ValueError, f"{name} contradicts"):
                rc.continuation_route(change, stacked, rc.RetryRoute(*asked), base="feat/p")
        moved = rc.continuation_route(change, stacked, rc.RetryRoute("main", None, None), base="main")
        self.assertEqual(moved, ("main", None, None))  # the stack parent goes with the branch it was stacked on
        with self.assertRaisesRegex(ValueError, "stack_parent_pr contradicts"):
            rc.continuation_route(change, stacked, rc.RetryRoute(None, None, 5), base="main")

    def test_review_correction_delivery_only_agreeing_records_of_this_delivery_settle_the_base(self):
        def base(*rows: dict[str, Any], stamp: str = "", handoff: Any = None) -> Optional[str]:
            facts = self.facts({"repo": "acme/svc", "pr_number": 7, "head_sha": self.HEAD, "base_branch": handoff})
            build = self.card("- Unit: `u1`", stamp)
            known = [{**r, "id": f"d_{n}"} for n, r in enumerate(rows)]  # the index leaves out only rows that say nothing of this base
            self.assertEqual(list(rc.BaseHistory(known).record_ids([(facts, build, self.CHANGE)])), rc.base_record_ids(facts, build, self.CHANGE, known))
            return rc.recorded_base(facts, build, self.CHANGE, rows)

        def row(decision: str, evidence: dict[str, Any], **kw: Any) -> dict[str, Any]:
            return {"decision": decision, "card_id": "t_1", "workstream": "w", "repo_slug": "Acme-Svc", "result": "published",
                    "evidence": evidence, **kw}

        def landed(child_base: Any, child: int = 7) -> dict[str, Any]:
            children = [{"change_id": 9, "base_branch": "main"}, {"change_id": child, "base_branch": child_base}]
            return {"repo": "acme/svc", "change_id": 5, "child_protection": {"children": children}}

        route = {"unit": "u1", "base_branch": "dev"}
        checked = {"repo": "acme/svc", "pr_number": 7, "head_sha": self.HEAD, "base_branch": "dev"}
        published = {"repo": "acme/svc", "change_id": 7, "head_sha": self.HEAD, "base_branch": "dev"}
        restacked = {"change_id": 7, "old_base_branch": "dev", "target_base": "dev", "retargeted": False}
        reviewed = {"pr_number": 7, "head_sha": self.HEAD, "base_branch": None, "specialists": {"base_branch": "dev"}}
        head = "b" * 40
        bound = {"route": row("spawn_build", route), "check": row("mechanical_verify", checked),
                 "publication": row("publish_change", published, workstream="", card_id=""),
                 "restack": row("restack_change", restacked, workstream="", card_id="", result="continuous"),
                 "rebase": row("rebase_change", {"repo": "acme/svc", "change_id": 7, "old_head_sha": self.HEAD,
                                                 "new_head_sha": "b" * 40, "target_base": "dev"}),
                 "countersign": row("countersign_rejection", published, result="countersigned"),
                 "specialist countersign": row("countersign_specialist", published, result="countersigned"),
                 "review": row("spawn_verify", reviewed, result="spawned"),
                 "merge-only question": row("merge_only_request", {"terms": {"change": {"change_id": 7}, "base_branch": "dev"}}),
                 "specialist rerun": row("rerun_specialist", {"change_id": 7, "round": {"target": {"pr_number": 7}, "base_branch": "dev"}}),
                 "a check of another head": row("mechanical_verify", {**checked, "head_sha": head}, result="fail"),
                 "a superseded check": row("mechanical_verify", checked, is_superseded=True),
                 "a refused publication": row("publish_change", published, result="refused"),
                 "a rebase of another head": row("rebase_change", {"change_id": 7, "old_head_sha": head, "target_base": "dev"}),
                 "landed parent": row("land_change", landed("dev"), workstream="", card_id="", result="merged")}
        self.assertIsNone(base())
        self.assertEqual(base(*bound.values(), stamp="- Target base branch: `dev`", handoff="dev"), "dev")
        other = row("spawn_build", {**route, "base_branch": "main"})
        for name, found in bound.items():
            with self.subTest(name):
                self.assertEqual(base(found), "dev")
                self.assertIsNone(base(found, other))
                self.assertIsNone(base(other, found))
        for name, kw in {"stamp": {"stamp": "- Target base branch: `dev`"}, "handoff": {"handoff": "dev"}}.items():
            with self.subTest(name):
                self.assertEqual(base(**kw), "dev")
                self.assertIsNone(base(other, **kw))
        for name, unbound in {
            "another Card": {**bound["route"], "card_id": "t_2"}, "another Workstream": {**bound["route"], "workstream": "x"},
            "another Unit": row("spawn_build", {**route, "unit": "u2"}), "no Unit": row("spawn_build", {"base_branch": "dev"}),
            "a replayed key": row("spawn_build", {**route, "replayed": True}), "no base": row("spawn_build", {"unit": "u1"}),
            "another Repository": {**bound["route"], "repo_slug": "acme-other"}, "no Repository": {**bound["route"], "repo_slug": None},
            "a check of another Change": row("mechanical_verify", {**checked, "pr_number": 8}),
            "a check elsewhere": row("mechanical_verify", {**checked, "repo": "acme/other"}),
            "a publication of another Change": row("publish_change", {**published, "change_id": 8}),
            "a restack of another Change": row("restack_change", {**restacked, "change_id": 8}),
            "a landing without this child": row("land_change", landed("dev", child=8)),
            "a refused landing": row("land_change", {"repo": "acme/svc", "change_id": 7}, result="refused"),
            "a check that could not read the base": row("mechanical_verify", {**checked, "base_branch": None}, result="fail"),
            "a review of another Change": row("spawn_verify", {**reviewed, "pr_number": 8}),
            "a review elsewhere": row("spawn_verify", reviewed, repo_slug="acme-other"),
            "a review without specialists": row("spawn_verify", {**reviewed, "specialists": None}),
            "a landing elsewhere": row("land_change", {**landed("dev"), "repo": "acme/other"}),
        }.items():
            with self.subTest(name):
                self.assertIsNone(base(unbound))
                self.assertEqual(base(unbound, other), "main")
        url = {"change_id": None, "url": "https://github.com/acme/svc/pull/7", "base_branch": "dev"}
        for name, unsettled in {  # another base counts whatever the flags; the Change may be on one the row does not name
            "a restack from another base": row("restack_change", {**restacked, "old_base_branch": "main"}, result="conflict"),
            "a restack onto another base": row("restack_change", {**restacked, "target_base": "main"}, result="error"),
            "a child not read back": row("land_change", landed(None)),
            "a restack without a base": row("restack_change", {"change_id": 7}, result="refused"),
            "a publication that did not read back as asked": row("publish_change", published, result="error"),
            "a publication that names the Change only by URL": row("publish_change", url, result="error"),
        }.items():
            with self.subTest(name):
                self.assertIsNone(base(bound["route"], unsettled))
        for bad in ("", " ", "dev ", "a b", "-x", "a..b", "a:b", "a\x00", 7, True, ["dev"]):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "target base of the reviewed Change is malformed"):
                base(row("spawn_build", {**route, "base_branch": bad}), bound["check"], other)
        for stamp in ("- Target base branch: dev", "- Target base branch: `dev`\n- Target base branch: `dev`"):
            with self.subTest(stamp=stamp), self.assertRaisesRegex(ValueError, "malformed"):
                base(bound["route"], stamp=stamp)

    def test_review_correction_delivery_names_the_rows_about_the_changes_base_settled_or_not(self):
        def row(rid: str, **evidence: Any) -> dict[str, Any]:
            return {"id": rid, "decision": "restack_change", "repo_slug": "acme-svc", "evidence": evidence}

        rows = [row("d_1", change_id=7, target_base="main"), row("d_2", change_id=8, target_base="main"), row("d_3", change_id=7)]
        self.assertEqual(rc.base_record_ids(self.facts({}), self.card(), self.CHANGE, rows), ["d_1", "d_3"])
        self.assertEqual(rc.base_record_ids(self.facts({}), self.card(), self.LOCAL, [*rows, row("d_4", target_base="x")]), [])

    def test_review_correction_delivery_the_index_reads_a_repository_as_the_rows_do_and_judges_each_change_once(self):
        def row(slug: Any, repo: Any = None, number: Any = 7, decision: str = "spawn_verify", card: str = "t_1") -> dict[str, Any]:
            return {"decision": decision, "card_id": card, "workstream": "w", "repo_slug": slug, "result": "spawned",
                    "evidence": {"repo": repo, "pr_number": number, "base_branch": "main", "unit": "u1"}}

        mine = [row("acme-svc"), row("Acme/Svc", "ACME-SVC"), row("acme/svc", "https://github.com/acme/svc"), row("acme-svc", "acme/svc", 7.0),
                row("acme-svc", None, None, "spawn_build")]
        foreign = [row("acme-svc", "acme/other"), row("acme-svc", "https://gitlab.com/acme/svc"), row("acme-svc", ["acme/svc"]), row("acme-svc", " "),
                   row("other", "acme/svc"), row(None, "acme/svc"), row("acme-svc", "acme/svc", 8), row("acme-svc", "acme/svc", [7]),
                   row("acme-svc", None, 7, "spawn_build", "t_other")]
        rows = [{**r, "id": f"d_{n}"} for n, r in enumerate([*foreign, *mine, *foreign])]
        facts, build = self.facts({}), self.card("- Unit: `u1`")
        want = [f"d_{len(foreign) + n}" for n in range(len(mine))]
        self.assertEqual(rc.base_record_ids(facts, build, self.CHANGE, rows), want)
        history, twin = rc.BaseHistory(rows), {**build, "id": "t_twin"}
        with mock.patch.object(rc, "_row_bases", wraps=rc._row_bases) as judged:
            self.assertEqual(history.record_ids([(facts, build, self.CHANGE)]), tuple(want))
            self.assertEqual(judged.call_count, len(mine))
            self.assertEqual(history.record_ids([(facts, twin, self.CHANGE)]), tuple(want[:-1]))  # another Build's own row stays its own
            self.assertEqual(history.record_ids([(facts, twin, self.CHANGE), (facts, build, self.CHANGE)]), tuple(want))
            self.assertEqual(judged.call_count, len(mine) + 1)  # only the Build's own row again
            self.assertEqual(history.record_ids([(facts, build, self.LOCAL)]), ())

    def test_review_correction_delivery_a_replay_answers_only_for_its_own_selection_and_scope(self):
        body = (f"## Card\n- Repository: `acme/svc` (`/x`)\n- Workstream: `w`\n- Unit: `u1`\n- Target base branch: `dev`\n"
                f"- Stack parent Change: `acme/svc#5`\n- Seed branch: `feat/x`\n{rc.selected_findings_stamp(['t_c#1', 't_s#1'])}")

        def replay(text: Any, *ids: str, repo: str = "acme/svc", unit: Optional[str] = "u1") -> Any:
            return rc.replayed_route(text, ids, repo={"repo": repo}, workstream="w", unit=unit)

        self.assertEqual(replay(body, "t_s#1", "t_c#1"), ("dev", "feat/x", 5))
        plain = "\n".join(line for line in body.splitlines() if "branch" not in line and "Stack" not in line)
        self.assertEqual(replay(plain, "t_s#1", "t_c#1"), (None, None, None))
        self.assertEqual(replay(plain + "\n- Default branch: `old`\n", "t_s#1", "t_c#1"), ("old", None, None))
        self.assertEqual(replay(body + "- Default branch: `old`\n", "t_s#1", "t_c#1"), ("dev", "feat/x", 5))
        for text, ids, kw in ((body, ("t_c#1",), {}), (body, ("t_c#1", "t_s#1"), {"unit": "u2"}), (None, ("t_c#1",), {}),
                              (body, ("t_c#1", "t_s#1"), {"repo": "acme/other"})):
            with self.assertRaisesRegex(ValueError, "use a new key"):
                replay(text, *ids, **kw)
