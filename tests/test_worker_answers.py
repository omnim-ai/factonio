"""The owner's one-click answer to a worker's question and its resume (`POST /v2/inbox/{item_id}/answer`).

`TestCore` covers the pure rules. `TestRefusals` (no worker or agent may answer or resume) and `TestStores` (what a
failing store leaves and says) run anywhere. `TestOwner` needs a process outside
Kanban worker context: it submits over HTTP to disposable boards through the real Hermes and counts every effect with
fresh reads.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from typing import Any
from unittest import mock

from tests import test_guarded_resume as gr
from tests import test_v2_workstreams as fx

from factonio import orchestrator
from factonio.config.config import in_worker_context
from factonio.orchestrator import worker_answer as shell
from factonio.projections import guarded_resume as gc
from factonio.projections import inbox, interventions
from factonio.projections import worker_answers as core

REQUEST = {**gr.REQUEST, "attempts": [], "evidence": [], "schema": 1, "run_id": 7}
WAIT = gc.SavedWait(board="/b/kanban.db", generation="g", device=3, workstream="ws", card_id="t_a", block_event_id=20,
                    run_id=7, request_id="d_1", terms_digest="x", comment_id=4)


def _block(rows: list[dict[str, Any]] | None = None, kind: str = "blocked", **payload: Any) -> dict[str, Any]:
    row = {"id": "d_1", "ts_ms": 1, "decision": "intervention_request", "superseded": False, "evidence": REQUEST}
    return {"reason": "r", "replies_since": 0, "comments": {}, "rows": [row] if rows is None else rows,
            "event": {"id": 20, "run_id": 7, "kind": kind, "payload": {"kind": "needs_input", **payload}, "created_ms": 1}}


class TestCore(unittest.TestCase):
    def setUp(self) -> None:
        asked = core.question("t_a", "blocked", _block())
        assert asked is not None
        self.asked = asked

    def test_only_a_decision_bound_to_its_own_needs_input_block_is_a_question(self):
        self.assertEqual(self.asked[1:4], (20, 7, "d_1"))
        row = _block()["rows"][0]
        blocker = {**REQUEST, "kind": "blocker", "options": [], "recommendation": None}
        for status, block in (("triage", _block()), ("blocked", None), ("blocked", _block(kind="block_loop_detected")),
                              ("blocked", _block(**{"kind": "capability"})), ("blocked", _block([])),
                              ("blocked", _block([{**row, "superseded": True}])),
                              ("blocked", _block([{**row, "evidence": {**REQUEST, "run_id": 6}}])),
                              ("blocked", _block([{**row, "evidence": blocker}]))):
            with self.subTest(status=status, block=block):
                self.assertIsNone(core.question("t_a", status, block))

    def test_an_intent_is_bound_to_the_terms_the_operation_and_the_choice(self):
        other = self.asked._replace(request={**self.asked.request, "why": "Another reason."})
        intents = {core.intent(self.asked, "answer", "one"), core.intent(self.asked, "answer", "two"),
                   core.intent(self.asked, "resume", "one"), core.intent(other, "answer", "one"),
                   core.intent(self.asked._replace(request_id="d_2"), "answer", "one")}
        self.assertEqual(len(intents), 5)

    def test_only_exact_served_pins_are_read(self):
        pins = {"request_key": self.asked.key, "op": "answer", "option_id": "one", "intent": "0" * 64}
        self.assertEqual(core.pins_of({**pins, "confirmed": True}), pins)
        resume = {k: v for k, v in pins.items() if k != "option_id"} | {"op": "resume"}
        self.assertEqual(core.pins_of({**resume, "confirmed": True}), resume)
        bad = [None, [], pins, {**pins, "confirmed": 1}, {**pins, "confirmed": "true"}, {**pins, "confirmed": True, "x": 1},
               {**resume, "option_id": "one", "confirmed": True}, {**resume, "op": "answer", "confirmed": True}]
        bad += [{**pins, "confirmed": True, k: v} for k, v in (("op", "land"), ("op", ["answer"]), ("intent", "0" * 63), ("intent", None),
                                                               ("request_key", "k1\n"), ("option_id", "a\0"), ("option_id", 1))]
        for body in bad:
            with self.subTest(body=body):
                self.assertIsNone(core.pins_of(body))

    def test_a_saved_answer_counts_only_with_the_exact_comment_it_added(self):
        digest = core.comment_digest("owner", "text")
        row = {"id": "d_a", "decision": "worker_answer", "evidence": core.answer_evidence(self.asked, "one", digest, WAIT)}
        found = core.saved_answer([row], {4: digest}, self.asked.key)
        assert found is not None
        self.assertEqual((found.id, found.option_label, found.wait), ("d_a", "1x only", WAIT))
        other = core.comment_digest("owner", "another text")
        for rows, comments, key in (([row], {}, self.asked.key), ([row], {4: other}, self.asked.key), ([row], {5: digest}, self.asked.key),
                                    ([row], {4: digest}, "k0"), ([{**row, "decision": "note"}], {4: digest}, self.asked.key)):
            self.assertIsNone(core.saved_answer(rows, comments, key))
        for change in ({"schema": 2}, {"schema": True}, {"option_id": ""}, {"wait": {**asdict(WAIT), "comment_id": "4"}},
                       {"wait": {}}, {"wait": None}, {"extra": 1}):
            with self.subTest(change=change):
                self.assertIsNone(core.answer_of({**row, "evidence": {**row["evidence"], **change}}))

    def test_a_refused_release_names_a_saved_answer_only_to_the_submission_that_saved_it(self):
        held = core.Answer("d_a", self.asked.key, "one", "1x only", "digest", WAIT)

        def says(op: str, current: str | None) -> tuple[str, str]:
            refused = core.unreleased(op, current, held)
            return refused.code, refused.message

        self.assertEqual({says(op, held.request_key) for op in ("answer", "resume")}, {("resume_pending", core.NOT_RESUMED)})
        self.assertEqual([says("answer", None), says("answer", "k-newer")],
                         [("answer_saved", core.SAVED_ENDED), ("answer_saved", core.SAVED_REPLACED)])
        self.assertEqual([says("resume", None)[0], says("resume", "k-newer")[0]], ["conflict", "conflict"])

    def test_an_unknown_pause_a_worker_and_an_unsupported_host_each_withhold(self):
        def why(**kw: Any) -> Any:
            return core.unavailable_reason(**{"worker": False, "host": True, "paused": False, **kw})

        self.assertIsNone(why())
        self.assertEqual([why(worker=True), why(host=False), why(paused=True), why(paused=None)],
                         [core.OWNER_ONLY, core.HOST_UNSUPPORTED, core.PAUSED, core.PAUSE_UNKNOWN])


class _Boards(unittest.TestCase):
    """The disposable boards of `test_guarded_resume`, without its tests."""

    setUp = gr.TestGuardedResume.setUp
    _kb, _ask, _card, _read = (getattr(gr.TestGuardedResume, n) for n in ("_kb", "_ask", "_card", "_read"))

    def _question(self, card: str | None = None, **changes: Any) -> str:
        card = card or self._card()
        run = int(self._kb("claim_task", card).current_run_id)
        self.assertTrue(self._ask(card, run, **changes)["ok"])
        self.assertTrue(self._kb("block_task", card, reason="Which cases?", kind="needs_input", expected_run_id=run))
        return card

    def _other_block(self, card: str, waiting: bool = True) -> None:
        """Another kind of block, begun and over, before the Card's next question: it keeps that one out of triage."""
        if waiting:
            self.assertTrue(self._kb("unblock_task", card))
        self.assertIsNotNone(self._kb("claim_task", card))
        self.assertTrue(self._kb("block_task", card, reason="no access", kind="capability"))
        self.assertTrue(self._kb("unblock_task", card))

    def _item(self, card: str) -> Any:
        res = fx._client()[1].get(f"{fx.API}/v2/inbox")
        self.assertEqual(res.status_code, 200, res.text)
        return next((i for i in res.json()["items"] if i["card_id"] == card), None)

    def _actions(self, card: str) -> dict[str, Any]:
        return {a["pins"].get("option_id", "resume"): a for a in self._item(card)["actions"]}

    def _post(self, action: dict[str, Any], **changes: Any) -> tuple[int, Any]:
        body = {**action["pins"], "confirmed": True, **changes}
        res = fx._client()[1].post(f"{fx.API}{action['endpoint']}", json=body)
        return res.status_code, res.json() if res.status_code == 200 else (res.json()["detail"]["code"], res.json()["detail"]["message"])

    def _effects(self, card: str) -> tuple[str, list[str], list[str], int]:
        """``(status, answer comments, events after the newest block, answer rows)``, read independently."""
        from factonio import trail

        events = [e["kind"] for e in self._read("task_events", card)]
        after = events[len(events) - events[::-1].index("blocked"):] if "blocked" in events else events
        rows = [r for r in trail.query_decisions(card_id=card) if r["decision"] == "worker_answer"]
        return (self._read("tasks", card)[0]["status"], [c["body"] for c in self._read("task_comments", card) if c["author"] == "owner"],
                after, len(rows))


