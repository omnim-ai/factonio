"""A display copy is not authority to repeat an operation."""

import hashlib
import json
import unittest
from dataclasses import replace

from tests._env import isolated_hermes_home
from factonio import ledger
from factonio.config.config.settings import private_digest, run_data_dir
from factonio.foundation.private_text import for_record
from factonio.foundation.run_files import unseal
from factonio.harness import approval
from factonio.ledger import builds, observations, plans
from factonio.orchestrator import guarded_resume, run_documents
from factonio.orchestrator.build_delivery import accept_request
from factonio.trail.decisions import IdempotencyConflictError, log_decision_once
from factonio.verification import review_record as review

ONE, TWO = "DB_PASSWORD=bluebird1", "DB_PASSWORD=bluebird2"


class StorageIdentity(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(isolated_hermes_home(fresh=True))

    def lose_key(self):
        (self.home / "plugin-data" / "factonio" / "digest-key" / "key").unlink()

    def test_key_and_value_on_disk_and_same_key_replay(self):
        def save(value):
            data = {"text": [{value: ["run", value, "/home/ann/data", "holdout/hidden.md"]}]}
            return ledger.append("sample", lambda _: [ledger.New("note.recorded", "worker", data, key=ONE)])[0]

        first = save(ONE)
        self.assertEqual(save(ONE), first)
        with self.assertRaises(ledger.KeyReused):
            save(TWO)
        saved = ledger.back_up().read_bytes()
        self.assertIn(b"/home/ann/data", saved)
        for word in (b"bluebird", b"hidden.md", hashlib.sha256(ONE.encode()).hexdigest().encode()):
            self.assertNotIn(word, saved)

    def test_note_and_resume_bind_original_evidence(self):
        def submit(value, key):
            return log_decision_once("intervention_request", workstream="sample", card_id="card", actor="worker",
                                     evidence={"why": value}, idempotency_key=key)[1]

        self.assertEqual(submit(ONE, "first"), "written")
        self.assertEqual(submit(ONE, "first"), "replayed")
        with self.assertRaises(IdempotencyConflictError):
            submit(TWO, "first")
        self.assertEqual(submit(TWO, "next"), "written")
        a, b = ledger.read("sample")
        self.assertEqual(a.data["evidence"], b.data["evidence"])
        original = guarded_resume.terms_digest([a], a.id)
        self.assertTrue(original)
        self.assertNotEqual(original, guarded_resume.terms_digest([replace(b, id=a.id)], a.id))
        self.lose_key()
        self.assertNotEqual(original, guarded_resume.terms_digest([a], a.id))
        with self.assertRaises(IdempotencyConflictError):
            submit(ONE, "first")

    def test_same_drafts_need_proof_of_the_same_request(self):
        draft = dict(card_id="card", documents={"spec.md": "spec", "acceptance.md": "accept"}, version="version",
                     units=[], criteria=[], non_goals=[])

        def request(text):
            data = dict(card_id="card", request=text, repo="repo", repository="org/repo", board="board", mode="standard", title="plan")
            return ledger.append("sample", lambda events: [accept_request("sample", events, data)])[0]

        first = request(ONE)
        [plan] = ledger.append("sample", lambda _: [ledger.New("plan.submitted", "worker", draft, cause=first.id)])
        for text, stale in ((ONE, False), (TWO, True)):
            latest = request(text)
            self.assertEqual(first.data["request"], latest.data["request"])
            self.assertEqual(plans._comes_back([first, plan, latest], latest, draft), stale)
        legacy = replace(first, data={"request": "<path>"})
        self.assertTrue(plans._comes_back([legacy, plan], replace(latest, data=legacy.data), draft))
        self.lose_key()
        self.assertTrue(plans._comes_back([first, plan], request(ONE), draft))

    def test_worker_handoff_cannot_replay_another_original(self):
        data = dict(card_id="card", request="why", repo="r", repository="org/r", board="b", mode="investigate", title="why")
        ledger.append("sample", lambda _: [ledger.New("request.accepted", "orchestrator", data)])
        facts = dict(kind="report", card_id="card", root_cause=for_record(ONE))
        mark = private_digest(["card", ONE])
        ledger.append("sample", lambda history: observations.handoff(history, facts, original_mark=mark))
        events = ledger.read("sample")
        self.assertEqual(observations.handoff(events, facts, original_mark=mark), [])
        for other in (None, private_digest(["card", TWO])):
            with self.assertRaises(ValueError):
                observations.handoff(events, facts, original_mark=other)

    def test_build_replay_checks_the_original_before_storage(self):
        ledger.append("sample", lambda _: [
            ledger.New("attempt.started", "system", dict(unit=None, number=1, charge=0)),
            ledger.New("action.requested", "system", dict(kind="build_card"), cause=ledger.PREVIOUS),
            ledger.New("action.settled", "system", dict(outcome="done", result={"build_card_id": "card"}), cause=ledger.PREVIOUS)])
        data = dict(head="a" * 40, branch="feature", summary=ONE)
        mark = private_digest(["card", data])
        facts = for_record(data)
        ledger.append("sample", lambda history: builds.report(history, "card", facts, closed=False, original_mark=mark))
        history = ledger.read("sample")
        self.assertEqual(builds.report(history, "card", facts, closed=True, original_mark=mark), [])
        for other in (None, private_digest(["card", dict(data, summary=TWO)])):
            with self.assertRaises(ValueError):
                builds.report(history, "card", facts, closed=True, original_mark=other)

    def test_review_needs_the_mark_from_before_the_worker_projection(self):
        opened, = ledger.append("sample", lambda _: [ledger.New("round.opened", "system", dict(unit=None, head="a", base="b", lanes=[]))])
        check = review.Check("card", "code", None, None, None, None, False)
        round_ = review.Round(opened, (check,), True, True, None, {}, ())
        facts = dict(verdict="pass", findings=[], coverage=for_record(ONE))
        mark = private_digest(["card", "code", ONE])
        report, = ledger.append("sample", lambda _: review.handoff(round_, check, facts, closed=False, original_mark=mark))
        ended = replace(check, report=report)
        self.assertEqual(review.handoff(round_, ended, facts, closed=True, original_mark=mark), [])
        for other in (None, private_digest(["card", "code", TWO])):
            with self.assertRaises(ValueError):
                review.handoff(round_, ended, facts, closed=True, original_mark=other)

    def test_new_request_and_sealed_documents_hide_secrets_and_bind_originals(self):
        root = run_data_dir("sample")
        root.mkdir(parents=True, exist_ok=True)
        path = root / "spec.md"
        args = dict(title=ONE, mode="quick", workstream="sample")
        self.assertTrue(run_documents.publish_direct_spec(path, ONE, **args))
        self.assertNotIn(b"bluebird", path.read_bytes())
        self.assertFalse(run_documents.publish_direct_spec(path, ONE, **args))
        with self.assertRaises(ValueError):
            run_documents.publish_direct_spec(path, TWO, **args)
        for name in ("spec.md", "definition.json", "acceptance.md"):
            versions = []
            for text in (ONE, TWO):
                raw = json.dumps({"summary": text, "path": "/home/ann/data"}) if name.endswith("json") else text
                digest, sealed = run_documents.store_contract("sample", raw.encode(), name=name)
                content = sealed.read_bytes()
                self.assertNotIn(b"bluebird", content)
                self.assertEqual(hashlib.sha256(content).hexdigest(), digest)
                if name.endswith("json"):
                    self.assertEqual(json.loads(unseal(content))["path"], "/home/ann/data")
                versions.append(digest)
            self.assertNotEqual(*versions)

    def test_plan_identity_is_not_rebuilt_from_the_restored_copy(self):
        from tests._repo_fixtures import definition
        from factonio.orchestrator.plan_submission import submission_data, publish_views
        from factonio.projections.plan_source import recorded_definition
        from factonio.verification.definition import decode_definition
        from factonio.verification.retry_assessment import promise_digest

        root = run_data_dir("sample")
        root.mkdir(parents=True, exist_ok=True)
        saved = []
        for value in (ONE, TWO):
            draft = definition("unit")
            draft["criteria"][0]["outcome"] = "Use " + value
            text = json.dumps(draft)
            original = decode_definition(text.encode())
            data = submission_data("sample", "request", "card", 1, text, original, "ask")
            [event] = ledger.append("sample", lambda _, d=data: [ledger.New("plan.submitted", "worker", d)])
            saved.append(event)
            self.assertEqual(event.data["promise_mark"], promise_digest(original))
            self.assertNotEqual(event.data["promise_mark"], promise_digest(recorded_definition(event)))
            publish_views("sample", data["documents"])
            for path in root.rglob("*"):
                if path.is_file():
                    self.assertNotIn(b"bluebird", path.read_bytes())
        a, b = saved
        self.assertNotEqual(a.data["promise_mark"], b.data["promise_mark"])
        self.assertNotEqual(a.data["criteria"][0]["outcome_mark"], b.data["criteria"][0]["outcome_mark"])
        self.assertFalse(plans.same_promise(a, b, "unit"))

    def test_command_secret_changes_invalidate_approval_without_recording_the_secret(self):
        from tests.test_harness_approval import _harness_repo, _write, approve_harness
        from factonio.harness import get_harness_approval_status

        repo = _harness_repo(self.home, self.home / "m")
        manifest = json.loads((repo / ".factonio" / "harness.json").read_text())
        for value in (ONE, TWO):
            manifest["phases"]["doctor"] = [f"run /home/ann/file {value}"]
            _write(repo, ".factonio/harness.json", json.dumps(manifest))
            self.assertFalse(get_harness_approval_status(str(repo))["approved"])
            answer = approve_harness(str(repo))
            self.assertTrue(answer["approved"])
            self.assertIn("/home/ann/file", str(answer))
            self.assertNotIn("bluebird", str(answer))
            status = get_harness_approval_status(str(repo))
            self.assertTrue(status["approved"])
            self.assertNotIn("bluebird", str(status))
            self.assertNotIn(b"bluebird", ledger.back_up().read_bytes())

    def test_a_command_grant_does_not_identify_a_secret_by_plain_hash(self):
        a, b = ({"commands": [["run", value, "/home/ann/test"]]} for value in (ONE, TWO))
        self.assertEqual(approval.display_commands(a), approval.display_commands(b))
        self.assertNotIn("bluebird", str(approval.display_commands(a)))
        self.assertIn("/home/ann/test", str(approval.display_commands(a)))
        mark = approval.commands_digest(a)
        self.assertEqual(mark, private_digest({"schema_version": approval.APPROVAL_SCHEMA_VERSION, **a}))
        self.assertNotEqual(mark, approval.commands_digest(b))
        self.lose_key()
        self.assertNotEqual(mark, approval.commands_digest(a))
