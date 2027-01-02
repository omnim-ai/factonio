"""One specialist rerun: what a request must say, what it costs, and that exactly one isolated Card starts for it."""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._mechanical_verify import _feature_repo, _git, _register_repo
from tests._repo_fixtures import _complete, _get_task, _set_repo_field, _task_count, build_records, complete_build, known_workstream
from tests.test_verify_panel import _cli, _tools

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.adapters.forges.github import GitHubForgeAdapter
from factonio.foundation.ports import ChangeBase, ForgeError
from factonio.metrics.retry_explanation import explain_retries
from factonio.verification import rerun_proof as rp
from factonio.verification import retry_assessment as ra
from factonio.verification import retry_charges as rc
from factonio.verification import rounds as rn
from factonio.verification import specialist_rerun as sr
from factonio.verification.panel_parts import stamps as ps

WS = "t-rerun"
UNIT = "u1"
SPECIALISTS = [
    {"id": "sdk", "name": "SDK", "role": "required", "brief": "SDK-BRIEF flag removed methods.", "model": None},
    {"id": "maint", "name": "Maintainability", "role": "advisory", "brief": "MAINT-BRIEF flag duplication.",
     "model": {"provider": "openai", "model": "gpt-5", "reasoning_effort": None}},
]
REQUEST: dict[str, Any] = {"repo": "acme/svc", "workstream": WS, "unit": UNIT, "change_id": 7, "reviewer_id": "sdk",
                           "round_id": "d_0123456789ab", "expected_attempt": 1, "why": "look again"}


def _row(unit: Optional[str] = UNIT, *, card: str = "t_r1", epoch: Optional[str] = None, ws: str = WS) -> dict[str, Any]:
    return {"workstream": ws, "card_id": card, "evidence": {"round": {"unit": unit}, "budget_epoch": epoch}}


def _task(cid: str, at: int, unit: Optional[str] = UNIT, *, body: str = "", phase: str = "build") -> dict[str, Any]:
    stamp = "" if unit is None else f"- Unit: `{unit}`\n"
    return {"id": cid, "title": f"[{phase}] {cid}", "body": stamp + body, "status": "done", "created_at": at, "tenant": WS,
            "workstream": WS, "skills": json.dumps([f"factonio:{phase}"]), "assignee": "factonio", "parents": ()}


def _history(tasks: list[dict[str, Any]], runs: dict[str, Any], records: rc.RetryRecords,
             attempts: tuple[str, ...] = ()) -> Any:
    """Place the fixture's delivered attempts and valid handoffs before the next Build."""
    from factonio.verification.review_record import specialist_errors
    from factonio.verification.panel import parse_unit_slug

    cards = {t["id"]: t for t in tasks if t["title"].startswith("[verify-specialist]")}
    if not cards or not any(t["title"].startswith("[verify-code]") for t in tasks):
        return build_records(tasks, runs, records=records)
    build, code = tasks[:2]
    ids = attempts or (next(iter(cards)),)
    head = "a" * 40
    at = next(t["created_at"] for t in reversed(tasks) if t["title"].startswith("[build]")) or 0
    reports: list[tuple[str, dict[str, Any] | None]] = []
    for cid in ids:
        report = None
        if cid in cards and cards[cid].get("unit", parse_unit_slug(cards[cid]["body"])) == UNIT:
            for run in runs.get(cid, []):
                if run["outcome"] != "completed" or not run["ended_at"] or run["ended_at"] > at:
                    continue
                meta = run["metadata"]
                facts = dict(json.loads(meta) if isinstance(meta, str) else meta)
                if facts["verdict"] == "reject":
                    facts["findings"] = ["Issue"]
                if not specialist_errors("specialist:sdk", head, facts):
                    report = facts
                    break
        reports.append((cid, report))
    reviewer = dict(id="sdk", name="SDK", model={}, role="required", brief_sha256="1" * 64, card_id=ids[0] or None)
    start = dict(cards={"code": code["id"]}, build=build["id"], unit=UNIT, head=head, change=7,
                 specialists=dict(schema_version=1, policy_revision="2" * 64, base_branch="main", reviewers=[reviewer]),
                 verdicts={"code": runs[code["id"]][0]["metadata"]["verdict"]}, specialist_attempts=reports,
                 mechanical_checks_receipt={"ran": True, "ok": True, "hooks_ok": True})
    return build_records([build, dict(code, review_start=start), *tasks[2:]], runs, records=records, repository="acme/svc")


def _budget(tasks: list[dict[str, Any]], runs: dict[str, Any], records: rc.RetryRecords, **kw: Any) -> dict[str, Any]:
    return rc.unit_retries(tasks, runs, _history(tasks, runs, records), **kw)


