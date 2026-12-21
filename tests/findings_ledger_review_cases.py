"""retry_evidence pure-core cases for the findings ledger: which run a reader read (its read-time source stamp versus
the timestamps), panel votes on another run, unorderable legacy run ids, a ``null`` versus an absent earlier finding,
severity projection and the restricted-name barrier in every lane.

Not a ``test_*`` module: `tests.test_findings_ledger` imports these classes, so they run once, with the suite the
`mutation-core` manifest runs for `findings_ledger.py` and `rounds.py`.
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
from factonio.verification import rounds  # noqa: E402
from tests._ledger_fixtures import (  # noqa: E402
    FIXED, SPECIALIST as SPECIALIST_STAMP, card as board_card, reviewed, reviewer,
)

SHA1, SHA2, SHA3 = "1" * 40, "2" * 40, "3" * 40
SKILLS = {"build": "factonio:build", "code": "factonio:verify-code", "behavior": "factonio:verify-behavior",
          "specialist": "factonio:verify-specialist"}
SPECIALIST = "- Specialist reviewer: `sec` (role=`required`, policy=`none`, brief=`" + "a" * 64 + "`)\n"
CODE = {"rule": "r", "kind": "code", "severity": "blocking", "location": "a.py:1", "issue": "bad",
        "repro": "pytest -k bad -> fails", "attribution": "introduced by the PR", "fix": "check the bound"}
SYMPTOMS = {"input": "POST /x", "observed": "500", "expected": "200"}
KEY = {"code": "issue", "behavior": "input", "specialist": "issue"}
W, B = fl.WITHHELD_SENSITIVE, fl.WITHHELD_BARRIER


def card(cid: str, kind: str, created: float, header: str = "") -> dict[str, Any]:
    return {"id": cid, "title": f"[{kind}] {cid}", "status": "done", "created_at": created,
            "skills": json.dumps([SKILLS[kind]]), "body": f"## Factonio Card\n- Unit: `u1`\n{header}\n## Unit\nwork\n"}


def ran(rid: Any, verdict: str, findings: Optional[list[Any]] = None, ended: Any = None, **meta: Any) -> dict[str, Any]:
    data = {"verdict": verdict, **({"findings": findings} if findings is not None else {}), **meta}
    return {"id": rid, "metadata": json.dumps(data), "outcome": "completed",
            **({"ended_at": ended} if ended is not None else {})}


def finding(lane: str, label: str) -> dict[str, Any]:
    return {**CODE, **SYMPTOMS, "issue": label, "input": label}


def reader(cid: str, lane: str, created: float, sources: Optional[str], *, listed: str = "`t_a#1`=code/blocking",
           panel: str = "") -> dict[str, Any]:
    """A later same-lane Card listing ``listed`` and stamped at its read with ``sources`` (``None``: an older Card)."""
    head = f"- Verification panel: `{panel}` (rigor=`high`, vendor=`v{cid[-1]}`, model=`m`)\n" if panel else ""
    head += f"- Prior findings: {listed}\n" + ("" if sources is None else f"{rounds.PRIOR_SOURCES_LABEL} {sources}\n")
    return card(cid, lane, created, head)


def src(run_id: str, head: str = SHA1) -> str:
    return f"`t_a#1`=`{run_id}`@`{head}`"


def gap_board(lane: str, sources: Optional[str], *, made: float = 112, rerun: bool = True
              ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``t_a`` run 5 (head 1…, ended 105) records FIRST; with ``rerun``, run 9 (head 1…, ended 110) records DIFFERENT
    at the same ordinal; ``t_b`` (created ``made``, run 11) reports ``t_a#1`` fixed with proof for FIRST."""
    tasks = [card("t_b1", "build", 100), card("t_a", lane, 101), reader("t_b", lane, made, sources)]
    runs = {"t_a": [ran(5, "reject", [finding(lane, "FIRST")], 105, head_sha=SHA1)]
            + ([ran(9, "reject", [finding(lane, "DIFFERENT")], 110, head_sha=SHA1)] if rerun else []),
            "t_b": [ran(11, "pass", [], 113, prior_findings=[{"id": "t_a#1", "status": "fixed",
                                                             "evidence": "PROOF-FIRST"}])]}
    return tasks, runs


def entry(tasks: list[dict[str, Any]], runs: dict[str, Any], fid: str = "t_a#1", **kw: Any) -> dict[str, Any]:
    return next(e for e in fl.build_findings_ledger(tasks, runs, [], unit="u1", **kw)["entries"] if e["id"] == fid)


