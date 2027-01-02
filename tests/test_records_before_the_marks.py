"""Continue the owner's work across the introduction of keyed marks. Only fixtures rewrite a ledger."""

from __future__ import annotations

import hashlib
import json
import unittest
from unittest import mock

from tests import test_limit_choice as limit, test_merge_only_build as mo, test_specialist_rerun as specialist
from tests._promise_world import REVIEWERS, World, world
from tests.test_land_choice import LandCase
from tests.test_plan_choice import ChoiceCase
from tests.test_v2_trail_ledger import _unlocked
from tests.test_worker_choice import AskedCase
from factonio import ledger
from factonio.config.config.settings import private_digest
from factonio.entrypoints.agent_tools_verify_handoff import record_build, record_check
from factonio.ledger.observations import assessment_assignments, handoff
from factonio.ledger.questions import bound_terms
from factonio.orchestrator import actions
from factonio.projections.interventions import validate_request
from factonio.verification.decision_host import terms_digest

NOTE = "Keep the name."


def old_pin(data, requests):
    if data["kind"] != "question":
        data.pop("original", None)
    for field in ("publication", "landing"):
        data.get(field, {}).pop("delivery_mark", None)
    if data["kind"] == "merge_only":
        data["facts"]["terms"].pop("original")
    if data["kind"] == "worker_question":
        facts = data["facts"]
        facts["terms"] = requests[facts["request_id"]]
    return terms_digest(bound_terms(data))


def before_update():
    """Restore the old facts and their checksums, including the former worker request checksum."""
    pins, requests = {}, {}
    with _unlocked() as db:
        for identity, kind, cause, raw in db.execute("SELECT id,type,cause,data FROM events ORDER BY seq").fetchall():
            data = json.loads(raw)
            for field in ("delivery_mark", "request_mark", "note_mark", "handoff_mark", "promise_mark"):
                data.pop(field, None)
            if kind == "plan.submitted":
                for criterion in data["criteria"]:
                    criterion.pop("outcome_mark", None)
            if data.get("kind") == "intervention_request":
                request, errors = validate_request(data["evidence"])
                assert request, errors
                requests[identity] = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
            if kind == "decision.asked":
                pins[identity] = data["digest"] = old_pin(data, requests)
            if kind == "decision.made" and cause in pins:
                data["digest"] = pins[cause]
            db.execute("UPDATE events SET data=? WHERE id=?", (json.dumps(data, sort_keys=True), identity))


class WorkerQuestions(AskedCase):
    def test_an_open_question_still_reaches_the_worker(self):
        w, j, card = self.asking()
        before_update()
        with w.messages():
            self.assertEqual(self.pressed(w, w.offers(j.id, "question")["b"]), 201)
            self.goes_on_once(w, card)

    def test_an_answer_saved_before_release_is_not_lost(self):
        w, j, card = self.asking()
        with mock.patch.object(actions, "after_commit"):
            self.assertEqual(self.pressed(w, w.offers(j.id, "question")["b"]), 201)
        self.assertEqual(w.card(card).status, "blocked")
        before_update()
        with w.messages():
            self.goes_on_once(w, card)


class Promises(limit.LimitCase):
    def test_the_amendment_can_be_finished_after_approval(self):
        w, j, card = limit.TestAChangedPromise.waiting_amendment(self)
        before_update()
        with w.messages():
            self.assertEqual(self.pressed(w, w.offers(j.id, "promise")["approve"])[0], 201)
            w.tick()
        self.assertTrue(j.hand_off(card)["ok"])

    def test_a_saved_approval_still_releases_just_that_amendment(self):
        w, j, card = limit.TestAChangedPromise.waiting_amendment(self)
        with mock.patch.object(actions, "after_commit"):
            self.assertEqual(self.pressed(w, w.offers(j.id, "promise")["approve"], NOTE)[0], 201)
        before_update()
        with w.messages():
            w.tick()
            w.tick()
        self.assertEqual((w.card(card).status, w.said(card).count(NOTE)), ("ready", 1))
        self.assertTrue(j.hand_off(card)["ok"])

    def test_the_assessor_can_repeat_a_lost_receipt_but_not_replace_the_inventory(self):
        w = self.enterContext(world(max_retries="1"))
        with mock.patch.object(w, "work", wraps=w.work) as sent:
            _, j = self.at_limit(w=w)
        before_update()
        events = ledger.read(j.id)
        [result] = [e.data for e in events if e.data.get("kind") == "assessment" and "result" in e.data]
        assigned = assessment_assignments(events)[result["card_id"]]
        mark = private_digest([assigned, sent.call_args.kwargs["metadata"]])
        self.assertEqual(handoff(events, result, closed=True, original_mark=mark), [])
        with self.assertRaises(ValueError):
            handoff(events, result, closed=True)
        with self.assertRaises(ValueError):
            handoff(events, dict(result, result={}), closed=True, original_mark=private_digest({}))


