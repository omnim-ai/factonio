"""The Retry assessment, its Unit, and the owner's question over the real Dashboard router and disposable stores."""

from __future__ import annotations

import contextlib
import json
import os
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio import ledger, trail  # noqa: E402
from tests.test_repair_start import kept_spec, replace_plan  # noqa: E402
from factonio.orchestrator import actions, decisions, repair_questions, retry_limit  # noqa: E402
from factonio.projections import memo, retry_limit as rl  # noqa: E402
from tests._promise_world import _in_terminal  # noqa: E402
from tests._repair import answer, question  # noqa: E402
from tests.test_findings_ledger import REPO, SHA1, SHA2, WS, _register, _seed, card, run  # noqa: E402
from tests.test_orchestrator_unit_guards import _call_tool, _tools  # noqa: E402
from tests.test_retry_limit import (  # noqa: E402
    REVIEW, _cards, _complete, _db, _define_card, _full_fix, _mode, _reject, _rows, at_limit, item,
)
from tests.test_v2_workstreams import API, _client  # noqa: E402

SLUG = REPO.replace("/", "-")
CHOICES = {"complete_fix": "One more Build", "different_approach": "Try another approach",
           "spec_conflict": "Change the request", "verification_problem": "Fix the check"}
NOTE = {"name": "note", "label": "Note (optional)", "type": "multiline", "required": False, "max_length": 4000, "initial": None}
DELIVERY = {"pr_number": 7, "repo": REPO, "head_sha": SHA2, "base_branch": "main"}


def sql(statement: str, *args: Any) -> None:
    with contextlib.closing(_db()) as conn, conn:
        conn.execute(statement, args)


def _set(card_id: str, status: str, *, started: float | None = None, kind: str | None = None) -> None:
    with contextlib.closing(_db()) as conn, conn:
        conn.execute("UPDATE tasks SET status = ?, block_kind = ? WHERE id = ?", (status, kind, card_id))
        if started is not None:
            conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at) VALUES (?, 'factonio', 'running', ?)",
                         (card_id, started))


def _later_run(cid: str, data: dict[str, Any]) -> None:
    """Change the board after handoff without writing another assessment record."""
    with contextlib.closing(_db()) as conn, conn:
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                     "VALUES (?, 'factonio', 'done', 3, 4, 'completed', ?)", (cid, json.dumps(data)))


def _run_id(card_id: str) -> int:
    with contextlib.closing(_db()) as conn:
        return int(conn.execute("SELECT MAX(id) FROM task_runs WHERE task_id = ?", (card_id,)).fetchone()[0])


def _events(kind: str) -> list[ledger.Event]:
    from tests._promise_world import actions
    return [e for e in (actions(WS) if kind.startswith("action.") else ledger.read(WS)) if e.type == kind]


def _pins(action: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {**action["pins"], "confirmed": True, **extra}


class _Api:
    def __init__(self) -> None:
        _, self.client = _client()

    def get(self, path: str, **params: Any) -> dict[str, Any]:
        memo.clear()
        res = self.client.get(f"{API}/v2/{path}", params=params)
        assert res.status_code == 200, res.text
        return dict(res.json())

    def detail(self) -> dict[str, Any]:
        return self.get(f"workstreams/{WS}")

    def unit(self) -> dict[str, Any]:
        units = self.detail()["units"]
        stepped = [u for u in units if u["retry_limit"] is not None]
        assert len(stepped) <= 1, stepped
        return stepped[0] if stepped else units[0]

    def summary_unit(self) -> dict[str, Any]:
        [stream] = [w for w in self.get("workstreams")["workstreams"] if w["workstream"] == WS]
        [unit] = [u for u in stream["units"] if u["retry_limit"] is not None] or stream["units"]
        return unit

    def inbox(self) -> list[dict[str, Any]]:
        return [i for i in self.get("inbox")["items"] if i["kind"] in ("retry_assessment", "decision")]

    def offers(self) -> dict[str, Any]:
        [row] = self.inbox()
        assert row["kind"] == "decision", row
        return {a["pins"]["option"]: a for a in row["actions"]}

    def post(self, body: Any) -> Any:
        return self.client.post(f"{API}/v2/decide", json=body)


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.api, self.tools = _Api(), _tools()
        self.addCleanup(memo.clear)

    @contextlib.contextmanager
    def home(self) -> Iterator[None]:
        # The synthetic PR has a known base and commit. Only the forge and local Git are outside the screen test.
        memo.clear()
        live = mock.Mock(state="open", base_branch="main", head_sha=SHA2)
        with isolated_hermes_home() as home, mock.patch("factonio.repos.delivery_target.inspect_forge_change_identity", return_value=live), \
                mock.patch("factonio.orchestrator.build.seed_reviewed_branch", return_value="acme-svc/retry-12345678"):
            _register(home, max_retries=1)
            yield

    def build(self, unit: str | None = "u1", **extra: Any) -> dict[str, Any]:
        return _call_tool(self.tools, "factonio_spawn_build", repo=REPO, workstream=WS, title="Again", body="Fix", unit=unit, **extra)

    def assess(self, mode: str = "feature", unit: str | None = "u1", *, delivery: dict[str, Any] | None = None) -> str:
        _mode(mode)
        if mode == "feature":
            _seed([_define_card()], {})
        at_limit(unit=unit, delivery=delivery)
        return str(self.build(unit)["retry_limit"]["assessment_task_id"])

    def ready(self, mode: str = "feature", unit: str | None = "u1", **meta: Any) -> str:
        cid = self.assess(mode, unit)
        _complete(cid, {**_full_fix(cid), **meta})
        self.assertIsNotNone(question(WS, cid))
        return cid

    def record(self, option: str, **extra: Any) -> str:
        res = self.api.post(_pins(self.api.offers()[option], **extra))
        self.assertEqual(res.status_code, 201, res.text)
        data = res.json()
        self.assertEqual({k: data[k] for k in ("ok", "workstream", "replayed")}, {"ok": True, "workstream": WS, "replayed": False})
        self.assertTrue(data["message"].startswith("Decision recorded."), data)
        self.assertIn(data["delivery"], ("done", "pending", None))
        return str(data["decision_id"])

    def started(self, did: str) -> str:
        [req] = [e for e in _events("action.requested") if e.cause == did and e.data["kind"] == "retry_limit"]
        [end] = [e for e in _events("action.settled") if e.cause == req.id]
        self.assertEqual(end.data["outcome"], "done")
        return str(end.data["result"]["card_id"])

    def refused(self, body: Any, status: int = 409) -> None:
        before = _cards(), _events("decision.made"), _events("action.requested")
        res = self.api.post(body)
        code = {403: "forbidden", 409: "conflict", 422: "invalid_request", 503: "store_unavailable"}[status]
        self.assertEqual(res.status_code, status, res.text)
        self.assertEqual(res.json()["detail"]["code"], code, res.text)
        self.assertEqual((_cards(), _events("decision.made"), _events("action.requested")), before)

    def moved_after_validation(self, body: dict[str, Any], change: Any, *, survives: bool = False) -> None:
        # A change after validation cannot undo an appended answer. Check delivery separately.
        real = decisions._prepare_answer
        after = {}

        def move(*args: Any) -> Any:
            prepared = real(*args)
            change()
            after.update(_cards())
            return prepared

        with mock.patch.object(decisions, "_prepare_answer", move):
            res = self.api.post(body)
        self.assertEqual(res.status_code, 201, res.text)
        [made] = _events("decision.made")
        [request] = _events("action.requested")
        [end] = _events("action.settled")
        self.assertEqual((made.cause, request.cause, end.cause), (body["question"], made.id, request.id))
        if survives:
            self.assertEqual(end.data["outcome"], "done")
            self.assertEqual(set(_cards()) - set(after), {self.started(made.id)})
        else:
            self.assertEqual(end.data["outcome"], "refused")
            self.assertEqual(_cards(), after)
        self.assertNotIn(body["question"], [a["pins"]["question"] for i in self.api.inbox() for a in i["actions"]])


class TestRetryLimitStates(_Case):
    def test_verify_then_not_started_serve_quiet_words_and_reads_create_no_card(self):
        with self.home():
            at_limit(newest_status="running")
            self.assertEqual(self.api.unit()["retry_limit"], {
                "state": "verify", "status": "pending", "label": "If this round is rejected",
                "sentence": "The last Retry the limit allows. If it is rejected, the assessment runs, then you decide.",
                "featured": False, "assessment": None, "decision": None, "amendment": None})
        with self.home():
            at_limit()
            before = set(_cards())
            for _ in range(3):
                unit = self.api.unit()
            summary = self.api.summary_unit()
            self.assertEqual(set(_cards()), before)
            self.assertEqual(_rows("spawn_assessment"), [])
            self.assertEqual(summary["retry_limit"], {
                "state": "not_started", "status": "pending", "label": "Not started",
                "sentence": "It starts when the orchestrator next asks for a Build. No Build starts until it finishes "
                            "and you decide.", "featured": True})
            self.assertEqual({k: unit["retry_limit"][k] for k in rl.SUMMARY_KEYS}, summary["retry_limit"])
            self.assertEqual((unit["retry_limit"]["assessment"], unit["need"]), (None, None))
            self.assertNotIn("decide", {a["kind"] for a in unit["actions"]})
            self.assertEqual(self.api.inbox(), [])

    def test_assessment_queued_running_and_blocked_are_handled_and_only_running_is_live(self):
        with self.home():
            card_id = self.assess()
            unit = self.api.unit()
            limit = unit["retry_limit"]
            self.assertEqual((limit["state"], limit["status"], limit["label"]), ("assessment", "pending", "Queued"))
            self.assertEqual(limit["assessment"]["card"]["id"], card_id)
            self.assertIsNone(limit["assessment"]["outcome"])
            self.assertNotEqual(unit["badge"], "Assessing")
            [row] = self.api.inbox()
            self.assertEqual((row["needs_you"], row["lane"], row["actions"], row["card_id"]), (False, "handled", [], card_id))
            self.assertEqual(row["lane_reason"], rl.LANE_REASONS["pending"])
            _set(card_id, "running", started=1_790_000_000.0)
            unit = self.api.unit()
            self.assertEqual((unit["state"], unit["activity"], unit["badge"], unit["tone"]), ("running", "running", "Assessing", None))
            self.assertEqual(unit["live_anchors_ms"], [1_790_000_000_000])
            self.assertEqual(unit["active_seconds"], 0)
            self.assertEqual(unit["retry_limit"]["label"], "Running")
            self.assertIn("reviews why 1 Retries did not pass", unit["retry_limit"]["sentence"])
            self.assertEqual(self.api.inbox()[0]["lane_reason"], rl.LANE_REASONS["running"])
            _set(card_id, "blocked")
            unit = self.api.unit()
            self.assertEqual((unit["retry_limit"]["status"], unit["retry_limit"]["label"]), ("fail", "Blocked"))
            self.assertNotEqual(unit["badge"], "Assessing")
            self.assertEqual(self.api.inbox()[0]["lane_reason"],
                             "The Retry assessment is blocked. You decide what happens next when it finishes.")
            _set(card_id, "blocked", kind="needs_input")
            limit = self.api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["status"], limit["label"], limit["assessment"]["card"]["display_status"]),
                             ("assessment", "needs_input", "Needs input", "needs_input"))
            [row] = self.api.inbox()
            self.assertEqual((row["lane"], row["actions"], row["lane_reason"]), ("handled", [],
                             "The Retry assessment is waiting for your input. You decide what happens next when it finishes."))
            _set(card_id, "triage", kind="needs_input")
            self.assertEqual(self.api.unit()["retry_limit"]["status"], "fail")

    def test_a_queued_last_permitted_build_without_runs_or_receipts_serves_verify(self):
        for first in ("done", "archived"):
            with self.subTest(first_build=first), self.home():
                b1, b2 = card("t_b1", "build", 0, status=first), card("t_b2", "build", 2, status="ready")
                c1 = {**card("t_c1", "code", 1), "parents": ("t_b1",)}
                _seed([b1, c1, b2], {"t_b1": [run(pr_number=7, repo=REPO, head_sha=SHA1)],
                                     "t_c1": [run("reject", REVIEW, head_sha=SHA1)]})
                self.assertEqual((_rows("mechanical_verify"), _events("decision.made")), ([], []))
                self.assertEqual(self.api.unit()["retry_limit"]["state"], "verify")
                self.assertEqual(self.api.summary_unit()["retry_limit"]["state"], "verify")


