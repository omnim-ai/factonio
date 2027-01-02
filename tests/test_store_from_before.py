"""Resume the store made by a416b686f. No re-encoding through the current writer or filter."""

import base64
import json
import os
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from tests._env import PLUGIN_ROOT
from tests._promise_world import Work, world
from tests._repo_fixtures import _commit
from factonio import ledger
from factonio.harness import require_harness_approved
from factonio.harness.journey_acceptance import accept_journey_loosening, accepted_digests, journey_finding_text
from factonio.orchestrator import actions, repair_questions
from factonio.repos.journey_acceptance import journey_acceptances

STORE = Path(__file__).parent / "fixtures/before/store.jsonl"
SHOWN = STORE.with_name("shown.jsonl")  # the old filter showed a phone number and a `?code=` address, Hermes hides both
DATE = "2026-12-01T10:00:00Z"


def restore(home, store=STORE):
    text = store.read_text().replace("@HOME@", str(home)).replace("@PLUGIN@", str(PLUGIN_ROOT)).replace("@PYTHON@", sys.executable)
    inputs, key, *rows = map(json.loads, text.splitlines())
    ledger.append("factory", lambda events: [])
    data = ledger.ledger_path().parent
    fake = data / "digest-key/key"
    fake.parent.mkdir(mode=0o700, exist_ok=True)
    fake.write_bytes(bytes.fromhex(key[1]))
    fake.chmod(0o600)
    with closing(sqlite3.connect(ledger.ledger_path())) as events, closing(sqlite3.connect(home / "kanban.db")) as board, events, board:
        for table, *fields in rows:
            if table == "event":
                fields[-1] = json.dumps(fields[-1], sort_keys=True)
                events.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)", fields)
            elif table == "file":
                path = data / fields[0]
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                path.write_text(fields[1])
                path.chmod(0o600)
            else:
                row = fields[0]
                board.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})", list(row.values()))
    return inputs[1]


class Stored(unittest.TestCase):
    store = STORE

    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, GIT_AUTHOR_DATE=DATE, GIT_COMMITTER_DATE=DATE))
        self.w = self.enterContext(world())
        self.enterContext(self.w.messages())
        # Same board path identity as the old process. No substitution inside the recorded evidence.
        board, encode = str(self.w.home / "kanban.db"), os.fsencode
        self.enterContext(mock.patch.object(os, "fsencode", lambda p: b"/fixture/kanban.db" if str(p) == board else encode(p)))
        self.old = restore(self.w.home, self.store)
        self.assertEqual(self.w.tip(), self.old["base"])

    def job(self, name):
        return Work(self.w, self.old[name], {})


