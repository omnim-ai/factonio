"""The Dashboard's specialist rerun (#477 Unit 3): the per-reviewer offer and attempt history of
`GET /v2/workstreams/{workstream}` and `POST /specialists/rerun`, through the isolated `/api/plugins/factonio` router over a
real board, Trail and checkout (`test_specialist_rerun.fixture`; only the forge is stubbed)."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from tests import test_specialist_rerun as rr
from tests._env import PLUGIN_ROOT, WORKER_ORIGINS, worker_origin
from tests._mechanical_verify import _feature_repo, _git, approve_test_repo
from tests._repo_fixtures import _complete, _set_repo_field, _task_count
from tests.test_v2_workstreams import API, _client
from tests.test_verify_panel import _cli

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.ports import ChangeBase  # noqa: E402
from factonio.projections import memo, specialist_reruns  # noqa: E402

RERUN = "/specialists/rerun"
PINS = {"repo", "workstream", "unit", "change_id", "round_id", "expected_attempt", "reviewer_id", "expected_head_sha",
        "base_branch", "policy_revision"}
ATTEMPT = {"attempt", "card_id", "ts", "actor", "why", "state", "verdict", "reason", "findings"}
RECEIPT = {"ok", "decision_id", "round_id", "reviewer_id", "attempt", "card_id", "retries", "retries_remaining", "max_retries"}


def _body(action: dict[str, Any], **over: Any) -> dict[str, Any]:
    return {**action["pins"], "why": "The baseline was wrong.", "confirmed": True, "idempotency_key": "k-1", **over}


class _Case(unittest.TestCase):
    change: Optional[int | str] = None  # the Change whose Unit is read, once its branch's Cards are served beside it

    def setUp(self) -> None:
        memo.clear()
        self.addCleanup(memo.clear)
        self.client = _client()[1]

    def get(self, path: str) -> dict[str, Any]:
        res = self.client.get(f"{API}{path}")
        self.assertEqual(res.status_code, 200, res.text)
        return dict(res.json())

    def unit(self, workstream: str = rr.WS) -> dict[str, Any]:
        """The Workstream's one Unit as a warm read serves it, asserted equal to a cold read of the same stores."""
        warm = self.get(f"/v2/workstreams/{workstream}")
        memo.clear()
        cold = self.get(f"/v2/workstreams/{workstream}")
        self.assertEqual([u["specialist_review"] for u in warm["units"]], [u["specialist_review"] for u in cold["units"]])
        self.assertEqual([u["retry_summary"] for u in warm["units"]], [u["retry_summary"] for u in cold["units"]])
        [unit] = [u for u in cold["units"] if self.change is None or (u["change"] or {}).get("change_id") == self.change]
        return dict(unit)

    def reviewers(self) -> dict[str, dict[str, Any]]:
        return {r["id"]: r for r in self.unit()["specialist_review"]["reviewers"]}

    def offer(self, reviewer: str = "sdk") -> dict[str, Any]:
        row = self.reviewers()[reviewer]
        self.assertIsNone(row["rerun_disabled_reason"])
        self.assertIsNotNone(row["rerun_action"], row)
        return dict(row["rerun_action"])

    def withheld(self, needle: str, reviewer: str = "sdk") -> str:
        row = self.reviewers()[reviewer]
        self.assertIsNone(row["rerun_action"])
        self.assertIn(needle, row["rerun_disabled_reason"])
        self.assertNotRegex(row["rerun_disabled_reason"], r"/(home|tmp|dev)/")
        return str(row["rerun_disabled_reason"])

    def post(self, body: Any, **kw: Any) -> Any:
        return self.client.post(f"{API}{RERUN}", json=body, **kw)

    def refused(self, res: Any, status: int, code: str) -> dict[str, Any]:
        self.assertEqual(res.status_code, status, res.text)
        self.assertEqual((set(res.json()), res.json()["detail"]["code"]), ({"detail"}, code))
        self.assertTrue(res.json()["detail"]["message"])
        self.assertNotRegex(res.text, r"/(home|tmp|dev)/|Traceback|SECRET")
        return dict(res.json()["detail"])

    def costs_nothing(self) -> Any:
        return _unchanged(self)