class TestRerunCore(unittest.TestCase):
    """The request, the pins, the charge and the allowance, without I/O."""

    def test_a_units_rerun_rows_are_the_ones_charged_to_it(self):
        from factonio.verification.retry_charges import RetryRecords, unit_reruns

        rows = [{"id": i, "workstream": ws, "evidence": {"round": {"unit": unit}}}
                for i, ws, unit in (("d_1", WS, UNIT), ("d_2", WS, "u9"), ("d_3", "other", UNIT), ("d_4", WS, UNIT))]
        self.assertEqual([r["id"] for r in unit_reruns(RetryRecords(reruns=rows), WS, UNIT)], ["d_1", "d_4"])
        self.assertEqual(unit_reruns(RetryRecords(reruns=()), WS, UNIT), [])

    def test_a_request_is_strict_and_never_coerced(self):
        from factonio.config.config.settings import private_digest
        ok = sr.parse_request({**REQUEST, "why": "  look again \n", "idempotency_key": "k" * 128},
                              why_mark=private_digest("look again"))
        self.assertEqual((ok.why, ok.change_id, ok.unit), ("look again", 7, UNIT))
        self.assertEqual(sr.parse_request({**REQUEST, "change_id": "feat/x", "why": "w" * 4000}).change_id, "feat/x")
        self.assertIsNone(sr.parse_request({**REQUEST, "unit": None}).unit)
        self.assertEqual(ok.terms("u9", "acme-svc"), {
            "repo": "acme-svc", "workstream": WS, "unit": "u9", "change_id": 7, "reviewer_id": "sdk",
            "round_id": "d_0123456789ab", "expected_attempt": 1, "why_sha256": private_digest("look again")})
        links = [sr.parse_request({**REQUEST, "why": reason}, why_mark=private_digest(reason))
                 for reason in ("password=bluebird1", "password=bluebird2")]
        self.assertEqual(links[0].why, links[1].why)
        self.assertNotIn("bluebird", links[0].why)
        self.assertIn("ci.test", sr.parse_request({**REQUEST, "why": "see https://ci.test/run/one"}).why)
        self.assertNotEqual(links[0].terms(UNIT, "s"), links[1].terms(UNIT, "s"), "a withheld part still tells reasons apart")
        hidden = sr.parse_request({**REQUEST, "why": "/home/me/x\n" * 300 + "end"}).why
        self.assertIn("/home/me", hidden)
        self.assertLessEqual(len(hidden), 4000)
        bad: dict[str, tuple[Any, ...]] = {
            "why": ("", " \n", "w" * 4001, None, 3, "a\x00b"), "change_id": (0, -1, True, 1.0, float("nan"), None, "", "a b"),
            "expected_attempt": (0, True, 1.0, "1", None), "reviewer_id": ("", "SDK", None, 1, "sdk\n"),
            "round_id": ("", "x", None), "workstream": ("", None, "a b"), "unit": ("", "a b", 1), "repo": ("", None, 1),
            "idempotency_key": ("", "k" * 129, 1), "actor": ("human",), "model": ("openai/gpt-5",)}
        for field, values in bad.items():
            for value in values:
                with self.subTest(field=field, value=str(value)[:20]), self.assertRaises(ValueError):
                    sr.parse_request({**REQUEST, field: value})

    def test_every_pin_must_be_recorded_and_unchanged(self):
        pins = sr.RerunPins("a" * 40, "main", "b" * 40, None, None, {"specification": "1" * 64, "design": "2" * 64})
        self.assertIsNone(sr.pins_problem(pins, dataclasses.replace(pins)))
        changed: dict[str, Any] = {"head_sha": "c" * 40, "base_branch": "dev", "base_commit": "c" * 40,
                                   "diff_base_sha": "c" * 40, "policy_revision": "3" * 64,
                                   "inputs": {"specification": "9" * 64, "design": "2" * 64}}
        self.assertEqual(set(changed), {f.name for f in dataclasses.fields(pins)})
        for field, value in changed.items():
            self.assertIn(sr.FULL_VERIFY, str(sr.pins_problem(pins, dataclasses.replace(pins, **{field: value}))), field)
        for unproven in ({"head_sha": None}, {"base_branch": None}, {"base_commit": None}, {"inputs": {}},
                         {"inputs": {"specification": "1" * 64, "design": None}}):
            same = dataclasses.replace(pins, **unproven)  # equal on both sides, and still no proof
            self.assertIn(sr.FULL_VERIFY, str(sr.pins_problem(same, same)), unproven)
        only_diff_base = dataclasses.replace(pins, base_commit=None, diff_base_sha="b" * 40)
        self.assertIsNone(sr.pins_problem(only_diff_base, only_diff_base))

    def test_only_what_the_reviewer_runs_on_disqualifies_it(self):
        model = {"provider": "openai", "model": "gpt-5", "reasoning_effort": "high"}
        now = {"role": "required", "brief_sha256": "1" * 64, "model_selection": "inherit", "model": model}
        self.assertIsNone(sr.reviewer_problem({**now, "name": "Old name"}, now))
        for name, over in (("role", {"role": "advisory"}), ("brief", {"brief_sha256": "2" * 64}),
                           ("model selection", {"model_selection": "chosen"}),
                           *(("model settings", {"model": {**model, k: "x"}}) for k in model)):
            self.assertIn(f"the reviewer's {name} changed", str(sr.reviewer_problem(now, {**now, **over})))
        self.assertIn("no longer", str(sr.reviewer_problem(now, None)))
        self.assertIn("did not record", str(sr.reviewer_problem({**now, "model": None}, now)))

    def test_an_offer_is_confirmed_only_for_exactly_the_recorded_round(self):
        binding = {"round_id": "d_1", "unit": None, "head_sha": "a" * 40, "base_branch": "main", "policy_revision": None}
        offered = {k: binding[k] for k in ("unit", "head_sha", "base_branch", "policy_revision")}
        self.assertIsNone(sr.offer_problem(None, binding), "the CLI and the tool name only the round")
        self.assertIsNone(sr.offer_problem(offered, binding))
        for field, value, label in (("unit", "u1", "Unit"), ("head_sha", "b" * 40, "head"), ("base_branch", "dev", "base branch"),
                                    ("policy_revision", "1" * 64, "policy")):
            for told, recorded in (({**offered, field: value}, binding), (offered, {**binding, field: value})):
                problem = str(sr.offer_problem(told, recorded))
                self.assertIn(label, problem)
                self.assertIn("round d_1", problem)

    def test_only_a_newer_or_unfinished_build_retires_a_round(self):
        def build(cid: str, status: str = "done") -> dict[str, Any]:
            return {"id": cid, "status": status}

        for name, builds, parent, named in (
                ("the reviewed one", [build("t_1")], "t_1", None), ("none recorded", [build("t_1")], None, None), ("none", [], None, None),
                ("a newer one", [build("t_1"), build("t_2")], "t_1", "t_2"),
                ("a newer one that was cancelled", [build("t_1"), build("t_2", "cancelled")], "t_1", None),
                ("a newer one that was archived", [build("t_1"), build("t_2", "archived")], "t_1", None),
                ("the reviewed one, archived", [build("t_1", "archived")], "t_1", None),
                ("the reviewed one, at work again", [build("t_1", "running")], "t_1", "t_1"),
                ("one at work, none recorded", [build("t_1", "ready")], None, "t_1")):
            with self.subTest(name):
                problem = sr.build_problem(builds, {"parent": parent})
                self.assertEqual(problem and problem.split()[2], named)
        self.assertIn(sr.FULL_VERIFY, sr.deleted_build_problem("t_1"))

    def test_recorded_rows_prove_the_target_or_name_what_took_it_further(self):
        head = "a" * 40

        def row(decision: str, result: str, **evidence: Any) -> dict[str, Any]:
            return {"id": "d_9", "decision": decision, "result": result, "is_superseded": False, "evidence": {"head_sha": head, **evidence}}

        for result, change, at, want in (("merged", 7, head, "landed"), ("queued", 7, head.upper(), "queued to merge"),
                                         ("merged", "feat", head, "landed"), ("refused", 7, head, None), ("merged", 8, head, None),
                                         ("merged", True, head, None), ("merged", 7, "b" * 40, None), ("merged", 7, None, None)):
            with self.subTest(result=result, change=change, at=at):
                problem = rp.landing_problem([row("land_change", result, change_id=change, head_sha=at)], [7, 1, "feat"], head)
                self.assertEqual(problem is None, want is None)
                self.assertIn(want or "", problem or "")
        published = row("publish_change", "published", branch="feat", change_id=7)
        self.assertEqual(rp.published_as([published], "feat", head), [7])
        for other in ({**published, "result": "refused"}, row("publish_change", "published", branch="dev", change_id=7),
                      row("publish_change", "published", branch="feat", change_id=7, head_sha="b" * 40)):
            self.assertEqual(rp.published_as([other], "feat", head), [])
        self.assertIn("Change #7", rp.published_problem("feat", 7))
        binding = {"target": {"branch": "feat"}, "head_sha": head, "base_branch": "main", "unit": UNIT}
        receipt = row("mechanical_verify", "pass", unit=UNIT)
        with mock.patch.object(rp, "validate_mechanical_verify_receipt", return_value=(True, "")) as valid:
            self.assertIsNone(rp.receipt_problem("d_9", receipt, binding))
            self.assertEqual(valid.call_args.kwargs, {"target_mode": "local", "head_sha": head, "base_branch": "main",
                                                      "pr_number": None, "branch": "feat"})
            for did, bad in ((None, receipt), ("d_9", None), ("d_9", {**receipt, "is_superseded": True}),
                             ("d_9", {**receipt, "decision": "land_change"}), ("d_9", row("mechanical_verify", "pass", unit="u2"))):
                self.assertIn(sr.FULL_VERIFY, str(rp.receipt_problem(did, bad, binding)))
            valid.return_value = (False, "bad")
            self.assertIn(sr.FULL_VERIFY, str(rp.receipt_problem("d_9", receipt, {**binding, "target": {"pr_number": 7}})))
            self.assertEqual((valid.call_args.kwargs["target_mode"], valid.call_args.kwargs["pr_number"]), ("pr", 7))

    def test_each_rerun_is_one_retry_of_its_unit_and_never_a_build(self):
        tasks = [_task("t_b1", 1), _task("t_o", 2, "u2"), _task("t_r1", 3, phase="verify-specialist")]
        base = _budget(tasks, {}, rc.NO_RECORDS, max_retries=3)["by_unit"]
        self.assertEqual((base[UNIT]["retries"], base[UNIT]["retries_remaining"]), (0, 3))
        rows = [_row(), _row(card="t_gone"), _row(ws="t-elsewhere", card="t_x")]
        out = _budget(tasks, {}, rc.RetryRecords(reruns=rows), max_retries=3)
        got = out["by_unit"][UNIT]
        self.assertEqual((got["retries"], got["retries_remaining"], got["budget_exhausted"]), (2, 1, False))
        self.assertEqual((got["executions"], got["card_ids"]), (base[UNIT]["executions"], base[UNIT]["card_ids"]))
        self.assertEqual(out["by_unit"]["u2"], {**base["u2"]})
        self.assertEqual((out["total_retries"], out["units_with_retries"], out["units_total"]), (2, 1, 2))
        spent = _budget(tasks, {}, rc.RetryRecords(reruns=[*rows, _row(card="t_3")]), max_retries=3)["by_unit"][UNIT]
        self.assertEqual((spent["retries_remaining"], spent["budget_exhausted"]), (0, True))

    def test_a_unit_without_a_build_and_a_row_without_a_unit_still_count(self):
        code = _task("t_c", 1, phase="verify-code")
        got = _budget([code], {}, rc.RetryRecords(reruns=[_row()]), max_retries=2)["by_unit"][UNIT]
        self.assertEqual((got["retries"], got["retries_remaining"], got["executions"]), (1, 1, 0))
        self.assertEqual(rc.build_budget(got, 2), (True, ""), "the first Build stays free")
        torn = {"workstream": WS, "card_id": "t_t", "evidence": {}}
        by_unit = _budget([_task("t_b1", 1), _task("t_o", 2, "u2")], {}, rc.RetryRecords(reruns=[torn]),
                                  max_retries=2)["by_unit"]
        self.assertEqual([by_unit[u]["retries"] for u in (UNIT, "u2")], [1, 1])
        implicit = _budget([_task("t_b", 1, None)], {}, rc.RetryRecords(reruns=[_row(None)]), max_retries=2,
                                   implicit_unit=True)["by_unit"][None]
        self.assertEqual(implicit["retries"], 1)

    def test_an_owner_decision_counts_reruns_only_in_its_own_epoch(self):
        did = "e_0123456789ab"
        decision = {"id": did, "choice": "different_approach", "why": "owner direction", "assessment_card_id": "t_as"}
        plain, build = _task("t_b0", 1), dict(_task("t_b1", 2), decision_id=did, charge=1)
        known_empty, spent = rc.RetryRecords(reruns=[_row()]), rc.RetryRecords(reruns=[_row(epoch=did)])  # one of another epoch
        for records, charges, want in ((known_empty, 0, True), (spent, 1, False)):
            charged = rc.epoch_charges(records, WS, UNIT, did)
            self.assertEqual(charged, charges)
            budget = rc.build_budget(_budget([build], {}, records, max_retries=1)["by_unit"][UNIT], 1)
            for mode, choice, builds in (("feature", "different_approach", [build]), ("quick", "different_approach", [build]),
                                         ("feature", "spec_conflict", [build]), ("feature", "complete_fix", [plain])):
                with self.subTest(charges=charges, mode=mode, choice=choice):
                    got = ra.retry_allowance(builds, 1, {**decision, "choice": choice}, True, budget=budget, runs={}, mode=mode,
                                             reruns=charged, newest_rejected=True)
                    allowed = want or choice == "complete_fix"  # its one Build is not a rerun's
                    self.assertEqual((got["allowed"], got["limit"], got["decision_id"]), (allowed, not allowed, did))
                    self.assertNotEqual(got["reason"], rc.UNKNOWN_RETRIES)
            rerun = sr.rerun_allowance([build], {}, 1, decision, entry={"retries": 0}, amendment_done=True, mode="feature",
                                       epoch_used=charged)
            self.assertEqual((rerun.allowed, rerun.assess), (want, charges == 1))
            self.assertIs(ra.retry_allowance([build], 1, None, False, budget=budget, runs={}, reruns=charged)["allowed"], False)
        self.assertEqual(rc.epoch_charges(known_empty, WS, UNIT, None), 1)

    def test_a_fresh_limit_counts_stamped_builds_and_reruns_together(self):
        builds = [dict(_task("t_b1", 1), charge=0), dict(_task("t_b2", 2), charge=1)]
        self.assertEqual(rc.fresh_budget(builds, {}, 3, 1), (True, ""))
        self.assertIs(rc.fresh_budget(builds, {}, 3, 2)[0], False)
        self.assertEqual(rc.fresh_budget([], {}, 1, 0), (True, ""))
        for limit in (None, 0, True, 1.0):
            self.assertIn("not a positive integer", rc.fresh_budget(builds[:1], {}, limit, 0)[1])

    def test_only_a_blocked_pending_card_names_what_the_owner_can_do(self):
        reviewer = {"attempts": [{}], "controlling_attempt": 1, "card_id": "t_x"}
        for status, state, needle in (("blocked", "pending", "Card t_x is blocked"), ("running", "pending", "only a settled attempt")):
            self.assertIn(needle, str(rn.rerun_refusal(reviewer, state=state, expected_attempt=1, card_status=status)))
        self.assertIsNone(rn.rerun_refusal(reviewer, state="crashed", expected_attempt=1, card_status="blocked"))

    def test_a_build_may_use_only_what_reruns_left(self):
        for reruns, allowed in ((1, True), (2, False)):
            rows = [_row(card=f"t_{i}") for i in range(reruns)]
            entry = _budget([_task("t_b1", 1)], {}, rc.RetryRecords(reruns=rows), max_retries=2)["by_unit"][UNIT]
            self.assertIs(rc.build_budget(entry, 2)[0], allowed, reruns)
        self.assertEqual(rc.build_budget(None, 2), (True, ""))

    def test_the_last_retry_is_spent_once_and_the_epoch_counts_its_own(self):
        def allowed(used: int, decision: Any = None, **kw: Any) -> sr.RerunAllowance:
            return sr.rerun_allowance(kw.pop("builds", [_task("t_b1", 1)]), {}, kw.pop("limit", 2), decision,
                                      entry={"retries": used}, amendment_done=kw.pop("amended", False), mode="standard",
                                      epoch_used=kw.pop("epoch_used", 0))

        self.assertEqual(allowed(1), sr.RerunAllowance(True, used=1))
        self.assertEqual((allowed(2).allowed, allowed(2).assess), (False, True))
        for limit in (None, 0, True, 2.0):
            self.assertIs(allowed(0, limit=limit).allowed, False, limit)
        did = "d_0123456789ab"
        stamped = [_task("t_b1", 1), dict(_task("t_b2", 2), decision_id=did, charge=1)]
        for effect, builds, amended, epoch_used, want in (
                    ("one_build", stamped, False, 0, (False, None)), ("directed_build", stamped, False, 1, (True, did)),
                    ("directed_build", stamped, False, 2, (False, None)), ("directed_build", stamped[:1], False, 0, (False, None)),
                    ("amendment", stamped, True, 0, (True, did)), ("amendment", stamped, False, 0, (False, None)),
                    ("none", stamped[:1], False, 0, (False, None))):
                with self.subTest(effect=effect, epoch_used=epoch_used), \
                        mock.patch.object(sr, "decision_effect", return_value=effect):
                    got = allowed(2, {"id": did, "choice": "x"}, builds=builds, amended=amended, epoch_used=epoch_used)
                    self.assertEqual((got.allowed, got.epoch), want)
                    self.assertEqual(got.used, epoch_used if got.allowed else 0, "what its own limit has spent")
                    self.assertTrue(got.allowed or got.reason)
        records = rc.RetryRecords(reruns=[_row(epoch=did), _row(), _row("u2", epoch=did)])
        self.assertEqual(rc.epoch_charges(records, WS, UNIT, did), 1)

    def test_a_recorded_repeated_blocker_is_waited_for_first_and_only_until_it_is_decided(self):
        from factonio.ledger.observations import assessment_inputs
        from tests._repo_fixtures import seed_assessment, seed_build

        def assessed(repeats: list[str]) -> dict[str, Any]:
            events: list[Any] = []
            seed_build(WS, "t_b1", UNIT, repository="acme/api", created=1, seq=1, handoff={}, events=events)
            body = f"- Repository: `acme/api`\n- Workstream: `{WS}`\n- Previous Build Card: `t_b1` (x)\n"
            card = _task("t_as", 3, phase="assess", body=ra.stamp_repeated_blockers(body, repeats) if repeats else body)
            seed_assessment(dict(card, seq=3, current_run_id=1), dict(outcome="spec_conflict", why="Conflict", recommendation="Amend"),
                            events=events)
            return assessment_inputs(events, [])[0]

        plain, told = assessed([]), assessed(["t_v#1"])
        build = _task("t_b1", 1)
        decided = {"id": "d_0123456789ab", "choice": "one_more", "assessment_card_id": "t_as", "build": build["id"]}

        def of(card: Any, used: int, decision: Any = None, builds: Any = (build,)) -> sr.RerunAvailability:
            return sr.rerun_availability([build, card], UNIT, builds, {}, 2, decision, entry={"retries": used},
                                         amendment_done=False, mode="standard", epoch_used=0)

        self.assertEqual(of(plain, 1), (sr.RerunAllowance(True, used=1), [], None))
        self.assertEqual(of(plain, 2)[1:], ([], "Retry budget exhausted: 2 of 2 retries used"))
        for used in (1, 2):
            got = of(told, used)
            self.assertEqual((got.allowance.allowed, got.repeats, got.refusal), (used == 1, ["t_v#1"], ra.repeat_reason(["t_v#1"])))
        self.assertEqual(of(told, 1, decided)[1:], ([], None))
        self.assertEqual(of(told, 1, builds=())[1:], ([], None), "no Build, nothing was repaired")

    def test_a_rerun_whose_epoch_cannot_be_read_counts_in_every_one(self):
        did, other = "d_0123456789ab", "d_ba9876543210"
        shape = {"round": {"unit": UNIT}}
        for name, evidence, want in (
                ("the first limit", {**shape, "budget_epoch": None}, (1, 0, 0)), ("one decision", {**shape, "budget_epoch": did}, (0, 1, 0)),
                ("missing", shape, (1, 1, 1)), ("no evidence", None, (1, 1, 1)), ("a list", [did], (1, 1, 1)),
                *((f"mistyped {bad!r}", {**shape, "budget_epoch": bad}, (1, 1, 1)) for bad in (0, False, [did], {"id": did}))):
            with self.subTest(name):
                records = rc.RetryRecords(reruns=[{"workstream": WS, "card_id": "t_r", "evidence": evidence}])
                self.assertEqual(tuple(rc.epoch_charges(records, WS, UNIT, e) for e in (None, did, other)), want)

    def test_a_build_is_free_only_after_a_replacement_that_had_passed(self):
        head = "a" * 40
        header = "- Repository: `Acme/svc` (`/x`)\n" + ps.specialist_stamp_line("sdk", "required", "1" * 64, "2" * 64)

        def run(verdict: str, ended: Any, **over: Any) -> dict[str, Any]:
            meta = {"verdict": verdict, "reviewer_id": "sdk", "head_sha": head.upper(), "reason": "r", "findings": []}
            top = {k: over.pop(k) for k in ("started_at", "outcome") if k in over}
            return {"id": 1, "started_at": 3, "ended_at": ended, "outcome": "completed", "metadata": {**meta, **over}, **top}

        def charge(second: Any, *, ids: tuple[str, ...] = ("t_a", "t_b"), repo: str = "acme/svc", at: Any = 9,
                   order: tuple[str, ...] = ("t_a", "t_b", "t_2"), first: str = "reject", third: Any = None,
                   unit: str = UNIT, code: str = "pass", replaced: bool = True,
                   admitted: tuple[Any, ...] = (3, 4, 5)) -> int:
            cards = {"t_2": {**_task("t_2", 9), "created_at": at}, "t_a": _task("t_a", 3, body=header, phase="verify-specialist"),
                     "t_b": _task("t_b", 4, unit, body=header, phase="verify-specialist"),
                     "t_c": _task("t_c", 5, body=header, phase="verify-specialist")}
            runs = {"t_a": [run(first, 3)], "t_b": second, "t_c": third, "t_v": [run(code, 3)]}
            tasks = [_task("t_1", 1), _task("t_v", 2, phase="verify-code"), *(cards[c] for c in order)]
            # The live admission cannot see an attempt made later, even if it is since deleted.
            before = order[:order.index("t_2")]
            ids = tuple(cid for cid, date in zip(ids, admitted, strict=False) if cid in before or
                        (cid not in order and (not date or date <= at)))
            attempts = ids if replaced and repo == "acme/svc" else ()
            reported = {k: v for k, v in runs.items() if v is not None}
            out = rc.unit_retries(tasks, reported, _history(tasks, reported, rc.NO_RECORDS, attempts), max_retries=3)
            self.assertEqual(set(out["by_card"]), {t["id"] for t in tasks}, "an answered Card is still counted")
            return out["by_card"]["t_2"]

        passed, three = [run("pass", 9)], ("t_a", "t_b", "t_c")
        for name, want, got in (
                ("the replacement passed", 0, charge(passed)), ("no recorded rerun", 1, charge(passed, replaced=False)),
                ("text metadata", 0, charge([{**passed[0], "metadata": json.dumps(passed[0]["metadata"])}])),
                ("a first attempt that never started", 0, charge(passed, ids=("", "t_a", "t_b"))),
                ("a pass a second late", 1, charge([run("pass", 10)])), ("still running", 1, charge([run("pass", None)])),
                ("never run", 1, charge(None)), ("an empty history", 1, charge([])),
                ("inconclusive", 1, charge([run("inconclusive", 9)])), ("rejecting", 1, charge([run("reject", 9)])),
                ("crashed", 1, charge([run("pass", 9, outcome="crashed")])),
                ("another reviewer's result", 1, charge([run("pass", 9, reviewer_id="api")])),
                ("another head", 1, charge([run("pass", 9, head_sha="b" * 40)])), ("no head", 1, charge([run("pass", 9, head_sha=None)])),
                ("no reason", 1, charge([run("pass", 9, reason=" ")])), ("a mistyped reason", 1, charge([run("pass", 9, reason=1)])),
                ("mistyped findings", 1, charge([run("pass", 9, findings="none")])),
                ("a mistyped finding", 1, charge([run("pass", 9, findings=[1])])),
                ("run again after the Build", 0, charge([*passed, run("inconclusive", 12, started_at=11)])),
                # A second run of the same Card cannot revoke a handoff, even with no start time.
                ("run again before the Build", 0, charge([*passed, run("inconclusive", 12, started_at=9)])),
                ("an unknown start", 0, charge([*passed, run("inconclusive", 12, started_at=None)])),
                ("another Repository", 1, charge(passed, repo="acme/other")), ("another Unit", 1, charge(passed, unit="u2")),
                ("a Build of unknown time", 1, charge(passed, at=None)),
                ("the replacement came after the Build", 1, charge(passed, order=("t_a", "t_2", "t_b"))),
                ("the replacement's Card is gone", 1, charge(None, order=("t_a", "t_2"))),
                ("a newest attempt whose Card is gone", 1, charge(passed, ids=three)),
                ("one deleted that was admitted after the Build", 0, charge(passed, ids=three, admitted=(3, 4, 10))),
                ("one deleted that was admitted in the Build's second", 1, charge(passed, ids=three, admitted=(3, 4, 9))),
                ("one deleted at an unknown time", 1, charge(passed, ids=three, admitted=(3, 4, None))),
                ("a present attempt needs no recorded time", 0, charge(passed, admitted=(None, None))),
                ("a present attempt recorded a second after its Card", 0, charge(passed, admitted=(3, 10))),
                ("only a later attempt was deleted, the rejection stands", 1, charge(None, order=("t_a", "t_2"), admitted=(3, 10))),
                ("a newest attempt that is unfinished", 1, charge(passed, ids=three, order=(*three, "t_2"))),
                ("a chain that ends in a pass", 0, charge([run("reject", 4)], ids=three, order=(*three, "t_2"), third=passed)),
                ("an attempt made after the Build", 0, charge(passed, ids=three, order=("t_a", "t_b", "t_2", "t_c"),
                                                                 third=[run("reject", 9)])),
                ("the Code Check rejects too", 1, charge(passed, code="reject")),
                ("the first attempt passed", 0, charge(passed, first="pass"))):
            with self.subTest(name):
                self.assertEqual(got, want)

    def _explained(self, tasks: Any, runs: Any, records: rc.RetryRecords, attempts: tuple[str, ...] = ()) -> Any:
        """``{unit: [(state, reason, card or decision, runs, checks)]}``, its charges checked against the totals."""
        records = _history(tasks, runs, records, attempts)
        totals = rc.unit_retries(tasks, runs, records, max_retries=3)
        self.assertEqual(totals, rc.unit_retries(tasks, {k: [{} for _ in v] for k, v in runs.items()}, records, max_retries=3))
        told = explain_retries(totals["by_unit"], runs, records)
        if told["units"] is None:
            return told
        self.assertEqual((told["state"], told["reason"]), ("known", None))
        for unit, rows in told["units"].items():
            self.assertEqual(sum(r["state"] == "charged" for r in rows), totals["by_unit"][unit]["retries"])
        return {unit: [(r["state"], r["reason"], r["card_id"] or r["decision_id"], r["run_count"], r["check_ids"])
                       for r in rows] for unit, rows in told["units"].items()}

    def test_an_explanation_lists_builds_then_every_rerun_that_was_charged(self):
        b1, b2, other, code = "t_00000001", "t_00000002", "t_00000003", "t_00000004"
        tasks = [_task(b1, 1), _task(other, 2, "u2"), _task(code, 3, phase="verify-code"), _task(b2, 4), _task("t_00000005", 5, None)]
        runs = {b1: [{}, {}], code: [{"metadata": {"verdict": "pass"}}]}
        torn = {"id": "d_00000000000b", "workstream": WS, "card_id": "t_t", "evidence": None}
        rows = [{**_row(card="t_gone"), "id": "d_00000000000a"}, torn, {**_row("u3"), "id": "d_00000000000c"},
                {**_row(None), "id": "d_00000000000d"}, {**_row(ws="t-elsewhere"), "id": "d_00000000000e"},
                {**_row(), "id": "PRIVATE"}]
        builds = [("exempt", "first_build", b1, 2, []), ("exempt", "round_passed", b2, 0, [code])]
        self.assertEqual(self._explained(tasks, runs, rc.NO_RECORDS), {UNIT: builds, "u2": [("exempt", "first_build", other, 0, [])]})
        unknown_scope = ("charged", "rerun_scope_unknown", torn["id"], None, [])
        self.assertEqual(self._explained(tasks, runs, rc.RetryRecords(reruns=rows)), {
            UNIT: [*builds, ("charged", "specialist_rerun", "d_00000000000a", None, []), unknown_scope,
                   ("charged", "specialist_rerun", None, None, [])],
            "u2": [("exempt", "first_build", other, 0, []), unknown_scope],
            "u3": [unknown_scope, ("charged", "specialist_rerun", "d_00000000000c", None, [])]})

    def test_an_explanation_is_unknown_when_a_charge_could_not_be_shown(self):
        unknown = {"state": "unknown", "reason": "history_unavailable", "units": None}
        tasks = [_task("t_00000001", 1)]
        for unit in ("../etc", "Demo", "holdout/case", ""):
            with self.subTest(unit=unit):
                self.assertEqual(self._explained(tasks, {}, rc.RetryRecords(reruns=[_row(unit)])), unknown)
        self.assertEqual(self._explained([], {}, rc.NO_RECORDS), {})

    def test_an_explanation_shows_merge_only_builds_without_splitting_the_round(self):
        b1, code, merge, b2 = "t_00000001", "t_00000002", "t_00000003", "t_00000004"
        tasks = [_task(b1, 1), _task(code, 2, phase="verify-code"), _task(merge, 3), _task("t_00000006", 3, "u2"),
                 {**_task("t_00000007", 3), "status": "cancelled"}, _task(b2, 4)]
        runs = {code: [{"metadata": {"verdict": "reject"}}], merge: [{}, {}]}
        admitted = rc.RetryRecords(merge_only={merge, "t_00000006", "t_00000007"})
        self.assertEqual(self._explained(tasks, runs, admitted), {UNIT: [
            ("exempt", "first_build", b1, 0, []), ("exempt", "merge_only", merge, 2, []), ("charged", "rejected", b2, 0, [code])]})

    def test_an_explanation_cites_the_regular_lanes_once_a_replacement_answered_the_rejection(self):
        header = "- Repository: `acme/svc` (`/x`)\n" + ps.specialist_stamp_line("sdk", "required", "1" * 64, "2" * 64)
        b1, code, first, second, b2 = (f"t_0000000{n}" for n in range(1, 6))
        tasks = [_task(b1, 1), _task(code, 2, phase="verify-code"), _task(first, 3, body=header, phase="verify-specialist"),
                 _task(second, 4, body=header, phase="verify-specialist"), _task(b2, 9)]
        meta = {"reviewer_id": "sdk", "head_sha": "a" * 40, "reason": "r", "findings": []}
        records = rc.RetryRecords(reruns=[{**_row(card=second), "id": "d_00000000000a"}])
        for ended, want in ((9, ("exempt", "round_passed", b2, 0, [code])), (10, ("charged", "no_pass", b2, 0, [second]))):
            with self.subTest(ended=ended):
                runs = {code: [{"metadata": {"verdict": "pass"}}],
                        first: [{"outcome": "completed", "started_at": 3, "ended_at": 3, "metadata": {**meta, "verdict": "reject"}}],
                        second: [{"outcome": "completed", "started_at": 4, "ended_at": ended, "metadata": {**meta, "verdict": "pass"}}]}
                self.assertEqual(self._explained(tasks, runs, records, (first, second))[UNIT][1:],
                                 [want, ("charged", "specialist_rerun", "d_00000000000a", None, [])])

    def test_a_full_verify_waits_only_for_an_active_rerun_of_its_own_subject_and_head(self):
        head, subject = "a" * 40, rn.RoundSubject(rn.RoundTarget("acme-svc", 7, None), WS, None)
        round_ = rn.RoundRecord("d_1", "acme-svc", False, {"pr_number": 7, "branch": None, "head_sha": head}, ("c",), WS)

        def card(status: str) -> dict[str, rn.RoundCard]:
            return {"t_r": rn.RoundCard(id="t_r", status=status, phase="verify-specialist", repo="acme/svc", unit=None,
                                        change=7, branch=None, base_branch=None, head_sha=head, panel_id=None, reviewer="sdk")}

        def wait(status: str = "ready", at: Optional[str] = head, of: str = "d_1", rec: Any = round_) -> Optional[str]:
            return sr.live_replacement([rec], subject, at, {"t_r": of}, card(status))

        for status in ("ready", "running", "blocked", "todo"):
            self.assertIn("t_r of round d_1", str(wait(status)), status)
        for clear in (wait("done"), wait("archived"), wait(at="c" * 40), wait(at=None), wait(of="d_2"),
                      wait(rec=dataclasses.replace(round_, superseded=True))):
            self.assertIsNone(clear)


    def test_what_a_build_recorded_about_its_rejections_is_final_and_a_broken_record_frees_nothing(self):
        header = "- Repository: `acme/svc` (`/x`)\n" + ps.specialist_stamp_line("sdk", "required", "1" * 64, "2" * 64)
        attempts = [_task("t_a", 3, body=header, phase="verify-specialist"), _task("t_b", 4, body=header, phase="verify-specialist")]
        meta = {"verdict": "pass", "reviewer_id": "sdk", "head_sha": "a" * 40, "reason": "r", "findings": []}
        runs = {"t_v": [{"outcome": "completed", "metadata": {"verdict": "pass"}}],
                "t_a": [{"outcome": "completed", "started_at": 3, "ended_at": 3, "metadata": {**meta, "verdict": "reject"}}],
                "t_b": [{"outcome": "completed", "started_at": 4, "ended_at": 5, "metadata": meta}]}
        chain = ("t_a", "t_b")

        for name, now, checks, proof, want in (
                ("answered", 5, attempts, chain, 0), ("not yet passed", 4, attempts, chain, 1),
                ("the pass is gone", 9, attempts[:1], chain, 1), ("no rerun", 9, attempts, (), 1),
                ("another Unit", 9, [attempts[0], dict(attempts[1], unit="u2")], chain, 1),
                ("a newer Build came between", 9, [*attempts, _task("t_x", 8)], chain, 1)):
            with self.subTest(name):
                tasks = [_task("t_1", 1), _task("t_v", 2, phase="verify-code"), *checks, _task("t_2", now)]
                history = _history(tasks, runs, rc.NO_RECORDS, proof)
                for later in (tasks, tasks[:2] + [dict(tasks[-1], body="All rejections answered.")], [tasks[-1]]):
                    for results in (runs, {}):
                        self.assertEqual(rc.unit_retries(later, results, history)["by_card"]["t_2"], want)


