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
from tests._repo_fixtures import _complete, _get_task, _set_repo_field, _task_count, _trail_rows, known_workstream
from tests.test_verify_panel import _cli, _tools

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.ports import ChangeBase, ForgeError
from factonio.verification import retry_assessment as ra
from factonio.verification import retry_charges as rc
from factonio.verification import rounds as rn
from factonio.verification import specialist_rerun as sr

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


class TestRerunCore(unittest.TestCase):
    """The request, the pins, the charge and the allowance, without I/O."""

    def test_a_request_is_strict_and_never_coerced(self):
        ok = sr.parse_request({**REQUEST, "why": "  look again \n", "idempotency_key": "k" * 128})
        self.assertEqual((ok.why, ok.change_id, ok.unit), ("look again", 7, UNIT))
        self.assertEqual(sr.parse_request({**REQUEST, "change_id": "feat/x", "why": "w" * 4000}).change_id, "feat/x")
        self.assertIsNone(sr.parse_request({**REQUEST, "unit": None}).unit)
        self.assertEqual(ok.terms("u9", "acme-svc"), {
            "repo": "acme-svc", "workstream": WS, "unit": "u9", "change_id": 7, "reviewer_id": "sdk",
            "round_id": "d_0123456789ab", "expected_attempt": 1, "why_sha256": hashlib.sha256(b"look again").hexdigest()})
        links = [sr.parse_request({**REQUEST, "why": f" see https://ci.test/run/{n}\n"}) for n in ("one", "two")]
        self.assertEqual(links[0].why, links[1].why)
        self.assertNotIn("ci.test", links[0].why)
        self.assertNotEqual(links[0].terms(UNIT, "s"), links[1].terms(UNIT, "s"), "a withheld part still tells reasons apart")
        hidden = sr.parse_request({**REQUEST, "why": "/home/me/x\n" * 300 + "end"}).why
        self.assertNotIn("/home/me", hidden)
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

    def test_each_rerun_is_one_retry_of_its_unit_and_never_a_build(self):
        tasks = [_task("t_b1", 1), _task("t_o", 2, "u2"), _task("t_r1", 3, phase="verify-specialist")]
        base = rc.unit_retries(tasks, {}, rc.NO_RECORDS, max_retries=3)["by_unit"]
        self.assertEqual((base[UNIT]["retries"], base[UNIT]["retries_remaining"]), (0, 3))
        rows = [_row(), _row(card="t_gone"), _row(ws="t-elsewhere", card="t_x")]
        out = rc.unit_retries(tasks, {}, rc.RetryRecords(reruns=rows), max_retries=3)
        got = out["by_unit"][UNIT]
        self.assertEqual((got["retries"], got["retries_remaining"], got["budget_exhausted"]), (2, 1, False))
        self.assertEqual((got["executions"], got["card_ids"]), (base[UNIT]["executions"], base[UNIT]["card_ids"]))
        self.assertEqual(out["by_unit"]["u2"], {**base["u2"]})
        self.assertEqual((out["total_retries"], out["units_with_retries"], out["units_total"]), (2, 1, 2))
        spent = rc.unit_retries(tasks, {}, rc.RetryRecords(reruns=[*rows, _row(card="t_3")]), max_retries=3)["by_unit"][UNIT]
        self.assertEqual((spent["retries_remaining"], spent["budget_exhausted"]), (0, True))

    def test_a_unit_without_a_build_and_a_row_without_a_unit_still_count(self):
        code = _task("t_c", 1, phase="verify-code")
        got = rc.unit_retries([code], {}, rc.RetryRecords(reruns=[_row()]), max_retries=2)["by_unit"][UNIT]
        self.assertEqual((got["retries"], got["retries_remaining"], got["executions"]), (1, 1, 0))
        self.assertEqual(rc.build_budget(got, 2), (True, ""), "the first Build stays free")
        torn = {"workstream": WS, "card_id": "t_t", "evidence": {}}
        by_unit = rc.unit_retries([_task("t_b1", 1), _task("t_o", 2, "u2")], {}, rc.RetryRecords(reruns=[torn]),
                                  max_retries=2)["by_unit"]
        self.assertEqual([by_unit[u]["retries"] for u in (UNIT, "u2")], [1, 1])
        implicit = rc.unit_retries([_task("t_b", 1, None)], {}, rc.RetryRecords(reruns=[_row(None)]), max_retries=2,
                                   implicit_unit=True)["by_unit"][None]
        self.assertEqual(implicit["retries"], 1)

    def test_unreadable_reruns_never_grant_capacity(self):
        entry = rc.unit_retries([_task("t_b1", 1)], {}, rc.RetryRecords(reruns=None), max_retries=3)["by_unit"][UNIT]
        self.assertEqual((entry["retries_remaining"], entry["budget_exhausted"]), (None, None))
        self.assertIs(rc.build_budget(entry, 3)[0], False)

    def test_an_owner_decision_grants_nothing_while_its_reruns_are_unreadable(self):
        did = "d_0123456789ab"
        decision = {"id": did, "choice": "different_approach", "why": "owner direction", "assessment_card_id": "t_as"}
        plain, build = _task("t_b0", 1), _task("t_b1", 2, body=ra.retry_decision_stamp_line(did) + "\n## Work\n")
        known_empty, spent = rc.RetryRecords(reruns=[_row()]), rc.RetryRecords(reruns=[_row(epoch=did)])  # one of another epoch
        for records, charges, want in ((known_empty, 0, True), (spent, 1, False), (rc.RetryRecords(reruns=None), None, False)):
            charged = rc.epoch_charges(records, WS, UNIT, did)
            self.assertEqual(charged, charges)
            budget = rc.build_budget(rc.unit_retries([build], {}, records, max_retries=1)["by_unit"][UNIT], 1)
            for mode, choice, builds in (("feature", "different_approach", [build]), ("quick", "different_approach", [build]),
                                         ("feature", "spec_conflict", [build]), ("feature", "complete_fix", [plain])):
                with self.subTest(charges=charges, mode=mode, choice=choice):
                    got = ra.retry_allowance(builds, 1, {**decision, "choice": choice}, True, budget=budget, runs={}, mode=mode,
                                             reruns=charged, newest_rejected=True)
                    allowed = want or (choice == "complete_fix" and charges is not None)  # its one Build is not a rerun's
                    self.assertEqual((got["allowed"], got["limit"], got["decision_id"]), (allowed, not allowed, did))
                    self.assertEqual(got["reason"] == rc.UNKNOWN_RETRIES, charges is None)
            rerun = sr.rerun_allowance([build], {}, 1, decision, entry={"retries": 0}, amendment_done=True, mode="feature",
                                       epoch_used=charged)
            self.assertEqual((rerun.allowed, rerun.assess), (want, charges == 1))
            self.assertIs(ra.retry_allowance([build], 1, None, False, budget=budget, runs={}, reruns=charged)["allowed"], False)
        self.assertIsNone(rc.epoch_charges(rc.RetryRecords(reruns=None), WS, UNIT, None))
        self.assertEqual(rc.epoch_charges(known_empty, WS, UNIT, None), 1)

    def test_a_fresh_limit_counts_stamped_builds_and_reruns_together(self):
        builds = [_task("t_b1", 1), _task("t_b2", 2)]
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
            entry = rc.unit_retries([_task("t_b1", 1)], {}, rc.RetryRecords(reruns=rows), max_retries=2)["by_unit"][UNIT]
            self.assertIs(rc.build_budget(entry, 2)[0], allowed, reruns)
        self.assertEqual(rc.build_budget(None, 2), (True, ""))

    def test_the_last_retry_is_spent_once_and_the_epoch_counts_its_own(self):
        def allowed(used: int, decision: Any = None, **kw: Any) -> sr.RerunAllowance:
            return sr.rerun_allowance(kw.pop("builds", [_task("t_b1", 1)]), {}, kw.pop("limit", 2), decision,
                                      entry={"retries": used}, amendment_done=kw.pop("amended", False), mode="standard",
                                      epoch_used=kw.pop("epoch_used", 0))

        self.assertEqual(allowed(1), sr.RerunAllowance(True))
        self.assertEqual((allowed(2).allowed, allowed(2).assess), (False, True))
        for limit in (None, 0, True, 2.0):
            self.assertIs(allowed(0, limit=limit).allowed, False, limit)
        did = "d_0123456789ab"
        stamped = [_task("t_b1", 1), _task("t_b2", 2, body=f"- Retry-limit decision: `{did}`\n")]
        with mock.patch.object(sr, "parse_retry_decision_stamp", lambda body: did if did in str(body) else None):
            for effect, builds, amended, epoch_used, want in (
                    ("one_build", stamped, False, 0, (False, None)), ("directed_build", stamped, False, 1, (True, did)),
                    ("directed_build", stamped, False, 2, (False, None)), ("directed_build", stamped[:1], False, 0, (False, None)),
                    ("amendment", stamped, True, 0, (True, did)), ("amendment", stamped, False, 0, (False, None)),
                    ("none", stamped[:1], False, 0, (False, None))):
                with self.subTest(effect=effect, epoch_used=epoch_used), \
                        mock.patch.object(sr, "decision_effect", return_value=effect):
                    got = allowed(2, {"id": did, "choice": "x"}, builds=builds, amended=amended, epoch_used=epoch_used)
                    self.assertEqual((got.allowed, got.epoch), want)
                    self.assertTrue(got.allowed or got.reason)
        records = rc.RetryRecords(reruns=[_row(epoch=did), _row(), _row("u2", epoch=did)])
        self.assertEqual(rc.epoch_charges(records, WS, UNIT, did), 1)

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

    def __init__(self, home: Path, max_retries: int = 3) -> None:
        from factonio.orchestrator import spawn_build_card, spawn_verification_pair

        self.home, self.forge = home, _Forge()
        self.repo, self.base, self.head = _feature_repo(home)
        _register_repo(self.repo, specs=(WS,), max_retries=max_retries)
        _set_repo_field("acme-svc", specialist_reviewers=SPECIALISTS)
        known_workstream(WS)
        self.build = spawn_build_card("acme/svc", WS, "U", "body", unit=UNIT)["task_id"]
        _complete(self.build, None, repo="acme/svc", branch="feat", head_sha=self.head)
        out = spawn_verification_pair("acme/svc", WS, branch="feat", base_branch="main", head_sha=self.head, unit=UNIT,
                                      impl_card_id=self.build, gate_verify_on_ci="never")
        assert out["ok"], out
        self.row = _trail_rows("spawn_verify")[0]
        self.round_id = self.row["id"]
        self.cards = {r["id"]: r["card_id"] for r in self.row["evidence"]["specialists"]["reviewers"]}

    def settle(self, reviewer: str = "sdk", verdict: str = "pass", card: Optional[str] = None, **kw: Any) -> None:
        findings = [] if verdict == "pass" else ["PRIOR-FINDING"]
        _complete(card or self.cards[reviewer], verdict, reviewer_id=reviewer, head_sha=self.head, reason="PRIOR-REASON",
                  findings=findings, **kw)

    def request(self, **over: Any) -> dict[str, Any]:
        return {**REQUEST, "change_id": "feat", "round_id": self.round_id, **over}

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

    def publish(self, change: int = 7, *, diff_base: Optional[str] = None) -> None:
        from factonio.trail import log_decision

        log_decision("publish_change", workstream=WS, repo_slug="acme-svc", phase="publish", result="published",
                     evidence={"branch": "feat", "head_sha": self.head, "base_branch": "main", "change_id": change})
        self.forge.live = ChangeBase("main", self.base, self.head, diff_base)