class TestBlockedReason(_Case):
    def test_every_featured_state_serves_a_reason_that_reads_on_its_own_and_does_not_repeat_the_status(self):
        ends = "No Build starts until it finishes and you decide."
        until = "No Build starts until you decide."
        seen: set[str] = set()

        def expect(state: str, want: str | None) -> None:
            detail = self.api.detail()
            view = detail["work_view"]
            [unit] = [u for u in detail["units"] if u["retry_limit"] is not None]
            [entry] = [e for e in (*view["open"], *view["done"]) if e["key"] == unit["key"]]
            seen.add(unit["retry_limit"]["state"])
            with self.subTest(state=state, want=want):
                self.assertEqual((unit["retry_limit"]["state"], entry["blocked_reason"]), (state, want))
                for said in (entry["status_label"], entry["status_label"].split(".")[0], "Retry limit reached"):
                    self.assertNotIn(said, want or "")

        with self.home():
            at_limit()
            expect("not_started", f"The Retry assessment starts when the orchestrator next asks for a Build. {ends}")
        with self.home():
            cid = self.assess()
            expect("assessment", f"The Retry assessment starts when a worker is free. {ends}")
            _set(cid, "running", started=1_790_000_000.0)
            expect("assessment", f"The Retry assessment reviews why 1 Retry did not pass. {ends}")
            for kind in ("needs_input", "capability"):
                _set(cid, "blocked", kind=kind)
                expect("assessment", "No Build starts until the Retry assessment finishes and you decide.")
            fix = _full_fix(cid)
            _complete(cid, {**fix, "inventory": [item(*fix["inventory"][0]["finding_ids"], location=f"a{n}.py:1") for n in range(13)]})
            question(WS, cid)
            expect("owner_decision", f"The Retry assessment lists 13 violations for one more Build to fix. {until}")
            amendment = self.started(self.record("spec_conflict"))
            chose = "You chose a Specification change."
            expect("amendment", f"{chose} No Build starts until its amendment is done. Then the Retry limit starts fresh.")
            for kind, held in (("needs_input", "needs your input"), ("capability", "is blocked")):
                _set(amendment, "blocked", kind=kind)
                expect("amendment", f"{chose} Its amendment {held}. No Build starts until it is done.")
            from tests.test_retry_limit import _submit_amendment
            _set(amendment, "ready")
            _submit_amendment(amendment)
            _complete(amendment, {})
            expect("build_allowed", None)
        for meta, want in (({"outcome": "different_approach"}, f"The Retry assessment recommends a different approach. {until}"),
                           ({"outcome": "complete_fix"}, "The Retry assessment finished without a usable result because "
                            "it gives no valid outcome; no choice can be recorded until it is corrected."),
                           (None, f"The Retry assessment lists 1 violation for one more Build to fix. {until}")):
            with self.home():
                cid = self.assess()
                if meta and meta["outcome"] == "complete_fix":
                    with self.assertRaisesRegex(ValueError, "inventory"):
                        _complete(cid, {**meta, "why": "w", "recommendation": "r"})
                    _set(cid, "done")
                else:
                    _complete(cid, _full_fix(cid) if meta is None else {**meta, "why": "w", "recommendation": "r"})
                question(WS, cid)
                expect("owner_decision", want)
        with self.home():
            self.ready(outcome="verification_problem", inventory=None)
            self.record("verification_problem")
            expect("stopped", "No Build follows your decision. The problem to fix is in verification, not in this Change.")
        self.assertLessEqual(rl.FEATURED, seen)