# --- The admission, on a real board, Trail and checkout -------------------------------------------------------------------


class _Forge:
    """A forge whose one Change #7 is ``state`` at ``live``."""

    def __init__(self) -> None:
        self.state, self.live, self.listed = "open", None, []  # type: ignore[var-annotated]

    def inspect_merge(self, _repo: Any, change: int) -> Any:
        return SimpleNamespace(change_id=change, state=self.state)

    def list_changes(self, _repo: Any, **_kw: Any) -> Any:
        if self.listed is None:
            raise ForgeError("unreachable")
        return self.listed


class Fx:
    """A real local-first round of Unit ``u1`` on ``feat``: every Card of it exists and ``sdk`` / ``maint`` are open."""

    def __init__(self, home: Path, max_retries: int = 3, unit: Optional[str] = UNIT) -> None:
        from factonio.orchestrator import spawn_build_card, spawn_verification_pair

        self.home, self.forge = home, _Forge()
        self.repo, self.base, self.head = _feature_repo(home)
        _register_repo(self.repo, specs=(WS,), max_retries=max_retries)
        _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)
        known_workstream(WS)
        self.unit = unit
        self.build = spawn_build_card("acme/svc", WS, "U", "body", unit=unit)["task_id"]
        complete_build(WS, self.build, repo="acme/svc", branch="feat", base_branch="main", head_sha=self.head)
        out = spawn_verification_pair("acme/svc", WS, branch="feat", base_branch="main", head_sha=self.head, unit=unit,
                                      impl_card_id=self.build, gate_verify_on_ci="never")
        assert out["ok"], out
        from factonio import ledger
        from factonio.verification.review_record import reviews
        self.row = reviews(ledger.read(WS))[unit][-1].row
        self.round_id = self.row["id"]
        self.cards = {r["id"]: r["card_id"] for r in self.row["evidence"]["specialists"]["reviewers"]}

    def settle(self, reviewer: str = "sdk", verdict: str = "pass", card: Optional[str] = None, **kw: Any) -> None:
        _complete(card or self.cards[reviewer], verdict, reviewer_id=reviewer, head_sha=self.head, reason="PRIOR-REASON",
                  findings=[] if verdict == "pass" else ["PRIOR-FINDING"], check=verdict in ("pass", "reject", "inconclusive"), **kw)

    def request(self, **over: Any) -> dict[str, Any]:
        return {**REQUEST, "unit": self.unit, "change_id": "feat", "round_id": self.round_id, **over}

    def tool(self, **over: Any) -> dict[str, Any]:
        args = {k: v for k, v in self.request(**over).items() if v is not None}
        return json.loads(_tools()["factonio_rerun_specialist"]["handler"](args, session_id="s"))

    def cli(self, *extra: str, drop: tuple[str, ...] = (), **over: Any) -> tuple[int, dict[str, Any]]:
        req = self.request(**over)
        flags = {"--branch": req["change_id"], "--workstream": WS, "--unit": UNIT, "--round-id": req["round_id"],
                 "--expected-attempt": str(req["expected_attempt"]), "--why": req["why"]}
        argv = [x for k, v in flags.items() if k not in drop for x in (k, v)]
        code, out, err = _cli()("specialists", "rerun", "acme/svc", req["reviewer_id"], *argv, "--json", *extra)
        return code, json.loads(out or err)

    def publish(self, change: int = 7, *, diff_base: Optional[str] = None, repo: Optional[str] = None) -> None:
        from tests._publication import publication
        publication(workstream=WS, repo_slug="acme-svc", phase="publish", result="published",
                     evidence={"repo": repo, "branch": "feat", "head_sha": self.head, "base_branch": "main", "change_id": change})
        self.forge.live = ChangeBase("main", self.base, self.head, diff_base)