class Before(Stored):
    def test_approved_design(self):
        result = self.job("approved design").spawn_build(unit="value")
        self.assertTrue(result["ok"], result)

    def test_open_design(self):
        job = self.job("open design")
        offers = self.w.offers(job.id, "design")
        self.assertIn("approve", offers)
        self.assertEqual(self.w.press(offers["approve"].action)[0], 201)
        self.assertTrue(job.spawn_build(unit="value")["ok"])

    def test_changed_picture(self):
        for name in ("approved design", "open design"):
            job = self.job(name)
            [picture] = job.folder().rglob("password-reset.png")
            picture.write_text("picturE")
            self.assertFalse(job.spawn_build(unit="value")["ok"])
            if name == "open design":
                self.assertEqual(self.w.press(self.w.offers(job.id, "design")["approve"].action)[0], 409)

    def test_commands(self):
        path = self.w.repo / ".factonio/harness.json"
        path.parent.mkdir(exist_ok=True)
        for command in ("PGPASSWORD=postgres true", "OPENAI_API_KEY=test true"):
            for suffix in ("", " extra"):
                with self.subTest(command=command, suffix=suffix):
                    path.write_text(json.dumps(dict(schema_version=2, phases=dict(doctor=[command + suffix]))))
                    result = require_harness_approved(self.w.repo, doctor_commands=[command + suffix])
                    self.assertEqual(result["approved"], not suffix, result)
                    code, view = self.w.api("GET", "/v2/repos/local-app/harness")
                    self.assertEqual((code, view["approved"]), (200, not suffix))

    def test_later_filter_calls_a_keyed_command_public(self):
        from factonio.harness.approval import compute_harness_command_digest

        path = self.w.repo / ".factonio/harness.json"
        path.parent.mkdir(exist_ok=True)
        command = "PGPASSWORD=postgres true new"
        manifest = dict(schema_version=2, phases=dict(doctor=[command]))
        path.write_text(json.dumps(manifest))
        result = self.w.owner_types("harness", "approve", self.w.name)
        self.assertEqual(result["exit"], 0, result)
        import hashlib
        from factonio.config.config.settings import private_digest
        from factonio.foundation import host_bindings
        from factonio.harness.approval import APPROVAL_SCHEMA_VERSION

        keyed, commands = compute_harness_command_digest(manifest)
        payload = {"schema_version": APPROVAL_SCHEMA_VERSION, **commands}
        plain = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(keyed, private_digest(payload))
        self.assertNotEqual(keyed, plain)
        self.assertNotIn(plain, str(result))
        events = str(ledger.read("repo:local-app"))
        self.assertIn(keyed, events)
        self.assertNotIn(plain, events)
        clear, hidden = mock.Mock(), mock.Mock()
        clear.redact_text.side_effect = lambda text, force: text
        hidden.redact_text.return_value = "hidden"
        from factonio.config.config.settings import digest_matches
        from factonio.config.config.specialists import brief_sha256
        from factonio.ledger.questions import bound_terms, questions

        stream, _ = self.old["pending"]
        history = ledger.read(stream)
        review = brief_sha256(command)
        key = ledger.events.event_key(command)
        self.assertTrue(questions(history))
        for host in (clear, hidden, host_bindings.get_plugin_host()):
            with mock.patch.object(host_bindings, "get_plugin_host", return_value=host):
                self.assertEqual(brief_sha256(command), review)
                self.assertEqual(ledger.events.event_key(command), key)
                self.assertEqual(ledger.read(stream), history)
                for question in questions(ledger.read(stream)).values():
                    data = question.asked.data
                    self.assertTrue(digest_matches(data["digest"], bound_terms(data)))
                path.write_text(json.dumps(manifest))
                self.assertEqual(compute_harness_command_digest(manifest)[0], keyed)
                self.assertTrue(require_harness_approved(self.w.repo, doctor_commands=[command])["approved"])
                path.write_text(json.dumps(manifest).replace("new", "now"))
                self.assertFalse(require_harness_approved(self.w.repo, doctor_commands=[command.replace("new", "now")])["approved"])

    def reviewed(self):
        job = self.job("review")
        job.branch = self.old["branch"]
        self.w.git("switch", "-c", job.branch)
        job.head = _commit(self.w.repo, {"app.py": "VALUE = 2\n"}, "feat: value 2")
        self.w.git("switch", "main")
        self.assertEqual(job.head, self.old["head"])
        return job

    def test_required_specialist(self):
        job = self.reviewed()
        result = job.land()
        self.assertTrue(result.get("merged"), result)
        self.assertEqual(self.w.tip(), job.head)

    def test_changed_brief(self):
        job = self.reviewed()
        result = self.w.owner_types("specialists", "set", self.w.name, "sdk", "--name", "SDK", "--role", "required", "--brief",
                                    "Reject any code that logs in with password: admix or sends Authorization: Basic.", "--inherit-model", "--confirm")
        self.assertEqual(result["exit"], 0, result)
        self.assertFalse(job.land().get("merged"))
        self.assertEqual(self.w.tip(), self.old["base"])

    def test_journey(self):
        ev = self.old["acceptance"]
        base, head = ev["base_sha"], ev["head_sha"]
        self.w.git("switch", "-c", "journeys")
        path, manifest = ".factonio/harness.json", self.old["manifest"]
        self.assertEqual(_commit(self.w.repo, {path: manifest}, "contract"), base)
        self.assertEqual(_commit(self.w.repo, {path: manifest.replace('"target": 2000', '"target": 2500')}, "relax"), head)
        accepted = accepted_digests(journey_acceptances(self.w.name, head), base_sha=base, head_sha=head)
        [entry] = ev["loosened_journeys"]
        for finding in (dict(entry, hook="password: admix"), entry):
            gate = dict(loosened=True, checked=True, base_commit=base, loosened_journeys=[finding], findings=[journey_finding_text(finding, base[:12])])
            checked = accept_journey_loosening(gate, accepted, head_sha=head)
            self.assertEqual(checked["loosened"], finding != entry)
        from factonio.harness.journey_acceptance import ACCEPTED_KEY
        from factonio.harness.journey_receipt import acceptance_receipt_errors
        pin = checked[ACCEPTED_KEY]
        self.assertNotEqual(pin["findings_digest"], ev["findings_digest"])
        for mark in (pin["findings_digest"], ev["findings_digest"]):
            receipt = {"head_sha": head, ACCEPTED_KEY: dict(pin, findings_digest=mark), "gate_loosening": checked}
            self.assertEqual(acceptance_receipt_errors(receipt, journey_acceptances(self.w.name, head), base), [])
        answer = self.w.owner_types(*self.old["journey"])["journey_acceptance"]
        self.assertEqual((answer["decision_id"], answer["status"]), (ev["decision_id"], "existing"))

    def test_note(self):
        note = self.old["note"]
        self.assertFalse(self.w.tool("factonio_log_decision", **dict(note, why="Use password: demo1235"))["ok"])
        result = self.w.tool("factonio_log_decision", **note)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["decision"]["id"], self.old["receipt"])

    def test_orchestrator(self):
        ask = self.old["ask"]
        self.assertNotEqual(self.w.tool("factonio_ask_owner", **dict(ask, question="Write to /home/aley/app.log?"))["question_id"], self.old["question"])
        self.assertEqual(self.w.tool("factonio_ask_owner", **ask)["question_id"], self.old["question"])

    def test_first_press(self):
        result = self.w.press(self.old["plan action"])
        self.assertEqual(result[0], 201, result)

    def test_new_plan(self):
        job = self.job("open plan")
        job.replan(3, "Write to /home/aley/app.log.")
        self.assertEqual(self.w.press(self.old["plan action"])[0], 409)

    def test_approved_plan(self):
        job = self.job("approved plan")
        self.assertTrue(job.spawn_build(unit="value")["ok"])

    def test_worker(self):
        stream, card = self.old["pending"]
        answer = self.w.offers(stream, "question")["b"]
        self.assertEqual(self.w.press(answer.action)[0], 201)
        self.w.tick()
        self.assertEqual(self.w.card(card).status, "ready")
        self.assertIn("Option b", self.w.said(card))

    def test_saved(self):
        _, card = self.old["saved"]
        self.assertEqual(self.w.card(card).status, "blocked")
        self.w.tick()
        self.w.tick()
        self.assertEqual((self.w.card(card).status, self.w.said(card).count("Use the second.")), ("ready", 1))