class TestOwnerDecision(_Case):
    def test_a_done_assessment_asks_the_owner_with_four_served_choices(self):
        with self.home():
            cid = self.ready()
            unit = self.api.unit()
            limit = unit["retry_limit"]
            self.assertEqual((limit["state"], limit["status"], limit["label"], limit["featured"]),
                             ("owner_decision", "warn", "Recommends one more Build", True))
            self.assertEqual(limit["sentence"], "It lists 1 violations for that Build to fix. No Build starts until you decide.")
            self.assertEqual((limit["assessment"]["outcome"], limit["assessment"]["outcome_label"],
                              limit["assessment"]["after_round"]), ("complete_fix", "One more Build", 2))
            [asked] = _events("decision.asked")
            facts = asked.data["facts"]
            self.assertEqual((asked.data["repo"], facts["unit"], facts["card_id"], facts["run_id"]), (SLUG, "u1", cid, _run_id(cid)))
            [row] = self.api.inbox()
            self.assertEqual((row["needs_you"], row["lane"], row["kind"]), (True, "needs_you", "decision"))
            self.assertEqual(self.api.detail()["needs_you_count"], 1)
            self.assertEqual(self.api.get("inbox")["summary"]["need_you_count"], 1)
            acts = row["actions"]
            self.assertEqual([a["label"] for a in acts], list(CHOICES.values()))
            for act, option in zip(acts, CHOICES, strict=True):
                self.assertEqual((act["kind"], act["enabled"], act["endpoint"], act["confirmation"], act["accepts_idempotency_key"]),
                                 ("decide", True, "/v2/decide", "confirm", False))
                self.assertEqual(act["pins"], {"stream": WS, "question": asked.id, "digest": asked.data["digest"], "option": option})
                self.assertEqual(act["inputs"], [NOTE])
            self.assertEqual(self.api.get(f"questions/{asked.id}")["actions"], acts)
            brief = row["intervention"]
            self.assertEqual((brief["type"], brief["headline"]), ("decision", "Repairs stopped for u1. What should happen next?"))
            self.assertIn("one more\nRecommendation: do it", brief["why"])
            self.assertEqual([o["id"] for o in brief["options"] if o["recommended"]], ["complete_fix"])
            tax = self.api.get("meta/taxonomy")["inbox_kinds"]
            self.assertIn({"code": "decision", "label": "Owner question"}, tax)
            self.assertIn({"code": "retry_assessment", "label": "Retry assessment"}, tax)
            with self.subTest(surface="Unit"):
                self.assertEqual((unit["need"], unit["activity"]), ({"item_id": row["id"], "kind": "decision"}, "needs_you"))
            with self.subTest(surface="Inbox"):
                self.assertEqual((row["card_id"], row["unit_key"], row["title"]), (cid, unit["key"], unit["title"]))
            with self.subTest(surface="Inbox summary"):
                self.assertEqual(row["sentence"], "Retry limit: choose what happens next")
            with self.subTest(surface="budget"):
                budget = "Round 2 was rejected after 1 Retries; the Retry limit is 1 Retries."
                self.assertIn(budget, brief["why"])
                self.assertIn(budget, asked.data["why"])
                self.assertIn(budget, self.api.get(f"questions/{asked.id}")["intervention"]["why"])

    def test_post_records_one_human_decision_then_conflicts_and_reads_reflect_it(self):
        with self.home():
            cid = self.ready()
            acts = self.api.offers()
            before = set(_cards())
            earlier = [(i["id"], i["actor_kind"]) for i in self.api.get("trail")["items"] if i["code"] == "decision.made"]
            did = self.record("complete_fix", note="do it")
            [made] = _events("decision.made")
            self.assertEqual((made.id, made.actor, made.data["note"]), (did, "owner", "do it"))
            self.refused(_pins(acts["verification_problem"]))
            self.assertEqual(_events("decision.made"), [made])
            limit = self.api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["status"], limit["label"]), ("build_allowed", "pass", "You chose: one more Build"))
            self.assertEqual(limit["sentence"], "This is the one Build your decision allows. It must fix all 1 listed violations.")
            self.assertEqual((limit["decision"]["id"], limit["decision"]["choice_label"], limit["decision"]["why"]),
                             (did, "One more Build", "do it"))
            self.assertIsInstance(limit["decision"]["decided_ms"], int)
            self.assertEqual(limit["assessment"]["card"]["id"], cid)
            self.assertEqual(self.api.inbox(), [])
            self.assertEqual(set(_cards()) - before, {self.started(did)})
            self.assertEqual([(i["id"], i["actor_kind"]) for i in self.api.get("trail")["items"] if i["code"] == "decision.made"],
                             [(did, "human"), *earlier])

    def test_refusals_write_nothing(self):
        with self.home():
            cid = self.assess()
            self.assertIsNone(question(WS, cid))
            _complete(cid, _full_fix(cid))
            question(WS, cid)
            pins = _pins(self.api.offers()["complete_fix"])
            for key in pins:
                self.refused({k: v for k, v in pins.items() if k != key}, 422)
            for patch in ({"confirmed": False}, {"why": "typed"}, {"actor": "human"}, {"stream": "../x"}, {"idempotency_key": "k"}):
                self.refused({**pins, **patch}, 422)
            self.refused([pins], 422)
            self.refused(dict(pins, option="retry"))
            self.assertEqual(self.api.client.post(f"{API}/v2/decide", content=b"{").status_code, 422)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                self.refused(pins, 403)
            self.assertEqual(_events("decision.made"), [])
            self.assertEqual(self.api.unit()["retry_limit"]["state"], "owner_decision")

    def test_simultaneous_confirmations_record_exactly_one_decision(self):
        with self.home(), ThreadPoolExecutor(4) as pool:
            self.ready(outcome="different_approach", inventory=None)
            acts = list(self.api.offers().values())
            codes = sorted(pool.map(lambda a: self.api.post(_pins(a)).status_code, acts * 2))
            self.assertEqual(codes, [200, 201, 409, 409, 409, 409])
            self.assertEqual(len(_events("decision.made")), 1)

    def test_a_different_approach_without_inventory_omits_only_one_more_build(self):
        with self.home():
            self.ready(outcome="different_approach", inventory=[item("t_c1#1")])
            unit = self.api.unit()
            acts = self.api.offers()
            self.assertEqual({k for k, a in acts.items() if a["enabled"]}, set(CHOICES) - {"complete_fix"})
            self.assertEqual((unit["retry_limit"]["label"], unit["retry_limit"]["sentence"]),
                             ("Recommends a different approach", "No Build starts until you decide."))
            self.assertEqual(unit["retry_limit"]["assessment"]["inventory"], [])
            self.assertTrue(self.api.inbox()[0]["needs_you"])
            self.refused(_pins(acts["different_approach"], option="complete_fix"))
            self.assertNotIn("complete_fix", acts)
            reason = "One more Build is not offered: the assessment lists no complete fix inventory."
            [asked] = _events("decision.asked")
            self.assertIn(reason, asked.data["why"])
            self.assertIn(reason, self.api.inbox()[0]["intervention"]["why"])
            self.assertIn(reason, self.api.get(f"questions/{asked.id}")["intervention"]["why"])

    def test_a_malformed_optional_inventory_is_unusable_for_every_other_outcome(self):
        for outcome in ("different_approach", "spec_conflict", "verification_problem"):
            for inventory in ([{"fix": "only field"}], {"fix": "x"}, [item("t_c1#1"), "plain"]):
                with self.subTest(outcome=outcome, inventory=inventory), self.home():
                    cid = self.assess()
                    with self.assertRaisesRegex(ValueError, "inventory"):
                        _complete(cid, {"outcome": outcome, "why": "w", "recommendation": "r", "inventory": inventory})
                    self.unusable(cid)
                    self.assertEqual(_events("decision.made"), [])

    def unusable(self, cid: str) -> None:
        self.assertNotEqual(_cards()[cid]["status"], "done")
        self.assertIsNone(question(WS, cid))
        unit = self.api.unit()
        limit = unit["retry_limit"]
        sentence = "It starts when a worker is free. No Build starts until it finishes and you decide."
        self.assertEqual((limit["state"], limit["label"], limit["sentence"]), ("assessment", "Queued", sentence))
        self.assertEqual(self.api.summary_unit()["retry_limit"]["sentence"], sentence)
        [entry] = [e for e in self.api.detail()["work_view"]["open"] if e["key"] == unit["key"]]
        self.assertEqual(entry["blocked_reason"], sentence.replace("It starts", "The Retry assessment starts"))
        self.assertEqual({k: limit["assessment"][k] for k in ("outcome", "why", "recommendation", "inventory")},
                         {"outcome": None, "why": None, "recommendation": None, "inventory": []})
        [entry] = self.api.inbox()
        self.assertEqual((entry["needs_you"], entry["actions"], entry["card_id"], unit["need"]), (False, [], cid, None))
        self.assertEqual([a for a in unit["actions"] if a["kind"] == "decide"], [])
        self.assertEqual(_events("decision.asked"), [])

    def test_an_unusable_result_offers_no_choice_and_no_need(self):
        with self.home():
            cid = self.assess()
            with self.assertRaisesRegex(ValueError, "inventory"):
                _complete(cid, {"outcome": "complete_fix", "why": "w", "recommendation": "r <b>x</b>"})
            self.unusable(cid)
        with self.home():
            cid = self.assess()
            with self.assertRaisesRegex(ValueError, "metadata.why"):
                _complete(cid, {"outcome": "verification_problem", "why": " ", "recommendation": "r"})
            self.unusable(cid)


class TestStoreUnavailable(_Case):
    def test_an_unreadable_trail_serves_no_step_or_choice_and_the_inbox_and_post_fail_closed(self):
        with self.home():
            self.ready()
            act = self.api.offers()["complete_fix"]
            ledger.ledger_path().write_bytes(b"not a database" * 64)
            memo.clear()
            res = self.api.client.get(f"{API}/v2/inbox")
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
            for path in ("workstreams", f"workstreams/{WS}"):
                res = self.api.client.get(f"{API}/v2/{path}")
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
                self.assertEqual(set(res.json()), {"detail"})  # no step, need or actions without a readable history
            res = self.api.post(_pins(act))
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
            self.assertNotIn(str(ledger.ledger_path().parent), res.text)


