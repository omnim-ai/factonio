"""Pure retry evidence cases imported by test_findings_ledger for mutation-core.

Built-in checks hand over one report. Only specialists have competing runs.
"""

from __future__ import annotations

import unittest
from typing import Any

from tests._finding_builds import findings, projected
from tests.test_findings_ledger import BLOCKER, CODE, SHA1, SHA2, SHA3, SPECIALIST, SYMPTOMS, card, panel_lane, run, status
from factonio.verification import findings_ledger as fl, rounds

B = fl.WITHHELD_BARRIER
NAME = "Secret-Login.MD"


def specialist(cid: str, created: int) -> dict[str, Any]:
    return card(cid, "specialist", created, header=SPECIALIST.format(role="required"))


def ran(rid: Any, verdict: str, items: list[Any], ended: int | None = None, **meta: Any) -> dict[str, Any]:
    return dict(run(verdict, items, **meta), id=rid, ended_at=ended)


def reviewer(lane: str, cid: str = "t_b", prior: str = "t_a#1") -> dict[str, Any]:
    return dict(card(cid, lane, 6), prior={prior: BLOCKER})


class TestRetryEvidenceReadBinding(unittest.TestCase):
    def test_retry_evidence_a_rerun_between_the_read_and_the_insert_never_takes_the_old_proof(self):
        for lane, key in (("code", "issue"), ("behavior", "input")):
            for made in (110, 112):
                with self.subTest(lane=lane, made=made):
                    tasks = [card("t_b1", "build", 0), card("t_a", lane, 1), dict(reviewer(lane), created_at=made)]
                    first = {**CODE, **SYMPTOMS, key: "FIRST"}
                    runs = {"t_a": [ran(5, "reject", [first], 105, head_sha=SHA1),
                                    ran(9, "reject", [{**first, key: "DIFFERENT"}], 110, head_sha=SHA1)],
                            "t_b": [ran(11, "pass", [], 113, prior_findings=[status("t_a#1", "fixed")])]}
                    [entry] = findings(tasks, runs, [], unit="u1")["entries"]
                    [report] = entry["status_reports"]
                    self.assertEqual((entry["id"], entry["head_sha"], entry["evidence"][key]), ("t_a#1", SHA1, "FIRST"))
                    self.assertEqual((entry["status"], report["relation"], report["observed"]), ("fixed", "bound", None))
                    tasks[-1]["prior"] = {}
                    [unassigned] = findings(tasks, runs, [], unit="u1")["entries"]
                    self.assertEqual((unassigned["status"], unassigned["status_reports"][0]["relation"]), ("open", "unknown"))

    def test_retry_evidence_a_repair_is_bound_to_the_run_its_issued_card_carried(self):
        tasks = [card("t_b1", "build", 0), card("t_a", "code", 1)]
        runs = {"t_a": [ran(5, "reject", [CODE], 103, head_sha=SHA1), ran(9, "reject", [], 105, head_sha=SHA2)]}
        reports = fl.review_reports(projected(tasks, runs), runs, unit="u1")
        [now] = [r for r in reports if r["card_id"] == "t_a"]
        event = now["run_id"]
        self.assertTrue(event.startswith("e_"))
        told = fl.render_finding_evidence(findings(tasks, runs, [], unit="u1"))
        for created in (105, 106):
            for rid, head, expected in ((event, SHA1, True), ("5", SHA1, False), (event, SHA2, False), (None, SHA1, False)):
                for evidence in (told, told.replace(event, "9"), ""):
                    with self.subTest(created=created, recorded=rid, head=head, evidence=evidence[:30]):
                        build = card("t_b2", "build", created)
                        build.update(body=build["body"] + evidence, admission={"sources": {"t_a#1": [rid, head]} if rid else {}})
                        self.assertIs(fl.repair_saw(build, now, "t_a#1"), expected)