class TestRefusals(_Boards):
    """A Kanban worker (its Card is in the environment) and an agent of the worker profile without a Card."""

    WORKER = {"HERMES_KANBAN_TASK": "t_other", "HERMES_KANBAN_RUN_ID": "1"}
    AGENT = {"HERMES_PROFILE": "factonio"}

    def _refused(self, caller: dict[str, str], op: str) -> None:
        card = self._question()
        before = self._effects(card)
        with mock.patch.dict(os.environ, caller):
            item = self._item(card)
            self.assertEqual({(a["kind"], a["enabled"], a["disabled_reason"]) for a in item["actions"]},
                             {("answer_worker", False, core.OWNER_ONLY)})
            self.assertEqual(len(item["intervention"]["responses"]), 3)  # its drafts stay
            action = item["actions"][0]
            if op == "resume":
                action = {**action, "pins": {k: v for k, v in action["pins"].items() if k != "option_id"} | {"op": op}}
            self.assertEqual(self._post(action), (403, ("forbidden", core.OWNER_ONLY)))
            for url in (action["endpoint"], "/v2/inbox/not-an-item/answer"):  # refused before the body or the item is read
                self.assertEqual(fx._client()[1].post(f"{fx.API}{url}", content=b"{").status_code, 403)
        self.assertEqual(self._effects(card), before)
        self.assertEqual(before, ("blocked", [], [], 0))

    def test_worker_answer_is_refused_403_before_the_body_is_read_and_changes_nothing(self):
        self._refused(self.WORKER, "answer")

    def test_worker_resume_is_refused_403_before_the_body_is_read_and_changes_nothing(self):
        self._refused(self.WORKER, "resume")

    def test_agent_answer_is_refused_403_before_the_body_is_read_and_changes_nothing(self):
        self._refused(self.AGENT, "answer")

    def test_agent_resume_is_refused_403_before_the_body_is_read_and_changes_nothing(self):
        self._refused(self.AGENT, "resume")