class TestDecidedStates(_Case):
    def test_the_units_next_assessment_is_still_offered(self):
        with self.home():
            previous = self.ready()
            build = self.started(self.record("complete_fix"))
            _reject(build, "t_c3", 3)
            sql("UPDATE task_runs SET metadata = ? WHERE task_id = ?", json.dumps(dict(DELIVERY, head_sha="3" * 40)), build)
            current = self.build()["retry_limit"]["assessment_task_id"]
            self.assertNotEqual(current, previous)
            _complete(current, _full_fix(current))
            fresh = question(WS, current).asked
            self.assertEqual([e.data["facts"]["card_id"] for e in _events("decision.asked")], [previous, current])
            offers = self.api.offers()
            self.assertEqual(set(offers), set(CHOICES))
            self.assertEqual({a["pins"]["question"] for a in offers.values()}, {fresh.id})

    def test_verification_fix_stops_the_unit_waiting_without_a_need(self):
        with self.home():
            self.ready(outcome="verification_problem", inventory=None)
            self.record("verification_problem")
            unit = self.api.unit()
            self.assertEqual({k: unit["retry_limit"][k] for k in ("state", "status", "label", "featured")},
                             {"state": "stopped", "status": "skipped", "label": "You chose: a verification fix", "featured": True})
            self.assertEqual((unit["activity"], unit["need"]), ("waiting", None))
            self.assertEqual(unit["retry_limit"]["decision"]["choice_label"], "A verification fix")

    def test_a_specification_change_waits_for_its_amendment_then_allows_a_fresh_limit(self):
        with self.home():
            self.ready(outcome="spec_conflict", inventory=None)
            with mock.patch.object(actions, "run"):
                did = self.record("spec_conflict")
            limit = self.api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["label"], limit["amendment"]), ("amendment", "You chose: a Specification change", None))
            actions.run(_events("action.requested")[0])
            cid = self.started(did)
            _set(cid, "running", started=1_790_000_100.0)
            unit = self.api.unit()
            self.assertEqual((unit["badge"], unit["state"], unit["tone"], unit["live_anchors_ms"]),
                             ("Amending", "running", None, [1_790_000_100_000]))
            self.assertEqual(unit["retry_limit"]["amendment"]["id"], cid)
            self.assertEqual(([c["id"] for c in self.api.detail()["framing_cards"]], unit["status_line"]),
                             (["t_def"], "Amendment · Running"))
            self.assertEqual(self.api.summary_unit()["status_line"], "Amendment · Running")
            for kind, status, label in (("needs_input", "needs_input", "Amendment needs input"), ("capability", "fail", "Amendment is blocked")):
                _set(cid, "blocked", kind=kind)
                limit = self.api.unit()["retry_limit"]
                self.assertEqual((limit["state"], limit["status"], limit["label"]), ("amendment", status, label))
                self.assertEqual(limit["decision"]["choice"], "spec_conflict")
            from tests.test_retry_limit import _submit_amendment
            _set(cid, "ready")
            _submit_amendment(cid)
            _complete(cid, {})
            unit = self.api.unit()
            limit = unit["retry_limit"]
            self.assertEqual((limit["state"], limit["label"], limit["sentence"]), ("build_allowed", "You chose: a Specification change",
                              "The amendment is done. Builds run again with a fresh limit of 1 Retries."))
            self.assertNotEqual(unit["badge"], "Amending")

    def test_the_spent_complete_fix_build_reads_build_allowed_until_assessable_then_not_started(self):
        with self.home():
            self.ready()
            did = self.record("complete_fix")
            limit = self.api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["label"], limit["assessment"]["after_round"]),
                             ("build_allowed", "You chose: one more Build", 2))
            self.assertEqual(limit["decision"]["id"], did)
            _reject(self.started(did), "t_c3", 3)
            limit = self.api.unit()["retry_limit"]
            self.assertEqual((limit["state"], limit["assessment"], limit["decision"]), ("not_started", None, None))


class TestImplicitUnitAndScrub(_Case):
    def test_the_implicit_unit_is_served_and_posts_a_null_unit(self):
        """Only quick work has one: a plan names its Units."""
        with self.home():
            self.ready("quick", None)
            self.assertIsNone(_events("decision.asked")[0].data["facts"]["unit"])
            res = self.api.post(_pins(self.api.offers()["different_approach"]))
            self.assertEqual(res.status_code, 201, res.text)
            self.assertNotIn("unit", res.json())
            self.assertEqual(self.api.unit()["retry_limit"]["state"], "verify")

    def test_untrusted_text_is_folded_withheld_capped_and_never_silently_cut(self):
        with self.home():
            cid = self.assess()
            meta = _full_fix(cid)
            rows = [item(*meta["inventory"][0]["finding_ids"], location=f"a{n}.py:1") for n in range(13)]
            rows[1]["violation"] = "see /x/plugin-data/factonio/runs/ws/holdout/u1/login.md"
            rows[2]["fix"] = "<script>alert(1)</script>"
            _complete(cid, {**meta, "why": "line one\n\n   line two", "recommendation": "r" * 700, "inventory": rows})
            assessment = self.api.unit()["retry_limit"]["assessment"]
            self.assertEqual(assessment["why"], "line one line two")
            self.assertEqual(len(assessment["recommendation"]), 600)
            self.assertEqual(len(assessment["inventory"]), 12)
            self.assertTrue(assessment["text_truncated"])
            self.assertNotIn("holdout", json.dumps(assessment))
            self.assertEqual(assessment["inventory"][2]["fix"], "<script>alert(1)</script>")
            self.assertIn("13 violations", self.api.unit()["retry_limit"]["sentence"])


class TestNoTypedReasonAndWake(_Case):
    def test_an_accepted_wake_is_notified_and_any_refusal_wakes_nobody(self):
        with self.home(), mock.patch("factonio.orchestrator.handoffs.starting_session", return_value="sess-9"):
            self.ready(recommendation="Rethink the cache.")
            acts = self.api.offers()
            did = self.record("different_approach")
            self.assertIn("Rethink the cache.", _cards()[self.started(did)]["body"])
            self.refused(_pins(acts["spec_conflict"]))
            [notice] = [r for r in _events("action.requested") if r.data["kind"] == "tell_session"]
            self.assertEqual(notice.cause, did)
            with mock.patch.object(actions.summaries, "inject_session_notice", return_value=True) as wake:
                actions.run(notice)
                actions.run(notice)
            wake.assert_called_once()
            prefix, fields = wake.call_args.args[1]()
            self.assertIn(did, prefix)
            self.assertEqual(set(fields), {"question", "answer", "note"})

    def test_host_acceptance_alone_counts_as_notified(self):
        with self.home(), mock.patch("factonio.orchestrator.handoffs.starting_session", return_value="sess-9"):
            self.ready()
            self.record("verification_problem")
            [notice] = [r for r in _events("action.requested") if r.data["kind"] == "tell_session"]
            for host in (None, object(), mock.Mock(inject_message=mock.Mock(return_value=False)),
                         mock.Mock(inject_message=mock.Mock(return_value=1)), mock.Mock(inject_message=mock.Mock(side_effect=RuntimeError)),
                         mock.Mock(inject_message=mock.Mock(return_value=True))):
                with self.subTest(host=host), mock.patch("factonio.summaries.worker.get_plugin_host", return_value=host), \
                        mock.patch("factonio.runtime.decision_host.get_plugin_host", return_value=host):
                    actions.run(notice)
                    settled = [e.data["outcome"] for e in _events("action.settled") if e.cause == notice.id]
                    self.assertEqual(settled, ["done"] if getattr(getattr(host, "inject_message", None), "return_value", None) is True else [])

    def test_a_sessionless_request_cannot_be_redirected_by_editing_the_starting_card(self):
        from factonio.orchestrator import driver

        with self.home():
            cid = self.assess()
            sql("UPDATE tasks SET session_id = 'sess-9' WHERE id = 't_def'")
            sql("UPDATE tasks SET session_id = 'other' WHERE id = ?", cid)
            self.assertIsNone(driver.starting_session(WS))

    def test_a_bad_pin_is_a_conflict_but_a_later_run_does_not_replace_the_report(self):
        with self.home():
            cid = self.ready()
            old = self.api.offers()["different_approach"]
            self.refused(_pins(old, digest="f" * 64))
            _later_run(cid, {"outcome": "spec_conflict", "why": "w2", "recommendation": "Amend the spec."})
            self.assertEqual(self.api.offers()["different_approach"]["pins"], old["pins"])
            self.assertEqual(_events("decision.made"), [])
            self.assertNotIn("Amend the spec.", self.api.inbox()[0]["intervention"]["why"])
            self.record("spec_conflict")

    def test_a_rerun_between_validation_and_the_append_does_not_stop_delivery(self):
        with self.home():
            cid = self.ready()
            body = _pins(self.api.offers()["different_approach"])
            self.moved_after_validation(body, lambda: _set(cid, "running", started=3.0), survives=True)
            self.assertEqual(len(_events("decision.asked")), 1)

    def test_a_rerun_still_queued_or_running_does_not_conflict_with_the_record(self):
        for status in ("running", "ready", "todo"):
            with self.subTest(status=status), self.home():
                cid = self.ready()
                pinned = _pins(self.api.offers()["different_approach"])
                _set(cid, status, started=3.0)
                self.assertEqual(self.api.post(pinned).status_code, 201)

    def test_a_concurrent_decision_between_read_and_append_is_409(self):
        with self.home():
            cid = self.ready()
            pinned = _pins(self.api.offers()["different_approach"])
            real = ledger.append

            def win(*args: Any) -> Any:
                with mock.patch.object(ledger, "append", real):
                    answer(WS, cid, "verification_problem", "winner")
                return real(*args)
            with mock.patch.object(ledger, "append", win):
                self.assertEqual(self.api.post(pinned).status_code, 409)
            self.assertEqual([r.data["note"] for r in _events("decision.made")], ["winner"])

    def test_a_store_failure_with_no_decision_is_503_and_writes_nothing(self):
        with self.home():
            self.ready()
            pinned = _pins(self.api.offers()["different_approach"])
            with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("busy")):
                self.refused(pinned, 503)
            self.assertEqual(self.api.post(pinned).status_code, 201)
            self.assertEqual(len(_events("decision.made")), 1)