class ShownBefore(Stored):
    """Each answer was given, or is given now, to words that today's filter shows differently."""
    store = SHOWN

    def setUp(self):
        super().setUp()
        bundle = self.w.home / "all.bundle"
        bundle.write_bytes(base64.b64decode(self.old["bundle"]))
        self.w.git("fetch", "-q", "--update-head-ok", str(bundle), "refs/heads/*:refs/heads/*")
        self.assertIn("code=abc123", self.store.read_text())
        actions._next_check.clear()  # an update restarts Hermes. In one process the next try waits longer the older the store is
        # The same folder for the digest of the settings, as above for the board.
        here, there, digest = str(self.w.home), "/".join(self.old["home"]), repair_questions.private_digest
        self.enterContext(mock.patch.object(repair_questions, "private_digest", lambda v: digest(json.loads(json.dumps(v).replace(here, there)))))

    def test_a_saved_answer_reaches_the_worker(self):
        _, card = self.old["worker"]
        self.assertEqual(self.w.card(card).status, "blocked")
        self.w.tick()
        self.w.tick()
        self.assertEqual((self.w.card(card).status, self.w.said(card).count("Recorded as decision")), ("ready", 1))
        self.assertNotIn("abc123", self.w.said(card))

    def test_a_saved_answer_at_the_repair_limit_starts_its_build(self):
        job = self.job("limit")
        self.assertEqual(job.cards("build", "ready"), [])
        self.w.tick()
        self.w.tick()
        self.assertEqual(len(job.cards("build", "ready")), 1)

    def test_a_rejection_is_accepted_with_the_first_press_and_lands(self):
        stream, branch, head, accept = self.old["rejection"]
        self.assertEqual(self.w.press(accept, note="Known.")[0], 201)
        job = Work(self.w, stream, {})
        job.branch, job.head = branch, head
        result = job.land()
        self.assertTrue(result.get("merged"), result)

    def test_a_plan_is_changed_with_the_first_press(self):
        stream, change = self.old["plan"]
        self.assertEqual(self.w.press(change, note="Again.")[0], 201)
        self.w.tick()
        job = Work(self.w, stream, {})
        self.assertEqual([c.status for c in job.cards("define")], ["done", "ready"])
        self.assertIn("code=abc123", (job.folder() / "definition.json").read_text())

    def test_an_approved_promise_still_counts_and_another_does_not(self):
        job, card = self.job("promise"), self.old["amendment"]
        draft = job.folder() / "definition.json"
        approved = draft.read_text()
        draft.write_text(approved.replace("or open", "and open"))
        self.w.claim(card)
        self.assertIn("promise_changed", self.w.work(card)["error"])
        draft.write_text(approved)
        result = job.hand_off(card)
        self.assertTrue(result.get("ok"), result)
