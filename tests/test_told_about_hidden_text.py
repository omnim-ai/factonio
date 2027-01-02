"""The writer hears about cuts on the call that hands the text over."""

import json
import os
from unittest import mock

from factonio import ledger, trail
from factonio.config.config import run_data_dir
from factonio.foundation.vocabulary import WITHHELD_BARRIER
from factonio.orchestrator import actions
from factonio.repos import push_messages
from factonio.repos.publish_remote import push_commit
from factonio.summaries import outside
from factonio.verification.retry_assessment import parse_promise_digest
from tests import _promise_world as pw
from tests.test_limit_choice import LimitCase
from tests.test_owner_questions import OPTIONS
from tests._env import isolated_hermes_home

SECRET = "DB_PASSWORD=Kx9fWq7mZtPv2"


class TestTold(LimitCase):
    def told(self, result, field):
        self.assertTrue(result["ok"], result)
        self.assertIn(f"Factonio hid private text in {field}.", result.get("message", ""))
        self.assertNotIn("Kx9fWq7mZtPv2", str(result))

    def test_writers_see_the_field_not_the_value(self):
        with pw.world() as w:
            j = w.start("Check " + SECRET, mode="feature")
            self.told(j.started, "the request")
            self.assertNotIn(SECRET, j.ready("define").body)
            self.told(w.tool("factonio_ask_owner", workstream=j.id, question="Use " + SECRET,
                             why="A choice.", options=OPTIONS, recommended="allow"), "the question")
            self.told(j.define(goal="Use " + SECRET), "outcome 1")
            self.told(j.spawn_build(body="Check " + SECRET, unit="value"), "the Build brief")
            self.assertNotIn("Kx9fWq7mZtPv2", j.reads("build"))
            self.assertNotIn("Kx9fWq7mZtPv2", str(ledger.read(j.id)))

    def test_owner_gets_a_notice_in_the_button_response_and_on_replay(self):
        with pw.world() as w:
            self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
            j = w.start(mode="feature")
            self.assertTrue(j.define()["ok"])
            action = w.offers(j.id, "plan")["send back"].action
            for expected in (201, 200):
                status, result = w.press(action, note="Check " + SECRET)
                self.assertEqual(status, expected)
                self.told(result, "your note")
            w.tick()
            self.assertNotIn(SECRET, j.ready("define").body)

    def test_owner_gets_a_notice_from_the_change_command(self):
        with pw.world() as w:
            j = w.start(mode="feature")
            self.assertTrue(j.define()["ok"])
            result = w.owner_types("plan", "change", w.name, j.id, "--note", "Check " + SECRET)
            self.assertEqual(result["exit"], 0)
            self.told(result, "your note")

    def amendment(self):
        define = pw.Work.define
        with mock.patch.object(pw.Work, "define", lambda j: define(j, goal="Use " + SECRET)):
            w, j = self.at_limit("feature")
        path = j.folder() / "definition.json"
        original = path.read_bytes()
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"])[0], 201)
        card = j.ready("define")
        w.claim(card.id)
        return w, j, card, path, original

    def test_approach_only_preserves_the_original_and_stamps_its_promise(self):
        _, j, card, path, original = self.amendment()
        self.assertEqual(path.read_bytes(), original)
        mark = next(e.data["promise_mark"] for e in ledger.read(j.id) if e.type == "plan.submitted")
        self.assertEqual(parse_promise_digest(card.body), mark)
        amended = original.replace(b"Edit the constant.", b"Compute the value.") + b"\n"
        path.write_bytes(amended)
        self.told(j.hand_off(card.id), "outcome 1")
        self.assertEqual(path.read_bytes(), amended)

    def test_only_the_changed_outcome_has_to_be_visible(self):
        w, j, card, path, original = self.amendment()
        for value, said in (("Use DB_PASSWORD=Yt87kML6wX04", "Remove private details"), ("Now public.", "kanban_block")):
            data = json.loads(original)
            data["criteria"][0].update(id="value-new", outcome=value)
            path.write_text(json.dumps(data))
            self.assertIn(said, j.hand_off(card.id)["error"])  # without the secret the owner can be asked, as the advice says
        path.write_bytes(original.replace(b"No other constant changes.", b"No other module changes."))
        self.assertIn("kanban_block", j.hand_off(card.id)["error"])
        self.assertTrue(w.work(card.id, "factonio_request_intervention", kind="blocker", headline="Change the goal?",
                               why="Scope changed.")["ok"])
        self.assertTrue(w.work(card.id, "kanban_block", reason="Change the goal?", kind="needs_input")["ok"])
        self.assertEqual(set(w.offers(j.id, "promise")), {"approve", "keep"})
        self.assertNotIn(SECRET, str(ledger.read(j.id)))

    def test_commit_location_before_review_and_again_at_push(self):
        for line in ("write the log to /var/log/app.log", "write the log to " + SECRET):
            with self.subTest(line=line), pw.world(hosted=True) as w:
                j = w.start()
                def with_message(tree, files, msg, text=line, commit=pw._commit):
                    return commit(tree, files, "fix: log\n\n" + text)

                with mock.patch.object(pw, "_commit", with_message):
                    result = j.build()
                problem, refused = push_commit(w.repo, "origin", "origin", j.head, j.branch)
                self.assertTrue(refused)
                for message in (result.get("error", ""), problem):
                    self.assertIn(j.head[:12], message)
                    column = line.index("Kx9f") + 1 if SECRET in line else line.index("/var") + 1
                    self.assertIn(f"line 3, character {column}", message)
                    self.assertNotIn("Kx9fWq7mZtPv2", message)
                    if SECRET in line:
                        self.assertNotIn("write the log to", message)
                    else:
                        self.assertIn("write the log to", message)
                self.assertFalse(any(e.type == "attempt.reported" for e in ledger.read(j.id)))
                from pathlib import Path
                tree = Path(w.card(j.last("build").id).workspace_path)
                pw._git(tree, "commit", "--amend", "-qm", "fix: log")
                metadata = {"head_sha": pw._git(tree, "rev-parse", "HEAD"), "branch": j.branch}
                self.assertTrue(w.work(j.last("build").id, metadata=metadata)["ok"])

    def test_a_promise_can_change_once_the_phone_number_is_out_of_it(self):
        define = pw.Work.define
        with mock.patch.object(pw.Work, "define", lambda j: define(j, goal="app.VALUE is 2. Call +351912345678.")):
            w, j = self.at_limit("feature")
        self.assertEqual(self.pressed(w, w.offers(j.id, "limit")["another approach"])[0], 201)
        card = j.ready("define").id
        w.claim(card)
        j.edit_plan("app.VALUE is 2. Call +351912345678.", "app.VALUE is 3. Call +351912345678.")
        self.assertIn("Remove private details", j.hand_off(card)["error"])
        j.edit_plan("app.VALUE is 3. Call +351912345678.", "app.VALUE is 3. Call the help line.")
        w.work(card, "factonio_request_intervention", kind="blocker", headline="May it change?", why="It is computed.")
        self.assertTrue((done := w.work(card, "kanban_block", reason="May it change?", kind="needs_input")).get("ok"), done)
        approve = w.offers(j.id, "promise")["approve"]
        self.assertIn("app.VALUE is 3. Call the help line.", json.dumps(approve.action) + w.screens(j.id))
        self.assertEqual(self.pressed(w, approve)[0], 201)
        self.assertTrue((done := j.hand_off(card)).get("ok"), done)

    def test_titles_that_hide_different_words_stay_different_work(self):
        with pw.world() as w:
            titles = ("Rotate /var/log/app.log", "Rotate /var/log/db.log", "Use " + SECRET, "Use DB_PASSWORD=Yt87kML6wX04", "Rotate the logs")
            names = [w.start(title=t).id for t in titles]
            self.assertEqual(len(set(names)), len(titles), names)
            self.assertEqual(names[-1], "local-app-rotate-the-logs")

    def test_one_odd_folder_does_not_hide_the_text_of_other_work(self):
        with pw.world() as w, w.messages() as said:
            one = w.start(title="one")
            hidden = one.folder() / "holdout"
            hidden.mkdir(exist_ok=True)
            (hidden / "shared-case.md").symlink_to("/etc/hostname")
            (one.folder().parent / "elsewhere").symlink_to(w.home)
            two = w.start(title="Update the docs")
            self.assertEqual(two.id, "local-app-update-the-docs")
            card = two.ready("build").id
            self.assertIn("Update the docs", w.card(card).title)
            w.question(card)
            self.assertEqual(w.press(w.offers(two.id, "question")["b"].action)[0], 201)
            w.tick()
            self.assertIn("Option b", json.dumps(said))
            self.assertTrue((done := two.build()).get("ok"), done)
            for page in ("/v2/workstreams", f"/v2/workstreams/{one.id}", f"/v2/workstreams/{two.id}", "/v2/inbox"):
                self.assertEqual(w.api("GET", page)[0], 200, page)
            self.assertEqual(outside.outgoing("see shared-case.md"), WITHHELD_BARRIER)

    def test_an_answer_waits_until_it_can_be_written_in_full(self):
        with pw.world() as w, w.messages():
            j = w.start()
            card = j.ready("build").id
            w.question(card)
            with mock.patch.object(actions, "after_commit"):
                self.assertEqual(w.press(w.offers(j.id, "question")["b"].action, note="Use the second.")[0], 201)
            hidden = j.folder() / "holdout"
            hidden.mkdir(exist_ok=True)
            (hidden / "case.md").symlink_to("/etc/hostname")
            w.tick()
            self.assertEqual((w.card(card).status, "Recorded as decision" in w.said(card)), ("blocked", False))
            (hidden / "case.md").unlink()
            actions._next_check.clear()
            w.tick()
            self.assertEqual(w.card(card).status, "ready")
            self.assertIn("Use the second.", w.said(card))

    def test_any_address_that_git_knows_can_be_published_to(self):
        with pw.world() as w:
            for address in ("git@github.com:acme/app.git", "ssh://git@github.com/acme/app.git", "ssh://git@github.com:22/acme/app.git",
                            "https://alex@github.com/acme/app.git", "git@host:/srv/git/app.git", "git@host:~/app.git", "https://git.local/opt/team/app.git"):
                with self.subTest(address=address):
                    self.assertEqual(push_messages.remote_address(w.repo, address, push=True), address)

    def test_a_shallow_clone_publishes_what_it_has_and_every_message_is_checked(self):
        commit = pw._commit
        for message, published in (("feat: value", True), ("log to /var/log/app.log", False)):
            with self.subTest(message=message), pw.world(hosted=True) as w:
                (w.repo / ".git/shallow").write_text(w.git("rev-parse", "HEAD") + "\n")
                self.assertEqual(w.git("rev-parse", "--is-shallow-repository"), "true")
                j = w.start()
                with mock.patch.object(pw, "_commit", lambda tree, files, _, message=message: commit(tree, files, message)):
                    self.assertTrue((done := j.build()).get("ok"), done)
                j.review()
                result = j.publish()
                self.assertEqual(bool(result.get("published")), published, result)
                self.assertEqual("private text in its message" in str(result), not published, result)

    def test_only_the_workers_own_commits_stop_a_handoff(self):
        def behind(w, tree):  # somebody else's commit is published, and the local main has not followed
            other = w.home / "other"
            pw._git(w.repo, "clone", "-q", str(w.forge.origin), str(other))
            pw._commit(other, {"b.py": "1\n"}, "fix: write to /var/log/app.log")
            pw._git(other, "push", "-q", "origin", "main")
            pw._git(tree, "fetch", "-q", "origin")
            pw._git(tree, "reset", "-q", "--hard", "origin/main")

        def no_main(w, _):
            pw._git(w.repo, "checkout", "-q", "--detach")
            pw._git(w.repo, "branch", "-q", "-D", "main")

        def shallow(w, _):
            (w.repo / ".git/shallow").write_text(w.git("rev-parse", "HEAD") + "\n")

        commit = pw._commit
        for before, message, stopped in ((behind, "feat: two", False), (behind, "log to /var/log/app.log", True),
                                         (no_main, "feat: two", False), (no_main, "log to /var/log/app.log", True), (shallow, "log to /var/log/app.log", False)):
            with self.subTest(before=before.__name__, message=message), pw.world(hosted=True) as w:
                j = w.start()

                def prepared(tree, files, _, w=w, before=before, message=message):
                    with mock.patch.object(pw, "_commit", commit):
                        before(w, tree)
                    return commit(tree, files, message)

                with mock.patch.object(pw, "_commit", prepared):
                    result = j.build()
                self.assertEqual("private text in its message" in result.get("error", ""), stopped, result)
                self.assertEqual(any(e.type == "attempt.reported" for e in ledger.read(j.id)), not stopped)
        for gone in (None, "/nowhere/at/all"):
            self.assertIsNone(push_messages.build_problem(gone, "a" * 40, "main"))

    def test_a_commit_message_is_located_without_quoting_it(self):
        secret = "Kx9fWq7mZtPv2"
        with mock.patch.object(outside, "current_names", lambda: {"refund-twice.md"}), \
                mock.patch.object(outside, "installation_roots", lambda: {"/workspace/app"}):
            for message, where in (("fix: one\n\nIt makes refund-twice.md pass.", "line 3, word 3"), ("refund-twice.md", "line 1, word 1"),
                                   ("fix: a hold\nout/one.md case", "across multiple lines"),
                                   (f"fix: read\n\nThe setting DB_PASSWORD={secret} is gone.", "line 3, character 25"),
                                   ("fix: log\n\nIt goes to /home/ann/app.log now.", "line 3, character 12 after ‘It goes to’")):
                with self.subTest(message=message):
                    shown = push_messages.outgoing(message)
                    self.assertNotEqual(shown, message)
                    self.assertEqual(push_messages._location(message, shown), where)

    def test_trail_projects_each_rows_own_scenarios_in_all_formats(self):
        with isolated_hermes_home(stores=True):
            from tests.test_trail import TestTrailCliAndApi
            run = TestTrailCliAndApi()._cli()
            name = "refund-twice.md"
            for stream in ("demo", "other"):
                trail.log_decision("spawn_verify", workstream=stream, phase="verify", why=name, result=name)
            directory = run_data_dir("demo") / "holdout"
            directory.mkdir(parents=True, exist_ok=True)
            (directory / name).write_text("Example.")
            for args in ([], ["--markdown"], ["--json"]):
                self.assertIn(name, run("trail", "--workstream", "demo", *args)[1])
                with mock.patch.dict(os.environ, HERMES_KANBAN_TASK="t_123"):
                    code, text = run("trail", "--workstream", "demo", *args)
                    self.assertEqual(code, 0)
                    self.assertNotIn(name, text)
                    self.assertIn(name, run("trail", *args)[1])