class TestQuickRetryDecisionApi(_Case):
    def test_quick_inbox_and_detail_serve_the_same_mixed_choices(self):
        with self.home():
            cid = self.ready("quick", outcome="spec_conflict", recommendation="Use a buffer.")
            acts = list(self.api.offers().values())
            self.assertEqual([a["inputs"] for a in acts], [[NOTE]] * 4)
            self.assertEqual([a["label"] for a in acts], list(CHOICES.values()))
            for act in acts[1:3]:
                self.assertIn("Start one Build following your direction", act["consequence_label"])
                self.assertNotIn("amendment first", act["consequence_label"])
            limit = self.api.unit()["retry_limit"]
            self.assertEqual((limit["label"], limit["assessment"]["outcome_label"]),
                             ("Recommends a change to the request", "A change to the request"))
            [row] = self.api.inbox()
            self.assertEqual(self.api.get(f"questions/{acts[0]['pins']['question']}")["actions"], acts)
            self.assertEqual([o["id"] for o in row["intervention"]["options"] if o["recommended"]], ["spec_conflict"])
            self.assertEqual(row["card_id"], cid)

    def test_quick_post_accepts_a_note_and_refusals_save_and_wake_nothing(self):
        with self.home():
            self.ready("quick")
            pins = _pins(self.api.offers()["spec_conflict"])
            for note in ("x" * 4001, 5, None, "a\x00b"):
                self.refused(dict(pins, note=note), 422)
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                self.refused(pins, 403)
            note = "Stream each row.\nKeep the last."
            with mock.patch.object(actions, "run"):
                self.record("spec_conflict", note=note)
            self.assertEqual([r.data["note"] for r in _events("decision.made")], [note])
            self.refused(dict(pins, note="again"))
            unit = self.api.unit()
            limit = unit["retry_limit"]
            self.assertEqual((limit["state"], limit["amendment"], limit["label"], limit["decision"]["why"]),
                             ("build_allowed", None, "You chose: a change to the request", "Stream each row. Keep the last."))
            self.assertIn("with no amendment", limit["sentence"])
            self.assertEqual(([a for a in unit["actions"] if a["kind"] == "decide"], self.api.inbox()), ([], []))

    def test_quick_implicit_unit_build_once_then_no_duplicate_permission(self):
        with self.home():
            self.ready("quick", None)
            before = set(_cards())
            did = self.record("different_approach", note="Stream rows.")
            self.assertEqual(self.build(None)["retry_limit"]["awaiting"], "verify")
            self.assertEqual(set(_cards()) - before, {self.started(did)})
            self.assertIn("Stream rows.", _cards()[self.started(did)]["body"])

    def test_a_replaced_rejection_serves_the_same_step_as_the_tool(self):
        from tests import test_land_gate_wiring as lg, test_specialist_attempts as attempts

        for replaced, state in ((False, "build_allowed"), (True, "verify")):
            with self.subTest(replaced=replaced), self.home():
                self.ready("quick")
                build = self.started(self.record("different_approach", note="Stream rows."))
                _complete(build, {"pr_number": 7, "repo": REPO, "head_sha": lg.SHA})
                from tests._review import specialist_round
                lines = lg._pr_lines(7, repo=REPO) + "- Unit: `u1`\n"
                roster = specialist_round(attempts.TWO, pr=7, repo=REPO, slug=SLUG, workstream=WS, unit="u1", build=build)
                sdk = roster["sdk"]
                lg._finish(roster["api"], "pass", "api")
                lg._finish(sdk, "reject", "sdk", findings=["removed Client.close"])
                if replaced:
                    attempts.set_card(attempts.rerun("sdk", repo=REPO, target=lines, change_id=7), "archived")
                self.assertEqual(self.api.unit()["retry_limit"]["state"], state)
                out = self.build()
                self.assertEqual((out["ok"], (out.get("retry_limit") or {}).get("awaiting")), (not replaced, "verify" if replaced else None), out)

    def test_quick_inconclusive_rounds_serve_the_same_step_as_the_tool(self):
        for choice in ("different_approach", "spec_conflict"):
            with self.subTest(choice=choice), self.home():
                self.check_inconclusive_rounds(choice)

    def check_inconclusive_rounds(self, choice: str) -> None:
        def served(state: str) -> str | None:
            before = set(_cards())
            for _ in range(2):
                limit = self.api.unit()["retry_limit"]
                listed = self.api.summary_unit()["retry_limit"]
                self.assertEqual((limit["state"], listed), (state, {k: limit[k] for k in rl.SUMMARY_KEYS}))
            self.assertEqual(set(_cards()), before)
            return limit["assessment"]["card"]["id"] if limit["assessment"] else None

        def refused(awaiting: str) -> str | None:
            before, cid = set(_cards()), served(awaiting)
            out = self.build()
            self.assertEqual((out["ok"], out["retry_limit"]["awaiting"], out["retry_limit"]["assessment_task_id"]), (False, awaiting, cid), out)
            self.assertEqual((set(_cards()), served(awaiting)), (before, cid))
            return cid

        previous = self.ready("quick")
        first = self.started(self.record(choice, note="Stream rows."))
        _reject(first, "t_c3", 3, "inconclusive")
        self.assertIsNone(refused("verify"))
        sql("UPDATE task_runs SET metadata = ? WHERE task_id = 't_c3'", json.dumps({"verdict": "reject", "findings": [], "head_sha": "3" * 40}))
        self.assertIsNone(refused("verify"))  # editing a run cannot turn inconclusive into rejection
        _seed([dict(card("t_again", "code", 13), parents=(first,))],
              {"t_again": [run("reject", [], head_sha="3" * 40)]})
        final = self.build()
        self.assertIs(final["ok"], True, final)
        self.assertIsNone(refused("verify"))
        _complete(final["task_id"], {**DELIVERY, "head_sha": "4" * 40})
        self.assertIsNone(refused("verify"))
        _seed([{**card(cid, phase, 14, status=status), "parents": (final["task_id"],)} for cid, phase, status in
               (("t_c4", "code", "done"), ("t_h4", "behavior", "running"))], {"t_c4": [run("inconclusive", [], head_sha="4" * 40)]})
        self.assertIsNone(refused("verify"))
        _complete("t_h4", {"verdict": "pass", "findings": [], "head_sha": "4" * 40})
        self.assertIsNone(served("not_started"))
        before = set(_cards())
        limit = self.build()["retry_limit"]
        current = limit["assessment_task_id"]
        self.assertEqual((limit["awaiting"], set(_cards()) - before), ("assessment", {current}))
        self.assertNotEqual(current, previous)
        self.assertEqual(refused("assessment"), current)
        _set(current, "running", started=1_790_000_000.0)
        self.assertEqual(refused("assessment"), current)
        _complete(current, {"outcome": "spec_conflict", "why": "w", "recommendation": "Narrow it."})
        question(WS, current)
        self.assertEqual([refused("owner_decision") for _ in range(2)], [current, current])