@contextlib.contextmanager
def _unchanged(case: unittest.TestCase) -> Iterator[None]:
    before = _task_count(), len(rr._rows())
    yield
    case.assertEqual((_task_count(), len(rr._rows())), before, "a refusal starts and charges nothing")


def _db(sql: str, *params: Any) -> None:
    with contextlib.closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"])) as conn, conn:
        conn.execute(sql, params)


def _log(decision: str, result: str, **evidence: Any) -> None:
    from factonio.trail import log_decision

    if decision == "land_change":
        from tests._landing import landing
        landing(workstream=rr.WS, repo_slug="acme-svc", result=result, evidence=evidence)
    else:
        log_decision(decision, workstream=rr.WS, repo_slug="acme-svc", phase="merge", result=result, evidence=evidence)


def _policy(**over: Any) -> None:
    _set_repo_field("acme-svc", specialist_reviewers=[{**r, **(over if r["id"] == "sdk" else {})} for r in rr.SPECIALISTS])


def _reviewed(fx: rr.Fx) -> None:
    """The whole round is done and only ``sdk`` rejects."""
    for lane in ("verify_code_task_id", "verify_behavior_task_id"):
        _complete(fx.row["evidence"][lane], "pass", check=True, head_sha=fx.head)
    fx.settle("maint")
    fx.settle("sdk", "reject")