class TestPriorAnswers(unittest.TestCase):
    def test_an_answer_is_a_decision_only_of_the_block_its_wait_names(self):
        def answer(row_id: str, block: Any, ts_ms: int) -> dict[str, Any]:
            return {"id": row_id, "ts_ms": ts_ms, "decision": "worker_answer", "actor": "human", "why": row_id, "result": "recorded",
                    "superseded": False, "evidence": {"wait": {**asdict(WAIT), "block_event_id": block}}}

        def prior(*rows: dict[str, Any]) -> list[list[str]]:
            events = [{"id": i, "run_id": i, "kind": k, "created_ms": ms, "payload": {}}
                      for i, k, ms in ((20, "blocked", 1000), (21, "unblocked", 3000), (30, "blocked", 5000), (31, "unblocked", 5000), (40, "blocked", 5000))]
            facts = {"assignee": "factonio", "runs": [], "comments": [], "events": events, "rows": list(rows)}
            served = interventions.detail({"id": "x", "kind": "reply_blocked", "card_id": "t_a", "intervention": None}, facts)["prior"]
            return [[d["id"] for d in p["decisions"]] for p in served]  # newest block (30) first

        note = {**answer("note", 0, 5400), "decision": "note", "evidence": None}
        # Every time shares the second the current block (40) started in: only the stored wait tells them apart.
        self.assertEqual(prior(answer("a", 20, 5100), answer("b", 30, 5200), answer("current", 40, 5300), note), [["note", "b"], ["a"]])
        self.assertEqual(prior(answer("a", 20, 2000), answer("none", None, 2000), answer("text", "20", 2000), {**note, "ts_ms": 2000}), [[], ["note", "a"]])