class TestSidebarRetryWrite(_Case):
    ORDER = "Remove the result mark from past rounds.\n- Keep every stored review."

    def stored(self, did: str) -> dict[str, Any]:
        params: dict[str, Any] = {"workstream": WS, "limit": 1}
        while True:
            page = self.api.get("trail", **params)
            for row in page["items"]:
                if row["id"] == did:
                    return row
            self.assertTrue(page["has_more"], "the decision is not on the Trail")
            params["before"] = page["next_cursor"]

    def test_storage_keeps_the_exact_note_for_all_four_choices(self):
        for option, label in CHOICES.items():
            with self.subTest(option=option), self.home():
                cid = self.ready()
                did = self.record(option, note=self.ORDER)
                row = self.stored(did)
                [asked] = _events("decision.asked")
                self.assertEqual((row["actor_kind"], row["code"]), ("human", "decision.made"))
                self.assertEqual(row["evidence"], {"question": asked.id, "answer": label, "note": self.ORDER, "unit": "u1", "option": option})
                f = asked.data["facts"]
                self.assertEqual((f["unit"], f["card_id"], f["run_id"], f["build"], f["reviewed"]), ("u1", cid, _run_id(cid), "t_b2", SHA2))
                self.assertEqual(f["target"], {"pr_number": 7, "branch": None, "base_branch": "main", "head_sha": SHA2})

    def test_storage_records_an_explicit_null_unit(self):
        with self.home():
            self.ready("quick", None)
            did = self.record("verification_problem", note=self.ORDER)
            self.assertIsNone(_events("decision.asked")[0].data["facts"]["unit"])
            self.assertEqual(self.stored(did)["evidence"]["note"], self.ORDER)

    def test_storage_survives_a_lost_reply_and_is_not_written_again(self):
        with self.home():
            self.ready()
            body = _pins(self.api.offers()["different_approach"], note=self.ORDER)
            with mock.patch.object(actions, "run", side_effect=RuntimeError("lost reply")):
                res = self.api.post(body)
            self.assertEqual((res.status_code, res.json()["delivery"]), (201, "pending"), "the answer is kept and the owner reads what is still owed")
            self.assertIn("pending", res.json()["message"])
            [made] = _events("decision.made")
            self.assertEqual(self.stored(made.id)["evidence"]["note"], self.ORDER)
            res = self.api.post(body)
            self.assertEqual((res.status_code, res.json()["decision_id"]), (200, made.id))
            self.assertEqual(len(_events("action.requested")), 1)

    def test_storage_wakes_only_the_original_driver_with_the_owners_note(self):
        with self.home():
            with mock.patch("factonio.orchestrator.handoffs.starting_session", return_value="sess-9"):
                self.ready()
            did = self.record("spec_conflict", note="Keep every stored review.")
            [notice] = [r for r in _events("action.requested") if r.data["kind"] == "tell_session"]
            inject = mock.Mock(return_value=True)
            host = mock.Mock(inject_message=inject, session_surface=mock.Mock(return_value="desktop"))
            with mock.patch("factonio.summaries.worker.get_plugin_host", return_value=host), \
                    mock.patch("factonio.runtime.decision_host.get_plugin_host", return_value=host):
                actions.run(notice)
            [call] = inject.call_args_list
            self.assertEqual(call.kwargs["session_key"], "sess-9")
            self.assertIn(did, call.args[0])
            self.assertIn("Keep every stored review.", call.args[0])

    def test_storage_amendment_carries_the_owners_direction(self):
        for choice in ("different_approach", "spec_conflict"):
            with self.subTest(choice=choice), self.home():
                self.ready(recommendation="ADVICE")
                from tests.test_retry_limit import _submit_amendment
                did = self.record(choice, note=self.ORDER)
                self.assertIn(self.started(did), self.build()["error"])
                _submit_amendment(self.started(did))
                self.assertTrue(self.build()["ok"])
                body = _cards()[self.started(did)]["body"]
                for text in (did, "ADVICE", *self.ORDER.splitlines()):
                    self.assertIn(text, body)

    def test_storage_complete_fix_builds_the_reviewed_inventory_and_verification_builds_nothing(self):
        with self.home():
            cid = self.ready()
            did = self.record("complete_fix")
            reviewed = _run_id(cid)
            _later_run(cid, {**_full_fix(cid), "inventory": [item("t_c1#1", "t_c1#2", "t_c2#1", fix="UNSEEN")]})
            self.assertNotEqual(_run_id(cid), reviewed)
            body = _cards()[self.started(did)]["body"]
            self.assertIn("## Fix Inventory", body)
            self.assertNotIn("UNSEEN", body)
        with self.home():
            self.ready()
            before = set(_cards())
            self.record("verification_problem")
            self.assertEqual(self.build()["retry_limit"]["awaiting"], "none")
            self.assertEqual(set(_cards()), before)

    def test_quick_build_follows_the_owners_direction(self):
        for choice in ("different_approach", "spec_conflict"):
            with self.subTest(choice=choice), self.home():
                self.ready("quick")
                did = self.record(choice, note=self.ORDER)
                first = self.started(did)
                self.assertEqual(self.build()["retry_limit"]["awaiting"], "verify")
                _reject(first, "t_c3", 3)
                self.assertIn("follows your direction, with no amendment", self.api.unit()["retry_limit"]["sentence"])
                for cid in (first, self.build()["task_id"]):
                    for text in (did, *self.ORDER.splitlines()):
                        self.assertIn(text, _cards()[cid]["body"])

    def test_storage_decided_unit_shows_the_work_the_owner_reviewed(self):
        with self.home():
            cid = self.assess()
            ids = _full_fix(cid)["inventory"][0]["finding_ids"]
            current = {"outcome": "complete_fix", "why": "w", "recommendation": "CURRENT",
                       "inventory": [item(fid, fix=f"CURRENT {fid}") for fid in ids]}
            _complete(cid, current)
            question(WS, cid)
            work = self.api.unit()["retry_limit"]["assessment"]
            self.assertEqual((work["outcome"], work["recommendation"], [r["fix"] for r in work["inventory"]]),
                             ("complete_fix", "CURRENT", [f"CURRENT {fid}" for fid in ids]))
            did = self.record("complete_fix")
            reviewed = self.api.unit()["retry_limit"]
            self.assertEqual((reviewed["state"], reviewed["sentence"]), ("build_allowed", "This is the one Build your decision allows. "
                             f"It must fix all {len(ids)} listed violations."))
            for later in ({**current, "recommendation": "UNREVIEWED", "inventory": [item(*ids, fix="UNREVIEWED")]},
                          {"outcome": "spec_conflict", "why": "w2", "recommendation": "UNREVIEWED"}):
                _later_run(cid, later)
                limit = self.api.unit()["retry_limit"]
                for key in ("state", "sentence", "decision"):
                    self.assertEqual(limit[key], reviewed[key])
                for key in ("outcome", "recommendation", "inventory"):
                    self.assertEqual(limit["assessment"][key], work[key])
            body = _cards()[self.started(did)]["body"]
            self.assertEqual([f"CURRENT {fid}" in body for fid in ids], [True] * len(ids))
            self.assertNotIn("UNREVIEWED", body)

    def test_storage_without_the_reviewed_run_authorizes_nothing_newer(self):
        with self.home():
            cid = self.ready()
            pinned = _run_id(cid)
            with mock.patch.object(actions, "run"):
                self.record("complete_fix")
            reviewed = self.api.unit()["retry_limit"]
            _later_run(cid, {**_full_fix(cid), "recommendation": "UNREVIEWED"})
            sql("DELETE FROM task_runs WHERE id = ?", pinned)
            unit = self.api.unit()
            limit = unit["retry_limit"]
            self.assertEqual((limit["sentence"], limit["assessment"]["inventory"]),
                             (reviewed["sentence"], reviewed["assessment"]["inventory"]))
            self.assertNotIn("UNREVIEWED", json.dumps(limit))
            self.assertEqual([a for a in unit["actions"] if a["kind"] == "decide"], [])
            self.assertEqual(self.api.inbox(), [])
            before = set(_cards())
            self.assertIn("must finish", self.build()["error"])
            self.assertEqual(set(_cards()), before)

    def restack(self, pr: int = 7) -> None:
        from tests._repo_fixtures import seed_move

        seed_move({"ok": True, "pr_number": pr, "head_branch": "feature", "old_head_sha": SHA2,
                         "new_head_sha": SHA2, "old_base_branch": "main", "target_base": "release", "pushed": True,
                         "retargeted": True, "verdict_continuous": True}, repo_slug=SLUG, workstream="another-stream", card_id="", actor="cli")

    def rebase(self, pr: int = 7) -> None:
        from tests._repo_fixtures import seed_move
        seed_move({"repo": REPO, "change_id": pr, "target_base": "release", "pushed": True, "verdict_continuous": True},
                  kind="rebase", workstream=WS, repo_slug=SLUG, card_id="t_b2")

    def parent_landing(self, pr: int = 7) -> None:
        from tests._landing import landing
        landing(workstream="", repo_slug=SLUG, phase="merge", result="merged", why="x", evidence={
            "repo": REPO, "change_id": 5, "child_protection": {"children": [{"change_id": pr, "outcome": "retargeted", "base_branch": "release"}]}})

    def test_conflict_when_the_reviewed_change_moves_to_another_base(self):
        for move in (self.restack, self.rebase, self.parent_landing):
            with self.subTest(move=move), self.home():
                cid = self.ready()
                body = _pins(self.api.offers()["different_approach"])
                move()
                self.refused(body)
                with self.assertRaises(repair_questions.Changed):
                    repair_questions.read_facts(WS, "retry_limit", cid, "u1", local=True)

    def test_conflict_spares_an_offer_when_only_another_change_moved(self):
        with self.home():
            self.ready()
            body = _pins(self.api.offers()["different_approach"])
            for move in (self.restack, self.rebase, self.parent_landing):
                move(pr=8)
            self.assertEqual(_pins(self.api.offers()["different_approach"]), body)
            self.assertEqual(self.api.post(body).status_code, 201)
            self.assertEqual(_events("decision.asked")[0].data["facts"]["target"]["base_branch"], "main")
            self.assertEqual(self.api.post(body).status_code, 200)

    def rewrite(self, cid: str, meta: dict[str, Any], header: str = "") -> None:
        sql("UPDATE task_runs SET metadata = ? WHERE task_id = ?", json.dumps(meta), cid)
        sql("UPDATE tasks SET body = ? WHERE id = ?", f"## Factonio Card\n- Unit: `u1`\n{header}\n## Unit\nwork\n", cid)

    def assert_coherence(self, delivered: dict[str, Any], coherent: list[tuple[dict[str, Any], str]],
                         broken: list[tuple[str, dict[str, Any], str]]) -> None:
        cid = self.assess(delivery=delivered)
        _complete(cid, _full_fix(cid))
        said = {"t_b2": delivered, "t_c2": {"verdict": "reject", "findings": ["x"], "head_sha": SHA2}}
        for name, data in said.items():
            self.rewrite(name, data)
        for name, claims, header in broken:
            with self.subTest(card=name, claims=claims, header=header):
                self.rewrite(name, {**said[name], **claims}, header)
                target = question(WS, cid).asked.data["facts"]["target"]
                self.assertEqual((target["pr_number"], target["branch"], target["head_sha"], target["base_branch"]),
                                 (delivered.get("pr_number"), delivered.get("branch"), SHA2, "main"))
                self.assertEqual(len(self.api.inbox()), 1)
                self.rewrite(name, said[name])
        for claims, header in coherent:
            with self.subTest(coherent=claims, header=header):
                self.rewrite("t_c2", {**said["t_c2"], **claims}, header)
                self.assertEqual(repair_questions.read_facts(WS, "retry_limit", cid, "u1", local=True)["reviewed"], SHA2)
        question(WS, cid)
        self.record("different_approach")
        self.assertEqual(len(_events("decision.made")), 1)

    def test_board_edits_cannot_redirect_a_review_of_the_change(self):
        url, pin = f"https://github.com/{REPO}/pull/", f"- Repository: `{REPO}` (`/x`)\n- Pull Request: `{REPO}#%s`\n"
        head = f"- Expected HEAD SHA: `{SHA2}`\n"
        with self.home():
            self.assert_coherence(DELIVERY,
                [({}, ""), ({"pr_number": 7}, ""), ({"pr_number": 7, "published_pr": url + "7", "change_id": "7", "repo": SLUG}, ""),
                 ({}, pin % 7 + head), ({"pr_number": 7, "repo": REPO, "branch": "feature", "base_branch": "main"}, pin % 7 + head),
                 ({"pr_number": None, "published_pr": None}, pin % 7)],
                [("t_c2", {"pr_number": 7, "published_pr": url + "8"}, ""), ("t_c2", {"pr_number": 8}, pin % 7 + head),
                 ("t_c2", {"pr_number": 7}, pin % 8 + head), ("t_c2", {"published_pr": "not a link"}, pin % 7),
                 ("t_c2", {"change_id": 8}, ""), ("t_c2", {"repo": "acme/other"}, pin % 7), ("t_c2", {"head_sha": "3" * 40}, pin % 7 + head),
                 ("t_c2", {"base_branch": "release"}, pin % 7), ("t_c2", {}, "- Repository: `acme/other` (`/x`)\n"),
                 ("t_c2", {}, "- Pull Request: unreadable\n"), ("t_c2", {"branch": "feat/x"}, pin % 7 + pin % 8),
                 ("t_c2", {}, f"- Local branch target: `feat/x` (base=`main`, head=`{SHA2}`)\n- Change: none\n"),
                 ("t_b2", {"change_id": 8}, ""), ("t_b2", {}, f"- Change: `{REPO}#8`\n")])

    def test_board_edits_cannot_redirect_a_review_of_the_local_branch(self):
        pin = f"- Local branch target: `%s` (base=`%s`, head=`{SHA2}`)\n- Change: none (unpublished local branch)\n"
        good = pin % ("feat/x", "main")
        with self.home(), mock.patch.object(repair_questions, "git_read", return_value=SHA2), \
                mock.patch("factonio.orchestrator.review_questions.git_read", return_value=SHA2):
            self.assert_coherence({"branch": "feat/x", "base_branch": "main", "head_sha": SHA2, "repo": REPO},
                [({}, ""), ({}, good), ({"branch": "feat/x", "base_branch": "main", "change_id": "feat/x", "repo": REPO}, good)],
                [("t_c2", {}, pin % ("feat/y", "main")), ("t_c2", {}, pin % ("feat/x", "dev")), ("t_c2", {"branch": "feat/y"}, good),
                 ("t_c2", {"base_branch": "dev"}, good), ("t_c2", {"pr_number": 7}, good), ("t_c2", {"head_sha": "3" * 40}, good),
                 ("t_c2", {}, good + f"- Pull Request: `{REPO}#7`\n"), ("t_c2", {}, "- Change: none\n")])

    def test_refusal_of_two_reviews_of_one_round_that_state_different_bases(self):
        for base in ("release", "main"):
            with self.home(), self.subTest(base=base):
                cid = self.assess()
                self.rewrite("t_c2", {"verdict": "reject", "findings": ["x"], "head_sha": SHA2, "base_branch": "main"})
                _seed([{**card("t_h", "behavior", 4), "parents": ("t_b2",), "change": 7}], {"t_h": [run("pass", [], head_sha=SHA2, base_branch=base)]})
                _complete(cid, _full_fix(cid))
                self.assertEqual(question(WS, cid) is not None, base == "main")

    def test_a_trail_row_cannot_redirect_the_review_even_after_the_card_is_deleted(self):
        for kind in ("spawn_verify", "mechanical_verify"):
            for number in (7, 8):
                with self.subTest(kind=kind, number=number), self.home():
                    cid = self.assess()
                    if kind == "mechanical_verify":
                        sql("DELETE FROM task_runs WHERE task_id = 't_c2'")
                        sql("DELETE FROM tasks WHERE id = 't_c2'")
                        from tests._repo_fixtures import seed_checks
                        seed_checks(WS, {"status": "fail", "unit": "u1", "pr_number": number, "head_sha": SHA2},
                                    repo_slug=SLUG, card_id="t_b2")
                    else:
                        trail.log_decision(kind, workstream=WS, repo_slug=SLUG, phase="verify", card_id="t_b2", why="x", result="fail",
                                           evidence={"status": "fail", "unit": "u1", "pr_number": number, "head_sha": SHA2})
                    _complete(cid, _full_fix(cid))
                    self.assertEqual(question(WS, cid).asked.data["facts"]["target"]["pr_number"], 7)

    def test_storage_binds_a_local_branch_after_the_review_card_is_deleted(self):
        with self.home(), mock.patch.object(repair_questions, "git_read", return_value=SHA2), \
                mock.patch("factonio.orchestrator.review_questions.git_read", return_value=SHA2):
            cid = self.assess(delivery={"branch": "feat/x", "base_branch": "main", "head_sha": SHA2, "repo": REPO})
            sql("DELETE FROM task_runs WHERE task_id = 't_c2'")
            sql("DELETE FROM tasks WHERE id = 't_c2'")
            from tests._repo_fixtures import seed_checks
            seed_checks(WS, {"status": "fail", "unit": "u1", "head_sha": SHA2}, repo_slug=REPO, card_id="t_b2")
            _complete(cid, _full_fix(cid))
            facts = question(WS, cid).asked.data["facts"]
            self.assertEqual(facts["reviewed"], SHA2)
            self.assertEqual(facts["target"], {"pr_number": None, "branch": "feat/x", "base_branch": "main", "head_sha": SHA2})
            [offer] = [a for row in self.api.inbox() for a in row["actions"]
                       if a["pins"].get("question") == question(WS, cid).asked.id and a["pins"].get("option") == "different_approach"]
            decision = self.api.post(_pins(offer))
            self.assertEqual(decision.status_code, 201, decision.text)
            self.assertEqual(_events("decision.made")[-1].cause, offer["pins"]["question"])

    def changes(self, cid: str) -> dict[str, Any]:
        from factonio.repos import update_repo
        from tests._repo_fixtures import seed_checks

        def later(kind: str, status: str) -> None:
            _seed([{**card("t_new", kind, 30, status=status), "parents": ("t_b2",) if kind != "build" else ()}],
                  {"t_new": [run("reject", ["again"], head_sha=SHA2)]} if status == "done" else {})

        return {
            "assessment rerun": lambda: _later_run(cid, {**_full_fix(cid), "recommendation": "new"}),
            "assessment running again": lambda: _set(cid, "running", started=9.0),
            "option evidence": lambda: sql("UPDATE task_runs SET metadata = ? WHERE id = ?", json.dumps(
                {**_full_fix(cid), "why": "rewritten"}), _run_id(cid)),
            "newer Build": lambda: later("build", "running"), "check running": lambda: later("code", "running"),
            "newer Verdict": lambda: later("code", "done"),
            "delivered head": lambda: self.rewrite("t_b2", dict(DELIVERY, head_sha="9" * 40)),
            "other Change": lambda: self.rewrite("t_b2", dict(DELIVERY, pr_number=8)),
            "target no longer provable": lambda: self.rewrite("t_b2", {}),
            "receipt": lambda: seed_checks(WS, {"status": "fail", "unit": "u1", "head_sha": SHA2},
                                           repo_slug=REPO, card_id="t_b2", why="mv"),
            "recorded round": lambda: trail.log_decision("spawn_verify", workstream=WS, repo_slug=REPO, phase="verify",
                                                         card_id="t_b2", evidence={"unit": "u1", "head_sha": SHA2}),
            "restack": self.restack, "rebase": self.rebase, "parent landing": self.parent_landing,
            "mode": lambda: _mode("quick"), "Specification": lambda: replace_plan(WS),
            "Retry limit": lambda: update_repo(REPO, actor="human", max_retries=2),
        }

    # What happened to finished Cards, or is only written on them. It decides nothing.
    ONLY_ON_CARDS = {"assessment rerun", "option evidence", "assessment running again", "mode",
                     "delivered head", "other Change", "target no longer provable", "recorded round"}

    def test_what_happened_to_finished_cards_refuses_no_answer(self):
        for name in self.ONLY_ON_CARDS:
            with self.subTest(name), self.home():
                cid = self.ready()
                body = _pins(self.api.offers()["different_approach"])
                self.changes(cid)[name]()
                self.assertEqual(self.api.post(body).status_code, 201)
                self.assertEqual(_events("decision.made")[0].cause, body["question"])

    def test_conflict_when_any_reviewed_fact_was_replaced_before_the_request(self):
        for name in self.changes("").keys() - self.ONLY_ON_CARDS:
            with self.subTest(name), self.home():
                cid = self.ready()
                body = _pins(self.api.offers()["different_approach"])
                self.changes(cid)[name]()
                before = ledger.read(WS)
                self.refused(body)
                if name == "Specification":
                    self.assertEqual(ledger.read(WS), before)
                    from factonio.orchestrator.handoffs import check_questions
                    check_questions()
                    fresh = self.api.offers()["different_approach"]
                    self.assertNotEqual(fresh["pins"]["question"], body["question"])

    def test_a_new_plan_with_the_same_specification_still_needs_a_fresh_repair_choice(self):
        from factonio.orchestrator.handoffs import check_questions
        from tests._repo_fixtures import complete_define
        from tests.test_retry_limit import greeting

        with self.home():
            self.ready()
            body = _pins(self.api.offers()["different_approach"])
            original = kept_spec(WS)
            complete_define(WS, "t_new_definition", seeded=greeting())
            self.assertEqual(kept_spec(WS), original)
            before = ledger.read(WS)
            self.refused(body, 409)
            self.assertEqual(ledger.read(WS), before)
            check_questions()
            fresh = self.api.offers()["different_approach"]
            self.assertNotEqual(fresh["pins"]["question"], body["question"])

    def test_conflict_when_any_reviewed_fact_is_replaced_just_before_the_append(self):
        for name in self.changes(""):
            with self.subTest(name), self.home():
                cid = self.ready()
                body = _pins(self.api.offers()["different_approach"])
                if name in self.ONLY_ON_CARDS | {"newer Build", "check running", "newer Verdict"}:
                    prepare, change = decisions._prepare_answer, self.changes(cid)[name]

                    def intervene(*args: Any, original: Any = prepare, edit: Any = change) -> Any:
                        prepared = original(*args)
                        edit()
                        return prepared

                    with mock.patch.object(decisions, "_prepare_answer", intervene):
                        result = self.api.post(body)
                    if name in {"newer Build", "check running", "newer Verdict", "recorded round", "mode"}:
                        self.assertEqual(result.status_code, 409)
                        self.assertEqual(_events("decision.made"), [])
                    else:
                        self.assertEqual(result.status_code, 201)
                        self.assertIn(self.started(result.json()["decision_id"]), _cards())
                elif name in {"Specification", "receipt", "rebase"}:
                    # Each change now advances the ledger. The conditional append
                    # must refuse the answer before committing it or starting delivery.
                    from factonio.orchestrator.handoffs import check_questions
                    before = kept_spec(WS)
                    replaced: list[ledger.Event] = []
                    edit = self.changes(cid)[name]

                    def move(*args: Any, prepare: Any = decisions._prepare_answer, snapshot: list[ledger.Event] = replaced,
                             change: Any = edit) -> Any:
                        prepared = prepare(*args)
                        change()
                        snapshot.extend(ledger.read(WS))
                        return prepared

                    with mock.patch.object(decisions, "_prepare_answer", move):
                        if name == "rebase":
                            cards_before = _cards()
                            response = self.api.post(body)
                            self.assertEqual(response.status_code, 409, response.text)
                            self.assertEqual(response.json()["detail"]["code"], "conflict")
                            self.assertEqual((_cards(), _events("decision.made")), (cards_before, []))
                            self.assertEqual(_events("action.requested"), [replaced[-2]])
                            self.assertEqual(replaced[-2].data["kind"], "rebase")
                            self.assertEqual(replaced[-1].cause, replaced[-2].id)
                        else:
                            self.refused(body, 409)
                            if name == "Specification":
                                self.assertNotEqual(kept_spec(WS), before)
                            else:
                                self.assertEqual(replaced[-1].data["kind"], "checks")
                    self.assertEqual(ledger.read(WS), replaced)
                    # No answer was committed. The next turn, not the refused
                    # press or an Inbox read, must replace the stale question.
                    check_questions()
                else:
                    self.moved_after_validation(body, self.changes(cid)[name])
                if name in {"Specification", "Retry limit"}:
                    [fresh] = self.api.inbox()
                    self.assertNotEqual(fresh["actions"][0]["pins"]["question"], body["question"])

    def test_conflict_when_a_newer_assessment_replaced_the_card(self):
        with self.home():
            old = self.ready()
            body = _pins(self.api.offers()["different_approach"])
            newer = {**card("t_as2", "build", 5000), "skills": json.dumps(["factonio:assess"]),
                     "body": _cards()[old]["body"], "created_at": 4_000_000_000}
            _seed([newer], {})
            _complete("t_as2", _full_fix(old))
            self.refused(body)

    def test_conflict_lets_one_of_many_competing_surfaces_decide(self):
        with self.home(), ThreadPoolExecutor(8) as pool:
            cid = self.ready()
            acts = self.api.offers()
            bodies = [_pins(act) for act in acts.values()] + [_pins(acts["different_approach"], note="Other.")]

            def other() -> int:
                try:
                    answer(WS, cid, "complete_fix", "Other surface.")
                    return 201
                except decisions.Conflict:
                    return 409
            jobs = [pool.submit(other), *(pool.submit(self.api.post, b) for b in bodies)]
            codes = [jobs[0].result(), *(j.result().status_code for j in jobs[1:])]
            self.assertEqual(sorted(codes), [201] + [409] * len(bodies))
            self.assertEqual(len(_events("decision.made")), 1)

    def test_refusal_of_a_malformed_body_never_falls_back_to_the_unpinned_form(self):
        with self.home():
            self.ready("quick")
            good = _pins(self.api.offers()["different_approach"])
            for key, values in (("digest", [None, "", "f" * 63, good["digest"].upper(), 7, ["f" * 64]]),
                                ("note", [None, 5, ["x"], "x" * 4001, "a\x00b"]), ("question", [None, "", 1]),
                                ("confirmed", [1]), ("actor", ["human"]), ("extra", [1]), ("option", [["x"]])):
                for value in values:
                    with self.subTest(key=key, value=value):
                        self.refused({**good, key: value}, 422)
            self.record("different_approach", note="x" * 4000)

    def test_refusal_of_an_ineligible_choice_or_unprovable_target(self):
        for name, cid, meta in (("no full head", "t_b2", dict(DELIVERY, head_sha="abc")),
                                ("review without a head", "t_c2", {"verdict": "reject", "findings": ["x"]}),
                                ("another Change", "t_c2", {"verdict": "reject", "findings": ["x"], "head_sha": SHA2, "pr_number": 9, "repo": REPO})):
            with self.subTest(name), self.home():
                self.ready(outcome="different_approach", inventory=None)
                body = _pins(self.api.offers()["different_approach"])
                self.refused(dict(body, option="complete_fix"))
                self.rewrite(cid, meta)
                # Neither Build nor check run metadata can invalidate or redirect the recorded target.
                self.assertEqual(self.api.post(body).status_code, 201)
                self.assertEqual(_events("decision.made")[-1].cause, body["question"])

    def test_refusal_of_a_worker_comes_before_the_body(self):
        with self.home():
            cid = self.ready()
            body = _pins(self.api.offers()["different_approach"])
            with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_worker"}):
                for sent in (body, {"digest": 1}, []):
                    self.refused(sent, 403)
            with self.assertRaises(PermissionError):
                answer(WS, cid, "verification_problem", worker=True)
            self.assertEqual(_events("decision.made"), [])

    def test_refusal_when_storage_is_unavailable_writes_and_wakes_nothing(self):
        with self.home():
            self.ready()
            body = _pins(self.api.offers()["different_approach"])
            with mock.patch.object(ledger, "append", side_effect=ledger.LedgerUnavailable("disk full")):
                self.refused(body, 503)
            with mock.patch.object(repair_questions, "read_retry_records", side_effect=ledger.LedgerUnavailable("unreadable")):
                self.refused(body, 503)
            spec = kept_spec(WS)
            saved = spec.rename(spec.with_suffix(".saved"))
            try:
                spec.write_bytes(b"\xff not text")
                before = ledger.read(WS)
                self.refused(body, 503)
                self.assertEqual(ledger.read(WS), before)
            finally:
                saved.replace(spec)
            board = os.environ["HERMES_KANBAN_DB"]
            os.rename(board, f"{board}.gone")
            try:
                self.assertEqual(self.api.post(body).status_code, 503)
            finally:
                os.rename(f"{board}.gone", board)
            self.assertEqual((_events("decision.made"), _events("action.requested")), ([], []))