@contextlib.contextmanager
def fixture(**kw: Any) -> Iterator[Fx]:
    with isolated_hermes_home(stores=True) as home:
        fx = Fx(home, **kw)
        with mock.patch("factonio.orchestrator.rerun_target.repo_forge", lambda _repo: fx.forge), \
                mock.patch("factonio.orchestrator.rerun_target.inspect_forge_change_base", lambda _r, _c: fx.forge.live):
            yield fx


def _opened() -> list[dict[str, Any]]:
    from factonio import ledger
    from factonio.verification.review_record import reviews
    return sorted((r.row for group in reviews(ledger.read(WS)).values() for r in group), key=lambda r: -r["seq"])


@contextlib.contextmanager
def damaged_round(damage: str) -> Iterator[None]:
    """Lose the real round, or mislabel a stray replacement note. Restore the exact row for a second read."""
    from factonio import ledger, trail

    if damage in ("missing", "torn"):
        [target] = [e.id for e in ledger.read(WS) if e.type == "round.opened"]
    else:
        target = trail.log_decision("rerun_specialist", workstream=WS, repo_slug="acme-svc", phase="verify",
                                    why="a stray copy", result="spawned", evidence=_rows()[0]["evidence"])["id"]
    changes = {"missing": "DELETE FROM events", "torn": "UPDATE events SET data='['",
               "foreign": "UPDATE events SET data=json_set(data,'$.repo','other')",
               "refused": "UPDATE events SET data=json_set(data,'$.result','refused')"}
    with contextlib.closing(sqlite3.connect(ledger.ledger_path())) as db:
        [row] = db.execute("SELECT * FROM events WHERE id=?", (target,))
        triggers = db.execute("SELECT name,sql FROM sqlite_master WHERE name IN ('no_update','no_delete')").fetchall()
        with db:
            for guard, _ in triggers:
                db.execute(f"DROP TRIGGER {guard}")
            if db.execute(changes[damage] + " WHERE id=?", (target,)).rowcount != 1:
                raise AssertionError("the record was not changed")
            for _, sql in triggers:
                db.execute(sql)
        try:
            # Even while unreadable the two admitted Builds are free and the delivered replacement costs one.
            assert db.execute("SELECT json_extract(data,'$.charge') FROM events WHERE stream=? AND type='attempt.started' ORDER BY seq",
                              (WS,)).fetchall() == [(0,), (0,)]
            assert db.execute("SELECT json_extract(s.data,'$.outcome') FROM events a JOIN events s ON s.cause=a.id "
                              "WHERE a.stream=? AND a.type='action.requested' AND json_extract(a.data,'$.kind')='specialist_card' "
                              "AND s.type='action.settled'", (WS,)).fetchall() == [("done",)]
            yield
        finally:
            with db:
                db.execute("DROP TRIGGER no_update")
                db.execute("DROP TRIGGER no_delete")
                db.execute("DELETE FROM events WHERE id=?", (target,))
                db.execute(f"INSERT INTO events VALUES ({','.join('?' for _ in row)})", row)
                for _, sql in triggers:
                    db.execute(sql)


def _rows() -> list[dict[str, Any]]:
    from factonio import ledger
    from factonio.verification.review_record import replacements
    return list(reversed(replacements(ledger.read(WS))))


def _status(card_id: str) -> str:
    return str(_get_task(card_id).status)


def _reviewer(reviewer: str = "sdk") -> dict[str, Any]:
    code, out, err = _cli()("specialists", "status", "acme/svc", "--branch", "feat", "--workstream", WS, "--json")
    assert code == 0, err
    return next(r for r in json.loads(out)["specialist_review"]["reviewers"] if r["id"] == reviewer)


class _Case(unittest.TestCase):
    def assert_refused(self, res: dict[str, Any], needle: str, before: tuple[int, int]) -> None:
        self.assertIs(res["ok"], False, res)
        self.assertIn(needle, res["error"])
        self.assertEqual((_task_count(), len(_rows())), before, "a refusal starts and charges nothing")