class TestStores(_Boards):
    """What a failing store leaves and says, below the route's caller check: runs anywhere."""

    def _pins(self, card: str, choice: str) -> dict[str, str]:
        pins = core.pins_of({**self._actions(card)[choice]["pins"], "confirmed": True})
        assert pins is not None
        return pins

    def _ledger(self, query: str = "") -> list[tuple[str, Any, str, str]]:
        res = fx._client()[1].get(f"{fx.API}/v2/trail{query}")
        self.assertEqual(res.status_code, 200, res.text)
        return [(i["label"], i["result"], i["result_label"], i["why"]) for i in res.json()["items"] if i["code"] == "worker_answer"]

    def test_a_rolled_back_answer_is_never_shown_as_answered_or_recorded(self):
        card, real = self._question(), shell.log_decision_once

        def torn(*args: Any, **kw: Any) -> Any:
            real(*args, **kw)  # the Trail commits, then the board transaction fails
            raise sqlite3.OperationalError("disk I/O error")

        with mock.patch.object(shell, "log_decision_once", torn), self.assertRaises(core.AnswerRefused):
            shell._save(card, self._pins(card, "one"))
        attempt = ("Worker answer attempt", "unconfirmed", "Unconfirmed", "The owner chose: 1x only")
        self.assertEqual(self._ledger(), [attempt])
        shell._save(card, self._pins(card, "two"))  # it reuses the rolled-back comment id
        saved = ("Worker question answered", "recorded", "Recorded", "The owner chose: 1x and 2x")
        self.assertEqual(self._ledger(), [saved, attempt])
        self.assertEqual(self._ledger("?preset=human"), [saved, attempt])
        self.assertEqual(self._ledger("?q=recorded"), [saved])
        from factonio import trail

        self.assertEqual([r["result"] for r in trail.query_decisions(card_id=card) if r["decision"] == "worker_answer"], ["", ""])  # the row alone claims nothing
        # The same attempt is no decision of its block in the Card's history either.
        self.assertTrue(self._kb("unblock_task", card))
        self._question(card, headline="Another question?")
        res = fx._client()[1].get(f"{fx.API}/v2/inbox/{self._item(card)['id']}")
        self.assertEqual([(d["label"], d["result"], d["why"]) for p in res.json()["prior"] for d in p["decisions"]
                          if d["label"] != "Workstream started"],
                         [(saved[0], saved[1], saved[3])])

    def test_an_answer_whose_board_cannot_be_read_is_not_shown_as_recorded(self):
        from factonio.projections import intervention_reads

        card = self._question()
        shell._save(card, self._pins(card, "one"))
        self.assertEqual([row[:2] for row in self._ledger()], [("Worker question answered", "recorded")])
        for lost in ({"side_effect": sqlite3.OperationalError("unreadable")}, {"return_value": contextlib.nullcontext(None)}):
            with self.subTest(lost=lost), mock.patch.object(intervention_reads, "open_kanban", **lost):
                self.assertEqual([row[:2] for row in self._ledger()], [("Worker answer attempt", "unconfirmed")])

    def test_the_saved_answer_of_the_current_question_is_not_in_the_history_of_the_one_before(self):
        card = self._question()
        shell._save(card, self._pins(card, "one"))
        self._other_block(card)
        self._question(card, headline="Another question?")
        shell._save(card, self._pins(card, "two"))  # saved, not resumed: still the current question
        res = fx._client()[1].get(f"{fx.API}/v2/inbox/{self._item(card)['id']}")
        self.assertEqual([[d["why"] for d in p["decisions"] if d["label"] == "Worker question answered"] for p in res.json()["prior"]],
                         [[], ["The owner chose: 1x only"]])
        self.assertEqual(res.json()["item"]["intervention"]["answer"], {"option_id": "two", "label": "1x and 2x"})

    def test_a_refused_release_is_reported_by_what_the_card_waits_on_afterwards(self):
        card = self._question()
        shell._save(card, self._pins(card, "one"))
        workstream, resume = self._item(card)["workstream"], self._pins(card, "resume")
        real = shell.guarded_resume.resume_saved_wait

        def refused(then: Any = None) -> tuple[str, str]:
            """The refusal of a resume whose release finds that ``then`` already happened."""
            def release(wait: Any) -> Any:
                if then is not None:
                    then()
                    return real(wait)
                return gc.ResumeOutcome("refused", "rolled_back")

            with mock.patch.object(shell, "in_worker_context", lambda: False), \
                    mock.patch.object(shell.guarded_resume, "resume_saved_wait", release), self.assertRaises(core.AnswerRefused) as caught:
                shell.submit(card, workstream, resume)
            return caught.exception.code, caught.exception.message

        self.assertEqual(refused(), ("resume_pending", core.NOT_RESUMED))  # the control: it still waits
        self.assertEqual(list(self._actions(card)), ["resume"])
        with mock.patch.object(shell, "load_question_key", side_effect=sqlite3.OperationalError("unreadable")):
            self.assertEqual(refused(), ("store_unavailable", core.RESUME_UNCONFIRMED))
        self.assertEqual(refused(lambda: self._kb("unblock_task", card)), ("conflict", "Already answered: 1x only."))
        self._other_block(card, waiting=False)
        before = self._read("task_events", card)
        code, message = refused(lambda: self._question(card, headline="Another question?"))
        self.assertEqual((code, message), ("conflict", "Already answered: 1x only. The worker has since asked something new, which was not touched."))
        self.assertEqual([e["kind"] for e in self._read("task_events", card)[len(before):]].count("unblocked"), 0)
        self.assertEqual(sorted(self._actions(card)), ["one", "two"])

    def test_an_unavailable_lock_says_a_saved_answer_is_kept_and_an_unsent_one_was_not_saved(self):
        card, fresh = self._question(), self._question()
        shell._save(card, self._pins(card, "one"))
        workstream = self._item(card)["workstream"]
        resume, one = self._pins(card, "resume"), self._pins(fresh, "one")
        before = [(self._effects(c), self._read("task_events", c)) for c in (card, fresh)]
        lock = f"{self.board}.factonio-spawn.lock"
        if os.path.exists(lock):
            os.unlink(lock)
        os.mkdir(lock)
        for asked, pins, message in ((card, resume, core.RESUME_UNAVAILABLE), (fresh, one, core.NOT_SAVED)):
            with self.subTest(op=pins["op"]), self.assertRaises(core.AnswerRefused) as caught:
                shell.submit(asked, workstream, pins)
            self.assertEqual((caught.exception.code, caught.exception.message), ("store_unavailable", message))
        self.assertNotIn("not saved", core.RESUME_UNAVAILABLE)
        self.assertEqual([(self._effects(c), self._read("task_events", c)) for c in (card, fresh)], before)
        self.assertEqual(self._item(card)["intervention"]["answer"], {"option_id": "one", "label": "1x only"})
        os.rmdir(lock)
        with mock.patch.object(shell, "in_worker_context", lambda: False):  # the control: the same pins, a healthy lock
            shell.submit(card, workstream, resume)
        status, comments, _, rows = self._effects(card)
        self.assertEqual((status, len(comments), rows), ("ready", 1, 1))