@contextlib.contextmanager
def fixture(**kw: Any) -> Iterator[Fx]:
    with isolated_hermes_home(stores=True) as home:
        fx = Fx(home, **kw)
        with mock.patch("factonio.orchestrator.rerun_target.repo_forge", lambda _repo: fx.forge), \
                mock.patch("factonio.orchestrator.rerun_target.inspect_forge_change_base", lambda _r, _c: fx.forge.live):
            yield fx


def _rows() -> list[dict[str, Any]]:
    return _trail_rows("rerun_specialist")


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
                        conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?" if state == "crashed" else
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
                _complete(card, "pass")
            with mock.patch.object(specialists, "create_specialist_card", fail):
                self.assertTrue(spawn_verification_pair(
                    "acme/svc", WS, branch="feat", base_branch="main", head_sha=fx.head, unit=UNIT, impl_card_id=fx.build,
                    gate_verify_on_ci="never")["ok"])
            fx.round_id = _trail_rows("spawn_verify")[0]["id"]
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


class TestResume(_Case):
    """Resume reads each reviewer's controlling attempt: a dead replacement never leaves its round completed."""

    def _resumed(self, fx: Fx) -> dict[str, Any]:
        from factonio.orchestrator import pause_workstream, resume_workstream

        self.assertTrue(pause_workstream(WS, why="stop")["ok"])
        return resume_workstream(WS, why="go")

    def _settled(self, fx: Fx, *reviewers: str) -> None:
        for lane in ("verify_code_task_id", "verify_behavior_task_id"):
            _complete(fx.row["evidence"][lane], "pass", head_sha=fx.head)
        for reviewer in reviewers:
            fx.settle(reviewer)

    def test_an_unfinished_required_attempt_starts_one_fresh_round_whichever_attempt_it_is(self):
        for rerun in (False, True):
            with self.subTest(rerun=rerun), fixture() as fx:
                self._settled(fx, "maint", *(("sdk",) if rerun else ()))
                card = fx.tool()["card_id"] if rerun else fx.cards["sdk"]
                res = self._resumed(fx)
                self.assertEqual((res["ok"], len(res["started"]), len(_trail_rows("spawn_verify"))), (True, 4, 2), res)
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
        from factonio.orchestrator import pause_resume

        with fixture() as fx:
            self._settled(fx, "maint", "sdk")
            fx.settle(card=fx.tool()["card_id"])
            before = _task_count()
            with mock.patch.object(pause_resume, "specialist_reruns", side_effect=sqlite3.DatabaseError("malformed")), \
                    self.assertRaises(StateUnknown):
                self._resumed(fx)
            self.assertEqual((_task_count(), _trail_rows("resume_workstream")), (before + 1, []), "only the pause's hold Card")
        for torn in (False, True):  # one naming no round, one contradicting this round's attempts
            with self.subTest(torn=torn), fixture() as fx:
                self._settled(fx, "maint", "sdk")
                fx.settle(card=fx.tool()["card_id"])
                evidence = {**_rows()[0]["evidence"], "round": {"round_id": fx.round_id}} if torn else {}
                with contextlib.closing(sqlite3.connect(fx.home / "plugin-data" / "factonio" / "trail.db")) as conn, conn:
                    conn.row_factory = sqlite3.Row
                    row = dict(conn.execute("SELECT * FROM decisions WHERE decision = 'rerun_specialist'").fetchone())
                    row.update(id="d_0123456789ab", evidence_json=json.dumps(evidence))
                    conn.execute(f"INSERT INTO decisions ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", [*row.values()])
                self.assertEqual(len(self._resumed(fx)["started"]), 4)
                fx.row = _trail_rows("spawn_verify")[0]
                fx.cards = {r["id"]: r["card_id"] for r in fx.row["evidence"]["specialists"]["reviewers"]}
                self._settled(fx, "maint", "sdk")
                self.assertEqual(self._resumed(fx)["started"], [], "the fresh round is after the torn record")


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
            with waiting(lambda: update_repo("acme/svc", max_retries=1)):
                res = fx.tool(expected_attempt=2)
            self.assert_refused(res, "1 of 1 retries used", before)
            self.assertEqual(res["awaiting"], "verify")
            with waiting(lambda: update_repo("acme/svc", max_retries=3)):
                self.assertEqual(fx.tool(expected_attempt=2)["retries"], 2)
            self.assertEqual((get_repo("acme/svc") or {})["max_retries"], 3)

    def test_a_setting_saved_during_the_live_proof_counts_and_none_is_saved_before_the_row(self):
        from factonio.orchestrator import specialist_rerun as shell
        from factonio.repos.registry import update_repo

        prove, log = shell.prove_target, shell.log_decision_idempotent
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
                update_repo("acme/svc", max_retries=1)
                saved.set()

            writer = threading.Thread(target=save)

            def racing(*args: Any, **kw: Any) -> Any:
                writer.start()
                self.assertFalse(saved.wait(0.5), "the edit waits until the attempt it was judged by is recorded")
                return log(*args, **kw)

            with mock.patch.object(shell, "log_decision_idempotent", racing):
                self.assertEqual(fx.tool()["max_retries"], 3)
            writer.join(30)
            self.assertTrue(saved.is_set())

    def test_a_superseded_receipt_is_never_replaced_by_a_newer_one(self):
        with fixture() as fx:
            fx.settle()
            from factonio.orchestrator import rerun_target

            real = rerun_target.get_decision
            newer = {**(real(fx.row["evidence"]["mechanical_verify_decision_id"]) or {}), "is_superseded": True}
            with mock.patch.object(rerun_target, "get_decision", return_value=newer):
                self.assert_refused(fx.tool(), sr.FULL_VERIFY, (_task_count(), 0))

    def test_a_branch_never_hides_a_landed_queued_or_published_change(self):
        from factonio.trail import log_decision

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
            log_decision("land_change", workstream=WS, repo_slug="acme-svc", phase="merge", result="queued",
                         evidence={"change_id": 7, "head_sha": fx.head})
            self.assert_refused(fx.tool(change_id=7), "queued to merge", before)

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
            seen: list[str] = []

            def no_row(*_a: Any, card_id: str, **_kw: Any) -> Any:
                seen.extend((card_id, _status(card_id)))
                raise sqlite3.OperationalError("database is locked")

            with mock.patch.object(shell, "log_decision_idempotent", no_row):
                self.assertIs(fx.tool(idempotency_key="k1")["ok"], False)
            self.assertEqual((seen[1], _status(seen[0]), _rows()), ("blocked", "archived", []))
            self.assertEqual((_reviewer()["state"], _reviewer()["controlling_attempt"]), ("pass", 1))
            res = fx.tool(idempotency_key="k1")
            self.assertEqual((res["ok"], res["retries"], res.get("replayed")), (True, 1, None))

    def test_a_process_killed_before_the_row_leaves_a_held_card_the_next_request_removes(self):
        from factonio.orchestrator import specialist_rerun as shell

        with fixture() as fx:
            fx.settle()
            before = set(_all_cards())
            with mock.patch.object(shell, "log_decision_idempotent", side_effect=_Killed), \
                    mock.patch.object(shell, "_discard"), self.assertRaises(_Killed):
                shell.rerun_specialist(fx.request(), actor="cli")
            held = (set(_all_cards()) - before).pop()
            self.assertEqual((_status(held), _rows()), ("blocked", []))
            res = fx.tool()
            self.assertEqual((_status(held), _status(res["card_id"]), len(_rows())), ("archived", "ready", 1))

    def test_a_process_killed_after_the_row_blocks_the_review_until_the_request_repeats(self):
        from factonio.orchestrator import specialist_rerun as shell

        for key in ("k1", None):
            with self.subTest(key=key), fixture() as fx:
                fx.settle()
                real = shell._release

                def killed(conn: Any, ws: str, card_id: str) -> None:
                    raise _Killed

                with mock.patch.object(shell, "_release", killed), self.assertRaises(_Killed):
                    shell.rerun_specialist({**fx.request(), "idempotency_key": key}, actor="orchestrator")
                self.assertIs(shell._release, real)
                [row] = _rows()
                self.assertEqual((_status(row["card_id"]), _reviewer()["controlling_attempt"]), ("blocked", 2))
                self.assertNotEqual(_reviewer()["state"], "pass", "the older pass never clears again")
                res = fx.tool(idempotency_key=key)
                self.assertEqual(res["ok"], key is not None, res)  # a keyed request gets its receipt back
                self.assertEqual((_status(row["card_id"]), len(_rows())), ("ready", 1))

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
        why = "CI failed, see https://ci.test/run/one and /home/me/log"
        with fixture() as fx:
            fx.settle()
            first = fx.tool(why=why, idempotency_key="k1")
            self.assertEqual(fx.tool(why=f"  {why}\n", idempotency_key="k1"), {**first, "replayed": True})
            before = _task_count(), 1
            for other in (why.replace("one", "two"), why.replace("/me/", "/you/"), "A different plain reason"):
                self.assert_refused(fx.tool(why=other, idempotency_key="k1"), "idempotency_key", before)
            with contextlib.closing(sqlite3.connect(fx.home / "plugin-data" / "factonio" / "trail.db")) as conn:
                stored = "\n".join(conn.iterdump())
            self.assertIn("CI failed, see ", _rows()[0]["why"])
            for text in ("ci.test", "/home/me/log", hashlib.sha256(why.encode()).hexdigest()):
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
            unit = workstream_status(workstream=WS)["workstreams"][WS]["units"][UNIT]
            self.assertEqual((unit["retries"], unit["retries_remaining"], unit["max_retries"]), (2, 1, 3))
            res = _client()[1].get(f"{API}/v2/workstreams/{WS}")
            self.assertEqual(res.status_code, 200, res.text)
            [shown] = [u["retry_summary"] for u in res.json()["units"]]
            self.assertEqual((shown["used"], shown["limit"], len(shown["rounds"])), (2, 3, 1), "no Build round is invented")

    def test_at_the_limit_the_last_retry_is_gone_and_one_assessment_starts(self):
        with fixture(max_retries=1) as fx:
            fx.settle()
            fx.settle("maint", "reject")
            for role in ("verify_code_task_id", "verify_behavior_task_id"):
                _complete(fx.row["evidence"][role], "pass", head_sha=fx.head)
            card = fx.tool()["card_id"]
            fx.settle("sdk", "reject", card)
            before = set(_all_cards())
            res = fx.tool(expected_attempt=2)
            self.assertEqual((res["ok"], res["awaiting"]), (False, "assessment"), res)
            self.assertEqual({res["assessment_task_id"]}, set(_all_cards()) - before)
            self.assertIn("[assess]", _get_task(res["assessment_task_id"]).title)
            code, again = fx.cli("--confirm", expected_attempt=2)
            self.assertEqual((code, again["assessment_task_id"], again["awaiting"]), (1, res["assessment_task_id"], "assessment"))
            build = json.loads(_tools()["factonio_spawn_build"]["handler"](
                {"repo": "acme/svc", "workstream": WS, "title": "Again", "body": "Fix", "unit": UNIT}, session_id="s"))
            self.assertEqual((build["ok"], build["retry_limit"]["retries_used"]), (False, 1), build)
            self.assertEqual((len(_rows()), len(set(_all_cards()) - before)), (1, 1))

    def test_an_invalid_request_at_the_limit_starts_no_assessment(self):
        with fixture(max_retries=1) as fx:
            fx.settle()
            fx.settle("maint", "reject")
            fx.tool(reviewer_id="maint")
            self.assert_refused(fx.tool(expected_attempt=2), "Attempt 1 controls", (_task_count(), 1))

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
