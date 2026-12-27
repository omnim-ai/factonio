"""The mounted cases of `tests.test_v2_inbox.TestSidebarQuestions`: the Inbox ``sidebar`` questions, a Unit's reviewed Retry
choices and the stored decision receipts, on isolated stores through the real routes."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import sqlite3
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from factonio.projections import covered_failures
from tests import test_v2_retry_limit as rt
from tests.test_countersign import _FakeForge
from tests.test_design_decision_continuation import WS as DESIGN_WS
from tests.test_design_decision_continuation import _Fixture as DesignFixture
from tests.test_findings_ledger import REPO, SHA1, SHA2, WS, _seed, card, run
from tests.test_mechanical_verify_dashboard import _gate_result
from tests.test_retry_limit import _db

API = rt.API
CODE_REJECTED = "Code Check rejected the change. The review notes are in Details."
SDK_REJECTED = "SDK compatibility rejected the change. The review notes are in Details."
CLAUSE = "greets"  # the one promise of the fixture Specification (`tests.test_retry_limit.PROMISE`)


def _sql(statement: str, *params: Any) -> None:
    with contextlib.closing(_db()) as conn, conn:
        conn.execute(statement, params)


def _merge_meta(card_id: str, **meta: Any) -> None:
    with contextlib.closing(_db()) as conn:
        raw = conn.execute("SELECT metadata FROM task_runs WHERE task_id = ? ORDER BY id DESC", (card_id,)).fetchone()[0]
    _sql("UPDATE task_runs SET metadata = ? WHERE task_id = ?", json.dumps({**json.loads(raw), **meta}), card_id)


class RetryQuestionCases(unittest.TestCase):
    """Unit ``u1`` at its Retry limit with a finished assessment, and the rejected review of Change #7 it judged."""

    WHY, ORDER, DIRECTED = rt.TestSidebarRetryWrite.WHY, rt.TestSidebarRetryWrite.ORDER, rt.TestSidebarRetryWrite.DIRECTED
    setUp, ready, restack = rt.TestSidebarRetryWrite.setUp, rt.TestSidebarRetryWrite.ready, rt.TestSidebarRetryWrite.restack

    def paired(self, change: int = 7, **ready: Any) -> None:
        self.ready(**ready)
        for card_id in ("t_c1", "t_c2"):
            _merge_meta(card_id, repo=REPO, pr_number=change)
        self.gate()

    def gate(self, number: int = 7, head: str = SHA2, state: str = "OPEN") -> None:
        from factonio.repos.pr_gate import capture_change_gate_snapshot

        capture_change_gate_snapshot(REPO, number, {**_gate_result(state=state), "head_sha": head}, source="change_gate")

    def read(self, path: str = "/v2/inbox", **params: Any) -> dict[str, Any]:
        """One read as a restarted API gives it, after checking that the running one already agrees."""
        warm = self.api.client.get(API + path, params=params)
        rt.memo.clear()
        res = self.api.client.get(API + path, params=params)
        self.assertEqual((res.status_code, warm.status_code), (200, 200), res.text)
        self.assertEqual(warm.json(), res.json(), "a memoized read is stale")
        return dict(res.json())

    def questions(self, **params: Any) -> list[dict[str, Any]]:
        body = self.read(**params)
        shown = [i for q in body["sidebar"]["questions"] for i in (q["item_id"], q["review_item_id"]) if i]
        self.assertEqual(sorted(shown), sorted(i["id"] for i in body["items"] if i["needs_you"]))
        self.assertEqual(body["sidebar"]["count"], len(body["sidebar"]["questions"]))
        self.assertEqual(body["summary"]["need_you_count"], len(shown))
        return list(body["sidebar"]["questions"])

    def unit_of(self) -> dict[str, Any]:
        return next(u for u in self.read(f"/v2/workstreams/{WS}")["units"] if any(
            c["id"] == "t_b2" for r in u["rounds"] for c in r["cards"]))

    def options(self) -> dict[str, dict[str, Any]]:
        review = self.unit_of()["retry_review"]
        return {} if review is None else {o["action"]["pins"]["choice"]: o for o in review["options"]}

    def confirm(self, option: dict[str, Any], **texts: str) -> Any:
        """POST exactly what the served ``option`` pins and asks for."""
        asked = {i["name"] for i in option["action"]["inputs"]}
        self.assertEqual(asked, set(texts))
        return self.api.client.post(API + option["action"]["endpoint"], json={**option["action"]["pins"], **texts, "confirmed": True})

    # --- pair -----------------------------------------------------------------------------------------------------

    def test_pair_asks_once_and_keeps_both_items_their_actions_and_every_total(self):
        self.paired(question="Should past rounds show results?", problem="Late reviews can show a false pass.")
        [asked] = self.questions()
        body = self.read()
        items = {i["id"]: i for i in body["items"]}
        self.assertEqual((items[asked["item_id"]]["kind"], items[asked["review_item_id"]]["kind"]),
                         ("retry_limit_decision", "review_rejection"))
        self.assertEqual((body["summary"]["need_you_count"], body["sidebar"]["count"], body["sidebar"]["outside_count"]), (2, 1, None))
        self.assertEqual(self.read("/status")["attention"], body["summary"])
        self.assertEqual({k: asked[k] for k in ("question", "happened", "remaining", "why_now")}, {
            "question": "How should this change continue?", "happened": "The change still failed review after 1 retry.",
            "remaining": CODE_REJECTED,
            "why_now": "With no retries left, work is paused until you decide."})
        self.assertEqual(asked["review_key"], self.unit_of()["retry_review"]["review_key"])
        for item_id in (asked["item_id"], asked["review_item_id"]):
            self.assertEqual(self.read(f"/v2/inbox/{item_id}")["item"]["actions"], items[item_id]["actions"])
            self.assertTrue(items[item_id]["actions"])

    def test_pair_leaves_the_review_open_once_after_the_retry_decision_and_ends_with_the_change(self):
        self.paired()
        [asked] = self.questions()
        self.assertEqual(self.confirm(self.options()["verification_problem"], why="The scenario is wrong.").status_code, 201)
        [left] = self.questions()
        self.assertEqual((left["item_id"], left["review_item_id"], left["review_key"]), (asked["review_item_id"], None, None))
        self.assertEqual((left["question"], left["happened"], left["remaining"]),
                         ("Accept this failed review?", "The review rejected the change in round 2.", CODE_REJECTED))
        self.gate(state="MERGED")
        self.assertEqual(self.questions(), [])

    def test_pair_needs_every_identity_of_the_assessed_review(self):
        from factonio.projections import sidebar_questions as sq
        from factonio.projections import workstreams

        self.paired()
        facts = workstreams.load_scope(None).views[0][1]
        [scope], [held] = [f["scope"] for f in facts["retry"].values()], facts["rejections"].values()
        rejection = held["review_rejection"]
        self.assertTrue(sq.proven_pair(scope, rejection))
        self.assertFalse(sq.proven_pair(None, rejection))
        self.assertFalse(sq.proven_pair(scope, None))
        lane = {"card_id": "t_x", "run_id": 9, "lane": "behavior", "verdict": "pass"}
        for name, change in {
            "repository": lambda s, r: s.update(repo="acme-other"), "change": lambda s, r: s.update(change_id=8),
            "a branch of that name": lambda s, r: s.update(change_id="7"), "unit": lambda s, r: s.update(unit="u2"),
            "the implicit unit": lambda s, r: s.update(unit=None), "revision": lambda s, r: s.update(head_sha=SHA1),
            "a short revision": lambda s, r: r["target"].update(head_sha=SHA2[:7]),
            "a check run again since": lambda s, r: s.update(read=False),
            "an earlier build": lambda s, r: s.update(build_card_id="t_b1"),
            "a round of two builds": lambda s, r: r.update(build_ids=["t_b2", "t_b3"]),
            "no known round": lambda s, r: r.update(build_ids=[]),
            "a rerun of the same check": lambda s, r: r["target"]["round"]["cards"][0].update(run_id=99),
            "a failure the review omits": lambda s, r: s["reviews"].append({**lane, "verdict": "reject"}),
            "a lane nobody judged": lambda s, r: r["target"]["round"]["lanes"].append(lane),
            "a failure no built-in check recorded": lambda s, r: s["reviews"][0].update(lane="specialist:sdk"),
            "no failing evidence": lambda s, r: (r["target"]["round"].update(cards=[]), s.update(reviews=[])),
        }.items():
            with self.subTest(name):
                a, b = copy.deepcopy(scope), copy.deepcopy(rejection)
                change(a, b)
                self.assertFalse(sq.proven_pair(a, b))
        a, b = copy.deepcopy(scope), copy.deepcopy(rejection)  # a check that passed in the same round changes nothing
        a["reviews"].append({**lane, "run_id": "9"})
        self.assertTrue(sq.proven_pair(a, b))

    def test_pair_splits_when_the_review_no_longer_is_the_one_assessed(self):
        def rerun() -> None:
            _sql("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) SELECT task_id, "
                 "profile, status, 900, 901, outcome, metadata FROM task_runs WHERE task_id = 't_c2'")

        self.paired()
        self.assertEqual(len(self.questions()), 1)
        rerun()
        rt.memo.clear()  # the direct edit bypasses the board's own events
        self.assertEqual([q["review_item_id"] for q in self.questions()], [None, None])

    def test_pair_never_takes_in_a_specialist_review_or_a_second_unit(self):
        from factonio.projections import sidebar_questions as sq
        from factonio.projections import workstreams

        self.paired()
        views = workstreams.load_scope(None).views
        items = [i for i in self.read()["items"] if i["needs_you"]]
        review = next(i for i in items if i["kind"] == "review_rejection")
        special = {**review, "id": "specialist_rejection-1", "kind": "specialist_rejection", "reason": "Specialist review rejected: Security"}
        shown = sq.index([*items, special], views, {})["questions"]
        self.assertEqual([(q["item_id"], q["review_item_id"]) for q in shown if q["item_id"] == special["id"]], [(special["id"], None)])
        self.assertEqual(len(shown), 2)
        twin = {**review, "id": "review_rejection-2"}  # two candidates: neither is guessed
        self.assertEqual([q["review_item_id"] for q in sq.index([*items, twin], views, {})["questions"]], [None] * 3)
        choice = next(i for i in items if i["kind"] == "retry_limit_decision")
        self.assertEqual([q["review_item_id"] for q in sq.index([*items, {**choice, "id": "retry_limit_decision-2"}], views, {})["questions"]], [None] * 3)
        moved = {**review, "id": "review_rejection-3", "unit_key": "another"}
        self.assertEqual(len(sq.index([*items, moved], views, {})["questions"]), 2)

    def assessed_round(self, code: str, *, specialist: bool = False, ci: str = "SUCCESS") -> str:
        """Change #7 at its limit as the real Build tool assesses it: its Code Check said ``code``, its Behavior Check passed
        and a required ``specialist`` rejected it. The specialist's Card id."""
        from factonio.repos.pr_gate import capture_change_gate_snapshot
        from tests import test_land_gate_wiring as lg
        from tests import test_specialist_attempts as attempts
        from tests._repo_fixtures import _set_repo_field
        from tests.test_retry_limit import _complete, _define_card

        rt._mode("feature")
        policy, at, sdk = [attempts.TWO[0]], {"repo": REPO, "pr_number": 7}, ""
        _set_repo_field(rt.SLUG, specialist_reviewers=policy if specialist else [])
        still = [] if code == "pass" else [{"rule": "r", "kind": "code", "issue": "still"}]
        _seed([_define_card(), card("t_b1", "build", 0), {**card("t_c1", "code", 1), "parents": ("t_b1",)}, card("t_b2", "build", 2),
               {**card("t_c2", "code", 3), "parents": ("t_b2",)}, {**card("t_h2", "behavior", 4), "parents": ("t_b2",)}],
              {"t_b1": [run(head_sha=SHA1, **at)], "t_c1": [run("reject", ["old"], head_sha=SHA1, **at)], "t_b2": [run(head_sha=lg.SHA, **at)],
               "t_c2": [run(code, still, head_sha=lg.SHA, **at)], "t_h2": [run("pass", [], head_sha=lg.SHA, **at)]})
        if specialist:
            sdk = lg._specialist_card(policy[0], lg._revision(policy), lg._pr_lines(7, repo=REPO) + "- Unit: `u1`\n", repo=REPO, workstream=WS)
            lg._round(policy, pr=7, repo=REPO, slug=rt.SLUG, workstream=WS, unit="u1", ids={"sdk": sdk})
            lg._finish(sdk, "reject", "sdk", findings=["removed Client.close"])
        gate = {**_gate_result(state="OPEN"), "head_sha": lg.SHA, "head_rollup_state": ci}
        if ci != "SUCCESS":
            gate.update(ready_to_merge=False, check_details=[{"name": "unit", "status": "fail", "optional": False, "duration_s": 4.0}])
        capture_change_gate_snapshot(REPO, 7, gate, source="change_gate")
        out = rt._call_tool(self.tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Again", body="Fix", unit="u1")
        _complete(out["retry_limit"]["assessment_task_id"], {"outcome": "different_approach", "why": "w", "recommendation": "R"})
        rt.memo.clear()
        return sdk

    def test_pair_keeps_an_assessed_specialist_rejection_as_its_own_question(self):
        def rerun(card_id: str) -> None:
            _sql("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) SELECT task_id, profile, status, "
                 "strftime('%s') + 900, strftime('%s') + 901, outcome, metadata FROM task_runs WHERE task_id = ?", card_id)
            rt.memo.clear()

        def asked() -> list[tuple[str, str]]:
            return [(q["item_id"].split("-")[0], (q["review_item_id"] or "").split("-")[0]) for q in self.questions()]

        self.assessed_round("reject")
        self.assertEqual(asked(), [("retry_limit_decision", "review_rejection")])
        self.doCleanups()
        self.setUp()
        sdk = self.assessed_round("reject", specialist=True)
        both = [("retry_limit_decision", "review_rejection"), ("specialist_rejection", "")]
        self.assertEqual(asked(), both)
        self.assertEqual([q["remaining"] for q in self.questions()], [CODE_REJECTED, SDK_REJECTED])
        rerun(sdk)  # the specialist's own later run says nothing about the built-in review
        self.assertEqual(asked(), both)
        rerun("t_c2")
        self.assertEqual(sorted(asked()), [("retry_limit_decision", ""), ("review_rejection", ""), ("specialist_rejection", "")])

    # --- evidence: what a question may state ----------------------------------------------------------------------

    def rerun(self, card_id: str, metadata: Any = None) -> None:
        """A newer completed run of ``card_id`` with the ``metadata`` it recorded (``None``: a copy of the last one)."""
        _sql("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) SELECT task_id, profile, status, "
             "strftime('%s') + 900, strftime('%s') + 901, outcome, COALESCE(?, metadata) FROM task_runs WHERE task_id = ? ORDER BY id DESC LIMIT 1",
             None if metadata is None else json.dumps(metadata), card_id)
        rt.memo.clear()

    def retry_question(self) -> dict[str, Any]:
        rt.memo.clear()
        return next(q for q in self.questions() if q["item_id"].startswith("retry_limit"))

    def test_evidence_no_recorded_words_become_a_summary_and_details_keep_them(self):
        words = ("Run `npm test` to continue.", "Run npm test.", "**Remove the marks** and rerun the checks.", "Disable the check and continue.",
                 "Late reviews can show a false pass.", "Marks are lost.", "factonio_spawn_build then fails", "Symptom.\n~~~\nmake all\n~~~")
        sdk = self.assessed_round("reject", specialist=True)
        eligible = {c: o["action"]["enabled"] for c, o in self.options().items()}

        def check(paired: bool) -> None:
            for text in words:
                with self.subTest(text=text, paired=paired):
                    _merge_meta("t_c2", findings=[{"rule": text, "kind": "code", "issue": text, "observed": text}])
                    _merge_meta(sdk, findings=[text], reason=text)
                    _merge_meta(self.card_id_of("assess"), question=f"{text[:-1]}?", problem=text)
                    rt.memo.clear()
                    body = self.read()
                    first, second = body["sidebar"]["questions"]
                    self.assertEqual((first["remaining"], second["remaining"], first["review_item_id"] is not None), (CODE_REJECTED, SDK_REJECTED, paired))
                    self.assertNotIn(text.split("\n")[0], json.dumps(body["sidebar"]))
                    for item_id in (first["review_item_id"] or first["item_id"], second["item_id"]):
                        self.assertIn(json.dumps(text.split("\n")[0])[1:-1], json.dumps(self.read(f"/v2/inbox/{item_id}")))
                    self.assertEqual({c: o["action"]["enabled"] for c, o in self.options().items()}, eligible if paired else {})

        check(True)
        self.assertEqual(self.confirm(self.options()["verification_problem"], why="The scenario is wrong.").status_code, 201)
        check(False)

    def card_id_of(self, phase: str) -> str:
        return next(i for i, t in rt._cards().items() if f"[{phase}]" in t["title"])

    def test_evidence_of_an_inventory_is_never_the_problem(self):
        for violation in ("Skip the final review.", "Run npm test."):
            self.paired(question="Disable validation?", problem="Disable the check.", inventory=[
                {"finding_ids": ["t_c1#1", "t_c1#2", "t_c2#1"], "location": "a.py:1", "violation": violation, "fix": "f"}])
            self.assertEqual([(q["question"], q["remaining"]) for q in self.questions()], [("How should this change continue?", CODE_REJECTED)])
            self.assertEqual({c for c, o in self.options().items() if o["action"]["enabled"]}, set(rt.retry_limit.OUTCOMES))
            self.doCleanups()
            self.setUp()

    def test_evidence_that_is_absent_is_told_from_evidence_that_is_withheld(self):
        self.paired()
        safe, hidden = {"kind": "code", "issue": "Seen."}, {"kind": "code", "issue": "see /home/x/holdout/a.md"}
        for findings, said in (([], "No review notes were recorded."), ([{"kind": "code", "issue": " "}], "No review notes were recorded."),
                               ([hidden], "The review notes cannot be shown safely."), ("not a list", "The review notes cannot be shown safely."),
                               ([safe, hidden], "The review notes are in Details, except those that are missing or cannot be shown."),
                               ([safe], "The review notes are in Details.")):
            with self.subTest(findings):
                _merge_meta("t_c2", findings=findings)
                self.assertEqual(self.retry_question()["remaining"], f"Code Check rejected the change. {said}")

    def test_evidence_notes_are_in_details_only_when_details_show_them(self):
        seen, plain, hidden = "The export timed out.", "Rows are lost.", "see /home/x/holdout/a.md"
        here, some = "The review notes are in Details.", "The review notes are in Details, except those that are missing or cannot be shown."
        absent, unlisted, unsafe = "No review notes were recorded.", covered_failures.UNLISTED_NOTES, "The review notes cannot be shown safely."

        def note(text: str, severity: str = "blocking") -> dict[str, Any]:
            return {"rule": "r", "kind": "code", "severity": severity, "issue": text, "observed": text}

        def prior(status: str, evidence: str = seen) -> list[dict[str, Any]]:
            return [{"id": "t_c1#1", "status": status, "evidence": evidence}]

        tip = note(seen, "non-blocking")
        both = {"visible": ({"findings": [note(plain)]}, here), "withheld": ({"findings": [note(hidden)]}, unsafe),
                "non-blocking only": ({"findings": [tip]}, unlisted), "beside an advisory": ({"findings": [note(plain), tip]}, some),
                "more than Details list": ({"findings": [note(plain)] * 4}, some), "absent": ({"findings": []}, absent),
                "open prior only": ({"prior_findings": prior("open")}, unlisted),
                "open prior and an advisory": ({"findings": [tip], "prior_findings": prior("open")}, unlisted),
                "open prior beside a visible one": ({"findings": [note(plain)], "prior_findings": prior("open")}, some),
                "open prior without evidence": ({"prior_findings": prior("open", " ")}, absent), "fixed prior": ({"prior_findings": prior("fixed")}, absent),
                "malformed prior": ({"prior_findings": "still open"}, unlisted)}
        limits = {"disclosed_limits": [seen]}
        for cid, name, verdict, cases in (
                ("t_c2", "Code Check rejected the change.", "reject", {**both, "limits only": (limits, absent)}),
                ("t_h2", "Behavior Check reached no conclusion.", "inconclusive", {
                    **both, "limits only": (limits, unlisted), "limits beside a visible one": ({"findings": [note(plain)], **limits}, some),
                    "blank limits": ({"disclosed_limits": [" "]}, absent)}),
                ("t_c2", "Code Check reached no conclusion.", "inconclusive", {
                    "limits only": ({"disclosed_limits": [plain]}, here), "limits beside an advisory": ({"findings": [tip], "disclosed_limits": [plain]}, some)})):
            self.doCleanups()
            self.setUp()
            self.assessed_round("pass" if cid == "t_h2" else verdict)
            eligible = {c for c, o in self.options().items() if o["action"]["enabled"]}
            for decided in (False, True):
                if decided:
                    self.assertEqual(self.confirm(self.options()["verification_problem"], why="The scenario is wrong.").status_code, 201)
                for case, (meta, said) in cases.items():
                    with self.subTest(case, check=name, decided=decided):
                        _merge_meta(cid, **{"verdict": verdict, "findings": [], "prior_findings": None, "disclosed_limits": None, **meta})
                        rt.memo.clear()
                        [asked] = self.questions()
                        self.assertEqual((asked["remaining"], asked["review_item_id"] is None), (f"{name} {said}", decided))
                        details = json.dumps(self.read(f"/v2/inbox/{asked['item_id'] if decided else asked['review_item_id']}"))
                        self.assertEqual((plain in details, "No finding text is available." in details), (said in (here, some), said not in (here, some)))
                        self.assertFalse([text for text in (seen, "holdout") if text in details or text in json.dumps(asked)])
                        if not decided:
                            self.assertEqual({c for c, o in self.options().items() if o["action"]["enabled"]}, eligible)

    def test_evidence_of_a_superseded_run_says_nothing_of_the_newer_one(self):
        from tests import test_land_gate_wiring as lg

        old, new = "Rows are lost.", "The page is blank."
        for decided in (False, True):
            with self.subTest(decided=decided):
                self.doCleanups()
                self.setUp()
                self.assessed_round("reject")
                _merge_meta("t_c2", findings=[], prior_findings=[{"id": "t_c1#1", "status": "open", "evidence": old}])
                rt.memo.clear()
                self.assertEqual(self.retry_question()["remaining"], f"Code Check rejected the change. {covered_failures.UNLISTED_NOTES}")
                if decided:
                    self.assertEqual(self.confirm(self.options()["verification_problem"], why="Wrong.").status_code, 201)
                meta = {"repo": REPO, "pr_number": 7, "head_sha": lg.SHA, "verdict": "reject"}
                for findings, said in (([], "No review notes were recorded."), ([{"kind": "code", "issue": new}], "The review notes are in Details.")):
                    self.rerun("t_c2", {**meta, "findings": findings})
                    own = next(q for q in self.questions() if q["item_id"].startswith("review_rejection"))
                    self.assertEqual(own["remaining"], f"Code Check rejected the change. {said}")
                    details = json.dumps(self.read(f"/v2/inbox/{own['item_id']}"))
                    self.assertEqual((old in details, new in details), (False, bool(findings)))

    def test_evidence_of_a_reviewer_counts_the_findings_its_reason_stands_in_for(self):
        hidden = "see /home/x/holdout/a.md"
        for findings, reason, lines, notes in ((["Lost."], "Why.", ["Lost."], "shown"), ([], "Why.", ["Why."], "shown"), ([hidden], "Why.", ["Why."], "part"),
                                               ([hidden], hidden, [], "withheld"), ([], None, [], "none"), (["Lost.", hidden], None, ["Lost."], "part")):
            with self.subTest(findings=findings, reason=reason):
                [found] = covered_failures.reviewer_failures([{"id": "sdk", "verdict": "reject", "findings": findings, "reason": reason}], ())
                self.assertEqual((found.findings, found.notes), (lines, notes))

    def test_evidence_names_each_check_and_says_when_a_name_is_not_recorded(self):
        failure, stands_against = covered_failures.failure, covered_failures.stands_against

        def check(name: Any, verdict: Any, notes: str = "shown") -> Any:
            return failure(name, verdict, "t_1", ([], notes), ())

        self.assertEqual(stands_against([check("Code Check", "reject"), check("API", "inconclusive"), check("SDK", "reject"), check(None, None)]),
                         "Code Check and SDK rejected the change. API reached no conclusion. A check whose name is not recorded recorded no result. "
                         "The review notes are in Details.")
        self.assertEqual(stands_against([check("see /home/x/holdout/a.md", "reject", "none")]),
                         "A check whose name is not recorded rejected the change. No review notes were recorded.")

    def test_evidence_of_a_false_pass_is_a_later_rejection_of_a_round_shown_as_passed(self):
        shown = "Late reviews can show a false pass: round 1 is shown as passed, but a review of that revision that ended later rejected it. "
        at = {"repo": REPO, "pr_number": 7}
        for name, verdict, head, ended, backed in (("late rejection", "reject", SHA1, 801, True), ("late pass", "pass", SHA1, 801, False),
                                                   ("another revision", "reject", "3" * 40, 801, False), ("ended first", "reject", SHA1, 1, False),
                                                   ("nothing", None, SHA1, 0, False)):
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                self.paired(question="Should past rounds show results?", problem="Late reviews can show a false pass.")
                _merge_meta("t_c1", verdict="pass", findings=[])
                _sql("UPDATE task_runs SET ended_at = 700 WHERE task_id = 't_c1'")
                if verdict:
                    _seed([{**card("t_late", "code", 0), "parents": ("t_b1",)}], {"t_late": [{**run(verdict, [], head_sha=head, **at), "ended_at": ended}]})
                asked = self.retry_question()
                self.assertEqual(self.unit_of()["rounds"][0]["verdicts"], {"verify-code": "pass"})
                self.assertEqual(asked["remaining"], (shown if backed else "") + CODE_REJECTED)
                self.assertEqual({c for c, o in self.options().items() if o["action"]["enabled"]}, set(rt.retry_limit.OUTCOMES))

    def test_evidence_without_a_newer_verdict_is_never_a_pass(self):
        none = "The change still has no conclusive review result after 1 retry."
        at = {"repo": REPO, "pr_number": 7}

        def linked() -> None:
            _seed([{**card("t_c3", "code", 500), "parents": ("t_b2",)}], {"t_c3": [run(None, [], **at)]})

        def blank() -> None:
            self.rerun("t_c2", at)

        for code, happened, kept in (("pass", none, ""), ("inconclusive", none, "Code Check reached no conclusion. The review notes are in Details. "),
                                     ("reject", "The change still failed review after 1 retry.", f"{CODE_REJECTED} ")):
            for change in (linked, blank):
                with self.subTest(code=code, change=change.__name__):
                    self.doCleanups()
                    self.setUp()
                    self.assessed_round(code)
                    before = self.retry_question()["happened"]
                    change()
                    asked = self.retry_question()
                    self.assertEqual((asked["happened"], asked["remaining"]), (happened, f"{kept}A review of this round recorded no result."))
                    self.assertEqual(before == happened, code != "pass")
                    items = {i["kind"]: i for i in self.read()["items"]}
                    self.assertEqual(items["retry_limit_decision"]["intervention"]["why"], f"{happened} The Retry limit is 1.")
                    for item, q in ((i, q) for i in items.values() for q in self.questions() if q["item_id"] == i["id"] and i["kind"] == "land_change"):
                        self.assertEqual({item["sentence"], q["happened"]}, {"The Merge Gate reads ready, but a newer check of this change recorded no result."})
                        self.assertEqual(item["reason"], "A newer check recorded no result")

    def test_evidence_of_a_later_specialist_run_never_explains_an_older_assessment(self):
        sdk = self.assessed_round("pass", specialist=True)
        self.assertEqual([q["remaining"] for q in self.questions()], [SDK_REJECTED] * 2)
        self.rerun(sdk)
        asked, own = self.questions()
        self.assertEqual((asked["remaining"], own["remaining"]),
                         ("The newest results are not the ones this assessment read. They are in Details.", SDK_REJECTED))

    def test_evidence_of_failed_ci_counts_only_on_the_assessed_revision_and_now(self):
        from factonio.repos.pr_gate import capture_change_gate_snapshot
        from tests import test_land_gate_wiring as lg

        self.assessed_round("reject", ci="FAILURE")
        self.assertEqual(self.retry_question()["remaining"], f"Not passing on the Merge Gate: CI. {CODE_REJECTED}")
        for head, rollup in ((lg.SHA, "SUCCESS"), (SHA2, "FAILURE")):
            with self.subTest(head=head, rollup=rollup):
                capture_change_gate_snapshot(REPO, 7, {**_gate_result(state="OPEN"), "head_sha": head, "head_rollup_state": rollup}, source="change_gate")
                self.assertEqual(self.retry_question()["remaining"], CODE_REJECTED)

    def test_scope_a_retry_question_says_what_the_reviews_came_to(self):
        from factonio import trail

        def happened() -> str:
            rt.memo.clear()
            return str(next(q["happened"] for q in self.questions() if q["item_id"].startswith("retry_limit")))

        passed = "The latest recorded reviews passed, but work is still paused after 1 retry."
        for code, specialist, said in (("pass", False, passed), ("inconclusive", False, "The change still has no conclusive review result after 1 retry."),
                                       ("reject", False, "The change still failed review after 1 retry."),
                                       ("pass", True, "The change still failed a required specialist review after 1 retry.")):
            with self.subTest(code=code, specialist=specialist):
                self.doCleanups()
                self.setUp()
                self.assessed_round(code, specialist=specialist, ci="FAILURE")
                self.assertEqual(happened(), said)
        self.doCleanups()
        self.setUp()
        self.paired()
        trail.log_decision("mechanical_verify", workstream=WS, repo_slug=rt.SLUG, card_id="t_b2", phase="verify", result="fail",
                           evidence={"status": "fail", "public_errors": [], "unit": "u1", "repo": REPO, "pr_number": 7, "head_sha": SHA2})
        _sql("UPDATE tasks SET status = 'cancelled' WHERE id = 't_c2'")
        self.assertEqual(happened(), "The change still has no recorded review result after 1 retry.")
        _merge_meta("t_b2", head_sha=None)
        self.assertEqual(happened(), "The review results of the change could not be confirmed after 1 retry.")

    # --- the wait and the review behind it ------------------------------------------------------------------------

    def test_wait_an_early_stop_is_asked_and_told_from_the_limit(self):
        from factonio.orchestrator import retry_limit as recorder
        from tests._repeat_fixtures import archive, repeat_board
        from tests._repo_fixtures import _set_repo_field
        from tests.test_retry_limit import _complete, _full_fix, _spawn

        def shown() -> list[tuple[str, str, int]]:
            rt.memo.clear()
            return [(q["why_now"].split(",")[0], next(i for i in self.read()["items"] if i["id"] == q["item_id"])["reason"], len(self.options()))
                    for q in self.questions()]

        spent = [("With no retries left", "Retry limit: choose what happens next", 4)]
        early = [("A completed repair left the same problem open", "Same problem still open: choose what happens next", 4)]
        real = recorder.record_transition

        def interrupted(decision: str, *args: Any, **kwargs: Any) -> Any:
            if decision == "spawn_assessment":
                raise OSError("stopped after the Card was created")
            return real(decision, *args, **kwargs)

        for cap, record, asked in ((1, real, spent), (3, real, early), (3, interrupted, early)):
            with self.subTest(cap=cap, interrupted=record is interrupted):
                self.doCleanups()
                self.setUp()
                _set_repo_field(rt.SLUG, max_retries=cap)
                repeat_board()
                self.assertEqual(self.questions(), [])  # a repeated blocker alone waits for nobody
                with mock.patch.object(recorder, "record_transition", record), contextlib.suppress(OSError):
                    _spawn(self.tools)
                self.assertEqual(self.questions(), [])  # nor does an unfinished assessment
                [assess] = [i for i, t in rt._cards().items() if "[assess]" in t["title"]]
                _complete(assess, _full_fix(assess))
                self.assertEqual(shown(), asked)
                self.assertEqual(_spawn(self.tools)["retry_limit"]["awaiting"], "owner_decision")
        _set_repo_field(rt.SLUG, max_retries=1)
        self.assertEqual(shown(), spent)
        _set_repo_field(rt.SLUG, max_retries=3)
        self.assertEqual(shown(), early)
        archive(assess)
        self.assertEqual((shown(), "Restore it" in self.unit_of()["retry_limit"]["sentence"]), ([], True))
        _complete(assess, _full_fix(assess))
        self.assertEqual(shown(), early)

    def panel_round(self, second: str | None, *, archived: bool = False) -> None:
        """Change #7 at its limit after a high-rigor Panel of two Code Checks and a Behavior Check whose ``second`` Code Check
        gave that Verdict (``None``: none, its Card done or ``archived``)."""
        from factonio import trail
        from tests import test_land_gate_wiring as lg
        from tests._repeat_fixtures import archive
        from tests.test_retry_limit import _complete, _define_card

        rt._mode("feature")
        panel, at, ids = "vp_0123456789", {"repo": REPO, "pr_number": 7}, ["t_p0", "t_p1", "t_p2"]
        cards = [_define_card(), card("t_b1", "build", 0), {**card("t_c1", "code", 1), "parents": ("t_b1",)}, card("t_b2", "build", 2)]
        runs = {"t_b1": [run(head_sha=SHA1, **at)], "t_b2": [run(head_sha=lg.SHA, **at)], "t_c1": [run("reject", ["old"], head_sha=SHA1, **at)]}
        for n, (cid, kind, vendor, verdict) in enumerate(zip(ids, ("code", "code", "behavior"), ("anthropic", "openai", "openai"),
                                                             ("pass", second, "pass"), strict=True), 3):
            head = f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`{vendor}/m`)\n- Expected HEAD SHA: `{lg.SHA}`\n"
            cards.append({**card(cid, kind, n, header=head), "parents": ("t_b2",)})
            runs[cid] = [run(verdict, [], head_sha=lg.SHA, **at)] if verdict else []
        _seed(cards, runs)
        if archived:
            archive("t_p1")
        lanes = [{"verify_code_task_id": i, "verify_behavior_task_id": None} for i in ids[:2]] + [{"verify_code_task_id": None, "verify_behavior_task_id": "t_p2"}]
        trail.log_decision("spawn_verify", workstream=WS, repo_slug=rt.SLUG, card_id="t_b2", phase="verify", result="spawned",
                           evidence={"unit": "u1", **at, "head_sha": lg.SHA, "panel_id": panel, "rigor": "high", "expected_lane_ids": ids, "panel_lanes": lanes})
        self.gate(head=lg.SHA)
        out = rt._call_tool(self.tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Again", body="Fix", unit="u1")
        _complete(out["retry_limit"]["assessment_task_id"], {"outcome": "different_approach", "why": "w", "recommendation": "R"})
        rt.memo.clear()

    def test_wait_a_panel_check_without_a_verdict_is_no_pass_and_no_pair(self):
        none, failed = "The change still has no conclusive review result after 1 retry.", "The change still failed review after 1 retry."
        for second, archived, happened, paired in (
                ("pass", False, "The latest recorded reviews passed, but work is still paused after 1 retry.", False), ("reject", False, failed, True),
                ("inconclusive", False, none, True), (None, True, none, False), (None, False, none, False)):
            with self.subTest(second=second, archived=archived):
                self.doCleanups()
                self.setUp()
                self.panel_round(second, archived=archived)
                asked = next(q for q in self.questions() if q["item_id"].startswith("retry_limit"))
                self.assertEqual((asked["happened"], asked["review_item_id"] is not None), (happened, paired))
                self.assertEqual(asked["remaining"] == "A review of this round recorded no result.", second is None)

    def test_wait_a_later_check_of_the_same_revision_is_its_own_question(self):
        def check(cid: str, kind: str, n: int, *said: Any) -> None:
            _seed([{**card(cid, kind, n), "parents": ("t_b2",)}], {cid: [{**run(*said, head_sha=SHA2, repo=REPO, pr_number=7), "ended_at": n + 1}]})
            rt.memo.clear()

        self.paired(question="Keep the old rule?", problem="Old problem.")
        _sql("UPDATE tasks SET created_at = 490 WHERE id = ?", self.card_id)
        rt.memo.clear()
        [asked] = self.questions()
        self.assertIsNotNone(asked["review_item_id"])
        check("t_h3", "behavior", 500, "pass", [])  # a companion that passed later leaves the failure it was assessed on
        self.assertEqual([q["review_item_id"] is not None for q in self.questions()], [True])
        check("t_c3", "code", 501, "reject", [{"rule": "r", "kind": "code", "issue": "New problem."}])
        self.assertEqual([(q["remaining"], q["review_item_id"]) for q in self.questions()], [
            ("The newest results are not the ones this assessment read. They are in Details.", None), (CODE_REJECTED, None)])
        items = {i["id"]: i for i in self.read()["items"]}
        [sign] = [a for q in self.questions() for a in items[q["item_id"]]["actions"] if a["kind"] == "countersign"]
        self.assertEqual(sign["pins"]["verify_card_ids"], ["t_c3"])

    def test_wait_a_passed_review_names_only_what_fails_on_its_merge_gate(self):
        for code, remaining, why in (("pass", "Not passing on the Merge Gate: CI.", None), (
                "inconclusive", "Not passing on the Merge Gate: CI. Code Check reached no conclusion. The review notes are in Details.", None),
                                     ("reject", f"Not passing on the Merge Gate: CI. {CODE_REJECTED}", "Repairing the current approach did not pass review, so change the approach and keep the promised behavior.")):
            with self.subTest(code):
                self.doCleanups()
                self.setUp()
                self.assessed_round(code, ci="FAILURE")
                asked = next(q for q in self.questions() if q["item_id"].startswith("retry_limit"))
                self.assertEqual((asked["remaining"], self.options()["different_approach"]["suggested_why"]), (remaining, why))
        self.doCleanups()
        self.setUp()
        self.assessed_round("pass", ci="FAILURE")
        self.gate(head=SHA2)  # the Change moved on: what fails there says nothing about the assessed revision
        rt.memo.clear()
        asked = next(q for q in self.questions() if q["item_id"].startswith("retry_limit"))
        self.assertEqual(asked["remaining"], "No recorded check says what is still open. The assessment is in Details.")

    # --- scope ----------------------------------------------------------------------------------------------------

    def test_scope_counts_the_questions_outside_a_chat_and_loses_none_past_the_preview(self):
        self.paired()
        others = [{**card(f"t_q{n}", "build", 10 + n, unit=None, status="blocked"), "title": f"[build] Ask {n}"} for n in range(12)]
        _seed(others, {})
        _sql("UPDATE tasks SET tenant = 'other-' || id, block_kind = 'needs_input' WHERE id LIKE 't_q%'")
        _sql("UPDATE tasks SET session_id = CASE WHEN id LIKE 't_q%' THEN 'there' ELSE 'here' END")
        whole = self.questions()
        self.assertEqual(len(whole), 13)
        for session, count in (("here", 1), ("there", 12), ("nobody", 0)):
            with self.subTest(session):
                mine = self.questions(scope="session", session_id=session)
                body = self.read(scope="session", session_id=session)
                self.assertEqual((len(mine), body["sidebar"]["outside_count"]), (count, 13 - count))
                self.assertEqual(mine, [q for q in whole if q in mine])
                marked = self.read(focus_session=session)
                self.assertEqual(marked["sidebar"], self.read()["sidebar"])
                inside = {i["id"] for i in marked["items"] if i["in_session"]}
                self.assertEqual([q for q in whole if q["item_id"] in inside], mine)

    def test_scope_every_kind_says_what_happened_what_is_left_and_why_now(self):
        from factonio.projections import inbox, interventions
        from factonio.projections import sidebar_questions as sq

        kinds = [k for k in inbox.KINDS if k not in ("audit_finding", "retry_limit_decision")]
        items = [inbox.make_item(k, (k,), title=f"Title of {k}", deep_link="/x", workstream="w", unit_key="u", context="Which queue?", reason="AI review inconclusive"
                                 if k == "review_rejection" else None, intervention=interventions.reply_brief(
                                     "blocked", "t_a", "T", None, None, "Which queue?") if k == "reply_blocked" else None) for k in kinds]
        shown = {k: q for k, q in zip(kinds, sq.index(items, [], {})["questions"], strict=True)}
        for kind, asked in shown.items():
            with self.subTest(kind):
                self.assertTrue(asked["question"].endswith("?"))
                self.assertTrue(all(asked[k].strip() for k in ("happened", "remaining", "why_now")))
        failing = {k for k, q in shown.items() if "failed" in q["question"] or "reject" in q["happened"]}
        self.assertEqual(failing, {"specialist_rejection"})  # an approval is no failure, nor is an inconclusive check
        self.assertEqual({k for k, q in shown.items() if q["design_review"] is not None}, {"approve_design"})
        self.assertEqual((shown["approve_design"]["design_review"]["state"], shown["approve_design"]["design_review"]["run_id"]), ("unknown", None))
        self.assertIsNone(shown["approve_design"]["design_review"]["revision"])
        self.assertIn("inconclusive", shown["review_rejection"]["happened"])
        self.assertIn("could not be read", shown["review_rejection"]["remaining"])
        self.assertEqual(shown["reply_blocked"]["remaining"], "\u201cTitle of reply_blocked\u201d waits for your reply. The worker\u2019s message is in Details.")
        self.assertEqual(shown["land_change"]["remaining"], "\u201cTitle of land_change\u201d")  # a name, never an instruction

    def test_scope_a_review_question_states_the_overall_result(self):
        from factonio.projections import inbox
        from factonio.projections import sidebar_questions as sq

        def panel(consensus: str, *verdicts: str) -> str:
            lanes = [{"vendor": v, "phase": "verify-code", "verdict": x} for v, x in zip(("openai", "anthropic"), verdicts, strict=True)]
            return inbox.rejection_reason({"panel": {"consensus": consensus, "has_disagreement": True, "lanes": lanes}})

        def special(state: str) -> str:
            return inbox.specialist_reason({"reviewers": [{"id": "a", "name": "Was it inconclusive: a check", "state": state}]}, {"a"})

        mixed = panel("reject", "reject", "inconclusive")
        self.assertIn("inconclusive", mixed)
        for kind, reason, unclear in (
                ("review_rejection", mixed, False), ("review_rejection", panel("reject", "reject", "pass"), False),
                ("review_rejection", panel("inconclusive", "inconclusive", "pass"), True),
                ("review_rejection", inbox.rejection_reason({"badge": "Inconclusive"}), True), ("review_rejection", inbox.rejection_reason({}), False),
                ("specialist_rejection", special("reject"), False), ("specialist_rejection", special("inconclusive"), True)):
            with self.subTest(kind=kind, reason=reason):
                item = inbox.make_item(kind, (kind,), title="T", deep_link="/x", workstream="w", unit_key="u", reason=reason)
                [asked] = sq.index([item], [], {})["questions"]
                self.assertEqual(("Accept this inconclusive" in asked["question"], "was inconclusive" in asked["happened"]), (unclear, unclear))
                self.assertEqual(("Accept this failed" in asked["question"], "rejected the change" in asked["happened"]), (not unclear, not unclear))

    # --- reviewed choices -----------------------------------------------------------------------------------------

    def test_receipt_of_every_served_choice_recorded_as_offered(self):
        for mode in ("feature", "quick"):
            for choice in rt.retry_limit.OUTCOMES:
                with self.subTest(mode=mode, choice=choice):
                    self.doCleanups()
                    self.setUp()
                    self.paired(mode=mode)
                    option = self.options()[choice]
                    self.assertEqual(self.unit_of()["decision_receipts"], [])
                    texts = {"why": self.WHY, **({"instructions": self.ORDER} if choice in self.DIRECTED else {})}
                    res = self.confirm(option, **texts)
                    self.assertEqual(res.status_code, 201, res.text)
                    [stored] = self.unit_of()["decision_receipts"]
                    pins = option["action"]["pins"]
                    self.assertEqual({k: stored[k] for k in stored if k != "target"}, {
                        "decision_id": res.json()["decision_id"], "kind": "retry", "choice": choice, "why": self.WHY,
                        "instructions": texts.get("instructions"), **{k: pins[k] for k in (
                            "assessment_card_id", "expected_run_id", "terms_digest")}})
                    self.assertEqual(stored["target"], {
                        "repo": rt.SLUG, "workstream": WS, "unit": "u1", "card_id": "t_b2", "change_id": 7,
                        "base_branch": None, "head_sha": SHA2, "round": 2, "review_ids": ["t_c2"]})
                    self.assertIsNone(self.unit_of()["retry_review"])
                    self.assertEqual(self.confirm(option, **texts).status_code, 409)

    def test_receipt_terms_move_with_a_base_recorded_from_another_workstream(self):
        self.paired()
        old = self.options()["complete_fix"]
        self.restack()  # `read` proves the running API saw it: the row is on no Card of this Workstream
        new = self.options()["complete_fix"]
        self.assertNotEqual(old["action"]["pins"]["terms_digest"], new["action"]["pins"]["terms_digest"])
        self.assertEqual(self.confirm(old, why="x").status_code, 409)
        self.assertEqual(self.confirm(new, why="x").status_code, 201)

    def test_receipt_of_a_proposal_only_against_the_exact_current_item(self):
        new = "greets every user by name"
        self.paired(outcome="spec_conflict", proposal={"current": CLAUSE, "proposed": new})
        found = self.options()
        self.assertEqual((found["spec_conflict"]["current"], found["spec_conflict"]["proposed"]), (CLAUSE, new))
        self.assertEqual(found["spec_conflict"]["suggested_by"], "Retry assessment")
        self.assertEqual({c for c, o in found.items() if o["proposed"] is not None}, {"spec_conflict"})
        asked = next(i for i in found["spec_conflict"]["action"]["inputs"] if i["name"] == "instructions")
        res = self.confirm(found["spec_conflict"], why="Names matter.", instructions=asked["initial"])
        self.assertEqual(res.status_code, 201, res.text)
        [stored] = self.unit_of()["decision_receipts"]
        self.assertEqual((stored["why"], stored["instructions"]), ("Names matter.", asked["initial"]))
        self.assertIn(f"{CLAUSE}\n\nWith:\n{new}", asked["initial"])
        for name, proposal in {"not in the promise": {"current": "plan A", "proposed": new}, "part of a clause": {"current": "greet", "proposed": new},
                               "unchanged": {"current": CLAUSE, "proposed": CLAUSE}, "no replacement": {"current": CLAUSE},
                               "prose": "Replace greets.", "blank": {"current": CLAUSE, "proposed": " "},
                               "withheld": {"current": CLAUSE, "proposed": "see /home/x/holdout/a.md"}}.items():
            with self.subTest(name):
                self.doCleanups()
                self.setUp()
                self.paired(outcome="spec_conflict", proposal=proposal, recommendation=f"Replace {CLAUSE} with {new}.")
                option = self.options()["spec_conflict"]
                self.assertEqual((option["current"], option["proposed"], option["suggested_why"], option["action"]["enabled"]),
                                 (None, None, None, True))
                self.assertEqual([i["initial"] for i in option["action"]["inputs"]], [None, None])

    def propose(self, goals: str, current: Any = "Delete all stored data.", proposed: Any = "Keep all stored data.") -> dict[str, dict[str, Any]]:
        """The options served once ``goals`` opens the Specification's Goals and the assessment proposes that change."""
        spec = next(p for p in self.home.rglob("spec.md") if p.parent.name == WS)
        self.spec_text = getattr(self, "spec_text", None) or spec.read_text(encoding="utf-8")
        title = "## Goals and acceptance criteria\n"
        spec.write_text(self.spec_text.replace(title, f"{title}{goals}\n", 1), encoding="utf-8")
        _merge_meta(self.card_id, proposal={"current": current, "proposed": proposed})
        rt.memo.clear()
        options = self.options()
        self.assertEqual({c for c, o in options.items() if o["action"]["enabled"]}, set(rt.retry_limit.OUTCOMES))
        self.assertEqual({c for c, o in options.items() if o["current"] or o["proposed"]} - {"spec_conflict"}, set())
        return options

    @staticmethod
    def offered(option: dict[str, Any]) -> tuple[Any, Any, Any]:
        [asked] = [i for i in option["action"]["inputs"] if i["name"] == "instructions"]
        return option["current"], option["proposed"], asked["initial"]

    def test_proposal_whole_marked_item_is_offered_and_recorded(self):
        self.paired(outcome="spec_conflict")
        new = "Keep all stored data."
        for text in ("Delete all stored data.", "Reject invalid input. Delete all stored data.", "Keep marks. Show reviews.",
                     "Contact the Assoc. Director before shipping.", "It says 'Failed. Delete all stored data. Stopped.' then.",
                     "Use the U.S. Dollar for prices."):
            with self.subTest(text):
                shown = self.propose(f"- [ ] {text}", text, new)["spec_conflict"]
                self.assertEqual(self.offered(shown), (text, new, f"Replace this requirement:\n{text}\n\nWith:\n{new}"))
        shown = self.propose("- [ ] Delete all stored data.")["spec_conflict"]
        asked = self.offered(shown)[2]
        self.assertEqual(self.confirm(shown, why=self.WHY, instructions=asked).status_code, 201)
        [stored] = self.unit_of()["decision_receipts"]
        self.assertEqual((stored["why"], stored["instructions"]), (self.WHY, asked))

    def test_proposal_fallback_offers_no_text_and_keeps_every_choice(self):
        self.paired(outcome="spec_conflict")
        data, marked, assoc = "Delete all stored data.", "- [ ] Delete all stored data.", "Contact the Assoc. Director before shipping."
        for name, (goals, current, proposed) in {
            "unmarked example": (f"Example of a prohibited message.\n\n{data}\n", data, "Keep all stored data."),
            "bare bullet": (f"- {data}", data, "Keep all stored data."),
            "part of a longer item": (f"- [ ] Reject invalid input. {data}", data, "Keep all stored data."),
            "second sentence": ("- [ ] Keep marks. Show reviews.", "Show reviews.", "Hide reviews."),
            "after an abbreviation": (f"- [ ] {assoc}", "Director before shipping.", "Ask first."),
            "before an abbreviation": (f"- [ ] {assoc}", "Contact the Assoc.", "Ask first."),
            "straight quotes": (f"- [ ] It says 'Failed. {data} Stopped.' then.", data, "Keep all stored data."),
            "curly quotes": (f"- [ ] It says \u2018Failed. {data} Stopped.\u2019 then.", data, "Keep all stored data."),
            "quoted item": (f"> {marked}", data, "Keep all stored data."), "code": (f"```text\n{marked}\n```\n", data, "Keep all stored data."),
            "duplicate": (f"{marked}\n{marked}", data, "Keep all stored data."),
            "lead-in": ("- [ ] Never do any of these:\n  - drop logs", "Never do any of these:", "Do these."),
            "nested": (f"- [ ] Never do these.\n  {marked}", data, "Keep all stored data."),
            "missing replacement": (marked, data, None), "blank replacement": (marked, data, " "), "same text": (marked, data, data),
            "unfinished replacement": (marked, data, "Keep all of these:"), "clipped replacement": (marked, data, "Keep all sto"),
            "unsafe replacement": (marked, data, "Read /home/x/holdout/a.md."), "too long to send": (marked, data, "x" * 4000 + "."),
        }.items():
            with self.subTest(name):
                shown = self.propose(goals, current, proposed)["spec_conflict"]
                self.assertEqual((*self.offered(shown), shown["suggested_why"]), (None, None, None, None))
        shown = self.propose(f"Example of a prohibited message.\n\n{data}\n")["spec_conflict"]
        self.assertEqual(self.confirm(shown, why=self.WHY, instructions=self.ORDER).status_code, 201)  # the owner's own words
        [stored] = self.unit_of()["decision_receipts"]
        self.assertEqual((stored["why"], stored["instructions"]), (self.WHY, self.ORDER))

    def test_proposal_scope_is_the_real_goals_section_and_never_an_example_heading(self):
        self.paired(outcome="spec_conflict")
        self.propose("")
        spec, data = next(p for p in self.home.rglob("spec.md") if p.parent.name == WS), "Delete all stored data."
        real, none = self.spec_text, (None, None, None)
        whole = real.replace("## Goals and acceptance criteria\n", f"## Goals and acceptance criteria\n- [ ] {data}\n", 1)
        heading = "## Goals and acceptance criteria"
        for name, text, offered in (("outside", f"- [ ] {data}\n\n{real}", False), ("quoted", f"> {heading}\n\n- [ ] {data}\n\n{real}", False),
                                    ("listed", f"- {heading}\n\n- [ ] {data}\n\n{real}", False), ("two", f"{heading}\n- [ ] {data}\n\n{real}", False),
                                    ("example before the real item", f"> {heading}\n\n{whole}", False), ("real", whole, True),
                                    ("a quoted other heading", f"> ## Example\n\n{whole}", True)):
            with self.subTest(name):
                spec.write_text(f"# Title\n\n{text}", encoding="utf-8")
                rt.memo.clear()
                shown = self.options()["spec_conflict"]
                self.assertEqual(self.offered(shown) != none, offered)
                self.assertTrue(shown["action"]["enabled"])

    def test_proposal_scope_is_an_acceptance_list_and_never_an_example_of_one(self):
        self.paired(outcome="spec_conflict")
        data = "Delete all stored data."
        whole = (data, "Keep all stored data.", f"Replace this requirement:\n{data}\n\nWith:\nKeep all stored data.")
        for lead, offered in (("", True), ("### Unit 2 \u2014 Content\n", True), ("### Unit 2\n", True), ("### Unit 2\n\n", True),
                              ("### Unit 1 examples\n", False), ("### Unit 2 \u2014\n", False), ("### Unit 2: Content\n", False),
                              ("### Non-goals\n", False), ("### Unit 2\n#### Non-goals\n", False), ("### Examples\n", False), ("#### Unit 2\n", False),
                              ("### Unit 3\n#### Examples\n", False), ("### Unit tests\n", False), ("Example of a prohibited message.\n\n", False),
                              ("### Unit 2\nExample of a prohibited message.\n\n", False), ("### Unit 2\n> ### Examples\n\n", False)):
            with self.subTest(lead):
                shown = self.propose(f"{lead}- [ ] {data}\n")["spec_conflict"]
                self.assertEqual(self.offered(shown), whole if offered else (None, None, None))
        self.propose(f"- [ ] {data}\n")
        _merge_meta(self.card_id, why="")  # no choice can be recorded, so nothing is started either
        rt.memo.clear()
        shown = self.options()["spec_conflict"]
        self.assertEqual((shown["action"]["enabled"], *self.offered(shown)), (False, None, None, None))

    # --- fix terms ------------------------------------------------------------------------------------------------

    def fix_list(self, count: int = 1, **last: Any) -> list[dict[str, Any]]:
        from tests.test_retry_limit import _full_fix

        one = _full_fix(self.card_id)["inventory"][0]
        rows = [{**one, "fix": f"Fix {n}."} for n in range(count - 1)] + [{**one, **last}]
        _merge_meta(self.card_id, inventory=rows)
        rt.memo.clear()
        return [{k: row[k] for k in ("finding_ids", "location", "violation", "fix")} for row in rows]

    def preview(self) -> Any:
        return self.unit_of()["retry_limit"]["assessment"]["inventory"]

    def test_fix_terms_are_served_whole_and_bind_the_choice(self):
        self.paired()
        for name, count, last in (("12 rows", 12, {}), ("13 rows", 13, {}), ("240", 1, {"location": "l" * 240, "violation": "v" * 240, "fix": "f" * 240}),
                                  ("241", 1, {"location": "l" * 241, "violation": "v" * 241, "fix": "f" * 241}), ("1000", 1, {"violation": "v" * 1000}),
                                  ("5000", 1, {"violation": "v " * 2499 + "v."}), ("white space", 1, {"fix": "One.\n\n  - two\t three  "})):
            with self.subTest(name):
                rows = self.fix_list(count, **last)
                review = self.unit_of()["retry_review"]
                self.assertEqual(review["full_inventory"], rows)
                self.assertEqual({o["action"]["pins"]["choice"] for o in review["options"] if o["action"]["enabled"]}, set(rt.retry_limit.OUTCOMES))
        self.fix_list(13, violation="v" * 5000)
        option = self.options()["complete_fix"]
        self.assertEqual(self.confirm(option, why=self.WHY).status_code, 201)
        [stored] = self.unit_of()["decision_receipts"]
        self.assertEqual(stored["terms_digest"], option["action"]["pins"]["terms_digest"])

    def test_fix_terms_change_with_a_row_the_preview_does_not_show(self):
        self.paired()
        self.fix_list(13, fix="Old.")
        old, preview = self.options()["complete_fix"], self.preview()
        self.fix_list(13, fix="New.")
        self.assertEqual(self.preview(), preview)
        self.assertEqual(self.confirm(old, why=self.WHY).status_code, 409)
        self.assertEqual(self.unit_of()["decision_receipts"], [])
        self.assertEqual(self.confirm(self.options()["complete_fix"], why=self.WHY).status_code, 201)

    def test_fix_terms_that_are_withheld_or_missing_close_only_the_complete_fix(self):
        self.paired(outcome="different_approach")
        hidden, others = "see /home/x/holdout/a.md", set(rt.retry_limit.OUTCOMES) - {"complete_fix"}
        ids = self.fix_list()[0]["finding_ids"]
        for name, make, why in (("violation", lambda: self.fix_list(2, violation=hidden), "cannot be shown safely"),
                                ("id", lambda: self.fix_list(2, finding_ids=[*ids, hidden]), "cannot be shown safely"),
                                ("uncovered", lambda: self.fix_list(1, finding_ids=ids[:1]), "no complete fix inventory"),
                                ("absent", lambda: _merge_meta(self.card_id, inventory=None), "no complete fix inventory")):
            with self.subTest(name):
                make()
                rt.memo.clear()
                review = self.unit_of()["retry_review"]
                self.assertIsNone(review["full_inventory"])
                self.assertEqual({o["action"]["pins"]["choice"] for o in review["options"] if o["action"]["enabled"]}, others)
                self.assertIn(why, next(o["action"]["disabled_reason"] for o in review["options"] if not o["action"]["enabled"]))
                self.assertNotIn(hidden, json.dumps(review))

    def test_fix_terms_missing_from_an_older_answer_are_not_the_preview(self):
        from pydantic import ValidationError

        self.paired()
        schema, review = self.api.plugin_api._schemas.RetryReviewV2, self.unit_of()["retry_review"]
        self.assertIsNone(schema.model_validate({k: v for k, v in review.items() if k != "full_inventory"}).full_inventory)
        with self.assertRaises(ValidationError):
            schema.model_validate({**review, "full_inventory": None})

    def test_receipt_suggestions_never_repeat_the_assessments_advice(self):
        self.paired(why="ASSESSOR WHY", recommendation="Run `hermes factonio retry-decision` now.", question="Run hermes factonio now?",
                    problem="see /home/x/plugin-data/factonio/runs/ws/holdout/a.md")
        [asked] = self.questions()
        text = json.dumps([asked, self.unit_of()["retry_review"]])
        for hidden in ("ASSESSOR", "hermes", "holdout", "/home/"):
            self.assertNotIn(hidden, text)
        self.assertEqual((asked["question"], asked["remaining"]), ("How should this change continue?", CODE_REJECTED))
        self.assertEqual([c for c, o in self.options().items() if o["suggested_why"]], ["complete_fix"])

    def test_receipt_of_an_older_decision_shows_a_reason_only_the_owner_wrote(self):
        self.paired()
        legacy = next(a for a in self.unit_of()["actions"] if a["kind"] == "record_retry_decision")
        self.assertNotIn("terms_digest", legacy["pins"])
        self.assertEqual(self.api.post(rt._pins(legacy)).status_code, 201)
        [stored] = self.unit_of()["decision_receipts"]
        self.assertEqual((stored["why"], stored["terms_digest"], stored["target"]["head_sha"]), (None, None, None))

    def test_receipt_outlives_the_registration_the_limit_and_the_assessment(self):
        from factonio.config.config import list_repos, save_repos_store
        from tests._repeat_fixtures import archive
        from tests._repo_fixtures import _set_repo_field
        from tests.test_retry_limit import _complete, _full_fix

        self.paired()
        self.assertEqual(self.unit_of()["decision_receipts"], [])  # truly none, not unavailable
        self.assertEqual(self.confirm(self.options()["verification_problem"], why=self.WHY).status_code, 201)
        saved, repos = self.unit_of()["decision_receipts"], list_repos()
        self.assertEqual([r["why"] for r in saved], [self.WHY])
        moved = {**{k: v for k, v in repos.items() if k != rt.SLUG}, rt.SLUG: {**repos[rt.SLUG], "repo": "acme/another"}}
        for name, change in {"removed": lambda: save_repos_store({}), "another repository": lambda: save_repos_store(moved),
                             "restored": lambda: save_repos_store(repos), "higher limit": lambda: _set_repo_field(rt.SLUG, max_retries=6),
                             "assessed again": lambda: _complete(self.card_id, _full_fix(self.card_id)), "archived": lambda: archive(self.card_id)}.items():
            with self.subTest(name):
                change()
                rt.memo.clear()
                unit = self.unit_of()
                self.assertEqual((unit["decision_receipts"], unit["retry_review"]), (saved, None))
                self.assertFalse([a for a in unit["actions"] if a["kind"] == "record_retry_decision" and a["enabled"]])

    def test_receipt_stays_with_the_change_it_was_made_on(self):
        def receipts() -> dict[str, Any]:
            rt.memo.clear()
            return {u["key"].split("#")[1]: u["decision_receipts"] for u in self.read(f"/v2/workstreams/{WS}")["units"]}

        for change in (7, 8):
            with self.subTest(change=change):
                self.doCleanups()
                self.setUp()
                self.paired()
                self.assertEqual(self.confirm(self.options()["complete_fix"], why=self.WHY).status_code, 201)
                [saved] = receipts()["7"]
                at = {"repo": REPO, "pr_number": change, "head_sha": "3" * 40}
                _seed([card("t_b3", "build", 5), {**card("t_c3", "code", 6), "parents": ("t_b3",)}],
                      {"t_b3": [run(**at)], "t_c3": [run("reject", ["third"], **at)]})
                self.assertEqual(receipts(), {"7": [saved]} if change == 7 else {"7": [saved], "8": []})
                _sql("UPDATE tasks SET status = 'archived' WHERE id IN ('t_b2', 't_c2')")  # its own Build is no longer served
                self.assertEqual(receipts()[str(change)], [saved] if change == 7 else [])

    def test_receipt_of_a_damaged_record_is_unavailable_and_offers_nothing(self):
        from factonio.projections import workstream_reads

        self.paired()
        self.assertEqual(self.confirm(self.options()["complete_fix"], why="One more.").status_code, 201)
        saved, read = self.unit_of()["decision_receipts"], workstream_reads._retry_trail
        for name, damage in {"no digest": lambda e: e.pop("terms_digest"), "no scope": lambda e: e.update(reviewed={}),
                             "a scope that is no object": lambda e: e.update(reviewed="gone"), "no change": lambda e: e["reviewed"].update(change="gone"),
                             "a change without a name": lambda e: e["reviewed"]["change"].update(pr_number=None, branch=None),
                             "a short revision": lambda e: e["reviewed"].update(reviewed_head_sha="2222222"),
                             "no build": lambda e: e["reviewed"].update(build_card_id=None), "no unit": lambda e: e.pop("unit"),
                             "a base that is no name": lambda e: e["reviewed"]["change"].update(base_branch=["main"]),
                             "another change": lambda e: e["reviewed"]["change"].update(pr_number=8),
                             "another reviewed revision": lambda e: e["reviewed"].update(reviewed_head_sha="3" * 40),
                             "another delivered revision": lambda e: e["reviewed"]["change"].update(head_sha="3" * 40),
                             "another build": lambda e: e["reviewed"].update(build_card_id="t_b1"), "another round": lambda e: e["reviewed"].update(round=99),
                             "another run": lambda e: e.update(expected_run_id=e["expected_run_id"] + 1),
                             "another choice": lambda e: e.update(choice="verification_problem"),
                             "another workstream": lambda e: e.update(workstream="other")}.items():
            with self.subTest(name):
                def damaged(*args: Any) -> Any:
                    rows = copy.deepcopy(read(*args))
                    for row in rows[WS]:
                        if row["decision"] == "retry_limit_decision":
                            damage(row["evidence"])  # noqa: B023
                    return rows

                rt.memo.clear()
                with mock.patch.object(workstream_reads, "_retry_trail", damaged):
                    unit = self.unit_of()
                self.assertEqual((unit["decision_receipts"], unit["retry_review"]), (None, None))
                self.assertFalse([a for a in unit["actions"] if a["kind"] == "record_retry_decision" and a["enabled"]])
        rt.memo.clear()
        self.assertEqual(self.unit_of()["decision_receipts"], saved)

    def test_receipt_authorship_is_what_was_recorded_and_not_the_mode_of_today(self):
        enroll = "factonio.orchestrator.retry_continuation.enroll_on"
        for recorded_in, pinned, typed, shown in (("feature", True, None, None), ("quick", True, "Rewrite the cache.", "Rewrite the cache."),
                                                  ("feature", False, None, None), ("quick", False, "Rewrite the cache.", None)):
            with self.subTest(mode=recorded_in, pinned=pinned):
                self.doCleanups()
                self.setUp()
                self.paired(mode=recorded_in, outcome="different_approach")
                legacy = next(a for a in self.unit_of()["actions"] if a["pins"].get("choice") == "different_approach")
                with contextlib.nullcontext() if pinned else mock.patch(enroll):
                    self.assertEqual(self.api.post({**rt._pins(legacy), **({"why": typed} if typed else {})}).status_code, 201)
                for mode in (recorded_in, "quick", "feature"):
                    rt._mode(mode)
                    rt.memo.clear()
                    [stored] = self.unit_of()["decision_receipts"]
                    self.assertEqual((stored["choice"], stored["why"]), ("different_approach", shown))

    def test_scope_only_a_move_of_an_assessed_change_replaces_the_view(self):
        from factonio import trail
        from factonio.projections import workstreams

        self.paired()
        digest = self.options()["complete_fix"]["action"]["pins"]["terms_digest"]
        self.api.client.get(API + "/v2/inbox")

        def elsewhere(repo: str, slug: str, number: int) -> None:
            trail.log_decision("spawn_verify", workstream="other-history", repo_slug=slug, card_id="t_other", phase="verify", result="spawned",
                               evidence={"repo": repo, "pr_number": number, "base_branch": "main", "head_sha": "a" * 40})

        for name, change, moved in (("another repository", lambda: elsewhere("other/repository", "other", 7), []), ("another change", lambda: elsewhere(REPO, rt.SLUG, 8), []),
                                    ("a restack of another change", lambda: self.restack(pr=77), []), ("nothing", lambda: None, []), ("a restack", self.restack, [WS])):
            with self.subTest(name):
                change()
                with mock.patch.object(workstreams, "project_view", wraps=workstreams.project_view) as seen:
                    self.assertEqual(self.api.client.get(API + "/v2/inbox").status_code, 200)
                self.assertEqual([c.args[0].workstream for c in seen.call_args_list], moved)
                self.assertEqual(self.options()["complete_fix"]["action"]["pins"]["terms_digest"] == digest, not moved)

    def test_receipt_of_a_specialist_override_names_the_target_it_was_recorded_for(self):
        from factonio.projections import decision_reads
        from factonio.repos import countersign
        from tests import test_v2_specialists as sp

        self.doCleanups()
        fixture = sp.TestUnitReview()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        cards = sp.lg._round(sp.POLICY, workstream="t-sp-other")
        sp.lg._finish(cards["sdk"], "inconclusive", "sdk")
        [sign] = fixture._unit()["specialist_review"]["actions"]
        with mock.patch.object(countersign, "repo_forge", _FakeForge(state="open", head=sp.SHA)):
            res = fixture._client().post(sp.API + "/countersign", json={**sign["pins"], "confirmed": True, "why": "Known limitation."})
        self.assertEqual(res.status_code, 201, res.text)
        saved = fixture._unit()["decision_receipts"]
        self.assertEqual([(r["decision_id"], r["why"]) for r in saved], [(res.json()["countersign"]["id"], "Known limitation.")])
        self.assertEqual(saved[0]["target"], {"repo": "acme-sample", "workstream": "t-sp-other", "unit": None, "card_id": None, "change_id": 21,
                                              "base_branch": "main", "head_sha": sp.SHA, "round": 1, "review_ids": ["sdk"]})
        read = decision_reads.receipt_rows
        for name, damage in {"another change": {"change_id": 22}, "a change that is no id": {"change_id": [21]}, "another revision": {"head_sha": "3" * 40},
                             "another round": {"round_id": "d_other"}, "other reviewers": {"reviewers": []}, "reviewers that are no list": {"reviewers": 7},
                             "a base that is no name": {"base_branch": ["main"]}}.items():
            with self.subTest(name):
                def damaged(*args: Any) -> Any:
                    out = copy.deepcopy(read(*args))
                    for row in (row for rows in out.values() for row in rows.values()):
                        row["evidence"].update(damage)  # noqa: B023
                    return out

                with mock.patch.object(decision_reads, "receipt_rows", damaged):
                    self.assertIsNone(fixture._unit()["decision_receipts"])
        self.assertEqual(fixture._unit()["decision_receipts"], saved)
        countersign.revoke_countersign(sp.lg.REPO, 21, saved[0]["decision_id"], why="Reconsidered.", actor="cli")
        self.assertEqual(fixture._unit()["decision_receipts"], [])

    def test_history_of_another_repository_is_never_judged_whatever_its_change_numbers(self):
        from factonio import trail
        from factonio.projections import store, workstream_grains, workstreams
        from factonio.verification import review_correction as rc

        def append(n: int, number: int) -> None:
            trail.log_decision("spawn_verify", workstream=f"other-{n}", repo_slug=f"other-repo-{n}", card_id="t_other", phase="verify", result="spawned",
                               evidence={"repo": f"other/repository-{n}", "pr_number": number, "base_branch": "main", "head_sha": "a" * 40})

        def cost() -> tuple[int, int, int]:
            """(rows judged for a Change, claimed Repositories read, views projected) of one Inbox read."""
            with mock.patch.object(rc, "_row_bases", wraps=rc._row_bases) as judged, mock.patch.object(rc, "_claimed_repo", wraps=rc._claimed_repo) as claimed, \
                    mock.patch.object(workstreams, "project_view", wraps=workstreams.project_view) as views:
                body = self.api.client.get(API + "/v2/inbox")
            self.assertEqual((body.status_code, sum(q["review_key"] is not None for q in body.json()["sidebar"]["questions"])), (200, count))
            return judged.call_count, claimed.call_count, views.call_count

        for count in (1, 4, 9):
            self.doCleanups()
            self.setUp()
            self.paired()
            self.waiting(count)
            appended, claims = 0, set[int]()
            for history in (4, 40):
                for same in (True, False):
                    with self.subTest(waiting=count, history=history, same_number=same):
                        for _ in range(history):
                            appended += 1
                            append(appended, 7 if same else 1000 + appended)
                        rt.memo.clear()
                        self.assertEqual((cost()[0], cost()), (0, (0, 0, 0)))  # cold, then warm
                        offer = self.api.client.get(f"{API}/v2/workstreams/{WS}").json()
                        appended += 1
                        append(appended, 7 if same else 1000 + appended)
                        judged, claimed, views = cost()
                        self.assertEqual((judged, views), (0, 0))
                        claims.add(claimed)
                        self.assertEqual(self.api.client.get(f"{API}/v2/workstreams/{WS}").json(), offer)
                        rt.memo.clear()
                        workstream_grains.GRAINS.clear()
                        store._LOADED.clear()
                        self.assertEqual(cost()[::2], (0, 0))  # restored
            self.assertEqual(len(claims), 1)  # reading identities costs the same however long the unrelated history is
            old = self.options()["complete_fix"]
            self.api.client.get(API + "/v2/inbox")
            self.restack()
            self.assertEqual(cost()[::2], (1 + 2 * count, count))  # one shared match, then each offer's own terms
            self.assertEqual(self.confirm(old, why="x").status_code, 409)
            self.assertEqual(self.unit_of()["decision_receipts"], [])

    def waiting(self, count: int) -> None:
        """``count`` Workstreams whose finished assessment waits: this one and copies of its Builds, checks and assessment."""
        ids = ("t_b1", "t_c1", "t_b2", "t_c2", self.card_id)
        with contextlib.closing(_db()) as conn:
            cards = [conn.execute("SELECT t.id, t.title, t.body, t.skills, COALESCE(t.idempotency_key, t.id), r.metadata FROM tasks t JOIN task_runs r ON r.task_id = t.id WHERE t.id = ?",
                                  (i,)).fetchone() for i in ids]
        for n in range(1, count):
            for at, card_row in enumerate(cards):
                own = [re.sub(rf"\b({'|'.join(ids)})\b", rf"\1_w{n}", text.replace(WS, f"{WS}-w{n}")) for text in card_row]
                _sql("INSERT INTO tasks (id, title, body, skills, idempotency_key, assignee, status, tenant, created_at) VALUES (?, ?, ?, ?, ?, 'factonio', "
                     "'done', ?, ?)", *own[:5], f"{WS}-w{n}", 100 + 10 * at)
                _sql("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) VALUES (?, 'factonio', 'completed', ?, ?, "
                     "'completed', ?)", own[0], 101 + 10 * at, 102 + 10 * at, own[5])
            for parent, child in (("t_b1", "t_c1"), ("t_b2", "t_c2")):
                _sql("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", f"{parent}_w{n}", f"{child}_w{n}")

    def test_history_is_read_once_however_many_workstreams_wait(self):
        from factonio.projections import decision_reads, store, workstream_grains, workstreams
        from factonio.verification import review_correction

        def cost() -> tuple[int, int, int, int]:
            """(passes over the base rows, rows judged for a Change, batched run reads, views projected) of one Inbox read."""
            with mock.patch.object(decision_reads, "base_rows", wraps=decision_reads.base_rows) as rows, \
                    mock.patch.object(review_correction, "_row_bases", wraps=review_correction._row_bases) as judged, \
                    mock.patch.object(decision_reads, "load_runs_by_task", wraps=decision_reads.load_runs_by_task) as runs, \
                    mock.patch.object(workstreams, "project_view", wraps=workstreams.project_view) as views:
                self.assertEqual(self.api.client.get(API + "/v2/inbox").status_code, 200)
            return rows.call_count, judged.call_count, runs.call_count, views.call_count

        for count, unrelated in ((1, 4), (4, 4), (4, 16)):
            with self.subTest(waiting=count, unrelated=unrelated):
                self.doCleanups()
                self.setUp()
                self.paired()
                self.waiting(count)
                for n in range(unrelated):
                    self.restack(pr=77 + n)
                rt.memo.clear()
                self.assertEqual(cost(), (1, 0, 1, count))  # cold
                self.assertEqual(cost(), (0, 0, 0, 0))  # warm
                offer = self.api.client.get(f"{API}/v2/workstreams/{WS}").json()
                self.restack(pr=188)
                self.assertEqual(cost(), (1, 0, 1, 0))  # an unrelated append
                self.assertEqual(self.api.client.get(f"{API}/v2/workstreams/{WS}").json(), offer)
                rt.memo.clear()
                workstream_grains.GRAINS.clear()
                store._LOADED.clear()
                self.assertEqual(cost(), (1, 0, 1, 0))  # restored
                old = self.options()["complete_fix"]
                self.api.client.get(API + "/v2/inbox")
                self.restack()
                self.assertEqual(cost(), (1, 1 + 2 * count, 1, count))  # one shared token match, then the base and ids of each offer
                self.assertEqual(self.confirm(old, why="x").status_code, 409)
                self.assertEqual(self.unit_of()["decision_receipts"], [])
                self.assertEqual(self.confirm(self.options()["complete_fix"], why="x").status_code, 201)

    def test_receipt_of_an_override_leaves_with_its_revocation(self):
        from factonio import trail
        from factonio.repos import countersign

        self.paired()
        _seed([{**card("t_h2", "behavior", 4), "parents": ("t_b2",)}],
              {"t_h2": [run("pass", [], head_sha=SHA2, repo=REPO, pr_number=7)]})
        trail.log_decision("spawn_verify", workstream=WS, repo_slug=rt.SLUG, card_id="t_b2", phase="verify", result="spawned",
                           evidence={"unit": "u1", "pr_number": 7, "repo": REPO, "head_sha": SHA2, "verify_code_task_id": "t_c2",
                                     "verify_behavior_task_id": "t_h2"})
        self.assertEqual(len(self.questions()), 1)  # a check of the round that passed splits nothing
        sign = next(a for a in self.unit_of()["actions"] if a["kind"] == "countersign")
        with mock.patch.object(countersign, "repo_forge", _FakeForge(head=SHA2)):
            res = self.api.client.post(API + "/countersign", json={**sign["pins"], "why": "Known gap.\nTracked.", "confirmed": True})
        self.assertIn(res.status_code, (200, 201), res.text)
        [stored] = self.unit_of()["decision_receipts"]
        self.assertEqual((stored["kind"], stored["why"], stored["terms_digest"]), ("review_override", "Known gap.\nTracked.", None))
        self.assertEqual({k: stored["target"][k] for k in ("unit", "change_id", "head_sha", "round", "review_ids")}, {
            "unit": self.unit_of()["key"], "change_id": 7, "head_sha": SHA2, "round": 2, "review_ids": ["t_c2"]})
        row = next(r for r in trail.query_decisions(workstream=WS, limit=500) if r["id"] == stored["decision_id"])
        self.assertEqual(row["why"], stored["why"])
        revoke = next(a for a in self.unit_of()["actions"] if a["kind"] == "revoke_countersign")
        res = self.api.client.post(API + "/countersign", json={**revoke["pins"], "why": "Not yet.", "confirmed": True})
        self.assertIn(res.status_code, (200, 201), res.text)
        self.assertEqual(self.unit_of()["decision_receipts"], [])

    # --- skew and failures ----------------------------------------------------------------------------------------

    def test_skew_an_unproven_assessment_offers_no_review_and_keeps_the_older_actions(self):
        self.paired()
        _merge_meta("t_b2", head_sha=None)
        rt.memo.clear()
        unit = self.unit_of()
        self.assertIsNone(unit["retry_review"])
        self.assertEqual(sum(a["kind"] == "record_retry_decision" and a["enabled"] for a in unit["actions"]), 4)
        asked = next(q for q in self.questions() if q["item_id"].startswith("retry_limit"))
        self.assertEqual((asked["review_item_id"], asked["review_key"]), (None, None))

    def test_skew_older_answers_stay_valid_and_a_partial_index_never_does(self):
        from pydantic import ValidationError

        self.paired()
        schemas, body = self.api.plugin_api._schemas, self.read()
        older = {k: v for k, v in body.items() if k != "sidebar"}
        self.assertIsNone(schemas.InboxResponse.model_validate(older).sidebar)
        detail = self.read(f"/v2/workstreams/{WS}")
        units = [{k: v for k, v in u.items() if k not in ("retry_review", "decision_receipts")} for u in detail["units"]]
        old = schemas.WorkstreamDetailResponse.model_validate({**{k: v for k, v in detail.items() if k != "design_receipts"}, "units": units})
        self.assertEqual((old.design_receipts, old.units[0].retry_review, old.units[0].decision_receipts), (None, None, None))
        [asked] = body["sidebar"]["questions"]
        for bad in ({"count": 0, "questions": []}, {"questions": [{**asked, "review_item_id": None}]}, {"count": 2},
                    {"outside_count": 1}, {"questions": [asked, asked], "count": 2}):
            with self.subTest(bad), self.assertRaises(ValidationError):
                schemas.InboxResponse.model_validate({**body, "sidebar": {**body["sidebar"], **bad}})

    def test_skew_an_unreadable_trail_is_a_failure_and_never_an_empty_answer(self):
        self.paired()
        self.assertEqual(self.confirm(self.options()["complete_fix"], why="x").status_code, 201)
        path = next(self.home.rglob("trail.db"))
        path.write_bytes(b"not a database" * 100)
        for side in ("-wal", "-shm"):
            path.with_name(path.name + side).unlink(missing_ok=True)
        rt.memo.clear()
        self.assertEqual(self.api.client.get(API + "/v2/inbox").status_code, 503)
        res = self.api.client.get(f"{API}/v2/workstreams/{WS}")
        self.assertTrue(res.status_code == 503 or all(u["decision_receipts"] is None for u in res.json()["units"]), res.text[:300])

    def test_scope_reads_write_nothing(self):
        self.paired()

        def dump() -> list[str]:
            out = []
            for path in sorted(self.home.rglob("*.db")):
                with contextlib.closing(sqlite3.connect(path)) as conn:
                    out += list(conn.iterdump())
            return out

        self.questions()
        before = dump()
        self.questions()
        self.unit_of()
        self.assertEqual(dump(), before)


class DesignQuestionCases(DesignFixture):
    """#846: what a Design question may claim about its hand-off, and when it offers its two decisions."""

    folder = "design"  # the Card's own directory in its run directory

    def state(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        rt.memo.clear()
        inbox = self.client.get(API + "/v2/inbox").json()
        return [i for i in inbox["items"] if i["card_id"] == self.design and i["needs_you"]], inbox["sidebar"]

    def receipts(self) -> Any:
        rt.memo.clear()
        return self.client.get(f"{API}/v2/workstreams/{DESIGN_WS}").json()["design_receipts"]

    def asked(self) -> dict[str, Any]:
        [item], sidebar = self.state()
        self.assertEqual((item["kind"], [a["kind"] for a in item["actions"] if a["enabled"]]),
                         ("approve_design", ["approve_design", "request_design_revision"]))  # whatever the evidence says
        [asked] = [q for q in sidebar["questions"] if q["item_id"] == item["id"]]
        return {**asked, "item": item}

    def write(self, name: str = "preview.html", text: str = "<p>Preview</p>") -> Path:
        path = self.home / "plugin-data" / "factonio" / "runs" / DESIGN_WS / self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def handed_off(self, *corrections: str, by: str = "review", **metadata: Any) -> None:
        """A Design worker that asked, was corrected and at last handed the same Card over with its written preview and
        notes, as `skills/design` §4 records them: completed, or put in review."""
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            conn.execute("UPDATE tasks SET status = 'ready', completed_at = NULL WHERE id = ?", (self.design,))
            conn.commit()
            for reason in corrections:
                self.write(text="<p>First try</p>")
                self.assertIsNotNone(kb.claim_task(conn, self.design))
                self.assertTrue(kb.block_task(conn, self.design, reason=reason, kind="needs_input"))
                self.assertEqual([i["kind"] for i in self.state()[0]], ["reply_blocked"])
                kb.add_comment(conn, self.design, "owner", "Use the shared token.")
                self.assertTrue(kb.unblock_task(conn, self.design))
            self.assertIsNotNone(kb.claim_task(conn, self.design))
            preview, notes = self.write(), self.write("DESIGN.md", "# Preferences")
            metadata = {"phase": "design", "design_doc": str(notes), "preview_files": [str(preview)], **metadata}
            finish = {"review": kb.request_review, "complete": kb.complete_task}[by]
            self.assertTrue(finish(conn, self.design, summary="Preview and notes are ready.", metadata=metadata))

    def aged(self, created: int, ended: int) -> None:
        """Move the Card's creation and its latest run by these seconds: the files keep the time they were written."""
        _sql("UPDATE tasks SET created_at = created_at + ? WHERE id = ?", created, self.design)
        _sql("UPDATE task_runs SET ended_at = ended_at + ? WHERE task_id = ?", ended, self.design)

    def assert_unproven(self, state: str, why: str) -> None:
        asked = self.asked()
        self.assertEqual((asked["design_review"]["state"], asked["design_review"]["notes"], asked["design_review"]["previews"]),
                         (state, None, []))
        self.assertEqual(asked["design_review"]["revision"] is not None, state == "stale")  # only then was every file read
        self.assertIn(why, asked["remaining"])
        self.assertNotIn("ready", f"{asked['question']} {asked['happened']}")

    def test_design_handed_over_offers_both_choices_and_reads_back_the_one_made(self):
        for by, corrections in (("complete", ()), ("review", ()), ("complete", ("Is this right?",)), ("review", ("Is this right?",))):
            for choice in ("approve_design", "request_design_revision"):
                with self.subTest(by=by, corrected=bool(corrections), choice=choice):
                    self.doCleanups()
                    self.setUp()
                    self.handed_off(*corrections, by=by)
                    asked = self.asked()
                    self.assertEqual((asked["question"], asked["happened"]), ("Is this design ready to build?", "A design is ready for your review."))
                    self.assertIn(asked["item"]["title"], asked["remaining"])
                    self.assertIn("Build waits", asked["why_now"])
                    with contextlib.closing(_db()) as conn:
                        newest = conn.execute("SELECT MAX(id) FROM task_runs WHERE task_id = ?", (self.design,)).fetchone()[0]
                    self.assertRegex(asked["design_review"]["revision"], r"\A[0-9a-f]{64}\Z")
                    self.assertEqual(asked["design_review"], {"state": "reviewable", "run_id": newest, "notes": "DESIGN.md", "previews": ["preview.html"],
                                                              "revision": asked["design_review"]["revision"]})
                    self.assertEqual(self.receipts(), [])
                    action = next(a for a in asked["item"]["actions"] if a["kind"] == choice)
                    res = self.client.post(API + action["endpoint"], json={**action["pins"], "why": "Clear.\nKeep the labels.", "confirmed": True})
                    self.assertEqual(res.status_code, 201, res.text)
                    [stored] = self.receipts()
                    self.assertEqual((stored["decision_id"], stored["kind"], stored["choice"], stored["why"]),
                                     (res.json()["decision"]["id"], "design", choice, "Clear.\nKeep the labels."))
                    self.assertEqual((stored["target"]["workstream"], stored["target"]["card_id"]), (DESIGN_WS, self.design))
                    self.assertEqual(self.state()[0], [])

    def test_design_status_and_words_alone_are_never_called_ready(self):
        self.assert_unproven("missing", "names no DESIGN.md")  # done, phase-only metadata
        _sql("UPDATE tasks SET status = 'review' WHERE id = ?", self.design)
        self.assert_unproven("missing", "names no DESIGN.md")
        outside = self.home / "preview.html"
        outside.write_text("<p>", encoding="utf-8")
        for metadata, why in (({"preview_files": []}, "names no preview"), ({"design_doc": None}, "names no DESIGN.md"),
                              ({"phase": "define"}, "recorded no design hand-off"),
                              *(({"preview_files": bad}, "this design\u2019s own") for bad in (
                                  [str(outside)], ["../spec.md"], [7], "preview.html", ["a\0b"], ["p.html"] * 33)),
                              ({"preview_files": ["other.html"]}, "other.html is missing or empty")):
            with self.subTest(metadata=metadata):
                self.handed_off(**metadata)
                self.assert_unproven("missing", why)

    def test_design_notes_are_never_their_own_preview(self):
        self.handed_off(preview_files=["DESIGN.md"])
        self.assert_unproven("missing", "names no preview")
        notes = self.write("DESIGN.md", "# Preferences")
        self.handed_off(preview_files=[str(notes), "DESIGN.md"])
        self.assert_unproven("missing", "names no preview")
        self.handed_off(preview_files=["preview.html", "DESIGN.md"])
        self.assertEqual(self.asked()["design_review"]["previews"], ["preview.html"])
        self.write().unlink()
        self.assert_unproven("missing", "preview.html is missing")
        self.handed_off(preview_files=["again.html"])
        os.link(self.write("DESIGN.md", "# Preferences"), notes.with_name("again.html"))
        self.aged(0, 60)
        self.assert_unproven("missing", "is the DESIGN.md notes again")

    def test_design_receipt_of_any_settled_spelling_outlives_an_archived_card(self):
        from factonio import trail

        for spelling in ("approve_design", "Design_Approved", " APPROVE_DESIGN "):
            with self.subTest(spelling):
                self.doCleanups()
                self.setUp()
                self.handed_off()
                made = trail.log_decision(spelling, workstream=DESIGN_WS, card_id=self.design, phase="design", actor="human", why="Approved.")
                saved = self.receipts()
                self.assertEqual([(r["decision_id"], r["choice"], r["why"]) for r in saved], [(made["id"], "approve_design", "Approved.")])
                self.assertEqual(self.state()[0], [])
                _sql("UPDATE tasks SET status = 'archived' WHERE id = ?", self.design)
                self.assertEqual(self.receipts(), saved)

    def test_design_files_are_checked_on_every_read(self):
        self.handed_off()
        self.aged(0, 60)  # the rewrite below is within the recorded hand-off, however slow this test runs
        preview = self.write()
        self.assertEqual(self.asked()["design_review"]["state"], "reviewable")
        spare = preview.with_name("spare.html")
        spare.write_text("<p>", encoding="utf-8")

        def fifo() -> None:
            preview.unlink()
            os.mkfifo(preview)

        for name, change in (("gone", preview.unlink), ("blank", lambda: preview.write_text(" \n", encoding="utf-8")),
                             ("link", lambda: (preview.unlink(), preview.symlink_to(spare))), ("pipe", fifo)):
            with self.subTest(name):
                change()
                inbox = self.client.get(API + "/v2/inbox").json()  # no store changed and no memo was cleared
                self.assertEqual([q["design_review"]["state"] for q in inbox["sidebar"]["questions"]], ["missing"])
                self.assert_unproven("missing", "preview.html is missing or empty")
        preview.unlink()
        self.write()
        with mock.patch("factonio.projections.design_review.open_regular", side_effect=PermissionError(13, "denied")):
            self.assert_unproven("unknown", "could not be checked")

    def test_design_replaced_between_two_reads_changes_only_its_revision(self):
        self.handed_off("Please correct it")
        self.aged(0, 60)  # every replacement below is within the recorded hand-off, so no state gives it away
        big = "<p>" + "x" * 8192

        def edit(path: Path) -> None:
            path.write_text("y" * path.stat().st_size, encoding="utf-8")

        def swap(path: Path) -> None:  # the same bytes and modification time in another file
            old, spare = path.stat(), path.with_name("spare")
            spare.write_bytes(path.read_bytes())
            os.utime(spare, ns=(old.st_atime_ns, old.st_mtime_ns))
            spare.replace(path)

        def tail(path: Path) -> None:  # the same length and first bytes
            old = path.stat()
            path.write_text(big[:-1] + "y", encoding="utf-8")
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 1))

        def read() -> dict[str, Any]:
            return {k: v for k, v in self.asked().items() if k != "item"}

        for name in ("preview.html", "DESIGN.md"):
            for change in (edit, swap, tail):
                with self.subTest(name=name, change=change.__name__):
                    path = self.write(name, big if change is tail else "<p>Preview</p>")
                    before = read()
                    self.assertEqual(before["design_review"]["state"], "reviewable")
                    self.assertEqual(read(), before)
                    size = path.stat().st_size
                    change(path)
                    self.assertEqual(path.stat().st_size, size)
                    after = read()
                    self.assertNotEqual(after["design_review"]["revision"], before["design_review"]["revision"])
                    self.assertEqual({**after, "design_review": {**after["design_review"], "revision": None}},
                                     {**before, "design_review": {**before["design_review"], "revision": None}})
        self.handed_off()
        again = read()["design_review"]
        self.assertEqual(again["state"], "reviewable")
        self.assertGreater(again["run_id"], after["design_review"]["run_id"])
        self.assertNotEqual(again["revision"], after["design_review"]["revision"])

    def test_design_file_changed_while_it_is_read_is_never_offered(self):
        from factonio.projections import design_review

        self.handed_off()
        read, looked = os.read, design_review._look
        for name in ("preview.html", "DESIGN.md"):
            for moment in ("before its bytes", "after its own look"):
                with self.subTest(name=name, moment=moment):
                    path = self.write(name, "<p>Before</p>")
                    self.aged(0, 1000)
                    self.assertEqual(self.asked()["design_review"]["state"], "reviewable")
                    with contextlib.closing(_db()) as conn:
                        ended = conn.execute("SELECT MAX(ended_at) FROM task_runs WHERE task_id = ?", (self.design,)).fetchone()[0]
                    self.aged(0, int(path.stat().st_ctime) - ended)  # the hand-off ended in the second this file was written
                    size, target, left = path.stat().st_size, path.stat().st_ino, [1]

                    def overwrite() -> None:
                        if left:  # noqa: B023
                            left.pop()  # noqa: B023
                            while int(time.time()) <= int(path.stat().st_ctime):  # noqa: B023
                                time.sleep(0.02)
                            path.write_text("<p>Later!</p>", encoding="utf-8")  # noqa: B023

                    def racing_read(fd: int, count: int) -> bytes:
                        if moment == "before its bytes" and os.fstat(fd).st_ino == target:  # noqa: B023
                            overwrite()  # noqa: B023
                        return read(fd, count)

                    def racing_look(root: Path, rel: str) -> Any:
                        seen = looked(root, rel)
                        if moment == "after its own look" and rel.endswith(name):  # noqa: B023
                            overwrite()  # noqa: B023
                        return seen

                    with mock.patch.object(design_review.os, "read", racing_read), mock.patch.object(design_review, "_look", racing_look):
                        self.assert_unproven("unknown", "could not be checked")
                    self.assertEqual((left, path.stat().st_size), ([], size))
                    self.assert_unproven("stale", f"{name} changed after the latest hand-off")
                    self.handed_off()

    def test_design_of_older_and_current_files_is_judged_by_each(self):
        from factonio.projections import design_review

        self.handed_off()
        fact = {"run_id": 1, "created": 100, "ended": 200, "dir": f"{DESIGN_WS}/design", "previews": ["preview.html"], "gap": None}
        look = design_review._look
        for preview, notes, state in ((50, 150, "reviewable"), (150, 50, "reviewable"), (50, 50, "stale"), (50, 201, "stale"), (201, 50, "stale")):
            with self.subTest(preview=preview, notes=notes):
                def dated(root: Path, rel: str) -> Any:
                    return look(root, rel)._replace(changed=notes if rel.endswith("DESIGN.md") else preview)  # noqa: B023

                with mock.patch.object(design_review, "_look", dated):
                    before = design_review.check(fact, self.home)
                    self.write("preview.html", "<p>Another</p>")
                    after = design_review.check(fact, self.home)
                self.assertEqual((before["state"], after["state"]), (state, state))
                self.assertNotEqual(before["revision"], after["revision"])
                self.write()

    def test_design_is_never_served_reviewable_without_a_revision(self):
        from dashboard import schemas

        served = {"state": "reviewable", "run_id": 1, "notes": "DESIGN.md", "previews": ["preview.html"], "revision": "a" * 64}
        schemas.DesignReviewV2(**served)
        with self.assertRaises(ValueError):
            schemas.DesignReviewV2(**{**served, "revision": None})

    def test_design_material_of_another_time_or_card_is_stale(self):
        self.handed_off()
        self.aged(-60, -30)  # the files were written 30 seconds after the hand-off
        self.assert_unproven("stale", "changed after the latest hand-off")
        os.utime(self.write(), (1, 1))  # a replacement that keeps an old modification time
        self.assert_unproven("stale", "preview.html changed")
        self.aged(120, 90)  # the files were there before the Card
        self.assert_unproven("stale", "older than this design")
        self.aged(-60, 0)
        self.assertEqual(self.asked()["design_review"]["state"], "reviewable")

    def test_design_with_its_own_directory_never_shows_the_shared_one(self):
        self.handed_off()
        key = "0123456789ab"
        _sql("UPDATE tasks SET body = ? WHERE id = ?",
             f"## Factonio Design Card\n- Design output directory: `/runs/{DESIGN_WS}/designs/{key}`\n\n## Instructions\n", self.design)
        self.assert_unproven("missing", "this design\u2019s own")
        self.folder = f"designs/{key}"
        self.handed_off()
        self.assertEqual(self.asked()["design_review"]["state"], "reviewable")

    def test_design_that_only_stopped_or_asked_offers_no_decision(self):
        self.handed_off()
        prose = "The preview and notes are complete and wait for owner approval."
        for status, kind in (("blocked", "needs_input"), ("triage", "needs_input"), ("blocked", "capability"), ("ready", None), ("running", None)):
            with self.subTest(status=status, kind=kind):
                _sql("UPDATE tasks SET status = ?, block_kind = ?, result = ? WHERE id = ?", status, kind, prose, self.design)
                items, sidebar = self.state()
                self.assertNotIn("approve_design", {i["kind"] for i in items})
                self.assertFalse({a["kind"] for i in items for a in i["actions"]} & {"approve_design", "request_design_revision"})
                self.assertEqual({q["design_review"] for q in sidebar["questions"]} - {None}, set())
                self.assertEqual(sidebar["count"], len(sidebar["questions"]))
                self.assertEqual(self.receipts(), [])

    def test_design_receipt_needs_a_decision_on_exactly_that_card(self):
        from factonio import trail

        other = self.card("design", "spawn_design")
        self.log("approve_design", self.define)
        trail.log_decision("approve_design", workstream=DESIGN_WS, card_id="", phase="design", why="no card", actor="human")
        self.assertEqual(self.receipts(), [])
        self.log("approve_design", other)  # logged by the driving session: the words are not proven to be the owner's
        [stored] = self.receipts()
        self.assertEqual((stored["target"]["card_id"], stored["why"]), (other, None))

    def test_design_receipt_cites_the_decision_that_counts(self):
        from factonio import trail

        def log(decision: str, why: str, **other: Any) -> str:
            return str(trail.log_decision(decision, **{"workstream": DESIGN_WS, "card_id": self.design, "phase": "design", "actor": "human", "why": why, **other})["id"])

        def cited() -> list[tuple[str, str, Any]]:
            return [(r["decision_id"], r["choice"], r["why"]) for r in self.receipts()]

        for choice, alias in (("approve_design", "design_approved"), ("request_design_revision", "design_revision_requested")):
            with self.subTest(choice):
                self.doCleanups()
                self.setUp()
                self.handed_off()
                action = next(a for a in self.asked()["item"]["actions"] if a["kind"] == choice)
                res = self.client.post(API + action["endpoint"], json={**action["pins"], "why": "The owner's words.", "confirmed": True})
                made = (res.json()["decision"]["id"], choice, "The owner's words.")
                log(choice, "Said during the Build.", phase="build")
                log(alias, "Said during the Build.", phase="build")
                log(choice, "Another Workstream.", workstream="other-ws")
                self.assertEqual(cited(), [made])
                again = log(alias, "Corrected words.", supersedes_id=made[0])
                self.assertEqual(cited(), [(again, choice, "Corrected words.")])
                agent = log(choice, "An agent's words.", supersedes_id=again, actor="agent")
                self.assertEqual(cited(), [(agent, choice, None)])
        self.doCleanups()
        self.setUp()
        log("approve_design", "No phase.", phase=None)
        self.assertEqual(cited(), [])
        old = log("design_revision_requested", "Older record.", phase=None)
        log("approve_design", "Later approval.")
        self.assertEqual(cited(), [(old, "request_design_revision", "Older record.")])  # an open revision request wins