class Notes(ChoiceCase):
    def test_repeating_the_note_returns_the_old_receipt_not_another_revision(self):
        w, j = self.waiting_for("plan")
        action = w.offers(j.id, "plan")["send back"].action
        with mock.patch.object(actions, "after_commit"):
            code, saved = w.press(action, note=NOTE)
        self.assertEqual(code, 201)
        before_update()
        with w.messages():
            w.tick()
            w.tick()
            self.assertEqual(j.roles().count("define"), 2)
            self.assertEqual(w.press(action, note="Different")[0], 409)
            code, repeated = w.press(action, note=NOTE)
            self.assertEqual(code, 200)
            self.assertEqual(repeated["decision_id"], saved["decision_id"])

    def test_change_plan_without_a_question_also_returns_the_original_receipt(self):
        w, j = self.planned(plans="auto")
        action = w.offers(j.id, "plan in force")["change"].action
        with w.messages():
            self.assertEqual(w.press(action, note=NOTE)[0], 201)
            before_update()
            self.assertEqual(w.press(action, note=NOTE)[0], 200)
            self.assertEqual(w.press(action, note="Different")[0], 409)
            self.assertEqual(j.roles().count("define"), 2)

    def test_resubmitting_the_same_request_can_keep_the_same_draft(self):
        from factonio.ledger.plans import _comes_back
        from factonio.orchestrator.build_delivery import accept_request

        _, j = self.planned()
        before_update()
        events = ledger.read(j.id)
        origin = next(e for e in events if e.type == "request.accepted")
        plan = next(e for e in events if e.type == "plan.submitted")
        [again] = ledger.append(j.id, lambda rows: [accept_request(j.id, rows, origin.data)])
        self.assertFalse(_comes_back(events, again, plan.data))

    def test_old_outcomes_still_cannot_change_ids(self):
        from factonio.orchestrator.plan_submission import _lineage
        from factonio.projections.plan_source import recorded_definition
        from factonio.verification.definition.rules import check_outcome_ids

        _, j = self.planned()
        before_update()
        plan = next(e for e in ledger.read(j.id) if e.type == "plan.submitted")
        definition = recorded_definition(plan)
        changed = [("another", _lineage(definition)[0][1])]
        with self.assertRaisesRegex(ValueError, "another ID"):
            check_outcome_ids(changed, [_lineage(definition, plan)])

    def test_a_partial_set_of_new_marks_is_not_an_old_plan(self):
        from factonio.orchestrator.plan_submission import _lineage
        from factonio.orchestrator import run_documents
        from factonio.projections.plan_source import recorded_definition

        _, j = self.planned()
        plan = next(e for e in ledger.read(j.id) if e.type == "plan.submitted")
        mark = plan.data["criteria"][0].pop("outcome_mark")
        with self.assertRaisesRegex(ValueError, "recorded outcomes"):
            _lineage(recorded_definition(plan), plan)
        plan.data["criteria"][0]["outcome_mark"] = mark
        del plan.data["promise_mark"]
        with self.assertRaisesRegex(ValueError, "original promise"):
            run_documents.recorded_promise(plan)


class Delivery(LandCase):
    def test_publish_command_answers_the_original_question(self):
        w = self.enterContext(world(hosted=True))
        j = w.start()
        j.build()
        j.review()
        key = j.agent("publish")["question_id"]
        before_update()
        self.assertNotEqual(j.publish(None, "--body", "Different")["exit"], 0)
        self.assertTrue(j.publish().get("published"))
        self.assertEqual([e.cause for e in ledger.read(j.id) if e.type == "decision.made"], [key])
        self.assertEqual(w.forge.did("pr", "create"), 1)

    def test_land_command_answers_the_original_question(self):
        w, j = self.reviewed(True)
        key = j.agent("land")["question_id"]
        before_update()
        before = self.moves(w)
        self.assertTrue(j.land().get("merged"))
        self.assertEqual([e.cause for e in ledger.read(j.id) if e.data.get("option") == "land"], [key])
        self.assertEqual(self.moves(w), before + 1)


class MergeLimit(unittest.TestCase):
    def test_open_and_already_granted_each_admit_one_build(self):
        for route in ("button", "decide", "saved"):
            with self.subTest(route=route), mo.fixture(mo.CONFLICT) as fx:
                source = mo.at_cap(fx)
                key = mo.ask(fx, "mo-3", card_id=source)["request_id"]
                if route == "saved":
                    mo.answer(key, "grant", fx=fx)
                before_update()
                w = World(fx.home, mo.REPO, None)
                with mock.patch("factonio.repos._run_gh", fx.forge):
                    if route == "button":
                        self.assertEqual(w.press(w.ask("decide", option="grant"))[0], 201)
                    if route == "decide":
                        self.assertEqual(w.owner_types("decide", key, "--option", "grant")["exit"], 0)
                before = len(mo.cards())
                result = mo.ask(fx, "mo-3", card_id=source)
                self.assertTrue(result["ok"], result)
                self.assertTrue(mo.ask(fx, "mo-3", card_id=source)["replayed"])
                self.assertEqual((len(mo.cards()), mo.answers(key)), (before + 1, ["grant"]))


