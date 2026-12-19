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


SIBLING = {**CODE, "location": "b.py:9", "cause": "paths are joined unescaped", "regression": "the join stays inside"}
LINK = {"id": "t_v1#1", "evidence": "b.py:9 calls the same unescaped join the t_v1#1 fix skipped"}


def entry(fid: str, lane: str = "code", kind: str = "code", severity: str = "blocking",
          source: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return {"id": fid, "lane": lane, "kind": kind, "severity": severity,
            "source": {"card_id": fid.split("#")[0], "run_id": "11", "ordinal": 1} if source is None else source}


class TestReviewCorrectionLinks(unittest.TestCase):
    """early_assessment: the ids a new Verify Card may link to, its trusted stamp and the handoff of a link."""

    def test_early_assessment_only_the_lanes_blocking_code_findings_are_linkable(self):
        entries = [entry("t_a#1"), entry("t_a#2", severity="non-blocking"), entry("t_a#3", kind="scenario"),
                   entry("t_b#1", lane="behavior"), entry("d_r#1", lane="code", source={"receipt_id": "d_r"})]
        self.assertEqual([e["id"] for e in rc.linkable_entries(entries, "code")], ["t_a#1"])
        self.assertEqual([e["id"] for e in rc.linkable_entries(entries, "behavior")], ["t_b#1"])

    def test_early_assessment_the_linkable_stamp_binds_each_id_to_its_run_and_round_trips(self):
        unknown = [entry("t_a#2", source={"card_id": "t_a", "run_id": None, "ordinal": 2}),
                   entry("t_a#3", source={"card_id": "t_a", "run_id": "x1", "ordinal": 3})]
        stamp = rc.linkable_stamp([entry("t_a#1"), *unknown])
        self.assertEqual(stamp, f"{rc.LINKABLE_LABEL} `t_a#1`@`11` `t_a#2`@none `t_a#3`@none\n")
        self.assertEqual(rc.parse_linkable(f"## C\n{stamp}\n## U\n"), {"t_a#1": "11", "t_a#2": None, "t_a#3": None})
        self.assertEqual(rc.linkable_stamp([]), f"{rc.LINKABLE_LABEL} none\n")
        self.assertEqual(rc.parse_linkable(f"## C\n{rc.LINKABLE_LABEL} none\n"), {})
        self.assertIsNone(rc.parse_linkable("## C\n- Unit: `u1`\n\n## U\n" + stamp))  # below the header
        for bad in ("`t_a#1`@`11` `t_a#1`@`12`", "`t_a#1`", "x", "`t_a#1`@`11` junk", "junk `t_a#1`@`11`", ""):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rc.parse_linkable(f"## C\n{rc.LINKABLE_LABEL} {bad}\n")
        with self.assertRaises(ValueError):
            rc.parse_linkable(f"## C\n{stamp}{stamp}")
        self.assertIn("`related_prior`", rc.link_rule([entry("t_a#1")]))
        self.assertEqual(rc.link_rule([]), "")

    def test_early_assessment_a_link_must_name_a_stamped_id_with_evidence_on_a_blocking_code_finding(self):
        linkable = {"t_v1#1": "11"}
        ok = {"findings": [{**SIBLING, "related_prior": LINK}, dict(CODE), "plain", {**CODE, "kind": "scenario"}]}
        self.assertEqual(rc.related_prior_failures(ok, linkable), [])
        self.assertEqual(rc.related_prior_failures({"findings": "x"}, linkable), [])
        self.assertEqual(rc.related_prior_failures(None, linkable), [])
        bad = [{**SIBLING, "related_prior": {**LINK, "id": "t_x#1"}},
               {**SIBLING, "severity": "non-blocking", "related_prior": LINK},
               {**SIBLING, "kind": "scenario", "related_prior": LINK},
               {**SIBLING, "related_prior": {**LINK, "evidence": " "}},
               {**SIBLING, "related_prior": {**LINK, "why": "x"}}, {**SIBLING, "related_prior": None},
               {**SIBLING, "related_prior": {"id": 7, "evidence": "e"}}, {**SIBLING, "related_prior": {"id": "t_v1#1"}}]
        self.assertEqual(rc.related_prior_failures({"findings": bad}, linkable), [
            "findings[1].related_prior.id must name an id of the Card's Linkable prior findings stamp",
            "findings[2].related_prior is allowed only on a blocking code finding",
            "findings[3].related_prior is allowed only on a blocking code finding",
            "findings[4].related_prior.evidence must be a non-blank string",
            "findings[5].related_prior must be an object with only id and evidence",
            "findings[6].related_prior must be an object with only id and evidence",
            "findings[7].related_prior.id must name an id of the Card's Linkable prior findings stamp",
            "findings[8].related_prior.evidence must be a non-blank string"])