class TestOwnerSurfaces(_Case):
    def test_every_owner_surface_refusal_names_the_dashboard(self):
        for surface in ("chat", "the Inbox", "the Inspector", "hermes factonio decide"):
            self.assertIn(surface, retry_limit.OWNER_SURFACES)
        self.assertIn(retry_limit.OWNER_SURFACES, retry_limit._refusal_message("u1", "r", {
            "awaiting": "owner_decision", "assessment_task_id": "t_as", "retries_used": 1, "max_retries": 1}))
        with self.home():
            self.ready()
            before = set(_cards())
            out = self.build(allow_retry_overflow=True)
            self.assertFalse(out["ok"])
            self.assertIn(retry_limit.OWNER_SURFACES, out["error"])
            pins = self.api.offers()["complete_fix"]["pins"]
            code, _, _ = _in_terminal(("decide", pins["question"], "--option", "complete_fix"), typed="no")
            self.assertNotEqual(code, 0)
            self.assertEqual((set(_cards()), _events("decision.made")), (before, []))
        for doc in ("docs/cli-and-tools.md", "docs/pipeline.md", "docs/ARCHITECTURE.md", "skills/orchestrator/references/workflow-reference.md"):
            with self.subTest(doc=doc):
                self.assertIn("decide", (PLUGIN_ROOT / doc).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