class OrdinaryTextKeepsItsFingerprint(unittest.TestCase):
    """New fingerprints are keyed. Verify older plain evidence against the same original."""

    SECRET = "Use password=hunter2-canary for the test shop."

    def plain(self, value) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    def test_a_review_by_a_required_specialist_still_counts(self):
        from factonio.config.config.specialists import brief_sha256, required_policy_revision, validate_policy
        brief = "Check every new route for missing authorization."
        policy = validate_policy([dict(id="security", name="Security", role="required", brief=brief, model=None)])
        known = dict(v=1, required=[dict(id="security", brief_sha256=self.plain(brief), model=None)])
        from factonio.config.config.settings import private_digest
        self.assertEqual(required_policy_revision(policy, roster={"reviewers": known["required"]}),
                         self.plain(json.dumps(known, sort_keys=True, separators=(",", ":"))))
        self.assertEqual(brief_sha256(brief), private_digest(brief))
        self.assertNotEqual(brief_sha256(self.SECRET), self.plain(self.SECRET))

    def test_an_accepted_journey_finding_stays_accepted(self):
        from factonio.harness.journey_acceptance import journey_findings_digest
        from factonio.config.config.settings import private_digest
        for reason in ("The step was removed.", self.SECRET):
            known = dict(schema_version=1, journey_findings=[["shop", "buy", reason]])
            self.assertEqual(journey_findings_digest([dict(hook="shop", journey="buy", reason=reason)]),
                             private_digest(json.dumps(known, separators=(",", ":"))))

    def test_a_note_sent_again_is_recognized(self):
        from factonio.foundation.validators import decision_request_fingerprint
        from factonio.trail.decisions import log_decision_once
        with world() as w:
            j = w.start()
            for n, why in enumerate(("Chose the smaller change.", self.SECRET)):
                ask = dict(workstream=j.id, why=why, actor="worker", idempotency_key=f"note-{n}")
                _, first = log_decision_once("tradeoff", **ask)
                [event] = [e for e in ledger.read(j.id) if e.data.get("code") == "tradeoff" and e.key and e.data.get("request_hash")][n:]
                known = decision_request_fingerprint(decision="tradeoff", actor="worker", why=why, workstream=j.id, repo_slug=event.data["repo"], evidence={})
                self.assertNotEqual(event.data["request_hash"], known)
                self.assertEqual((first, log_decision_once("tradeoff", **ask)[1]), ("written", "replayed"))


class RepeatedHandoffs(unittest.TestCase):
    def test_a_saved_specialist_retry_with_a_note_starts_once(self):
        from tests.test_specialist_choice import SpecialistChoice

        case = SpecialistChoice()
        self.addCleanup(case.doCleanups)
        case.setUp()
        with mock.patch.object(actions, "after_commit"):
            case.answer("retry_sdk")
        before_update()
        [request] = [e for e in ledger.read(specialist.WS) if e.type == "action.requested" and e.data["kind"] == "retry_specialist"]
        actions.run(request)
        actions.run(request)
        [end] = [e.data for e in ledger.read(specialist.WS) if e.cause == request.id and e.type == "action.settled"]
        self.assertEqual(end["outcome"], "done")
        self.assertEqual(end["result"]["attempt"], 2)

    def test_a_build_can_repeat_its_delivery_but_cannot_replace_the_commit(self):
        with world() as w:
            j = w.start()
            with mock.patch.object(w, "work", wraps=w.work) as sent:
                self.assertTrue(j.build()["ok"])
            meta = sent.call_args.kwargs["metadata"]
            card = j.last("build").id
            before_update()
            history = ledger.read(j.id)
            record_build(card, meta)
            with self.assertRaises(ValueError):
                record_build(card, dict(meta, head_sha="b" * 40))
            self.assertEqual(ledger.read(j.id), history)

    def test_a_reviewer_can_repeat_its_verdict(self):
        with world() as w:
            j = w.start()
            j.build()
            j.review()
            card = j.last(REVIEWERS[0])
            before_update()
            history = ledger.read(j.id)
            record_check(card.id, "code", j.result(card, REVIEWERS[0]))
            self.assertEqual(ledger.read(j.id), history)

    def test_a_specialist_can_repeat_its_result_but_not_change_its_reason(self):
        with specialist.fixture() as fx:
            fx.settle()
            before_update()
            history = ledger.read(specialist.WS)
            meta = dict(verdict="pass", reviewer_id="sdk", head_sha=fx.head, reason="PRIOR-REASON", findings=[])
            record_check(fx.cards["sdk"], "specialist", meta)
            with self.assertRaises(ValueError):
                record_check(fx.cards["sdk"], "specialist", dict(meta, reason="Other"))
            self.assertEqual(ledger.read(specialist.WS), history)