class TestRetryEvidenceReadBinding(unittest.TestCase):
    """A reader's status report binds to the run and head its header stamped when it read the prior finding."""

    def test_retry_evidence_a_rerun_between_the_read_and_the_insert_never_takes_the_old_proof(self):
        for lane in ("code", "behavior"):
            with self.subTest(lane=lane):
                e = entry(*gap_board(lane, src("5")))  # read run 5; inserted at 112, after run 9 ended at 110
                report = e["status_reports"][0]
                self.assertEqual((e["evidence"][KEY[lane]], e["status"], report["relation"]), ("DIFFERENT", "open",
                                                                                              "earlier"))
                seen = report["observed"]
                self.assertEqual((seen["run_id"], seen["head_sha"], seen["fields"][KEY[lane]]), ("5", SHA1, "FIRST"))
                legacy = entry(*gap_board(lane, None))  # an older Card: the timestamps cannot see the gap
                self.assertEqual((legacy["status"], legacy["status_reports"][0]["relation"]), ("fixed", "bound"))

    def test_retry_evidence_a_genuinely_fresh_read_binds_even_at_equal_stamps(self):
        for lane in ("code", "behavior"):
            for made in (110, 112):  # 110: created in the second the rerun ended
                with self.subTest(lane=lane, made=made):
                    fresh = entry(*gap_board(lane, src("9"), made=made))
                    self.assertEqual((fresh["status"], fresh["status_reports"][0]["relation"]), ("fixed", "bound"))
                    stale = entry(*gap_board(lane, src("5"), made=made))
                    self.assertEqual((stale["status"], stale["status_reports"][0]["relation"]), ("open", "earlier"))
        tied = entry(*gap_board("code", None, made=110))
        self.assertEqual((tied["status"], tied["status_reports"][0]["relation"]), ("open", "unknown"))
        single = entry(*gap_board("code", src("5"), rerun=False))
        self.assertEqual((single["status"], single["status_reports"][0]["relation"]), ("fixed", "bound"))

    def test_retry_evidence_a_stamp_that_names_no_exact_run_and_head_decides_nothing(self):
        dup = f"{src('9')}\n{rounds.PRIOR_SOURCES_LABEL} {src('9')}"
        for name, stamp in (("head", src("9", SHA2)), ("foreign run", src("7")), ("no run", "`t_a#1`=none@none"),
                            ("other id", "`t_a#2`=`9`@`" + SHA1 + "`"), ("none", "none"), ("repeated line", dup),
                            ("malformed", "`t_a#1`=9@" + SHA1)):
            with self.subTest(stamp=name):
                e = entry(*gap_board("code", stamp))
                report = e["status_reports"][0]
                self.assertEqual((e["status"], report["relation"], report["observed"]["run_id"]), ("open", "unknown",
                                                                                                    None))
                self.assertEqual((report["status"], report["evidence"]), ("fixed", "PROOF-FIRST"))  # facts kept

    def test_retry_evidence_the_source_stamp_round_trips_and_fails_closed(self):
        line = rounds.prior_sources_stamp({"t_a#1": ("5", SHA1), "t_b#2": (None, None), "t_c#3": ("x", "ABC")})
        self.assertEqual(line, f"{rounds.PRIOR_SOURCES_LABEL} `t_a#1`=`5`@`{SHA1}` `t_b#2`=none@none "
                               "`t_c#3`=none@none\n")
        self.assertEqual(fl.parse_prior_sources_stamp(f"## C\n{line}\n## Unit\nx"),
                         {"t_a#1": ("5", SHA1), "t_b#2": (None, None), "t_c#3": (None, None)})
        self.assertEqual(rounds.parse_prior_sources(rounds.prior_sources_stamp({})), {})
        self.assertIsNone(fl.parse_prior_sources_stamp("## C\n- Unit: `u1`\n## Unit\n" + line))  # free text forges none
        label = rounds.PRIOR_SOURCES_LABEL
        for bad in (f"{label}", f"{label} `t_a#1`=`5`@none `t_a#1`=`6`@none", f"{label} `t_a#1`=`5`@none extra",
                    f"{label} none\n{label} none", f"{label} `t_a#1`=`5`@`{'A' * 40}`", f"{label} none none"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rounds.parse_prior_sources(bad)

    def test_retry_evidence_stamped_run_seen_matches_run_and_head_exactly(self):
        sel, old = {"id": 9, "h": SHA1}, {"id": 5, "h": SHA2}
        head = lambda r: r.get("h")  # noqa: E731  (the ledger passes the run's own head rule)
        cases = [(("9", SHA1), ("bound", None)), (("5", SHA2), ("earlier", old)), (("5", SHA1), ("unknown", None)),
                 (("9", None), ("unknown", None)), (("7", SHA1), ("unknown", None)), ((None, SHA1), ("unknown", None)),
                 (None, ("unknown", None))]
        for stamped, expected in cases:
            with self.subTest(stamped=stamped):
                self.assertEqual(rounds.stamped_run_seen(sel, [old], stamped, head), expected)
        self.assertEqual(rounds.stamped_run_seen({"id": 9}, [], ("9", None), head), ("bound", None))


def panel_board(members: list[tuple[str, float, Optional[str], Optional[str]]], *, independent: bool = True
                ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """``t_a`` run 5 records FIRST (ended 105), rerun 9 records CURRENT (ended 110); ``t_i`` (created 115, read run 9)
    reports ``t_a#1`` fixed; panel ``vp_x`` members ``(id, created, sources stamp or None, status or None)``."""
    tasks = [card("t_b1", "build", 100), card("t_a", "code", 101)]
    runs: dict[str, Any] = {"t_a": [ran(5, "reject", [finding("code", "FIRST")], 105, head_sha=SHA1),
                                    ran(9, "reject", [finding("code", "CURRENT")], 110, head_sha=SHA1)]}
    if independent:
        tasks.append(reader("t_i", "code", 115, src("9")))
        runs["t_i"] = [ran(20, "pass", [], 116, prior_findings=[{"id": "t_a#1", "status": "fixed", "evidence": "I"}])]
    for n, (cid, made, sources, mark) in enumerate(members):
        tasks.append(reader(cid, "code", made, sources, panel="vp_x", listed="`t_a#1`=code/blocking" if mark else
                            "none"))
        reports = [{"id": "t_a#1", "status": mark, "evidence": f"P-{cid}"}] if mark else []
        runs[cid] = [ran(30 + n, "reject" if mark == "open" else "pass", [], made + 1, prior_findings=reports)]
    return tasks, runs


class TestRetryEvidencePanelVotes(unittest.TestCase):
    """A panel member that saw another run casts no vote, and never lets its panel reach ``fixed`` without it."""

    def test_retry_evidence_a_legacy_panel_member_on_an_earlier_run_cannot_reopen_an_independent_fix(self):
        stale_open, silent = ("t_p1", 108, None, "open"), ("t_p2", 120, None, None)  # p1 created before run 9 ended
        self.assertEqual(entry(*panel_board([stale_open, silent]))["status"], "fixed")
        self.assertEqual(entry(*panel_board([("t_p1", 118, None, "open"), silent]))["status"], "open")  # bound dissent
        lone_fix = [stale_open, ("t_p2", 120, None, "fixed")]
        self.assertEqual(entry(*panel_board(lone_fix))["status"], "fixed")  # skipped: the independent fix decides
        self.assertEqual(entry(*panel_board(lone_fix, independent=False))["status"], "open")  # never fixed alone
        both = [("t_p1", 118, None, "fixed"), ("t_p2", 120, None, "fixed")]
        self.assertEqual(entry(*panel_board(both, independent=False))["status"], "fixed")

    def test_retry_evidence_an_ordinary_shared_stamp_panel_keeps_dissent_and_consensus(self):
        def status(marks: tuple[str, str], read: str, independent: bool = False) -> str:
            members = [(f"t_p{n}", 120 + n, src(read), mark) for n, mark in enumerate(marks, start=1)]
            return entry(*panel_board(members, independent=independent))["status"]

        self.assertEqual(status(("open", "fixed"), "9"), "open")
        self.assertEqual(status(("fixed", "fixed"), "9"), "fixed")
        self.assertEqual(status(("open", "open"), "5", independent=True), "fixed")  # a stale shared read: no vote
        self.assertEqual(status(("fixed", "fixed"), "5"), "open")


class TestRetryEvidenceUnorderableRuns(unittest.TestCase):
    """Without timestamps, a competing run whose id cannot be ordered leaves the observed run unknown."""

    def test_retry_evidence_run_seen_refuses_a_unique_run_beside_an_unorderable_id(self):
        sel, reader_run = {"id": 9, "ended_at": 110}, {"id": 7}
        for other in ({}, {"id": None}, {"id": "6"}, {"id": True}, {"id": 6.5}, {"id": float("nan")}):
            with self.subTest(other=other):
                self.assertEqual(rounds.run_seen(sel, [{"id": 5}, other], reader_run, lambda r: r[-1]),
                                 ("earlier", None))
        self.assertEqual(rounds.run_seen(sel, [{"id": 5}, {"id": 8}], reader_run, lambda r: r[-1]), ("earlier", {"id": 5}))
        self.assertEqual(rounds.run_seen(sel, [{"id": 5}, {"id": 6}], reader_run, lambda r: r[-1]), ("earlier", None))

    def test_retry_evidence_an_unorderable_competing_run_keeps_known_facts_and_marks_the_observation(self):
        def board(other: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            tasks = [card("t_b1", "build", 100), card("t_a", "code", 101), reader("t_b", "code", 106, None)]
            runs = {"t_a": [ran(5, "reject", [finding("code", "FIRST")], head_sha=SHA1),
                            ran(other, "reject", [finding("code", "OTHER")], head_sha=SHA2),
                            ran(9, "reject", [finding("code", "CURRENT")], 120, head_sha=SHA3)],
                    "t_b": [ran(7, "pass", [], prior_findings=[{"id": "t_a#1", "status": "fixed", "evidence": "P"}])]}
            return tasks, runs

        for other in (None, "x"):
            with self.subTest(other=other):
                report = entry(*board(other))["status_reports"][0]
                self.assertEqual((report["relation"], report["run_id"], report["status"], report["evidence"]),
                                 ("earlier", "7", "fixed", "P"))
                self.assertEqual(report["observed"], {"run_id": None, "head_sha": fl.UNSEEN_HEAD, "fields": {},
                                                      "classification": {"kind": fl.UNSEEN_HEAD,
                                                                         "severity": fl.UNSEEN_HEAD}})
        control = entry(*board(8))["status_reports"][0]["observed"]  # 8 started after the reader's run 7
        self.assertEqual((control["run_id"], control["head_sha"], control["fields"]["issue"]), ("5", SHA1, "FIRST"))


class TestRetryEvidenceEarlierSlot(unittest.TestCase):
    """An earlier run's ordinal: absent, occupied by ``null``, or a finding, each said apart, never an obligation."""

    def test_retry_evidence_a_null_earlier_finding_is_not_an_absent_one(self):
        def ledger(earlier: list[Any]) -> dict[str, Any]:
            tasks = [card("t_b1", "build", 100), card("t_a", "code", 101), reader("t_b", "code", 106, src("5"))]
            runs = {"t_a": [ran(5, "reject", earlier, 105, head_sha=SHA1),
                            ran(9, "reject", [finding("code", "CURRENT")], 110, head_sha=SHA1)],
                    "t_b": [ran(11, "pass", [], 107, prior_findings=[{"id": "t_a#1", "status": "fixed",
                                                                     "evidence": "P"}])]}
            return fl.build_findings_ledger(tasks, runs, [], unit="u1")

        null = "unavailable: that run recorded finding 1 as null, no finding object"
        absent = "unavailable: that run recorded no finding 1"
        for earlier, reason in (([None], null), ([], absent), ([None, finding("code", "TWO")], null)):
            with self.subTest(earlier=earlier):
                led = ledger(earlier)
                seen = led["entries"][0]["status_reports"][0]["observed"]
                self.assertEqual(seen, {"run_id": "5", "head_sha": SHA1, "fields": {"finding": reason},
                                        "classification": {"kind": reason, "severity": reason}})
                self.assertEqual(([e["id"] for e in led["entries"]], led["history"]), (["t_a#1"], []))
                self.assertEqual([len(g) for g in fl.ledger_groups(led).values()], [1, 0, 0, 0])
                self.assertIn(f"  - observed \"finding\": \"{reason}\"\n", fl.render_finding_evidence(led))


class TestRetryEvidenceSeverityProjection(unittest.TestCase):
    """``severity`` is projected once, from the validated enum: an invalid value is never shown, nor advisory."""

    def test_retry_evidence_an_invalid_severity_is_unavailable_now_and_in_history(self):
        bad = {**CODE, "severity": "INTERNAL-TRIAGE-LABEL"}
        for lane, item in (("code", bad), ("specialist", {"issue": "x", "severity": "INTERNAL-TRIAGE-LABEL"})):
            with self.subTest(lane=lane):
                extra = SPECIALIST if lane == "specialist" else ""
                tasks = [card("t_b1", "build", 100), card("t_a", lane, 101, extra),
                         card("t_b", lane, 106, extra + "- Prior findings: `t_a#1`=code/blocking\n"
                              + f"{rounds.PRIOR_SOURCES_LABEL} {src('5')}\n")]
                runs = {"t_a": [ran(5, "reject", [item], 105, head_sha=SHA1),
                                ran(9, "reject", [item, {**CODE, "severity": "non-blocking"}], 110, head_sha=SHA1)],
                        "t_b": [ran(11, "pass", [], 107, prior_findings=[{"id": "t_a#1", "status": "open",
                                                                         "evidence": "P"}])]}
                led = fl.build_findings_ledger(tasks, runs, [], unit="u1")
                now, kept = led["entries"]
                seen = now["status_reports"][0]["observed"]
                self.assertEqual((now["evidence"]["severity"], now["details"]["severity"], now["severity"],
                                  seen["fields"]["severity"], seen["classification"]["severity"]),
                                 (fl.CLASS_INVALID, fl.CLASS_INVALID, "blocking", fl.CLASS_INVALID, fl.CLASS_INVALID))
                self.assertEqual(kept["evidence"]["severity"], "non-blocking")
                self.assertNotIn("INTERNAL-TRIAGE-LABEL", fl.render_findings_ledger(led, retry_number=1, max_retries=3))
                self.assertEqual([e["id"] for e in fl.ledger_groups(led)[fl.GROUP_OPEN_CODE]],
                                 ["t_a#1"] + (["t_a#2"] if lane == "specialist" else []))  # never advisory


NAME = "Secret-Login.MD"


def restricted_board(leak: str = "see secret-login.md here", safe: str = "KEPT-S"
                     ) -> tuple[list[dict[str, Any]], dict[str, Any], list[Any]]:
    """Every lane mentions the restricted basename in one field (any case) beside an unrelated ``safe`` field."""
    code = {**CODE, "issue": leak, "location": "a.py:9", "repro_detail": {"mode": "checkout", "inputs": "KEPT-IN",
                                                                          "observed": leak}}
    tasks = [card("t_b1", "build", 100), card("t_a", "code", 101), card("t_h", "behavior", 102),
             card("t_s", "specialist", 103, SPECIALIST),
             reader("t_c", "code", 106, f"`t_a#1`=`5`@`{SHA1}`"),
             card("t_h2", "behavior", 107, "- Prior findings: `t_h#1`=code/blocking\n"
                  f"{rounds.PRIOR_SOURCES_LABEL} `t_h#1`=`6`@`{SHA1}`\n")]
    runs = {"t_a": [ran(5, "reject", [code], 105, head_sha=SHA1),
                    ran(9, "reject", [{**CODE, "rule": f"{leak} rule"}], 110, head_sha=SHA1)],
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
    """The casefolded restricted-name rule withholds correction-bound text of every lane; unrelated fields stay."""

    def test_retry_evidence_restricted_names_are_withheld_in_every_lane_and_projection(self):
        self._assert_withheld(fl.build_findings_ledger(*restricted_board(), unit="u1", restricted_names=[NAME]))

    def test_retry_evidence_every_folded_spelling_of_either_side_is_withheld_and_safe_text_kept_verbatim(self):
        safe = "KEPT-S café ＦＵＬＬ\u200b \x1b[1mbold\x1b[0m secret-logout.md"
        for name, leak in (("Secret-Lo\u200bgin.MD", "see SECRET-LOGIN.md here"),
                           ("ＳＥＣＲＥＴ-Login.md", "see secret-login.md here"),
                           ("\x1b[4mSecret-Login\x1b[0m.md", "see secret-login.md here"),
                           (NAME, "see secret-lo\u200bgin.md here"), (NAME, "see ＳＥＣＲＥＴ－ＬＯＧＩＮ．ｍｄ here"),
                           (NAME, "see \x1b[1msecret-login\x1b[0m.md here"),
                           (NAME, "x" * 900 + "\nlate Secret-Lo\u2060gin.md tail")):
            with self.subTest(name=name, leak=leak[-30:]):
                led = fl.build_findings_ledger(*restricted_board(leak, safe), unit="u1", restricted_names=[name])
                self._assert_withheld(led, safe)
                self.assertNotIn(leak[-20:], fl.render_findings_ledger(led, retry_number=1, max_retries=3))

    def _assert_withheld(self, led: dict[str, Any], safe: str = "KEPT-S") -> None:
        e = {x["id"]: x for x in led["entries"]}
        self.assertEqual((e["t_a#1"]["rule"], e["t_a#1"]["evidence"]["location"]), (B, "a.py:1"))  # the rerun's rule
        seen = e["t_a#1"]["status_reports"][0]
        self.assertEqual((seen["evidence"], seen["observed"]["fields"]["issue"], seen["observed"]["fields"]["location"],
                          seen["observed"]["fields"]["repro_detail.observed"],
                          seen["observed"]["fields"]["repro_detail.inputs"]), (B, B, "a.py:9", B, "KEPT-IN"))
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
        led = fl.build_findings_ledger(*restricted_board(), unit="u1", restricted_names=None)
        generated = (B, fl.RULE_NOT_STATED, fl.REPRO_NOT_RECORDED)  # Factonio's own words, not report text
        for x in led["entries"]:
            with self.subTest(fid=x["id"]):
                self.assertEqual([k for k, v in x["evidence"].items() if k not in ("severity", "withheld")
                                  and v not in generated], [])
                self.assertTrue(all(r["evidence"] in (B, fl.WITHHELD_BEHAVIOR_STATUS) for r in x["status_reports"]))
        self.assertEqual({x["id"]: x["evidence"].get("severity") for x in led["entries"]},
                         {"t_a#1": "blocking", "t_h#1": None, "t_s#1": None, "t_s#2": None, "d_1#1": None,
                          "d_1#2": None})
        observed = led["entries"][0]["status_reports"][0]["observed"]["fields"]
        self.assertEqual({k: v for k, v in observed.items() if k != "severity"}, {k: B for k in observed
                                                                                  if k != "severity"})


class TestSpecialistStatusDeciders(unittest.TestCase):
    """A specialist finding's status: only an evidenced status of a valid result of the same reviewer on the same
    numbered Change decides it (`findings_ledger._valid_decider`); a pass, another target or reviewer never does."""

    @staticmethod
    def _status(tasks: list[dict[str, Any]], runs: dict[str, Any], fid: str) -> str:
        return {e["id"]: e["status"] for e in fl.build_findings_ledger(tasks, runs, [], unit="u1")["entries"]}[fid]

    def test_only_a_valid_result_of_the_same_reviewer_on_the_same_numbered_change_decides_a_specialist_finding(self):
        req = reviewer("required")
        fixed = [FIXED("t_s1#1")]
        deciders = {"the same reviewer": (req, {}, "fixed"),
                    "no numbered target": (SPECIALIST_STAMP.format(role="required"), {}, "open"),
                    "another Change": (reviewer("required", pr=8), {"pr": 8}, "open"),
                    "another reviewer's result": (req, {"reviewer_id": "other"}, "open"),
                    "another head than its stamp": (req, {"head_sha": SHA2}, "open")}
        for name, (header, meta, want) in deciders.items():
            with self.subTest(decider=name):
                tasks = [board_card("t_b1", "build", 0), board_card("t_s1", "specialist", 1, header=req),
                         board_card("t_s2", "specialist", 2, header=header)]
                extra = {k: v for k, v in meta.items() if k != "pr"}
                runs = {"t_s1": [reviewed("reject", ["leak"])],
                        "t_s2": [reviewed("pass", [], prior_findings=fixed, **extra)]}
                self.assertEqual(self._status(tasks, runs, "t_s1#1"), want)
        tasks = [board_card("t_b1", "build", 0), board_card("t_s1", "specialist", 1, header=SPECIALIST_STAMP.format(role="required")),
                 board_card("t_s2", "specialist", 2, header=req)]
        runs = {"t_s1": [reviewed("reject", ["leak"])], "t_s2": [reviewed("pass", [], prior_findings=fixed)]}
        self.assertEqual(self._status(tasks, runs, "t_s1#1"), "open")  # a source without one is decided by nothing

    def test_a_cancelled_specialist_pass_never_fixes_a_finding(self):
        req = reviewer("required")
        tasks = [board_card("t_b1", "build", 0), board_card("t_s1", "specialist", 1, header=req),
                 board_card("t_s2", "specialist", 2, status="cancelled", header=req)]
        runs = {"t_s1": [reviewed("reject", ["leak"])], "t_s2": [reviewed("pass", [], prior_findings=[FIXED("t_s1#1")])]}
        self.assertEqual(self._status(tasks, runs, "t_s1#1"), "open")
        tasks.append(board_card("t_s3", "specialist", 3, status="archived", header=req))
        runs["t_s3"] = [reviewed("pass", [], prior_findings=[FIXED("t_s1#1")])]
        self.assertEqual(self._status(tasks, runs, "t_s1#1"), "fixed")