class TestAdmission(_Case):
    def test_one_isolated_card_replaces_one_reviewer_and_nothing_else(self):
        with fixture() as fx:
            holdout = fx.home / "plugin-data" / "factonio" / "runs" / WS / "holdout"
            holdout.mkdir(parents=True, exist_ok=True)
            (holdout / "SCENARIO-SENTINEL.py").write_text("x = 1\n", encoding="utf-8")
            fx.settle("sdk", "reject")
            fx.settle("maint", "reject")
            before = _task_count()
            res = fx.tool(why="WHY-SENTINEL")
            self.assertEqual({k: res[k] for k in ("ok", "round_id", "reviewer_id", "attempt", "retries", "retries_remaining",
                                                  "max_retries")},
                             {"ok": True, "round_id": fx.round_id, "reviewer_id": "sdk", "attempt": 2, "retries": 1,
                              "retries_remaining": 2, "max_retries": 3})
            self.assertEqual((_task_count(), len(_rows())), (before + 1, 1))
            self.assertNotIn("replayed", res)
            new, old = _get_task(res["card_id"]), _get_task(fx.cards["sdk"])
            self.assertEqual(new.body, old.body, "the same trusted inputs, brief included")
            self.assertEqual((new.status, new.skills, new.model_override), ("ready", old.skills, old.model_override))
            for leak in ("WHY-SENTINEL", "PRIOR-FINDING", "PRIOR-REASON", "MAINT-BRIEF", "SCENARIO-SENTINEL", str(holdout), fx.cards["sdk"]):
                self.assertNotIn(leak, new.body)
            self.assertIn(str(fx.row["evidence"]["mechanical_verify_decision_id"]), new.body)
            from hermes_cli import kanban_db as kb
            from hermes_cli.kanban_db_connect import connect_closing

            with connect_closing() as conn:
                self.assertEqual(kb.parent_ids(conn, new.id), [fx.build])
            self.assertEqual((_rows()[0]["actor"], _rows()[0]["card_id"]), ("orchestrator", new.id))
            self.assertEqual((_reviewer()["state"], _reviewer()["controlling_attempt"]), ("pending", 2))
            self.assertEqual(_reviewer("maint")["controlling_attempt"], 1)

    def test_every_ended_state_and_either_role_may_be_rerun_and_a_pending_one_may_not(self):
        with fixture(max_retries=9) as fx:
            before = _task_count(), 0
            self.assert_refused(fx.tool(), "pending", before)
            card = fx.cards["sdk"]
            for attempt, state in enumerate(("pass", "reject", "inconclusive", "malformed", "crashed", "missing"), 1):
                if state == "malformed":
                    _complete(card, "pass", reviewer_id="other")
                elif state in ("crashed", "missing"):
                    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
                        conn.execute("UPDATE tasks SET status = 'archived' WHERE id = ?" if state == "crashed" else
                                     "DELETE FROM tasks WHERE id = ?", (card,))
                else:
                    fx.settle("sdk", state, card)
                self.assertEqual(_reviewer()["state"], state)
                res = fx.tool(expected_attempt=attempt)
                self.assertTrue(res["ok"], (state, res))
                self.assertEqual((res["attempt"], res["retries"]), (attempt + 1, attempt))
                card = res["card_id"]
            fx.settle("maint", "pass")
            self.assertEqual(fx.tool(reviewer_id="maint")["retries"], 7)

    def test_a_card_hermes_gave_up_on_is_rerun_once_the_owner_archives_it(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli import kanban_db_dispatch as dispatch
        from hermes_cli.kanban_db_connect import connect_closing

        with fixture() as fx:
            card = fx.cards["sdk"]
            with connect_closing() as conn:
                for _ in range(20):
                    if kb.claim_task(conn, card) is None:
                        break
                    dispatch._record_task_failure(conn, card, error="worker died", outcome="crashed", release_claim=True,
                                                  end_run=True)
            self.assertEqual(_status(card), "blocked")
            self.assert_refused(fx.tool(), f"Card {card} is blocked", (_task_count(), 0))
            with connect_closing() as conn:
                self.assertTrue(kb.archive_task(conn, card))
            self.assertEqual(fx.tool()["attempt"], 2)

    def test_a_start_that_never_happened_is_rerunnable(self):
        from factonio.orchestrator import spawn_verification_pair, specialists

        with fixture() as fx:
            real = specialists.create_specialist_card

            def fail(ctx: Any, conn: Any, entry: Any, create: Any) -> str:
                if entry["reviewer"]["id"] == "sdk":
                    raise RuntimeError("no start")
                return real(ctx, conn, entry, create)

            for card in {*fx.cards.values(), fx.row["evidence"]["verify_code_task_id"],
                         fx.row["evidence"]["verify_behavior_task_id"]}:
                _complete(card, "pass", check=True)
            with mock.patch.object(specialists, "create_specialist_card", fail):
                self.assertTrue(spawn_verification_pair(
                    "acme/svc", WS, branch="feat", base_branch="main", head_sha=fx.head, unit=UNIT, impl_card_id=fx.build,
                    gate_verify_on_ci="never")["ok"])
            fx.round_id = _opened()[0]["id"]
            self.assertEqual(_reviewer()["state"], "not_started")
            self.assertEqual(fx.tool()["attempt"], 2)
            self.assertEqual(_reviewer()["state"], "pending")

    def test_stale_blank_foreign_and_paused_requests_cost_nothing(self):
        from factonio.orchestrator import pause_workstream

        with fixture() as fx:
            fx.settle()
            before = _task_count(), 0
            for over, needle in (({"expected_attempt": 2}, "Attempt 1 controls"), ({"round_id": "d_0123456789ab"}, "decides this Unit"),
                                 ({"reviewer_id": "nobody"}, ""), ({"why": "  "}, "why"), ({"unit": "u2"}, ""),
                                 ({"workstream": "t-other"}, ""), ({"actor": "human"}, "takes only"),
                                 ({"repo": "acme/none"}, "not registered")):
                with self.subTest(over=over):
                    self.assert_refused(fx.tool(**over), needle, before)
            with fixture_pause_unknown():
                self.assert_refused(fx.tool(), "", before)
            self.assertTrue(pause_workstream(WS, why="stop")["ok"])
            before = _task_count(), 0
            self.assert_refused(fx.tool(), "paused", before)

    def test_a_full_verify_waits_for_the_rerun_and_then_returns_the_current_card(self):
        def verify() -> dict[str, Any]:
            return json.loads(_tools()["factonio_spawn_verify"]["handler"](
                {"repo": "acme/svc", "workstream": WS, "unit": UNIT, "branch": "feat", "base_branch": "main",
                 "head_sha": fx.head, "impl_card_id": fx.build, "gate_verify_on_ci": "never"}, session_id="s"))

        with fixture() as fx:
            fx.settle()
            card = fx.tool()["card_id"]
            before = _task_count()
            res = verify()
            self.assertEqual((res["ok"], res.get("blocked_by")), (False, "state_unknown"), res)
            self.assertIn(card, res["error"])
            self.assertEqual((_task_count(), _status(card)), (before, "ready"))
            fx.settle("sdk", "pass", card)
            res = verify()  # the built-in Cards are still active: the round comes back with the replacement
            self.assertTrue(res["round_reused"], res)
            self.assertEqual({r["id"]: r["card_id"] for r in res["specialists"]["reviewers"]}["sdk"], card)
            self.assertNotIn(fx.cards["sdk"], json.dumps(res))


    def test_a_full_verify_never_returns_a_round_a_rerun_without_a_round_follows(self):
        from factonio import ledger
        from factonio.orchestrator import spawn_verification_pair

        def verify() -> dict[str, Any]:
            return spawn_verification_pair("acme/svc", WS, branch="feat", base_branch="main", head_sha=fx.head, unit=UNIT,
                                           impl_card_id=fx.build, gate_verify_on_ci="never")

        for name, stream in (("its own", WS), ("no", ""), ("another", "t-elsewhere")):
            with self.subTest(workstream=name), fixture() as fx:
                self.assertTrue(verify()["round_reused"])
                fx.settle()
                fx.settle(card=fx.tool()["card_id"])
                self.assertTrue(verify()["round_reused"], "a rerun of the round itself is read")
                before = _task_count()
                events = ledger.read(WS)
                attempt = next(e for e in events if e.type == "action.requested" and e.data["kind"] == "specialist_card")
                if stream != WS:
                    with self.assertRaises((ledger.LedgerUnavailable, ValueError)) if not stream else contextlib.nullcontext():
                        ledger.append(stream, lambda _, data=attempt.data: [ledger.New("action.requested", "owner", data)])
                    self.assertTrue(verify()["round_reused"])
                    continue
                attempt.data["attempt"] = {}
                with mock.patch.object(ledger, "histories", return_value={WS: events}):
                    with self.assertRaisesRegex(ledger.LedgerUnavailable, "specialist attempts"):
                        verify()
                    review = json.loads(_cli()("specialists", "status", "acme/svc", "--branch", "feat", "--json")[1])["specialist_review"]
                    self.assertIn("specialist attempts", review["reason"])
                self.assertEqual((_task_count(), len(_opened())), (before, 1))
                for lane in ("verify_code_task_id", "verify_behavior_task_id"):
                    _complete(fx.row["evidence"][lane], check=True, verdict="pass", head_sha=fx.head)
                fx.settle("maint")
                fresh = verify()
                self.assertNotIn("round_reused", fresh)
                again = verify()
                self.assertTrue(again["round_reused"], "a round recorded after that rerun is whole")
                self.assertEqual(again["verify_code_task_id"], fresh["verify_code_task_id"])


class TestResume(_Case):
    """Resume reads each reviewer's controlling attempt: a dead replacement never leaves its round completed."""

    def _resumed(self, fx: Fx) -> dict[str, Any]:
        from factonio.orchestrator import pause_workstream, resume_workstream

        self.assertTrue(pause_workstream(WS, why="stop")["ok"])
        return resume_workstream(WS, why="go")

    def _settled(self, fx: Fx, *reviewers: str) -> None:
        for lane in ("verify_code_task_id", "verify_behavior_task_id"):
            _complete(fx.row["evidence"][lane], check=True, verdict="pass", head_sha=fx.head)
        for reviewer in reviewers:
            fx.settle(reviewer)

    def test_an_unfinished_required_attempt_starts_one_fresh_round_whichever_attempt_it_is(self):
        for rerun in (False, True):
            with self.subTest(rerun=rerun), fixture() as fx:
                self._settled(fx, "maint", *(("sdk",) if rerun else ()))
                card = fx.tool()["card_id"] if rerun else fx.cards["sdk"]
                res = self._resumed(fx)
                self.assertEqual((res["ok"], len(res["started"]), len(_opened())), (True, 4, 2), res)
                self.assertEqual((_status(card), _status(fx.cards["sdk"])), ("archived", "archived"))
                self.assertEqual((_reviewer()["state"], _reviewer()["controlling_attempt"]), ("pending", 1))

    def test_a_round_whose_controlling_attempts_are_done_is_kept(self):
        with fixture() as fx:
            self._settled(fx, "maint", "sdk")
            card = fx.tool()["card_id"]
            fx.settle(card=card)
            res = self._resumed(fx)
            self.assertEqual((res["ok"], res["started"], res["invalidated"]), (True, [], []), res)
            self.assertEqual((_status(card), _reviewer()["state"], _reviewer()["controlling_attempt"]), ("done", "pass", 2))

    def test_an_unfinished_round_retires_every_finished_attempt(self):
        with fixture() as fx:
            fx.settle()
            card = fx.tool()["card_id"]
            fx.settle(card=card)
            self.assertEqual(len(self._resumed(fx)["started"]), 4)
            self.assertEqual({_status(c) for c in (card, *fx.cards.values())}, {"archived"})

    def test_unreadable_reruns_refuse_and_a_contradictory_one_never_completes_its_round(self):
        from factonio.foundation.vocabulary import StateUnknown
        from factonio.verification import review_record

        with fixture() as fx:
            self._settled(fx, "maint", "sdk")
            fx.settle(card=fx.tool()["card_id"])
            before = _task_count()
            with mock.patch.object(review_record, "replacements", side_effect=StateUnknown("malformed")), \
                    self.assertRaises(StateUnknown):
                self._resumed(fx)
            from factonio import ledger
            self.assertEqual((_task_count(), ledger.commands(["resume"], [WS])), (before, []), "refused before even creating a hold Card")
        for torn in (False, True):  # one naming no round, one contradicting this round's attempts
            with self.subTest(torn=torn), fixture() as fx:
                self._settled(fx, "maint", "sdk")
                fx.settle(card=fx.tool()["card_id"])
                evidence = {**_rows()[0]["evidence"], "round": {"round_id": fx.round_id}} if torn else {}
                from tests.test_specialist_attempts import rerun
                rerun("sdk", "t_gone", of=fx.row, repo="acme/svc", change_id="feat", evidence=evidence)
                with self.assertRaisesRegex(StateUnknown, "specialist attempts"):
                    self._resumed(fx)
                self.assertFalse(ledger.commands(["resume"], [WS]))


@contextlib.contextmanager
def fixture_pause_unknown() -> Iterator[None]:
    from factonio.foundation.store_kanban import CardStateUnknown

    with mock.patch("factonio.orchestrator.specialist_rerun.check_card_creation",
                    side_effect=CardStateUnknown("pause state unknown", WS)):
        yield


class TestLiveProof(_Case):
    def test_any_changed_input_asks_for_a_full_verify(self):
        from factonio.config.config import spec_file_path

        def policy(i: int, **over: Any) -> None:
            _set_repo_field("acme-svc", specialist_reviewers=[{**r, **(over if n == i else {})} for n, r in enumerate(SPECIALISTS)])

        with fixture() as fx:
            fx.settle()
            fx.settle("maint")
            before, spec = (_task_count(), 0), spec_file_path(WS)
            text = spec.read_text(encoding="utf-8")
            for name, over in (("brief", {"brief": "Other."}), ("role", {"role": "advisory"}),
                               ("model", {"model": SPECIALISTS[1]["model"]})):
                policy(0, **over)
                with self.subTest(name):
                    self.assert_refused(fx.tool(), sr.FULL_VERIFY, before)
            policy(0)
            _set_repo_field("acme-svc", verify_code_model="gpt-5", verify_code_provider="openai")
            spec.write_text(text + "more\n", encoding="utf-8")
            self.assert_refused(fx.tool(reviewer_id="maint"), sr.FULL_VERIFY, before)
            spec.write_text(text, encoding="utf-8")
            moved = _git(fx.repo, "commit-tree", f"{fx.head}^{{tree}}", "-p", fx.head, "-m", "more")
            _git(fx.repo, "update-ref", "refs/heads/feat", moved)
            self.assert_refused(fx.tool(reviewer_id="maint"), sr.FULL_VERIFY, before)
            _git(fx.repo, "update-ref", "refs/heads/feat", fx.head)
            base = _git(fx.repo, "commit-tree", f"{fx.base}^{{tree}}", "-p", fx.base, "-m", "base")
            _git(fx.repo, "update-ref", "refs/remotes/origin/main", base)
            self.assert_refused(fx.tool(reviewer_id="maint"), sr.FULL_VERIFY, before)
            _git(fx.repo, "update-ref", "refs/remotes/origin/main", fx.base)
            policy(1, name="Renamed", brief="An unrelated advisory edit.")
            _set_repo_field("acme-svc", verify_code_model=None, verify_code_provider=None)
            self.assertTrue(fx.tool()["ok"], "an unrelated advisory edit does not disqualify sdk")

    def test_a_setting_saved_while_the_request_waits_for_the_board_counts(self):
        from factonio.config.config import get_repo
        from factonio.orchestrator import specialist_rerun as shell
        from factonio.repos.registry import update_repo, write_specialist_policy

        def edit(brief: str) -> None:
            write_specialist_policy("acme/svc", lambda old: [{**r, "brief": brief} if r["id"] == "sdk" else r for r in old or []],
                                    actor="cli")

        @contextlib.contextmanager
        def waiting(save: Any) -> Iterator[None]:
            real = shell.kanban_spawn_lock

            @contextlib.contextmanager
            def lock(path: Path) -> Iterator[None]:
                save()
                with real(path):
                    yield

            with mock.patch.object(shell, "kanban_spawn_lock", lock):
                yield

        with fixture() as fx:
            fx.settle()
            before = _task_count(), 0
            with waiting(lambda: edit("Another scope.")):
                self.assert_refused(fx.tool(), sr.FULL_VERIFY, before)
            with waiting(lambda: edit(SPECIALISTS[0]["brief"])):
                first = fx.tool()
            self.assertEqual((first["ok"], first["retries"]), (True, 1), first)
            fx.settle(card=first["card_id"])
            before = _task_count(), 1
            with waiting(lambda: update_repo("acme/svc", actor="human", max_retries=1)):
                res = fx.tool(expected_attempt=2)
            self.assert_refused(res, "1 of 1 retries used", before)
            self.assertEqual((res["awaiting"], res["error"].endswith("(awaiting: verify).")), ("verify", True), res["error"])
            with waiting(lambda: update_repo("acme/svc", actor="human", max_retries=3)):
                self.assertEqual(fx.tool(expected_attempt=2)["retries"], 2)
            self.assertEqual((get_repo("acme/svc") or {})["max_retries"], 3)

    def test_a_setting_saved_during_the_live_proof_counts_and_none_is_saved_before_the_row(self):
        from factonio.orchestrator import specialist_rerun as shell
        from factonio.repos.registry import update_repo

        prove, log = shell.prove_target, shell.ledger.append
        with fixture() as fx:
            fx.settle()
            before, saved = (_task_count(), 0), threading.Event()

            def proving(save: Any) -> Any:
                def slow(*args: Any) -> Any:
                    save()
                    return prove(*args)
                return mock.patch.object(shell, "prove_target", slow)

            changed = [{**SPECIALISTS[0], "brief": "Another scope."}, SPECIALISTS[1]]
            with proving(lambda: _set_repo_field("acme-svc", specialist_reviewers=changed)):
                self.assert_refused(fx.tool(), sr.FULL_VERIFY, before)
            _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)
            with proving(lambda: _set_repo_field("acme-svc", path=str(fx.home))):
                self.assert_refused(fx.tool(), "registration changed", before)
            _set_repo_field("acme-svc", path=str(fx.repo))

            def save() -> None:
                update_repo("acme/svc", actor="human", max_retries=1)
                saved.set()

            writer = threading.Thread(target=save)

            def racing(*args: Any, **kw: Any) -> Any:
                if args[0] == WS and not writer.ident:
                    writer.start()
                    self.assertFalse(saved.wait(0.5), "the edit waits until the attempt it was judged by is recorded")
                return log(*args, **kw)

            with mock.patch.object(shell.ledger, "append", racing):
                self.assertEqual(fx.tool()["max_retries"], 3)
            writer.join(30)
            self.assertTrue(saved.is_set())

    def test_a_missing_receipt_is_never_replaced_by_a_newer_one(self):
        with fixture() as fx:
            fx.settle()
            from factonio.ledger import checks
            from tests._repo_fixtures import seed_checks
            run = next(e for e in checks.all_runs() if e.id == fx.row["evidence"]["mechanical_verify_decision_id"])
            seed_checks(WS, run.data["receipt"], repo_slug="acme-svc")
            with mock.patch.object(checks, "all_runs", return_value=[e for e in checks.all_runs() if e.id != run.id]):
                self.assert_refused(fx.tool(), sr.FULL_VERIFY, (_task_count(), 0))

    def test_a_branch_never_hides_a_landed_queued_or_published_change(self):

        with fixture() as fx:
            fx.settle()
            before = _task_count(), 0
            fx.forge.listed = None
            self.assert_refused(fx.tool(), "could not be proven", before)
            fx.forge.listed = [SimpleNamespace(change_id=7, head_branch="feat", head_sha=fx.head)]
            self.assert_refused(fx.tool(), "published as Change #7", before)
            fx.forge.listed = []
            _git(fx.repo, "update-ref", "refs/remotes/origin/main", fx.head)
            self.assert_refused(fx.tool(), "", before)
            _git(fx.repo, "update-ref", "refs/remotes/origin/main", fx.base)
            fx.publish()
            self.assert_refused(fx.tool(), "Change #7", before)
            from tests._landing import landing
            landing(workstream=WS, repo_slug="acme-svc", phase="merge", result="queued",
                         evidence={"change_id": 7, "head_sha": fx.head})
            self.assert_refused(fx.tool(change_id=7), "queued to merge", before)

    def test_only_the_changes_of_the_branch_prove_it_unpublished(self):
        def pull(n: int, branch: str = "feat", state: str = "MERGED", **over: Any) -> dict[str, Any]:
            return {"number": n, "title": "t", "headRefName": branch, "headRefOid": f"{n:040x}", "baseRefName": "main",
                    "isDraft": False, "url": f"https://github.com/acme/svc/pull/{n}", "state": state,
                    "isCrossRepository": False, **over}

        def gh(rows: list[dict[str, Any]], code: int = 0) -> Any:
            """`gh pr list` over ``rows``, honoring ``--head`` and ``--limit`` as the real one does."""
            def run(_self: Any, _repo: Any, args: list[str], **_kw: Any) -> Any:
                head = args[args.index("--head") + 1] if "--head" in args else None
                found = [r for r in rows if head in (None, r["headRefName"])][:int(args[args.index("--limit") + 1])]
                return SimpleNamespace(returncode=code, stdout=json.dumps(found), stderr="HTTP 502" if code else "")
            return mock.patch.object(GitHubForgeAdapter, "_gh", run)

        others = [pull(n, f"old-{n}") for n in range(1, 1202)]
        with fixture() as fx, mock.patch("factonio.orchestrator.rerun_target.repo_forge", lambda _r: GitHubForgeAdapter()):
            fx.settle()
            before = _task_count(), 0
            for state in ("OPEN", "CLOSED", "MERGED"):
                with self.subTest(state=state), gh([*others, pull(1300, state=state, headRefOid=fx.head)]):
                    self.assert_refused(fx.tool(), "published as Change #1300", before)
            for name, rows, code, needle in (
                    ("a head the forge does not name", [pull(1300, headRefOid=None)], 0, "Change #1300"),
                    ("too many Changes of this branch", [pull(n) for n in range(1, 1002)], 0, "refusing a partial list"),
                    ("an unreachable forge", [], 1, "could not be proven")):
                with self.subTest(name), gh(rows, code):
                    self.assert_refused(fx.tool(), needle, before)
            with gh([*others, pull(1300)]):  # the branch name was used before, for another head
                res = fx.tool()
            self.assertEqual((res["ok"], res["attempt"], _task_count()), (True, 2, before[0] + 1), res)

    def test_a_linked_change_reruns_its_local_first_round_only_while_open_and_unchanged(self):
        with fixture() as fx:
            fx.settle("maint")
            fx.publish()
            before = _task_count(), 0
            for state in ("closed", "merged"):
                fx.forge.state = state
                self.assert_refused(fx.tool(change_id=7, reviewer_id="maint"), "read-only", before)
            fx.forge.state = "open"
            for live in (ChangeBase("main", "c" * 40, fx.head), ChangeBase("dev", fx.base, fx.head),
                         ChangeBase("main", fx.base, "c" * 40), ChangeBase("main", fx.base, fx.head, "c" * 40)):
                fx.forge.live = live
                self.assert_refused(fx.tool(change_id=7, reviewer_id="maint"), sr.FULL_VERIFY, before)
            fx.forge.live = ChangeBase("main", fx.base, fx.head, fx.base)
            _git(fx.repo, "update-ref", "-d", "refs/heads/feat")  # the Change is what is live, not the leftover branch
            res = fx.tool(change_id=7, reviewer_id="maint")
            self.assertEqual((res["ok"], res["round_id"], res["attempt"], res["retries"]), (True, fx.round_id, 2, 1), res)
            self.assertIn(f"{fx.base}...{fx.head}", _get_task(res["card_id"]).body)