class TestRetryEvidencePanelVotes(unittest.TestCase):
    def test_retry_evidence_a_panel_keeps_dissent_and_consensus(self):
        for assigned, independent, marks, expected in (
                (True, False, ("open", "fixed"), "open"), (True, False, ("fixed", "fixed"), "fixed"),
                (True, False, (None, "fixed"), "open"), (True, True, ("open", None), "open"),
                (False, True, ("open", "open"), "fixed"), (False, False, ("fixed", "fixed"), "open")):
            with self.subTest(assigned=assigned, independent=independent, marks=marks):
                tasks = [card("t_b1", "build", 0), card("t_a", "code", 1)]
                runs = {"t_a": [run("reject", [CODE])]}
                if independent:
                    tasks.append(reviewer("code"))
                    runs["t_b"] = [run("pass", [], prior_findings=[status("t_a#1", "fixed")])]
                for n, mark in enumerate(marks, 1):
                    cid = f"t_p{n}"
                    tasks.append(dict(panel_lane(cid, 7 + n, f"v{n}"), prior={"t_a#1": BLOCKER} if assigned else {}))
                    reports = [status("t_a#1", mark)] if mark else []
                    runs[cid] = [run("reject" if mark == "open" else "pass", [], prior_findings=reports)]
                [entry] = findings(tasks, runs, [], unit="u1")["entries"]
                self.assertEqual(entry["status"], expected)

    def test_retry_evidence_a_shared_panel_keeps_every_verdict_while_it_governs_any_lane(self):
        tasks = [card("t_b1", "build", 0), card("t_c1", "code", 1), card("t_b2", "build", 2),
                 panel_lane("t_c2", 3, "openai", "vp_a"), panel_lane("t_other", 4, "anthropic", "vp_a"),
                 card("t_h2", "behavior", 5, header="- Verification panel: `vp_a` (rigor=`high`, vendor=`v`, model=`m`)\n")]
        runs = {"t_c1": [run("reject", [CODE])], "t_h2": [run("inconclusive")], "t_other": [run("pass")],
                "t_c2": [run("reject", [CODE])], "t_c3": [run("pass")], "t_h3": [run("pass")]}
        self.assertEqual(fl.newest_round_verdicts(projected(tasks, runs), runs, unit="u1"), ["reject", "pass", "inconclusive"])
        tasks.extend([card("t_c3", "code", 6), card("t_h3", "behavior", 7)])
        checks = projected(tasks, runs)
        self.assertEqual(fl.newest_round_verdicts(checks, runs, unit="u1"), ["pass", "pass"])
        self.assertEqual(fl.newest_round_verdicts(projected(tasks[1:2], runs), runs, unit="u1"), [])
        reports = {r["card_id"]: r for r in fl.review_reports(checks, runs, unit="u1")}
        self.assertEqual([(reports[c]["verdict"], reports[c]["panel_id"]) for c in ("t_c1", "t_c2")],
                         [("reject", None), ("reject", "vp_a")])
        self.assertEqual(reports["t_c2"]["metadata"]["findings"], [CODE])


class TestRetryEvidenceUnorderableRuns(unittest.TestCase):
    def test_retry_evidence_run_seen_refuses_a_unique_run_beside_an_unorderable_id(self):
        sel, reader_run = {"id": 9, "ended_at": 110}, {"id": 7}
        for other in ({}, {"id": None}, {"id": "6"}, {"id": True}, {"id": 6.5}, {"id": float("nan")}):
            with self.subTest(other=other):
                self.assertEqual(rounds.run_seen(sel, [{"id": 5}, other], reader_run, lambda r: r[-1]), ("earlier", None))
        self.assertEqual(rounds.run_seen(sel, [{"id": 5}, {"id": 8}], reader_run, lambda r: r[-1]), ("earlier", {"id": 5}))
        self.assertEqual(rounds.run_seen(sel, [{"id": 5}, {"id": 6}], reader_run, lambda r: r[-1]), ("earlier", None))

    def test_retry_evidence_an_unorderable_competing_run_keeps_known_facts_and_marks_the_observation(self):
        def report(other: Any) -> dict[str, Any]:
            tasks = [card("t_b1", "build", 0), specialist("t_a", 1), specialist("t_b", 6)]
            runs = {"t_a": [ran(5, "reject", [{**CODE, "issue": "FIRST"}], head_sha=SHA1),
                            ran(other, "reject", [{**CODE, "issue": "OTHER"}], head_sha=SHA2),
                            ran(9, "reject", [{**CODE, "issue": "CURRENT"}], 120, head_sha=SHA3)],
                    "t_b": [ran(7, "pass", [], prior_findings=[{"id": "t_a#1", "status": "fixed", "evidence": "P"}])]}
            return findings(tasks, runs, [], unit="u1")["entries"][0]["status_reports"][0]

        for other in (None, "x"):
            with self.subTest(other=other):
                item = report(other)
                self.assertEqual((item["relation"], item["run_id"], item["status"], item["evidence"]), ("earlier", "7", "fixed", "P"))
                self.assertEqual(item["observed"], {"run_id": None, "head_sha": fl.UNSEEN_HEAD, "fields": {},
                                                    "classification": {"kind": fl.UNSEEN_HEAD, "severity": fl.UNSEEN_HEAD}})
        control = report(8)["observed"]
        self.assertEqual((control["run_id"], control["head_sha"], control["fields"]["issue"]), ("5", SHA1, "FIRST"))