class TestOwner(_Boards):
    """Outside a Kanban worker only."""

    def setUp(self) -> None:
        if in_worker_context():  # read before the isolated home, which hides the worker running this suite
            if os.environ.get("FACTONIO_REQUIRE_OWNER_CLI_TESTS") == "1":
                self.fail("FACTONIO_REQUIRE_OWNER_CLI_TESTS=1 requires running outside Kanban worker context")
            self.skipTest("the owner's answer runs outside Kanban worker context (enforced in CI)")
        super().setUp()

    def _answered(self, card: str, label: str = "1x only", status: str = "ready", between: tuple[str, ...] = ()) -> None:
        got = self._effects(card)
        self.assertEqual((got[0], got[2], got[3]), (status, ["commented", *between] + ["unblocked"] * (status == "ready"), 1))
        (comment,) = got[1]
        self.assertTrue(comment.startswith(f"Owner's answer: {label}\n"), comment)

    def _unresumed(self, card: str, choice: str = "one") -> dict[str, Any]:
        """``card`` answered while its resume is refused: the served retry."""
        with mock.patch.object(shell.guarded_resume, "resume_saved_wait", return_value=gc.ResumeOutcome("refused", "rolled_back")):
            self.assertEqual(self._post(self._actions(card)[choice]), (409, ("resume_pending", core.NOT_RESUMED)))
        actions = self._actions(card)
        self.assertEqual(list(actions), ["resume"])
        return actions["resume"]

    def test_one_click_comments_once_and_resumes_only_the_card_that_asked(self):
        card, other = self._question(), self._question()
        item = self._item(card)
        self.assertEqual([(a["kind"], a["label"], a["enabled"], a["confirmation"], a["pins"]["option_id"]) for a in item["actions"]],
                         [("answer_worker", "Send", True, "none", "one"), ("answer_worker", "Send", True, "none", "two")])
        self.assertEqual(self._post(self._actions(card)["two"]), (200, {"ok": True}))
        self._answered(card, "1x and 2x")
        self.assertIsNone(self._item(card))
        self.assertEqual(self._effects(other), ("blocked", [], [], 0))

    def test_competing_and_repeated_clicks_have_one_effect(self):
        card = self._question()
        actions = self._actions(card)
        with ThreadPoolExecutor(4) as pool:
            got = list(pool.map(self._post, [actions["one"], actions["two"]] * 2))
        self.assertEqual(sorted(status for status, _ in got), [200, 409, 409, 409])
        winner = ("1x only", "1x and 2x")[[s for s, _ in got].index(200) % 2]
        self._answered(card, winner)
        for action in actions.values():  # a second tab, after the Card left the Inbox
            self.assertEqual(self._post(action), (409, ("conflict", f"Already answered: {winner}.")))
        self._answered(card, winner)

    def test_a_malformed_forged_or_foreign_choice_changes_nothing(self):
        card, other = self._question(), self._question()
        one = self._actions(card)["one"]
        for changes, status in (({"confirmed": False}, 422), ({"extra": 1}, 422), ({"op": "land"}, 422),
                                ({"option_id": "two"}, 409), ({"option_id": "three"}, 409), ({"intent": "0" * 64}, 409)):
            with self.subTest(changes=changes):
                self.assertEqual(self._post(one, **changes)[0], status)
        self.assertEqual(self._post({**one, "endpoint": self._actions(other)["one"]["endpoint"]})[0], 409)
        self.assertEqual(self._post({**one, "endpoint": "/v2/inbox/nope/answer"})[0], 422)
        raw = '{"op":"answer","op":"answer"}'
        self.assertEqual(fx._client()[1].post(f"{fx.API}{one['endpoint']}", content=raw).status_code, 422)
        for each in (card, other):
            self.assertEqual(self._effects(each), ("blocked", [], [], 0))

    def test_a_replaced_or_closed_question_is_never_answered(self):
        card = self._question()
        stale = self._actions(card)["one"]
        run = int(self._read("task_runs", card)[-1]["id"])
        self.assertTrue(self._ask(card, run, headline="Another question?")["ok"])
        self.assertEqual(self._post(stale), (409, ("stale_snapshot", core.REPLACED)))
        self.assertEqual(self._effects(card), ("blocked", [], [], 0))
        current = self._actions(card)["one"]
        self.assertTrue(self._kb("unblock_task", card))
        self.assertEqual(self._post(current), (404, ("not_found", core.CLOSED)))
        self.assertEqual(self._effects(card), ("ready", [], ["unblocked"], 0))

    def test_a_correction_racing_the_click_is_refused_inside_the_board_lock(self):
        card = self._question()
        one, item = self._actions(card)["one"], self._item(card)
        run = int(self._read("task_runs", card)[-1]["id"])
        self.assertTrue(self._ask(card, run, headline="Another question?")["ok"])
        pins = core.pins_of({**one["pins"], "confirmed": True})
        assert pins is not None
        with self.assertRaises(core.AnswerRefused) as caught:  # past the route's own check, as a race would be
            shell.submit(card, item["workstream"], pins)
        self.assertEqual(caught.exception.code, "stale_snapshot")
        self.assertEqual(self._effects(card), ("blocked", [], [], 0))

    def test_a_failed_resume_is_shown_after_refresh_and_retried_without_answering_again(self):
        card = self._question()
        retry = self._unresumed(card)
        self._answered(card, status="blocked")
        item = self._item(card)
        self.assertEqual((item["intervention"]["answer"], item["intervention"]["responses"], retry["label"]),
                         ({"option_id": "one", "label": "1x only"}, [], "Retry resume"))
        self.assertEqual(self._post(retry), (200, {"ok": True}))
        self._answered(card)

    def test_concurrent_retries_resume_once_and_the_others_say_it_was_answered(self):
        card = self._question()
        retry = self._unresumed(card)
        with ThreadPoolExecutor(4) as pool:
            got = list(pool.map(self._post, [retry] * 4))
        self.assertEqual(sorted(got, key=lambda g: g[0]), [(200, {"ok": True})] + [(409, ("conflict", "Already answered: 1x only."))] * 3)
        self._answered(card)

    def _overtaken(self, card: str, then: Any) -> tuple[int, Any]:
        """The reply to answering ``card`` with ``one`` while ``then`` happens after the save and before its release."""
        real = shell.guarded_resume.resume_saved_wait

        def release(wait: Any) -> Any:
            self.assertEqual(len(self._effects(card)[1]), 1)  # the answer is on the Card by now
            self.assertTrue(then())
            return real(wait)

        with mock.patch.object(shell.guarded_resume, "resume_saved_wait", release):
            return self._post(self._actions(card)["one"])

    def test_an_answer_saved_before_another_client_resumed_the_card_is_reported_as_saved(self):
        card = self._question()
        late = self._actions(card)["two"]
        self.assertEqual(self._overtaken(card, lambda: self._kb("unblock_task", card)), (409, ("answer_saved", core.SAVED_ENDED)))
        self._answered(card)  # one comment, one unblock, one row
        self.assertIsNone(self._item(card))
        self.assertEqual(self._post(late), (409, ("conflict", "Already answered: 1x only.")))  # the control: it saved nothing
        self._answered(card)

    def test_an_answer_saved_before_the_worker_corrected_its_question_is_reported_as_saved_for_the_earlier_one(self):
        card = self._question()
        late, run = self._actions(card)["two"], int(self._read("task_runs", card)[-1]["id"])
        got = self._overtaken(card, lambda: self._ask(card, run, headline="Another question?")["ok"])
        self.assertEqual(got, (409, ("answer_saved", core.SAVED_REPLACED)))
        self._answered(card, status="blocked")  # one comment, no unblock
        item = self._item(card)
        self.assertEqual((item["intervention"]["headline"], item["intervention"]["answer"], sorted(self._actions(card))),
                         ("Another question?", None, ["one", "two"]))
        self.assertEqual(self._post(late)[1][0], "conflict")
        self._answered(card, status="blocked")

    def test_an_answer_to_an_unresumed_question_names_the_saved_one(self):
        card = self._question()
        late = self._actions(card)["two"]
        self._unresumed(card)
        status, (code, message) = self._post(late)
        self.assertEqual((status, code), (409, "resume_pending"))
        self.assertIn("Already answered: 1x only.", message)
        self._answered(card, status="blocked")

    def test_an_old_retry_never_touches_a_later_block(self):
        card = self._question()
        retry = self._unresumed(card)
        self.assertEqual(self._post(retry)[0], 200)
        self._other_block(card, waiting=False)
        self._question(card)
        before = self._read("task_events", card)
        status, (code, message) = self._post(retry)
        self.assertEqual((status, code), (409, "conflict"))
        self.assertIn("The worker has since asked something new", message)
        self.assertEqual((self._read("task_events", card), self._read("tasks", card)[0]["status"]), (before, "blocked"))
        self.assertEqual(sorted(self._actions(card)), ["one", "two"])  # the earlier answer is not this question's

    def test_a_comment_like_the_answer_never_counts_as_one(self):
        card = self._question()
        self._kb("add_comment", card, "owner", "Owner's answer: 1x only")
        self.assertEqual(sorted(self._actions(card)), ["one", "two"])
        self.assertIsNone(self._item(card)["intervention"]["answer"])

    def test_a_store_failing_midway_keeps_nothing_and_the_next_click_answers_once(self):
        card, real = self._question(), shell.log_decision_once
        one = self._actions(card)["one"]

        def torn(*args: Any, **kw: Any) -> Any:
            real(*args, **kw)  # the Trail commits, then the board transaction fails
            raise sqlite3.OperationalError("disk I/O error")

        with mock.patch.object(shell, "log_decision_once", torn):
            self.assertEqual(self._post(one), (503, ("store_unavailable", core.NOT_SAVED)))
        self.assertEqual(self._effects(card), ("blocked", [], [], 1))
        self.assertEqual(self._post(self._actions(card)["two"]), (200, {"ok": True}))
        got = self._effects(card)
        self.assertEqual((got[0], len(got[1]), got[2]), ("ready", 1, ["commented", "unblocked"]))

    def test_a_lost_commit_reply_is_settled_by_reading_and_never_repeated(self):
        card, real = self._question(), shell.guarded_resume.answer_board

        @contextlib.contextmanager
        def lost() -> Any:
            with real() as opened:
                yield opened
            raise sqlite3.OperationalError("reply lost")

        with mock.patch.object(shell.guarded_resume, "answer_board", lost):
            self.assertEqual(self._post(self._actions(card)["one"]), (200, {"ok": True}))
        self._answered(card)

    def test_an_unconfirmed_save_or_resume_is_never_reported_as_success(self):
        card = self._question()
        with mock.patch.object(shell, "load_answer", side_effect=[None, sqlite3.OperationalError("unreadable")]):
            self.assertEqual(self._post(self._actions(card)["one"]), (503, ("store_unavailable", core.SAVE_UNCONFIRMED)))
        self._answered(card, status="blocked")
        with mock.patch.object(shell.guarded_resume, "resume_saved_wait", return_value=gc.ResumeOutcome("unknown", "x")):
            self.assertEqual(self._post(self._actions(card)["resume"]), (503, ("store_unavailable", core.RESUME_UNCONFIRMED)))
        self._answered(card, status="blocked")

    def test_a_pause_withholds_both_and_cannot_slip_past_the_release(self):
        from factonio.orchestrator import pause_workstream, resume_workstream

        card, fresh = self._question(), self._question()
        retry, one = self._unresumed(card), self._actions(fresh)["one"]
        for each in (card, fresh):
            pause_workstream(self._item(each)["workstream"], why="hold")
        self.assertEqual({a["disabled_reason"] for c in (card, fresh) for a in self._item(c)["actions"]}, {core.PAUSED})
        for action in (retry, one):
            self.assertEqual(self._post(action), (409, ("conflict", core.PAUSED)))
        self._answered(card, status="blocked", between=("linked",))
        self.assertEqual(self._effects(fresh), ("blocked", [], ["linked"], 0))
        self.assertTrue(resume_workstream(self._item(card)["workstream"])["ok"])
        self.assertEqual(self._post(retry), (200, {"ok": True}))  # the saved answer outlived the pause
        self._answered(card, between=("linked",))

        third, held = self._question(), []
        real = shell.guarded_resume.resume_saved_wait

        def releasing(wait: Any) -> Any:
            with open(f"{self.board}.factonio-spawn.lock", "r+b") as lock:  # every pause waits for this lock
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(True)
            return real(wait)

        with mock.patch.object(shell.guarded_resume, "resume_saved_wait", releasing):
            self.assertEqual(self._post(self._actions(third)["one"])[0], 200)
        self.assertEqual(held, [True])

    def test_an_unknown_pause_state_or_an_unsupported_hermes_sends_nothing(self):
        card = self._question()
        one = self._actions(card)["one"]
        for target, name, value, reason in ((orchestrator, "listed_paused", lambda names: dict.fromkeys(names), core.PAUSE_UNKNOWN),
                                            (shell.guarded_resume, "host_supported", lambda: False, core.HOST_UNSUPPORTED)):
            with self.subTest(name), mock.patch.object(target, name, value):
                self.assertEqual({a["disabled_reason"] for a in self._item(card)["actions"]}, {reason})
                self.assertEqual(self._post(one), (409, ("conflict", reason)))
        self.assertEqual(self._effects(card), ("blocked", [], [], 0))


class TestGoal(unittest.TestCase):
    def test_the_goal_is_served_only_when_it_adds_to_the_title(self):
        def goal(value: Any, title: str = "Export orders") -> Any:
            fact = {"card_id": "t_a", "title": title, "status": "blocked", "unit_key": None, "created_ms": 1, "block": _block(), "reason": "r", "message": "r"}
            (item,) = inbox.reply_items([fact], goal=value, answerable=True, workstream="ws", repo="acme-sample", deep_link="/v2/workstreams/ws")
            return item["intervention"]["goal"]

        self.assertEqual(goal("Order history export"), "Order history export")
        self.assertEqual([goal("Export orders"), goal("ws"), goal(None)], [None, None, None])


if __name__ == "__main__":
    unittest.main()