class _Killed(BaseException):
    """The process ends here: nothing after the raise runs that a dead process would not run."""


class TestStaging(_Case):
    def test_a_failed_card_or_row_leaves_nothing_that_runs_or_costs(self):
        from factonio.orchestrator import specialist_rerun as shell

        with fixture() as fx:
            fx.settle()
            cards = _task_count()
            with mock.patch.object(shell, "create_specialist_card", side_effect=sqlite3.OperationalError("disk I/O error")):
                self.assert_refused(fx.tool(), "", (cards, 0))
            before = set(_all_cards())

            def no_row(stream: str, start: Any) -> Any:
                [request] = start(shell.ledger.read(stream))
                self.assertEqual(request.data["kind"], "specialist_card")
                self.assertNotIn(request.data["cards"][0], _all_cards(), "not visible before admission")
                raise sqlite3.OperationalError("database is locked")

            with mock.patch.object(shell.ledger, "append", no_row):
                self.assertIs(fx.tool(idempotency_key="k1")["ok"], False)
            self.assertEqual((set(_all_cards()), _rows()), (before, []))
            self.assertEqual((_reviewer()["state"], _reviewer()["controlling_attempt"]), ("pass", 1))
            res = fx.tool(idempotency_key="k1")
            self.assertEqual((res["ok"], res["retries"], res.get("replayed")), (True, 1, None))

    def test_a_process_killed_before_admission_rolls_back_the_invisible_card(self):
        from factonio.orchestrator import specialist_rerun as shell

        with fixture() as fx:
            fx.settle()
            before = set(_all_cards())
            with mock.patch.object(shell.ledger, "append", side_effect=_Killed), self.assertRaises(_Killed):
                shell.rerun_specialist(fx.request(), actor="cli")
            self.assertEqual((set(_all_cards()), _rows()), (before, []))
            res = fx.tool()
            self.assertEqual(set(_all_cards()) - before, {res["card_id"]})
            self.assertEqual((_status(res["card_id"]), len(_rows()), res["retries"]), ("ready", 1, 1))

    def test_a_process_killed_after_the_row_blocks_the_review_until_the_request_repeats(self):
        from factonio.orchestrator import specialist_rerun as shell

        for key in ("k1", None):
            with self.subTest(key=key), fixture() as fx:
                fx.settle()
                before = set(_all_cards())
                with mock.patch("factonio.orchestrator.review_delivery.confirm_round", side_effect=_Killed), self.assertRaises(_Killed):
                    shell.rerun_specialist({**fx.request(), "idempotency_key": key}, actor="orchestrator")
                [request] = shell.ledger.outstanding(shell.ledger.read(WS))
                self.assertEqual(set(_all_cards()) - before, set(request.data["cards"]))
                with self.assertRaises(shell.ledger.LedgerUnavailable):
                    _rows()  # the older pass cannot clear while confirmation is uncertain
                res = fx.tool(idempotency_key=key)
                self.assertEqual(res["ok"], key is not None, res)
                [row] = _rows()
                self.assertEqual((row["id"], _status(row["card_id"]), _reviewer()["controlling_attempt"]), (request.id, "ready", 2))
                self.assertEqual(set(_all_cards()) - before, {row["card_id"]})

    def test_a_keyed_replay_returns_the_first_receipt_even_after_completion(self):
        with fixture() as fx:
            fx.settle()
            first = fx.tool(idempotency_key="k1")
            fx.settle("sdk", "reject", first["card_id"])
            before = _task_count(), 1
            self.assertEqual(fx.tool(idempotency_key="k1"), {**first, "replayed": True})
            self.assertEqual(fx.tool(idempotency_key="k1", unit=None), {**first, "replayed": True})
            for over in ({"why": "other"}, {"reviewer_id": "maint"}, {"expected_attempt": 2}, {"unit": "u2"}):
                self.assert_refused(fx.tool(idempotency_key="k1", **over), "idempotency_key", before)
            code, res = fx.cli("--confirm", "--idempotency-key", "k1")
            self.assertEqual(code, 1, "another origin is another request")
            self.assert_refused(res, "idempotency_key", before)
            self.assertEqual((_task_count(), len(_rows())), before)

    def test_a_keyed_reason_that_differs_only_in_withheld_text_conflicts(self):
        why = "CI failed, see https://ci.test/run/one and /home/me/log DB_PASSWORD=bluebird1"
        with fixture() as fx:
            fx.settle()
            first = fx.tool(why=why, idempotency_key="k1")
            self.assertEqual(fx.tool(why=f"  {why}\n", idempotency_key="k1"), {**first, "replayed": True})
            before = _task_count(), 1
            for other in (why.replace("one", "two"), why.replace("/me/", "/you/"), why.replace("bird1", "bird2"), "A different plain reason"):
                self.assert_refused(fx.tool(why=other, idempotency_key="k1"), "idempotency_key", before)
            with contextlib.closing(sqlite3.connect(fx.home / "plugin-data" / "factonio" / "ledger.db")) as conn:
                stored = "\n".join(conn.iterdump())
            self.assertIn("CI failed, see ", _rows()[0]["why"])
            for text in ("ci.test", "/home/me/log"):
                self.assertIn(text, stored)
            for text in ("bluebird", hashlib.sha256(why.encode()).hexdigest()):
                self.assertNotIn(text, stored)

    def test_competing_processes_start_one_attempt_and_one_last_retry(self):
        script = (
            "import json, os, sys\n"
            "stores = {k: v for k, v in os.environ.items() if k == 'HOME' or k.startswith('HERMES_')}\n"
            "from unittest import mock\nfrom tests.test_specialist_rerun import _Forge, _cli, _tools\n"
            "os.environ.update(stores)\nforge = _Forge()\nsurface, args = sys.argv[1], json.loads(sys.argv[2])\n"
            "print('ready', flush=True); sys.stdin.readline()\n"
            "with mock.patch('factonio.orchestrator.rerun_target.repo_forge', lambda _r: forge), \\\n"
            "        mock.patch('factonio.config.config._ancestor_environs', return_value=[]):\n"
            "    if surface == 'tool': print(_tools()['factonio_rerun_specialist']['handler'](args, session_id='s'))\n"
            "    else:\n        code, out, err = _cli()(*args); print(json.dumps(json.loads(out or err)))\n")
        with fixture(max_retries=1) as fx:
            fx.settle("sdk")
            fx.settle("maint")
            argv = ["specialists", "rerun", "acme/svc", "sdk", "--branch", "feat", "--workstream", WS, "--unit", UNIT,
                    "--round-id", fx.round_id, "--expected-attempt", "1", "--why", "look again", "--confirm", "--json"]
            calls: list[tuple[str, Any]] = [("cli", argv), ("tool", fx.request()), ("tool", fx.request(reviewer_id="maint"))]
            env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(PLUGIN_ROOT), str(PLUGIN_ROOT / "src"), *filter(None, sys.path)])}
            before = set(_all_cards())
            procs = [subprocess.Popen([sys.executable, "-c", script, surface, json.dumps(args)], env=env, cwd=PLUGIN_ROOT,
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for surface, args in calls]
            for proc in procs:
                assert proc.stdout is not None
                self.assertEqual(proc.stdout.readline().strip(), "ready")
            for proc in procs:
                assert proc.stdin is not None
                proc.stdin.write("go\n")
                proc.stdin.flush()
            done = [p.communicate(timeout=120) for p in procs]
            results = [json.loads(out.strip().splitlines()[-1]) for out, _ in done]
            self.assertEqual(sorted(r["ok"] for r in results), [False, False, True], results)
            self.assertEqual(len(_rows()), 1)
            reviews = [c for c in set(_all_cards()) - before if "verify-specialist" in str(_get_task(c).skills)]
            self.assertEqual(reviews, [_rows()[0]["card_id"]])


def _all_cards() -> list[str]:
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn:
        return [str(r[0]) for r in conn.execute("SELECT id FROM tasks")]


def _build(unit: Optional[str] = UNIT, **over: Any) -> dict[str, Any]:
    args = {"repo": "acme/svc", "workstream": WS, "title": "Again", "body": "Fix", **({} if unit is None else {"unit": unit}), **over}
    return json.loads(_tools()["factonio_spawn_build"]["handler"](args, session_id="s"))


def _archive(card_id: str) -> None:
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        assert kanban_db.archive_task(conn, card_id), card_id


def _delete(card_id: str) -> None:
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing() as conn:
        assert kanban_db.delete_archived_task(conn, card_id), card_id


class TestSharedRetries(_Case):
    def test_every_reader_counts_the_same_retries(self):
        from factonio.orchestrator import workstream_status
        from tests.test_v2_retry_limit import API, _client

        with fixture() as fx:
            fx.settle()
            fx.settle("maint")
            fx.tool()
            card = fx.tool(reviewer_id="maint")["card_id"]
            with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
                conn.execute("DELETE FROM tasks WHERE id = ?", (card,))
            entry = workstream_status(workstream=WS)["workstreams"][WS]
            unit = entry["units"][UNIT]
            self.assertEqual((unit["retries"], unit["retries_remaining"], unit["max_retries"]), (2, 1, 3))
            self.assertEqual([(r["reason"], r["card_id"], r["decision_id"]) for r in entry["retry_explanation"]["units"][UNIT]],
                             [("first_build", fx.build, None),
                              *(("specialist_rerun", None, r["id"]) for r in sorted(_rows(), key=lambda r: r["card_id"] == card))])
            res = _client()[1].get(f"{API}/v2/workstreams/{WS}")
            self.assertEqual(res.status_code, 200, res.text)
            [shown] = [u["retry_summary"] for u in res.json()["units"]]
            self.assertEqual((shown["used"], shown["limit"], len(shown["rounds"])), (2, 3, 1), "no Build round is invented")

    def test_at_the_limit_the_last_retry_is_gone_and_one_assessment_starts(self):
        with fixture(max_retries=1) as fx:
            fx.settle()
            fx.settle("maint", "reject")
            for role in ("verify_code_task_id", "verify_behavior_task_id"):
                _complete(fx.row["evidence"][role], "pass", check=True, head_sha=fx.head)
            card = fx.tool()["card_id"]
            fx.settle("sdk", "reject", card)
            before = set(_all_cards())
            res = fx.tool(expected_attempt=2)
            self.assertEqual((res["ok"], res["awaiting"]), (False, "assessment"), res)
            self.assertEqual({res["assessment_task_id"]}, set(_all_cards()) - before)
            self.assertIn("[assess]", _get_task(res["assessment_task_id"]).title)
            code, again = fx.cli("--confirm", expected_attempt=2)
            self.assertEqual((code, again["assessment_task_id"], again["awaiting"]), (1, res["assessment_task_id"], "assessment"))
            build = _build()
            self.assertEqual((build["ok"], build["retry_limit"]["retries_used"]), (False, 1), build)
            self.assertEqual((len(_rows()), len(set(_all_cards()) - before)), (1, 1))

    def _reviewed(self, fx: Fx, *verdicts: str, code: str = "pass") -> None:
        """The round's Verify Cards done, and ``sdk`` settled with each of ``verdicts`` in turn, each after a real rerun."""
        for lane, verdict in (("verify_code_task_id", code), ("verify_behavior_task_id", "pass")):
            _complete(fx.row["evidence"][lane], check=True, verdict=verdict, head_sha=fx.head, findings=[] if verdict == "pass" else ["A defect"])
        fx.settle("maint")
        fx.settle("sdk", verdicts[0])
        for attempt, verdict in enumerate(verdicts[1:], start=1):
            res = fx.tool(expected_attempt=attempt)
            self.assertTrue(res["ok"], res)
            fx.settle("sdk", verdict, res["card_id"])

    def _counted(self, fx: Fx, build: str, unit: Optional[str] = UNIT) -> tuple[int, int]:
        """``(the charge of Build Card build, Retries used)`` of the Unit, the same in every reader that shows or enforces it."""
        from factonio.config.config import get_repo
        from factonio.foundation.store_kanban import query_workstream_cards, resolve_kanban_db_path
        from factonio.metrics import thread_cards
        from factonio.metrics.card_scope import read_retry_records
        from factonio.orchestrator import workstream_status
        from factonio.orchestrator.retry_limit import load_unit_retry_context
        from factonio.runtime.watchdog import _blocked_unit_retries

        db = resolve_kanban_db_path()
        _, tasks, runs = query_workstream_cards(db, workstream=WS)
        used = (load_unit_retry_context(WS, get_repo("acme/svc") or {}, unit, tasks, runs).entry or {})["retries"]
        charge = rc.unit_retries(tasks, runs, read_retry_records(), implicit_unit=True)["by_card"][build]
        if unit is None:  # the readers below serve stamped Units
            return charge, used
        blocked = [{**t, "status": "blocked", "title": "", "body": "- Unit: `other`", "skills": "[]"}
                   for t in tasks if t["id"] == build]
        self.assertEqual(workstream_status(workstream=WS)["workstreams"][WS]["units"][UNIT]["retries"], used)
        self.assertEqual(_blocked_unit_retries(blocked), {build: used})
        for card in thread_cards(db, workstream=WS)["cards"]:
            if card["id"] == build:
                self.assertEqual(card["retries"], charge)
        return charge, used

    def test_a_build_after_a_replacement_is_charged_by_what_controlled_the_review_when_it_was_created(self):
        for verdicts, code, charge in (
                (("pass", "pass"), "pass", 0), (("reject", "pass"), "pass", 0), (("inconclusive", "pass"), "pass", 0),
                (("reject", "reject", "pass"), "pass", 0), (("reject",), "pass", 1), (("reject", "reject"), "pass", 1),
                (("reject", "inconclusive"), "pass", 1), (("reject", "pass"), "reject", 1)):
            with self.subTest(verdicts=verdicts, code=code), fixture(max_retries=5) as fx:
                self._reviewed(fx, *verdicts, code=code)
                build = _build()
                self.assertTrue(build["ok"], build)
                self.assertEqual(self._counted(fx, build["task_id"]), (charge, len(verdicts) - 1 + charge))

    def test_the_history_of_an_unstamped_unit_counts_what_its_build_guard_counts(self):
        from tests.test_v2_retry_limit import API, _client

        for verdicts, used in ((("pass",), 0), (("reject",), 1), (("pass", "pass"), 1), (("reject", "pass"), 1), (("reject", "reject"), 2)):
            with self.subTest(verdicts=verdicts), fixture(unit=None) as fx:
                self._reviewed(fx, *verdicts)
                build = _build(unit=None)["task_id"]
                self.assertEqual(self._counted(fx, build, None)[1], used)
                complete_build(WS, build, repo="acme/svc", branch="feat", head_sha=fx.head)
                [unit] = _client()[1].get(f"{API}/v2/workstreams/{WS}").json()["units"]
                self.assertEqual((unit["retry_summary"] or {"used": 0})["used"], used)

    def test_what_happens_after_a_build_never_changes_its_charge(self):
        for verdicts, late, charge in ((("reject",), "pass", 1), (("reject", "pass"), "reject", 0)):
            with self.subTest(verdicts=verdicts), fixture(max_retries=5) as fx:
                self._reviewed(fx, *verdicts)
                build = _build()["task_id"]
                _archive(build)  # the round decides again, so a real rerun of it can follow the Build
                res = fx.tool(expected_attempt=len(verdicts))
                self.assertTrue(res["ok"], res)
                self.assertEqual(self._counted(fx, build), (charge, len(verdicts) + charge))
                fx.settle("sdk", late, res["card_id"])
                _archive(_rows()[0]["card_id"])
                self.assertEqual(self._counted(fx, build), (charge, len(verdicts) + charge))

    def test_a_deleted_attempt_controls_only_the_builds_created_after_it(self):
        for rejected_only in (False, True):
            with self.subTest("deleted after the Build", rejected_only=rejected_only), fixture(max_retries=5) as fx:
                verdicts = ("reject",) if rejected_only else ("reject", "pass")
                self._reviewed(fx, *verdicts)
                build, charge = _build()["task_id"], int(rejected_only)
                _archive(build)
                res = fx.tool(expected_attempt=len(verdicts))
                self.assertTrue(res["ok"], res)
                want = charge, len(verdicts) + charge
                self.assertEqual(self._counted(fx, build), want)
                _archive(res["card_id"])
                self.assertEqual(self._counted(fx, build), want)
                _delete(res["card_id"])
                self.assertEqual(self._counted(fx, build), want, "the Build keeps its charge, the attempt its own")
                self.assertEqual((_reviewer()["state"], _reviewer()["controlling_attempt"]), ("missing", len(verdicts) + 1))
        for handed_over in (False, True):
            with self.subTest("deleted before the Build", handed_over=handed_over), fixture(max_retries=5) as fx:
                self._reviewed(fx, "reject", "pass")
                gone = fx.tool(expected_attempt=2)["card_id"]
                if handed_over:
                    fx.settle("sdk", "reject", gone)
                _archive(gone)
                _delete(gone)
                build = _build()
                if not handed_over:
                    self.assertFalse(build["ok"], build)
                    self.assertIn(gone, build["error"])
                    self.assertEqual(_reviewer()["state"], "missing")
                    continue
                self.assertTrue(build["ok"], build)
                self.assertEqual(self._counted(fx, build["task_id"]), (1, 3), "a missing Card never frees a Build")

    def test_deleting_the_pass_that_freed_a_build_charges_nothing_and_still_blocks_the_review(self):
        from tests.test_v2_retry_limit import API, _client

        def shown() -> set[int]:
            return {u["retry_summary"]["used"] for u in _client()[1].get(f"{API}/v2/workstreams/{WS}").json()["units"]}

        for first, unit in (("reject", UNIT), ("reject", None), ("pass", UNIT)):
            with self.subTest(first=first, unit=unit), fixture(max_retries=2, unit=unit) as fx:
                self._reviewed(fx, first, "pass")
                build = _build(unit, idempotency_key="again")["task_id"]
                recorded, passed = _get_task(build).body, _rows()[0]["card_id"]
                self.assertEqual((self._counted(fx, build, unit), shown()), ((0, 1), {1}))
                _archive(passed)
                self.assertEqual((self._counted(fx, build, unit), shown()), ((0, 1), {1}))
                _delete(passed)
                self.assertEqual((self._counted(fx, build, unit), shown()), ((0, 1), {1}), "one admission, one Retry")
                self.assertEqual(_build(unit, idempotency_key="again")["task_id"], build)
                self.assertEqual(_get_task(build).body, recorded, "a replay records nothing anew")
                if unit is not None:
                    self.assertEqual(_reviewer()["state"], "pass", "the worker's report outlives the Card")
                complete_build(WS, build, repo="acme/svc", branch="feat", head_sha=fx.head)
                self.assertEqual((self._counted(fx, build, unit), shown()), ((0, 1), {1}))
                following = _build(unit)
                self.assertTrue(following["ok"], following)

    def test_a_pass_counts_even_when_deleted_but_not_when_reported_after_the_build(self):
        with self.subTest("deleted before"), fixture(max_retries=5) as fx:
            self._reviewed(fx, "reject", "pass")
            _archive(_rows()[0]["card_id"])
            _delete(_rows()[0]["card_id"])
            self.assertEqual(_reviewer()["state"], "pass")
            self.assertEqual(self._counted(fx, _build()["task_id"]), (0, 1))
        with self.subTest("reported after"), fixture(max_retries=5) as fx:
            self._reviewed(fx, "reject")
            build = _build()["task_id"]
            _archive(build)
            fx.settle(card=fx.tool()["card_id"])
            self.assertEqual(self._counted(fx, build), (1, 2))
        with self.subTest("the free Build outlives every attempt after it"), fixture(max_retries=5) as fx:
            self._reviewed(fx, "reject", "pass")
            build = _build()["task_id"]
            _archive(build)
            self.assertTrue(fx.tool(expected_attempt=2)["ok"])
            for row in _rows():
                _archive(row["card_id"])
                _delete(row["card_id"])
            self.assertEqual(self._counted(fx, build), (0, 2))

    def test_a_branch_that_moves_while_the_request_waits_out_the_second_is_refused(self):
        from factonio.orchestrator import specialist_rerun as shell

        with fixture() as fx:
            self._reviewed(fx, "pass")
            _archive(_build()["task_id"])
            before = _task_count(), 0
            with mock.patch.object(shell, "prove_target", wraps=shell.prove_target) as proof:
                _git(fx.repo, "update-ref", "refs/heads/feat", fx.base)
                self.assert_refused(fx.tool(), "full Verify", before)
            proof.assert_called_once()

    def test_a_round_whose_build_card_was_deleted_asks_for_a_full_verify(self):
        with fixture() as fx:
            self._reviewed(fx, "pass")
            _archive(fx.build)
            self.assertTrue(fx.tool(reviewer_id="maint")["ok"], "an archived Build Card still stands")
            _delete(fx.build)
            self.assert_refused(fx.tool(), f"Build Card {fx.build}, which this Verify round reviewed, no longer exists; run a "
                                           "fresh full Verify", (_task_count(), 1))

    def test_a_replacement_after_an_archived_build_is_ordered_by_admission_not_wall_time(self):
        from factonio import ledger

        with fixture() as fx:
            self._reviewed(fx, "pass")
            build = _build()["task_id"]
            _archive(build)
            before = ledger.read(WS)[-1].seq
            res = fx.tool()
            self.assertTrue(res["ok"], res)
            [row] = _rows()
            self.assertGreater(row["seq"], before)
            self.assertEqual(row["evidence"]["round"]["parent"], fx.build)
            self.assertEqual(self._counted(fx, build), (0, 1))

    def test_losing_the_round_after_admission_cannot_change_the_charge(self):
        for name in ("missing", "torn", "foreign", "refused"):
            with self.subTest(name), fixture() as fx:
                self._reviewed(fx, "reject", "pass")
                build = _build()["task_id"]
                self.assertEqual(self._counted(fx, build), (0, 1))
                from factonio import ledger
                with damaged_round(name):
                    if name in ("missing", "torn"):
                        with self.assertRaisesRegex(ledger.LedgerUnavailable, "unreadable event"):
                            self._counted(fx, build)
                    else:
                        self.assertEqual(self._counted(fx, build), (0, 1))
                self.assertEqual(self._counted(fx, build), (0, 1))

    def test_below_the_limit_only_a_repeated_blocker_assessment_holds_a_rerun(self):
        from factonio.repos.registry import update_repo

        for stamped, archived in ((False, False), (False, True), (True, False), (True, True)):
            with self.subTest(stamped=stamped, archived=archived), fixture(max_retries=1) as fx:
                self._reviewed(fx, "reject", "reject")
                card = fx.tool(expected_attempt=2)["assessment_task_id"]
                if stamped:
                    from factonio.orchestrator.guards import keep_wait
                    keep_wait(WS, None, {"id": card, "body": _get_task(card).body}, ["t_x#1"])
                with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
                    # Text alone must neither pin nor release the assessment.
                    body = "" if stamped else ra.stamp_repeated_blockers(_get_task(card).body, ["t_x#1"])
                    conn.execute("UPDATE tasks SET body = ? WHERE id = ?", (body, card))
                if archived:
                    _archive(card)
                update_repo("acme/svc", actor="human", max_retries=3)
                before = _task_count(), 1
                res = fx.tool(expected_attempt=2)
                if stamped:
                    self.assert_refused(res, "t_x#1", before)
                    self.assertEqual((res["awaiting"], res["assessment_task_id"]), ("assessment", card))
                else:
                    self.assertEqual((res["ok"], res.get("retries"), _task_count()), (True, 2, before[0] + 1), res)

    def test_at_the_limit_an_archived_assessment_is_replaced_once_and_a_live_one_is_kept(self):
        with fixture(max_retries=1) as fx:
            self._reviewed(fx, "reject", "reject")
            old = fx.tool(expected_attempt=2)["assessment_task_id"]
            before = _task_count(), 1
            self.assert_refused(fx.tool(expected_attempt=2), old, before)
            _archive(old)
            fresh = fx.tool(expected_attempt=2)
            self.assertEqual((fresh["ok"], fresh["awaiting"], _task_count()), (False, "assessment", before[0] + 1), fresh)
            self.assertNotIn(fresh["assessment_task_id"], (None, old))
            self.assertEqual(_status(fresh["assessment_task_id"]), "ready")
            self.assert_refused(fx.tool(expected_attempt=2), fresh["assessment_task_id"], (before[0] + 1, 1))
            self.assertEqual(_build()["retry_limit"]["assessment_task_id"], fresh["assessment_task_id"])

    def test_an_invalid_request_at_the_limit_starts_no_assessment(self):
        with fixture(max_retries=1) as fx:
            fx.settle()
            fx.settle("maint", "reject")
            fx.tool(reviewer_id="maint")
            self.assert_refused(fx.tool(expected_attempt=2), "Attempt 1 controls", (_task_count(), 1))

    def test_a_receipt_counts_from_the_limit_the_rerun_spends(self):
        from factonio import trail
        from factonio.orchestrator import spawn_verification_pair
        from factonio.repos.registry import update_repo

        with self.subTest("the first limit, raised"), fixture(max_retries=1) as fx:
            self._reviewed(fx, "reject", "reject")
            update_repo("acme/svc", actor="human", max_retries=3)
            res = fx.tool(expected_attempt=2)
            self.assertEqual((res["retries"], res["retries_remaining"], res["max_retries"]), (2, 1, 3))
        with self.subTest("an owner decision's fresh limit"), fixture(max_retries=2) as fx:
            trail.record_transition("start_workstream", workstream=WS, repo_slug="acme-svc", phase="define", why="r", evidence={"mode": "quick"})
            self._reviewed(fx, "reject", "reject", "reject")
            assessment = fx.tool(expected_attempt=3)["assessment_task_id"]
            _complete(assessment, None, outcome="different_approach", why="w", recommendation="r")
            from tests._repair import answer
            result = answer(WS, assessment, "different_approach", "Another way.")
            self.assertFalse(result["replayed"])
            build = result["task_id"]
            complete_build(WS, build, repo="acme/svc", branch="feat", head_sha=fx.head)
            pair = spawn_verification_pair("acme/svc", WS, branch="feat", base_branch="main", head_sha=fx.head, unit=UNIT,
                                           impl_card_id=build, gate_verify_on_ci="never")
            self.assertTrue(pair["ok"], pair)
            fx.row = next(r for r in _opened() if r["card_id"] == build)
            fx.round_id = fx.row["id"]
            fx.cards = {r["id"]: r["card_id"] for r in fx.row["evidence"]["specialists"]["reviewers"]}
            self._reviewed(fx, "reject")
            first = fx.tool(idempotency_key="k1")
            self.assertEqual((first["retries"], first["retries_remaining"], first["max_retries"]), (1, 1, 2), first)
            [row] = [r for r in _rows() if r["id"] == first["decision_id"]]
            self.assertEqual((row["evidence"]["budget_epoch"], row["evidence"]["budget"]),
                             (result["decision_id"], {"retries": 1, "max_retries": 2}))
            fx.settle(card=first["card_id"])
            last = fx.tool(expected_attempt=2)
            self.assertEqual((last["retries"], last["retries_remaining"]), (2, 0), last)
            self.assertEqual(fx.tool(idempotency_key="k1"), {**first, "replayed": True})

    def test_the_watchdog_reports_a_blocked_build_whose_spent_retries_are_unreadable(self):
        from factonio.foundation.store_kanban import resolve_kanban_db_path
        from factonio.runtime.watchdog import scan_stuck_cards

        def alerts(card: str) -> list[tuple[str, str]]:
            return [(f["kind"], f["reason"]) for f in scan_stuck_cards(resolve_kanban_db_path(), max_retries=2, triage=False)
                    if f["task_id"] == card]

        with fixture(max_retries=2) as fx:
            self._reviewed(fx, "pass", "pass")
            build = _build()["task_id"]
            with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
                conn.execute("UPDATE tasks SET status = 'blocked' WHERE id = ?", (build,))
            self.assertEqual(alerts(build), [], "one of two Retries is spent")
            from factonio import ledger
            from factonio.runtime.watchdog import _blocked_unit_retries
            rows = [dict(id=i, workstream=stream, status="blocked", body="", title="")
                    for i, stream in (("other", "broken"), (build, WS), ("unrelated", WS))]
            with mock.patch.object(ledger, "read", side_effect=[ledger.LedgerUnavailable("broken"), ledger.read(WS)]) as read:
                self.assertEqual(_blocked_unit_retries(rows), {"other": None, build: 1})
                self.assertEqual(read.call_args_list, [mock.call("broken"), mock.call(WS)])
            with mock.patch("factonio.runtime.watchdog.read_retry_records", side_effect=ledger.LedgerUnavailable("malformed")):
                self.assertEqual(alerts(build), [("retry_cap_reached",
                                                  "Blocked after 0 consecutive failures (Unit retries unknown): no reason")])

    def test_a_long_reason_is_kept_and_its_secret_is_not(self):
        secret = "ghp_" + "A1b2C3d4" * 5
        why = f"{secret} " + "w" * 3900 + " END"
        with fixture() as fx:
            fx.settle()
            self.assertTrue(fx.tool(why=why)["ok"])
            code, out, _ = _cli()("trail", "--workstream", WS, "--json")
            self.assertEqual(code, 0)
            for text in (out, json.dumps(_reviewer()["attempts"])):
                self.assertNotIn(secret, text)
                self.assertIn("w" * 3900 + " END", text)


class TestSurfaces(_Case):
    def test_an_attempt_of_zero_is_a_rerun_flag_to_every_other_action(self):
        from factonio import ledger
        with fixture():
            before = ledger.commands(["policy"])
            changes = "--name", "Renamed", "--confirm"
            for argv, needle in ((("set", "acme/svc", "sdk", *changes), "set takes no target or rerun flags"),
                                 (("remove", "acme/svc", "sdk", "--confirm"), "remove takes no target or rerun flags"),
                                 (("list", "acme/svc"), "list is read-only"),
                                 (("status", "acme/svc", "--branch", "feat", "--workstream", WS), "status is read-only")):
                with self.subTest(argv[0]):
                    code, out, err = _cli()("specialists", *argv, "--expected-attempt", "0", "--json")
                    self.assertEqual(code, 1)
                    self.assertIn(needle, json.loads(out or err)["error"])
            self.assertEqual(ledger.commands(["policy"]), before)
            for argv in (("list", "acme/svc"), ("status", "acme/svc", "--branch", "feat"), ("set", "acme/svc", "sdk", *changes)):
                code, _, err = _cli()("specialists", *argv, "--json")
                self.assertEqual(code, 0, f"an omitted flag is not one: {err}")

    def test_the_cli_needs_every_pin_and_an_explicit_confirmation(self):
        with fixture() as fx:
            fx.settle()
            before = _task_count(), 0
            code, res = fx.cli()
            self.assertEqual(code, 1)
            self.assert_refused(res, "--confirm", before)
            for flag in ("--branch", "--workstream", "--round-id", "--expected-attempt", "--why"):
                code, res = fx.cli("--confirm", drop=(flag,))
                self.assertEqual(code, 1, flag)
                self.assert_refused(res, flag, before)
            code, res = fx.cli("--confirm", "--role", "advisory")
            self.assertEqual(code, 1)
            code, res = fx.cli("--confirm")
            self.assertEqual((code, res["ok"], res["attempt"]), (0, True, 2), res)
            self.assertEqual(_rows()[0]["actor"], "cli")

    def test_the_record_names_who_typed_the_command(self):
        """An agent may start an attempt. It is not the owner's, wherever it is typed."""
        from factonio.verification.decision_host import Caller

        for automation, interactive, actor in (((), True, "cli"), (("agent-terminal",), True, "orchestrator"), ((), False, "system")):
            with self.subTest(actor=actor), fixture() as fx:
                fx.settle()
                caller = Caller(surface="cli", worker=False, automation=automation, interactive=interactive)
                with mock.patch("factonio.runtime.decision_host.cli_caller", return_value=caller):
                    code, res = fx.cli("--confirm")
                self.assertEqual((code, res["attempt"], [r["actor"] for r in _rows()]), (0, 2, [actor]), res)
                self.assertEqual((_reviewer()["state"], _reviewer()["controlling_attempt"]), ("pending", 2), "the attempt counts")

    def test_a_worker_is_refused_before_anything_is_read(self):
        from factonio.entrypoints.agent_tools import WORKER_SAFE_TOOLS
        from factonio.entrypoints.agent_tools_workflow import RERUN_SPECIALIST_TOOL

        self.assertNotIn("factonio_rerun_specialist", WORKER_SAFE_TOOLS)
        with fixture() as fx:
            fx.settle()
            handler, before = _tools()["factonio_rerun_specialist"]["handler"], (_task_count(), 0)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_probe"}), \
                    mock.patch("factonio.orchestrator.get_repo", side_effect=AssertionError("looked up")):
                self.assert_refused(json.loads(handler({"nonsense": 1})), "owner-only", before)
                with self.assertRaises(PermissionError):
                    RERUN_SPECIALIST_TOOL.handler(fx.request())
                code, res = fx.cli(drop=("--why",))
            self.assertEqual(code, 1)
            self.assert_refused(res, "owner-only", before)


if __name__ == "__main__":
    unittest.main()