class TestRetryEvidenceEarlierSlot(unittest.TestCase):
    def test_retry_evidence_a_null_earlier_finding_is_not_an_absent_one(self):
        null = "unavailable: that run recorded finding 1 as null, no finding object"
        absent = "unavailable: that run recorded no finding 1"
        for earlier, reason in (([None], null), ([], absent), ([None, CODE], null)):
            with self.subTest(earlier=earlier):
                tasks = [card("t_b1", "build", 0), specialist("t_a", 1), specialist("t_b", 6)]
                runs = {"t_a": [ran(5, "reject", earlier, 105, head_sha=SHA1), ran(9, "reject", [CODE], 110, head_sha=SHA1)],
                        "t_b": [ran(11, "pass", [], 107, prior_findings=[status("t_a#1", "fixed")])]}
                led = findings(tasks, runs, [], unit="u1")
                seen = led["entries"][0]["status_reports"][0]["observed"]
                self.assertEqual(seen, {"run_id": "5", "head_sha": SHA1, "fields": {"finding": reason},
                                        "classification": {"kind": reason, "severity": reason}})
                self.assertEqual(([e["id"] for e in led["entries"]], led["history"]), (["t_a#1"], []))
                self.assertEqual([len(g) for g in fl.ledger_groups(led).values()], [1, 0, 0, 0])
                self.assertIn(f"  - observed \"finding\": \"{reason}\"\n", fl.render_finding_evidence(led))


class TestRetryEvidenceSeverityProjection(unittest.TestCase):
    def test_retry_evidence_an_invalid_severity_is_unavailable_now_and_in_history(self):
        bad = {**CODE, "severity": "INTERNAL-TRIAGE-LABEL"}
        for lane, item in (("code", bad), ("specialist", {"issue": "x", "severity": "INTERNAL-TRIAGE-LABEL"})):
            with self.subTest(lane=lane):
                tasks = [card("t_b1", "build", 0), specialist("t_a", 1) if lane == "specialist" else card("t_a", lane, 1),
                         specialist("t_b", 6) if lane == "specialist" else reviewer(lane)]
                current = [item, {**CODE, "severity": "non-blocking"}]
                runs = {"t_a": [ran(5, "reject", [item] if lane == "specialist" else current, 105, head_sha=SHA1),
                                ran(9, "reject", current, 110, head_sha=SHA1)],
                        "t_b": [ran(11, "pass", [], 107, prior_findings=[status("t_a#1", "open")])]}
                led = findings(tasks, runs, [], unit="u1")
                now, kept = led["entries"]
                seen = now["status_reports"][0]["observed"]
                self.assertEqual((now["evidence"]["severity"], now["details"]["severity"], now["severity"]),
                                 (fl.CLASS_INVALID, fl.CLASS_INVALID, "blocking"))
                if lane == "specialist":
                    self.assertEqual((seen["fields"]["severity"], seen["classification"]["severity"]), (fl.CLASS_INVALID, fl.CLASS_INVALID))
                else:
                    self.assertIsNone(seen)
                self.assertEqual(kept["evidence"]["severity"], "non-blocking")
                self.assertNotIn("INTERNAL-TRIAGE-LABEL", fl.render_findings_ledger(led, retry_number=1, max_retries=3))
                self.assertEqual([e["id"] for e in fl.ledger_groups(led)[fl.GROUP_OPEN_CODE]],
                                 ["t_a#1"] + (["t_a#2"] if lane == "specialist" else []))


def restricted_board(leak: str = "see secret-login.md here", safe: str = "KEPT-S"
                     ) -> tuple[list[dict[str, Any]], dict[str, Any], list[Any]]:
    code = {**CODE, "rule": f"{leak} rule", "issue": leak, "location": "a.py:9",
            "repro_detail": {"mode": "checkout", "inputs": "KEPT-IN", "observed": leak}}
    tasks = [card("t_b1", "build", 0), card("t_a", "code", 1), card("t_h", "behavior", 2), specialist("t_s", 3),
             reviewer("code", "t_c"), reviewer("behavior", "t_h2", "t_h#1")]
    runs = {"t_a": [ran(5, "reject", [code], 105, head_sha=SHA1), ran(9, "reject", [CODE], 110, head_sha=SHA1)],
            "t_h": [ran(6, "reject", [{"rule": "r", "kind": "code", "input": "POST /x", "observed": leak,
                                       "expected": "200"}], 106, head_sha=SHA1)],
            "t_s": [ran(7, "reject", [{"issue": safe, "message": leak}, leak])],
            "t_c": [ran(11, "reject", [], 107, prior_findings=[{"id": "t_a#1", "status": "open", "evidence": leak}])],
            "t_h2": [ran(12, "pass", [], 108, prior_findings=[{"id": "t_h#1", "status": "fixed",
                                                               "evidence": "STATUS-SENTINEL"}])]}
    rows = [{"id": "d_1", "decision": "mechanical_verify", "card_id": "",
             "evidence": {"status": "fail", "public_errors": [leak, {"message": leak, "location": "KEPT-M"}],
                          "unit": "u1", "head_sha": SHA1}}]
    return tasks, runs, rows