def _second_repository(fx: rr.Fx, max_retries: int) -> None:
    """A later Unit ``u2`` of the same Workstream, built in another Repository with its own Retry limit."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing
    from factonio.repos import add_repo

    (fx.home / "two").mkdir()
    repo, _, head = _feature_repo(fx.home / "two")
    _git(repo, "branch", "-m", "feat", "feat2")
    add_repo("acme/two", local_path=str(repo), clone=False, inspect_remote=False, max_retries=max_retries)
    approve_test_repo("acme/two")
    # A foreign Card on the same board must not change the first Repository's budget.
    # Its Workstream's recorded start does not authorize a Build in acme/two.
    with connect_closing() as conn:
        build = kb.create_task(conn, title="[build] U2", tenant=rr.WS, assignee="factonio", skills=["factonio:build"],
                               body="## Factonio Build Card\n- Repository: `acme/two`\n- Unit: `u2`\n")
    _complete(build, None, repo="acme/two", branch="feat2", head_sha=head)


def _verify_again(fx: rr.Fx, build: str, branch: str = "feat", unit: Optional[str] = rr.UNIT) -> None:
    """The round of ``build`` at the same head becomes the one ``fx`` settles."""
    from factonio.orchestrator import spawn_verification_pair

    rr.complete_build(rr.WS, build, repo="acme/svc", branch=branch, base_branch="main", head_sha=fx.head)
    out = spawn_verification_pair("acme/svc", rr.WS, branch=branch, base_branch="main", head_sha=fx.head, unit=unit,
                                  impl_card_id=build, gate_verify_on_ci="never")
    assert out["ok"], out
    from factonio import ledger
    from factonio.verification.review_record import reviews
    fx.row = reviews(ledger.read(rr.WS))[unit][-1].row
    assert fx.row["card_id"] == build
    fx.cards = {r["id"]: r["card_id"] for r in fx.row["evidence"]["specialists"]["reviewers"]}


def _snapshot(fx: rr.Fx, state: str) -> None:
    from factonio.repos.pr_gate import capture_change_gate_snapshot
    from tests.test_mechanical_verify_dashboard import _gate_result

    capture_change_gate_snapshot("acme/svc", 7, _gate_result(head_sha=fx.head, base_branch="main", repo="acme/svc", state=state),
                                 source="change_gate")


class TestOffer(_Case):
    def test_only_a_confirmed_worker_loss_opens_the_offer(self):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with rr.fixture(max_retries=1) as fx:
            card = fx.cards["sdk"]
            self.withheld("Attempt 1 is pending")
            with connect_closing() as conn:
                self.assertIsNotNone(kb.claim_task(conn, card))
                self.assertTrue(kb.block_task(conn, card, reason="Needs help", kind="capability"))
            self.withheld(f"Card {card} is blocked")
            self.assertIn(f"Card {card} is blocked", fx.tool()["error"])
            with connect_closing() as conn:
                self.assertTrue(kb.archive_task(conn, card))
            with mock.patch("factonio.foundation.store_kanban.continues_from", return_value=False):
                self.withheld("Attempt 1 is pending")
                self.assertIn("pending", fx.tool()["error"])
            self.assertEqual(self.unit()["specialist_review"]["state"], "blocked")
            self.assertEqual(rr._reviewer()["state"], "crashed")
            action = self.offer()
            self.assertEqual(action["pins"]["expected_attempt"], 1)
            self.assertEqual(fx.tool()["retries"], 1)
            self.withheld("Attempt 2 is pending")

    def test_a_settled_reviewer_is_offered_with_every_pin_and_its_own_consequence(self):
        with rr.fixture() as fx:
            fx.settle("sdk", "reject")
            fx.settle("maint")
            sdk, maint = self.offer(), self.offer("maint")
            revision = self.unit()["specialist_review"]["policy_revision"]
            self.assertEqual(sdk["pins"], {
                "repo": "acme-svc", "workstream": rr.WS, "unit": rr.UNIT, "change_id": "feat", "round_id": fx.round_id,
                "expected_attempt": 1, "reviewer_id": "sdk", "expected_head_sha": fx.head, "base_branch": "main",
                "policy_revision": revision})
            self.assertEqual(maint["pins"], {**sdk["pins"], "reviewer_id": "maint"})
            for act in (sdk, maint):
                self.assertEqual((act["kind"], act["method"], act["endpoint"], act["enabled"], act["confirmation"],
                                  act["accepts_idempotency_key"]), ("rerun_specialist", "POST", RERUN, True, "confirm", True))
                [why] = act["inputs"]
                self.assertEqual((why["name"], why["type"], why["required"], why["max_length"]), ("why", "multiline", True, 4000))
                self.assertIn("1 Unit Retry", act["consequence_label"])
            self.assertIn("stop counting toward clearance", sdk["consequence_label"])
            self.assertIn("does not block clearance", maint["consequence_label"])
            self.assertEqual(self.get("/status")["capabilities"].count("rerun_specialist"), 1)

    def test_attempts_are_complete_oldest_first_and_the_same_as_the_cli_and_the_list_carries_none(self):
        with rr.fixture(max_retries=9) as fx:
            fx.settle("sdk", "reject")
            fx.settle("maint")
            self.unit()
            for n in range(1, 6):
                res = self.post(_body(self.offer(), why=f"  again {n}\n", idempotency_key=f"k-{n}"))
                self.assertEqual(res.status_code, 201, res.text)
                self.withheld(f"Attempt {n + 1} is pending")
                fx.settle("sdk", "pass" if n % 2 else "reject", res.json()["card_id"])
            unit = self.unit()
            review = unit["specialist_review"]
            sdk = {r["id"]: r for r in review["reviewers"]}["sdk"]
            self.assertEqual([(a["attempt"], a["state"], a["actor"], a["why"]) for a in sdk["attempts"]], [
                (1, "reject", "orchestrator", None), *((n + 1, "pass" if n % 2 else "reject", "human", f"again {n}") for n in range(1, 6))])
            self.assertEqual({frozenset(a) for a in sdk["attempts"]}, {frozenset(ATTEMPT)})
            self.assertEqual(sdk["controlling_attempt"], 6)
            self.assertEqual({k: sdk[k] for k in ("card_id", "state", "verdict", "reason", "findings")},
                             {k: sdk["attempts"][-1][k] for k in ("card_id", "state", "verdict", "reason", "findings")})
            code, out, err = _cli()("specialists", "status", "acme/svc", "--branch", "feat", "--workstream", rr.WS, "--json")
            self.assertEqual(code, 0, err)
            cli = json.loads(out)["specialist_review"]
            for mine, theirs in zip(review["reviewers"], cli["reviewers"], strict=True):
                self.assertEqual((mine["controlling_attempt"], mine["attempts"]), (theirs["controlling_attempt"], theirs["attempts"]))
            recorded = {k: cli["round"][k] for k in ("unit", "diff_base_sha", "mechanical_verify_decision_id")}
            self.assertEqual({k: review["round"][k] for k in recorded}, recorded)
            self.assertEqual((recorded["unit"], recorded["mechanical_verify_decision_id"]),
                             (rr.UNIT, fx.row["evidence"]["mechanical_verify_decision_id"]))
            self.assertEqual(unit["retry_summary"]["used"], 5)
            self.assertNotIn("attempts", json.dumps(self.get("/v2/workstreams")))
            self.assertNotIn("rerun_action", json.dumps(self.get("/v2/inbox")))

    def test_an_implicit_unit_and_an_advisory_only_policy_are_pinned_as_null(self):
        advisory = [rr.SPECIALISTS[1]]
        with mock.patch.object(rr, "SPECIALISTS", advisory), rr.fixture(unit=None) as fx:
            fx.settle("maint", "reject")
            act = self.offer("maint")
            self.assertEqual((act["pins"]["unit"], act["pins"]["policy_revision"]), (None, None))
            body = _body(act)
            for field in ("unit", "policy_revision"):  # a missing pin is not a null one
                self.assertIn(field, self.refused(self.post({k: v for k, v in body.items() if k != field}), 422,
                                                  "invalid_request")["message"])
            self.assertEqual(self.post(body).status_code, 201)

    def test_the_unit_an_offer_names_is_the_one_rerun_when_another_reviewed_the_same_target(self):
        from factonio.orchestrator import spawn_build_card

        for first, second, change in ((rr.UNIT, None, "feat"), (rr.UNIT, None, 7), (rr.UNIT, "u2", "feat"), (rr.UNIT, "u2", 7),
                                      (None, rr.UNIT, "feat"), (None, None, "feat"), (None, None, 7)):
            with self.subTest(first=first, second=second, change=change), rr.fixture(unit=first) as fx:
                memo.clear()
                self.change = None
                _reviewed(fx)
                if second != first:
                    _verify_again(fx, spawn_build_card("acme/svc", rr.WS, "More", "body", unit=second)["task_id"], unit=second)
                    _reviewed(fx)
                if change == 7:
                    fx.publish(diff_base=fx.base, repo="acme/svc")
                    memo.clear()
                    self.change = 7
                    _snapshot(fx, "OPEN")
                body = _body(self.offer())
                self.assertEqual((body["unit"], body["change_id"], body["round_id"]), (second, change, fx.row["id"]))
                if second is None and first is not None:
                    with self.costs_nothing():  # the tool and the CLI never guess an omitted Unit
                        tool = fx.tool(change_id=change, round_id=body["round_id"], unit=None)
                        code, out, err = _cli()("specialists", "rerun", "acme/svc", "sdk", "--change" if change == 7 else "--branch",
                                                str(change), "--workstream", rr.WS, "--round-id", body["round_id"],
                                                "--expected-attempt", "1", "--why", "again", "--confirm", "--json")
                    self.assertNotEqual(code, 0)
                    for told in (tool, json.loads(out or err)):
                        self.assertIs(told["ok"], False)
                        self.assertIn("cannot be determined", told["error"])
                res = self.post(body)
                self.assertEqual(res.status_code, 201, res.text)
                [row] = rr._rows()
                self.assertEqual((row["evidence"]["round"]["unit"], row["evidence"]["round"]["round_id"]), (second, fx.row["id"]))
                self.withheld("Attempt 2 is pending")
                again = self.post(body)
                self.assertEqual((again.status_code, again.json()), (200, {**res.json(), "replayed": True}))

    def test_a_warm_read_withdraws_the_offer_as_soon_as_its_records_stop_proving_it(self):
        from factonio.orchestrator import pause_workstream

        def receipt(fx: rr.Fx) -> None:
            from factonio.ledger import checks
            rid = fx.row["evidence"]["mechanical_verify_decision_id"]
            available = checks.all_runs
            self.enterContext(mock.patch.object(checks, "all_runs", side_effect=lambda *_: [e for e in available() if e.id != rid]))

        def build(status: str) -> Any:
            def run(_: rr.Fx) -> None:
                out = rr._build()
                self.assertTrue(out["ok"], out)
                _db("UPDATE tasks SET status = ? WHERE id = ?", status, out["task_id"])
            return run

        def deleted(fx: rr.Fx) -> None:
            rr._archive(fx.build)
            rr._delete(fx.build)

        def landed(fx: rr.Fx) -> None:
            from factonio.repos.specialist_gate import specialist_summary
            _log("land_change", "merged", change_id="feat", head_sha=fx.head, repo="acme/svc",
                 specialist_review=specialist_summary(self.unit()["specialist_review"]))

        cases: tuple[tuple[str, Any, str], ...] = (
            ("the receipt is unavailable", receipt, "Mechanical Verification receipt"),
            ("the head landed", landed, "read-only"),
            ("the head is queued", lambda fx: _log("land_change", "queued", change_id="feat", head_sha=fx.head), "queued to merge"),
            ("the brief changed", lambda _: _policy(brief="Other."), "full Verify"),
            ("the reviewer's model changed", lambda _: _policy(model=rr.SPECIALISTS[1]["model"]), "full Verify"),
            ("the inherited model changed", lambda _: _set_repo_field(
                "acme-svc", models={"verify_code": {"provider": "openai", "model": "gpt-5"}}), "model settings changed"),
            ("a newer Build is queued", build("ready"), "follows this Verify round"),
            ("the reviewed Build is deleted", deleted, ""),
            ("the Workstream is paused", lambda _: pause_workstream(rr.WS, why="stop"), "paused"))
        for name, change, needle in cases:
            with self.subTest(name), rr.fixture() as fx:
                memo.clear()
                _reviewed(fx)
                body = _body(self.offer())
                change(fx)
                if name != "the reviewed Build is deleted":  # the Unit has no Build Card left to be served by
                    self.withheld(needle)
                with self.costs_nothing():
                    self.refused(self.post(body), 409, "conflict")

    def test_an_unknown_pause_and_unreadable_records_offer_nothing_and_hide_nothing(self):
        from factonio.repos import rerun_evidence

        with rr.fixture() as fx:
            fx.settle("sdk", "reject")
            self.offer()
            with mock.patch("factonio.orchestrator.detail_pause_fields", return_value={"paused": None, "pause": None}):
                row = self.get(f"/v2/workstreams/{rr.WS}")["units"][0]["specialist_review"]["reviewers"][0]
                self.assertEqual((row["rerun_action"], row["rerun_disabled_reason"]), (None, specialist_reruns.PAUSE_UNKNOWN))
            self.offer()  # the held view was a copy: nothing withdrew the memoized offer
            memo.clear()
            from factonio.ledger import LedgerUnavailable
            with mock.patch.object(rerun_evidence.checks, "all_runs", side_effect=LedgerUnavailable("SECRET")):
                unit = self.get(f"/v2/workstreams/{rr.WS}")["units"][0]
            review = unit["specialist_review"]
            self.assertEqual((review["state"], review["failing_reviewer_ids"]), ("blocked", ["sdk"]))
            self.assertIn("cannot be read", review["reviewers"][0]["rerun_disabled_reason"])
            self.assertTrue(unit["stage_flow"])

    def test_at_the_limit_the_reason_names_what_the_unit_waits_for_and_a_read_starts_nothing(self):
        with rr.fixture(max_retries=1) as fx:
            _reviewed(fx)
            act = self.offer()
            first = self.post(_body(act))
            self.assertEqual((first.status_code, first.json()["retries_remaining"]), (201, 0), first.text)
            fx.settle("sdk", "reject", first.json()["card_id"])
            before = _task_count()
            reason = self.withheld("")
            self.assertRegex(reason, r"(?i)retr")
            self.assertEqual(_task_count(), before, "a read creates no assessment")
            body = _body(act, expected_attempt=2, idempotency_key="k-2")
            detail = self.refused(self.post(body), 409, "conflict")
            self.assertEqual((detail["awaiting"], detail["retries_used"], detail["max_retries"]), ("assessment", 1, 1))
            self.assertEqual(_task_count(), before + 1)
            self.assertNotEqual(self.withheld(""), reason, "the served wait follows the assessment")

    def test_each_unit_is_offered_under_the_retry_limit_of_its_own_repository(self):
        for own, other, status in ((1, 3, 409), (3, 1, 201), (1, None, 409), (3, None, 201)):
            with self.subTest(own=own, other=other), rr.fixture(max_retries=own) as fx:
                memo.clear()
                self.change = None
                _reviewed(fx)
                act = self.offer()
                fx.settle("sdk", "reject", self.post(_body(act)).json()["card_id"])
                if other is not None:
                    _second_repository(fx, other)
                    self.change = "feat"
                if status == 201:
                    self.assertEqual(self.offer()["pins"]["expected_attempt"], 2)
                else:
                    self.assertIn("Not started", self.withheld(f"1 of {own} retries used"))
                res = self.post(_body(act, expected_attempt=2, idempotency_key="k-2"))
                self.assertEqual(res.status_code, status, res.text)
                if status == 201:
                    self.assertEqual((res.json()["retries"], res.json()["max_retries"]), (2, own))
                else:
                    self.assertIn("Queued", self.withheld(f"1 of {own} retries used"), "its own assessment, not the other limit's")

    def test_an_owner_decision_binds_to_the_reviewed_changes_own_repository(self):
        from factonio import trail
        from tests._repair import answer

        with rr.fixture(max_retries=1) as fx:
            trail.record_transition("start_workstream", workstream=rr.WS, repo_slug="acme-svc", phase="define", why="r", evidence={"mode": "quick"})
            _reviewed(fx)
            act = self.offer()
            fx.settle("sdk", "reject", self.post(_body(act)).json()["card_id"])
            limit = self.refused(self.post(_body(act, expected_attempt=2, idempotency_key="k-2")), 409, "conflict")
            _complete(limit["assessment_task_id"], None, outcome="different_approach", why="w", recommendation="r")
            result = answer(rr.WS, limit["assessment_task_id"], "different_approach", "Another way.")
            _verify_again(fx, result["task_id"])
            _reviewed(fx)
            _second_repository(fx, 1)
            self.change = "feat"
            res = self.post(_body(self.offer(), idempotency_key="k-3"))
            self.assertEqual((res.status_code, res.json().get("retries"), res.json().get("max_retries")), (201, 1, 1), res.text)

    def test_the_pins_of_a_long_branch_name_are_accepted(self):
        from factonio.orchestrator import spawn_build_card

        with rr.fixture() as fx:
            branch = f"x/{'a' * 120}/{'b' * 89}"
            self.assertEqual(len(branch), 212)
            _git(fx.repo, "branch", branch, fx.head)
            _verify_again(fx, spawn_build_card("acme/svc", rr.WS, "U2", "body", unit="u2")["task_id"], branch, "u2")
            _reviewed(fx)
            [review] = [r for u in self.get(f"/v2/workstreams/{rr.WS}")["units"]
                        if (r := u["specialist_review"]) is not None and r["round"]["unit"] == "u2"]
            body = _body(review["reviewers"][0]["rerun_action"])
            self.assertEqual(body["change_id"], branch)
            self.refused(self.post({**body, "base_branch": branch}), 409, "conflict")  # a valid name, not the reviewed base
            self.assertEqual(self.post(body).status_code, 201)

    def test_a_linked_change_is_offered_while_open_and_read_only_once_closed(self):
        with rr.fixture() as fx:
            fx.settle("sdk", "reject")
            self.offer()
            fx.publish(diff_base=fx.base)
            self.withheld("published as Change #7")
            _db("UPDATE task_runs SET metadata = json_set(metadata, '$.pr_number', 7) WHERE task_id = ?", fx.build)
            memo.clear()
            self.withheld("published as Change #7")  # changing the finished report cannot supply the missing link
            fx.publish(diff_base=fx.base, repo="acme/svc")
            self.change = 7
            _snapshot(fx, "OPEN")
            act = self.offer()
            self.assertEqual((act["pins"]["change_id"], act["pins"]["round_id"]), (7, fx.round_id))
            _snapshot(fx, "CLOSED")
            from factonio.ledger import closures
            action = closures.request(rr.WS, "close_change", "owner", repo="acme/svc", change_id=7)
            closures.settle(action, dict(workstream=rr.WS, repo_slug="acme/svc", card_id=fx.build, result="abandoned",
                                         evidence=dict(change_id=7, change_closed=True, repo="acme/svc")))
            self.withheld("closed")
            fx.forge.state = "closed"
            self.refused(self.post(_body(act)), 409, "conflict")
            fx.forge.state = "open"
            fx.forge.live = ChangeBase("main", fx.base, "c" * 40)
            self.refused(self.post(_body(act)), 409, "conflict")
            fx.forge.live = ChangeBase("main", fx.base, fx.head, fx.base)
            self.assertEqual(self.post(_body(act)).status_code, 201)

    def test_an_earlier_round_keeps_its_attempts_and_is_never_offered(self):
        from factonio.orchestrator import spawn_verification_pair

        with rr.fixture() as fx:
            _reviewed(fx)
            old = self.offer()
            res = self.post(_body(old))
            fx.settle("sdk", "reject", res.json()["card_id"])
            moved = _git(fx.repo, "commit-tree", f"{fx.head}^{{tree}}", "-p", fx.head, "-m", "more")
            _git(fx.repo, "update-ref", "refs/heads/feat", moved)
            build = rr._build()["task_id"]
            rr.complete_build(rr.WS, build, repo="acme/svc", branch="feat", head_sha=moved)
            out = spawn_verification_pair("acme/svc", rr.WS, branch="feat", base_branch="main", head_sha=moved, unit=rr.UNIT,
                                          impl_card_id=build, gate_verify_on_ci="never")
            self.assertTrue(out["ok"], out)
            review = self.unit()["specialist_review"]
            [earlier] = review["history"]
            sdk = earlier["reviewers"][0]
            self.assertEqual([(a["attempt"], a["state"]) for a in sdk["attempts"]], [(1, "reject"), (2, "reject")])
            self.assertEqual({(r["rerun_action"], r["rerun_disabled_reason"]) for r in earlier["reviewers"]}, {(None, None)})
            self.assertEqual([len(r["attempts"]) for r in review["reviewers"]], [1, 1])
            with self.costs_nothing():
                self.refused(self.post(_body(old, expected_attempt=2, idempotency_key="k-2")), 409, "conflict")


class TestEndpoint(_Case):
    def test_a_worker_is_refused_before_the_body_or_any_store_is_read(self):
        from dashboard import v2_writes

        with rr.fixture() as fx:
            fx.settle()
            with self.costs_nothing():
                for origin in WORKER_ORIGINS:
                    with self.subTest(origin=origin), worker_origin(origin), \
                            mock.patch.object(v2_writes, "json_body", side_effect=AssertionError("body read")), \
                            mock.patch("factonio.orchestrator.get_repo", side_effect=AssertionError("looked up")):
                        self.refused(self.client.post(f"{API}{RERUN}", content=b"{nope"), 403, "forbidden")

    def test_a_new_attempt_is_201_and_the_same_request_again_is_its_first_receipt(self):
        with rr.fixture() as fx:
            fx.settle("sdk", "pass")
            fx.settle("maint")
            self.assertEqual(self.unit()["specialist_review"]["state"], "pass")
            body = _body(self.offer(), why="  The baseline\nwas wrong. ")
            res = self.post(body)
            self.assertEqual((res.status_code, set(res.json())), (201, RECEIPT), res.text)
            self.assertEqual({k: res.json()[k] for k in RECEIPT - {"decision_id", "card_id"}}, {
                "ok": True, "round_id": fx.round_id, "reviewer_id": "sdk", "attempt": 2, "retries": 1, "retries_remaining": 2,
                "max_retries": 3})
            [row] = rr._rows()
            self.assertEqual((row["id"], row["actor"], row["why"]), (res.json()["decision_id"], "human", "The baseline\nwas wrong."))
            unit = self.unit()
            self.assertEqual((unit["specialist_review"]["state"], unit["retry_summary"]["used"]), ("blocked", 1))
            [listed] = [w for w in self.get("/v2/workstreams")["workstreams"] if w["workstream"] == rr.WS]
            self.assertEqual(listed["needs_you_count"], 0)
            self.assertIn(row["id"], json.dumps(self.get("/v2/trail")))
            fx.settle("sdk", "reject", res.json()["card_id"])
            from factonio.orchestrator.handoffs import check_questions
            check_questions()
            self.assertEqual([i["workstream"] for i in self.get("/v2/inbox")["items"] if i["kind"] == "decision"
                              and "retry_sdk" in {a["pins"].get("option") for a in i["actions"]}], [rr.WS])
            with self.costs_nothing():
                again = self.post({k: v for k, v in body.items() if k != "idempotency_key"}, headers={"Idempotency-Key": "k-1"})
                self.assertEqual((again.status_code, again.json()), (200, {**res.json(), "replayed": True}))
                for over in ({"why": "Another reason."}, {"reviewer_id": "maint"}, {"expected_head_sha": "b" * 40}):
                    self.refused(self.post({**body, **over}), 409, "conflict")

    def test_every_invalid_body_is_422_and_names_no_value(self):
        with rr.fixture() as fx:
            fx.settle()
            body = _body(self.offer())
            bad: dict[str, tuple[Any, ...]] = {
                "why": ("", " \n", "w" * 4001, None, 3, "a\x00SECRET"), "confirmed": (False, None, 1, "true"),
                "expected_attempt": (0, -1, True, 1.0, "1", None), "change_id": (0, True, 1.5, "", " ", None, ["feat"]),
                "unit": ("", " ", 1), "round_id": ("", None, "SECRET x"), "workstream": ("", None), "repo": ("", None),
                "reviewer_id": ("", None, "SECRET X"), "expected_head_sha": ("", "abc1234", None, "g" * 40), "base_branch": ("", None, 1),
                "policy_revision": ("", "SECRET", 1), "idempotency_key": ("", " ", None, "k" * 129, 1),
                "actor": ("human",), "model": ("SECRET",), "override": (True,)}
            with self.costs_nothing():
                for field, values in bad.items():
                    for value in values:
                        with self.subTest(field=field, value=str(value)[:12]):
                            self.refused(self.post({**body, field: value}), 422, "invalid_request")
                for field in (*sorted(PINS), "why", "confirmed", "idempotency_key"):
                    with self.subTest(missing=field):
                        self.refused(self.post({k: v for k, v in body.items() if k != field}), 422, "invalid_request")
                for raw in (b"", b"[]", b"{nope", json.dumps(body).replace('"expected_attempt": 1', '"expected_attempt": NaN').encode(),
                            json.dumps(body)[:-1].encode() + b', "why": "twice"}'):
                    with self.subTest(raw=raw[:9]):
                        self.refused(self.client.post(f"{API}{RERUN}", content=raw, headers={"Content-Type": "application/json"}),
                                     422, "invalid_request")
                self.refused(self.post(body, headers={"Idempotency-Key": "other"}), 422, "invalid_request")
                self.refused(self.client.post(f"{API}{RERUN}?force=1", json=body), 422, "invalid_request")

    def test_unknown_targets_stale_pins_and_failing_stores_have_their_own_status(self):
        from factonio import orchestrator
        from factonio.foundation.store_kanban import CardStateUnknown

        with rr.fixture() as fx:
            fx.settle()
            body = _body(self.offer())
            with self.costs_nothing():
                for over in ({"repo": "acme/none"}, {"workstream": "t-none"}):
                    self.refused(self.post({**body, **over}), 404, "not_found")
                for over in ({"unit": "u2"}, {"unit": None}, {"expected_head_sha": "b" * 40}, {"base_branch": "dev"},
                             {"policy_revision": None}, {"policy_revision": "1" * 64}, {"expected_attempt": 2},
                             {"round_id": "d_0123456789ab"}, {"reviewer_id": "nobody"}, {"change_id": 9}):
                    with self.subTest(over=over):
                        self.refused(self.post({**body, **over}), 409, "conflict")
                fx.forge.listed = None
                self.refused(self.post(body), 502, "forge_unavailable")
                fx.forge.listed = []
                for exc in (CardStateUnknown("/home/me/SECRET"), sqlite3.OperationalError("/home/me/SECRET"), RuntimeError("SECRET")):
                    with self.subTest(exc=type(exc).__name__), mock.patch.object(orchestrator, "rerun_specialist", side_effect=exc):
                        self.refused(self.post(body), 503, "store_unavailable")
                with mock.patch("factonio.orchestrator.specialist_rerun.open_board", side_effect=sqlite3.OperationalError("SECRET")):
                    self.refused(self.post(body), 503, "store_unavailable")
            self.assertEqual(self.post(body).status_code, 201)

    def test_a_secret_in_the_reason_is_withheld_everywhere_it_is_shown(self):
        with rr.fixture() as fx:
            fx.settle()
            res = self.post(_body(self.offer(), why="see /home/me/notes DB_PASSWORD=SECRET-notes\nthe baseline was wrong"))
            self.assertEqual(res.status_code, 201, res.text)
            [_, latest] = self.reviewers()["sdk"]["attempts"]
            self.assertIn("/home/me/notes", latest["why"])
            self.assertIn("the baseline was wrong", latest["why"])
            self.assertNotIn("SECRET", json.dumps([latest, self.get("/v2/trail")]))


if __name__ == "__main__":
    unittest.main()