class TestRetryEvidenceRestrictedNames(unittest.TestCase):
    def test_retry_evidence_restricted_names_are_withheld_in_every_lane_and_projection(self):
        self._assert_withheld(findings(*restricted_board(), unit="u1", restricted_names=[NAME]))

    def test_retry_evidence_every_folded_spelling_of_either_side_is_withheld_and_safe_text_kept_verbatim(self):
        safe = "KEPT-S café ＦＵＬＬ\u200b \x1b[1mbold\x1b[0m secret-logout.md"
        for name, leak in (("Secret-Lo\u200bgin.MD", "see SECRET-LOGIN.md here"),
                           ("ＳＥＣＲＥＴ-Login.md", "see secret-login.md here"),
                           ("\x1b[4mSecret-Login\x1b[0m.md", "see secret-login.md here"),
                           (NAME, "see secret-lo\u200bgin.md here"), (NAME, "see ＳＥＣＲＥＴ－ＬＯＧＩＮ．ｍｄ here"),
                           (NAME, "see \x1b[1msecret-login\x1b[0m.md here"),
                           (NAME, "x" * 900 + "\nlate Secret-Lo\u2060gin.md tail")):
            with self.subTest(name=name, leak=leak[-30:]):
                led = findings(*restricted_board(leak, safe), unit="u1", restricted_names=[name])
                self._assert_withheld(led, safe)
                self.assertNotIn(leak[-20:], fl.render_findings_ledger(led, retry_number=1, max_retries=3))

    def _assert_withheld(self, led: dict[str, Any], safe: str = "KEPT-S") -> None:
        e = {x["id"]: x for x in led["entries"]}
        code = e["t_a#1"]["evidence"]
        self.assertEqual((e["t_a#1"]["rule"], code["location"]), (B, "a.py:9"))
        seen = e["t_a#1"]["status_reports"][0]
        self.assertEqual((seen["evidence"], code["issue"], code["repro_detail.observed"], code["repro_detail.inputs"]),
                         (B, B, B, "KEPT-IN"))
        self.assertEqual((e["t_h#1"]["evidence"]["observed"], e["t_h#1"]["status_reports"][0]["evidence"]),
                         (B, fl.WITHHELD_BEHAVIOR_STATUS))
        self.assertEqual((e["t_s#1"]["evidence"]["message"], e["t_s#1"]["evidence"]["issue"], e["t_s#2"]["evidence"]
                          ["finding"]), (B, safe, B))
        self.assertEqual((e["d_1#1"]["evidence"]["finding"], e["d_1#2"]["evidence"]["message"],
                          e["d_1#2"]["evidence"]["location"]), (B, B, "KEPT-M"))
        text = fl.render_findings_ledger(led, retry_number=1, max_retries=3)
        self.assertNotIn("secret-login", text.casefold())
        self.assertNotIn("STATUS-SENTINEL", text)

    def test_retry_evidence_an_unreadable_listing_withholds_all_text_but_keeps_validated_values(self):
        led = findings(*restricted_board(), unit="u1", restricted_names=None)
        generated = (B, fl.RULE_NOT_STATED, fl.REPRO_NOT_RECORDED)
        for x in led["entries"]:
            with self.subTest(fid=x["id"]):
                self.assertEqual([k for k, v in x["evidence"].items() if k not in ("severity", "withheld")
                                  and v not in generated], [])
                self.assertTrue(all(r["evidence"] in (B, fl.WITHHELD_BEHAVIOR_STATUS) for r in x["status_reports"]))
        self.assertEqual({x["id"]: x["evidence"].get("severity") for x in led["entries"]},
                         {"t_a#1": "blocking", "t_h#1": None, "t_s#1": None, "t_s#2": None, "d_1#1": None,
                          "d_1#2": None})
