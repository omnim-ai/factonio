"""Hermes's filter can hide other words after an update. What the owner answered, and what waits for an answer, stays valid."""

import contextlib
import json
import re
from unittest import mock

from factonio import ledger
from factonio.ledger import owed
from factonio.orchestrator import actions
from hermes_cli.plugins_context import PluginContext
from tests import _promise_world as pw
from tests.test_journey_contracts import hook, journey, report
from tests.test_limit_choice import LimitCase
from tests.test_told_about_hidden_text import SECRET

REAL = PluginContext.redact_text
CHATS = ("agent:main:telegram:dm:123456789", "agent:main:slack:group:T0123ABC:C0123ABCD:1700000000.000100")


@contextlib.contextmanager
def hides_also(*words):
    def later(self, text, *, force=False):
        return re.sub(rf"\b(?:{'|'.join(words)})\b", "«redacted:later»", REAL(self, text, force=force))
    with mock.patch.object(PluginContext, "redact_text", later):
        yield


def statuses(job, role):
    return [c.status for c in job.cards(role)]


class TestALaterFilter(LimitCase):
    """Each question is asked today. Then the filter changes before the owner answers, or after that and before it is carried out."""

    def both(self, about, choice, word, check, note=""):
        """``check(world, job)`` once the question is answered and carried out, for either moment."""
        for when in ("before the answer", "before it is carried out"):
            with self.subTest(about=about, choice=choice, when=when), self.asked() as (w, j):
                offer = w.offers(j.id, about)[choice]
                inputs = {"note": note} if note else {}
                if when == "before the answer":
                    with hides_also(word):
                        self.assertEqual(w.press(offer.action, **inputs)[0], 201)
                        w.tick()
                        check(w, j)
                else:
                    with mock.patch.object(actions, "after_commit"):
                        self.assertEqual(w.press(offer.action, **inputs)[0], 201)
                    with hides_also(word):
                        w.tick()
                        w.tick()
                        check(w, j)

    @contextlib.contextmanager
    def world(self, make, **settings):
        with pw.world(**settings) as w, w.messages():
            yield w, make(w)

    def test_a_plan_goes_back(self):
        def make(w):
            self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
            j = w.start(mode="feature")
            self.assertTrue(j.define(goal="Return a constant.")["ok"])
            return j
        self.asked = lambda: self.world(make)
        self.both("plan", "send back", "constant", lambda _, j: self.assertEqual(statuses(j, "define"), ["done", "ready"]), "Use a constant.")

    def test_a_design_goes_back(self):
        def make(w):
            self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)
            j = w.start(mode="feature")
            self.assertTrue(j.define(has_ui=True)["ok"])
            self.assertEqual(w.press(w.offers(j.id, "plan")["approve"].action)[0], 201)
            j.design()
            return j
        self.asked = lambda: self.world(make)
        self.both("design", "send back", "desktop", lambda _, j: self.assertEqual(statuses(j, "design"), ["done", "ready"]), "Once more.")

    def test_a_worker_gets_the_answer_once(self):
        def make(w):
            j = w.start()
            w.question(j.ready("build").id, "Which constant?")
            w.tick()
            return j
        def once(w, j):
            card = j.last("build")
            self.assertEqual((card.status, w.said(card.id).count("Recorded as decision")), ("ready", 1))
        self.asked = lambda: self.world(make)
        self.both("question", "b", "constant", once, "The second constant.")

    def test_an_answer_on_the_card_is_recognized_after_a_crash(self):
        with pw.world() as w, w.messages():
            j = w.start()
            card = j.ready("build").id
            w.question(card, "Which constant?")
            w.tick()
            with mock.patch.object(ledger, "append", wraps=ledger.append) as append:
                def settle_dies(stream, write):
                    events = ledger.read(stream)
                    if any(n.type == "action.settled" for n in write(events) if isinstance(n, ledger.New)):
                        raise OSError("stopped before it was settled")
                    return mock.DEFAULT
                append.side_effect = settle_dies
                self.assertEqual(w.press(w.offers(j.id, "question")["b"].action, note="The second constant.")[0], 201)
            self.assertEqual(w.card(card).status, "ready")
            with hides_also("constant"):
                w.tick()
                w.tick()
            settled = [e.data["outcome"] for e in ledger.read(j.id) if e.type == "action.settled"]
            self.assertIn("done", settled)
            self.assertNotIn("refused", settled)
            self.assertEqual(w.said(card).count("Recorded as decision"), 1)

    def test_the_repair_limit(self):
        self.asked = lambda: self.world(lambda w: self.at_limit("feature", w=w)[1], max_retries="1")
        for choice, role in (("another approach", "define"), ("one more Build", "build")):
            self.both("limit", choice, "wrong|computed|2", lambda _, j, role=role: self.assertEqual(statuses(j, role)[-1], "ready"), "It is computed.")

    def test_a_changed_promise(self):
        def make(w):
            j = self.at_limit("feature", w=w)[1]
            self.assertEqual(w.press(w.offers(j.id, "limit")["another approach"].action)[0], 201)
            w.tick()
            j.amend("app.VALUE is 3.")
            return j
        self.asked = lambda: self.world(make, max_retries="1")
        # Without the numbers both promises read the same, so nobody could be asked about this change today.
        self.both("promise", "approve", "2|3", lambda _, j: self.assertTrue((done := j.hand_off(j.last("define").id)).get("ok"), done))

    def test_another_promise_still_needs_its_own_approval(self):
        with pw.world(max_retries="1") as w, w.messages():
            j = self.at_limit("feature", w=w)[1]
            w.press(w.offers(j.id, "limit")["another approach"].action)
            w.tick()
            card = j.amend("app.VALUE is 3.")
            self.assertEqual(w.press(w.offers(j.id, "promise")["approve"].action)[0], 201)
            j.edit_plan("app.VALUE is 3.", "app.VALUE is 4.")
            with hides_also("3", "4"):
                self.assertIn("promise_changed", j.hand_off(card)["error"])

    def test_a_rejection_is_accepted_and_lands(self):
        def make(w):
            j = w.start()
            j.build(3)
            j.review(code="reject")
            w.tick()
            return j
        self.asked = lambda: self.world(make)
        self.both("rejection", "accept", "wrong|Code", lambda _, j: self.assertTrue((done := j.land()).get("merged"), done), "Known.")

    def test_a_publication(self):
        def make(w):
            j = w.start()
            self.assertTrue(j.build()["ok"])
            j.review()
            j.agent("publish")
            return j
        self.asked = lambda: self.world(make, hosted=True)
        def published(_, j):
            done = [e.data["result"] for e in ledger.read(j.id) if e.type == "action.settled" and e.data.get("result")]
            self.assertTrue(any(r.get("change_id") for r in done), done)
        self.both("question", "publish", "Publish|passed", published)

    def test_a_landing(self):
        def make(w):
            j = w.start()
            self.assertTrue(j.build(opens_pr=True)["ok"])
            j.review()
            j.agent("land")
            return j
        self.asked = lambda: self.world(make, hosted=True, merge_policy="ask")

        def landed(_, j):
            done = [e.data["result"] for e in ledger.read(j.id) if e.type == "action.settled" and e.data.get("result")]
            self.assertTrue(any(r.get("merged") for r in done), done)
        self.both("question", "land", "ci|Land|Merge|reviews", landed)


class TestTheDraft(LimitCase):
    """The saved plan hides a secret, so only the worker's own file can start a revision."""

    def planned(self, w):
        j = w.start(mode="feature")
        self.assertTrue(j.define(goal="Use " + SECRET)["ok"])
        return j, j.folder() / "definition.json"

    def test_a_line_break_from_an_editor_stops_nothing(self):
        with pw.world() as w, w.messages():
            j, draft = self.planned(w)
            draft.write_text(draft.read_text() + "\n")
            self.assertEqual(w.owner_types("plan", "change", w.name, j.id, "--note", "Again.")["exit"], 0)
            w.tick()
            self.assertEqual(statuses(j, "define"), ["done", "ready"])
            self.assertIn(SECRET, draft.read_text())

    def test_a_draft_that_changed_meanwhile_starts_too_and_needs_the_owner(self):
        """Nobody may have the first file any more, for example after its Card was deleted. Waiting for it would never end."""
        with pw.world() as w, w.messages():
            j, draft = self.planned(w)
            draft.write_text(draft.read_text().replace("Use DB", "Never use DB"))
            self.assertEqual(w.press(w.ask("change_plan", j.id), note="Again.")[0], 201)
            w.tick()
            self.assertEqual(statuses(j, "define"), ["done", "ready"])
            self.assertIn("Never use " + SECRET, draft.read_text())

    def test_at_the_repair_limit_too(self):
        with pw.world(max_retries="1") as w, w.messages():
            define = pw.Work.define
            with mock.patch.object(pw.Work, "define", lambda j: define(j, goal="Use " + SECRET)):
                j = self.at_limit("feature", w=w)[1]
            draft = j.folder() / "definition.json"
            original = draft.read_text()
            draft.write_text(original.replace("Use DB", "Never use DB"))
            self.assertEqual(w.press(w.offers(j.id, "limit")["another approach"].action)[0], 201)
            w.tick()
            self.assertEqual(statuses(j, "define"), ["done", "ready"])
            card = j.ready("define").id
            w.claim(card)
            self.assertIn("promise_changed", w.work(card)["error"])  # no promise changes without the owner
            draft.write_text(original)
            self.assertNotIn("promise_changed", str(j.hand_off(card)))

    def test_a_missing_draft_waits_and_the_inbox_says_why(self):
        with pw.world() as w, w.messages():
            j, draft = self.planned(w)
            original = draft.read_text()
            draft.unlink()
            status, said = w.press(w.ask("change_plan", j.id), note="Again.")
            self.assertEqual((status, said["delivery"]), (201, "pending"))
            self.assertIn("definition.json is missing", said["message"])
            with mock.patch.object(owed, "DELAY_SECONDS", 0):
                self.assertIn("definition.json is missing", str(owed.delayed()))
            draft.write_text(original)
            w.tick()
            self.assertEqual(statuses(j, "define"), ["done", "ready"])


class TestTheChatHearsOfAStoppedCheck(LimitCase):
    def test_commands(self):
        files = {"app.py": "VALUE = 2\n", ".factonio/harness.json": json.dumps({"schema_version": 2, "phases": {"doctor": ["true"]}})}
        for chat in CHATS:
            with self.subTest(chat=chat), pw.world() as w, w.messages() as said, mock.patch.object(pw, "SESSION", chat):
                j = w.start()
                j.build(files=files)
                self.assertFalse(j.verify()["ok"])
                w.tick()
                [approve] = [a for a in w.asks() if a["pins"].get("option") == "approve_commands"]
                self.assertEqual(w.press(approve)[0], 201)
                w.tick()
                self.assertEqual([m["session_key"] for m in said if "recorded answer" in m["content"]], [chat])

    def test_a_weaker_journey(self):
        path, approve = ".factonio/harness.json", ("harness", "approve")
        contract = json.dumps({"schema_version": 4, "hooks": [hook(command="true", report=report(journey()))]})
        for chat in CHATS:
            with self.subTest(chat=chat), pw.world() as w, w.messages() as said, mock.patch.object(pw, "SESSION", chat):
                pw._commit(w.repo, {path: contract}, "contract")
                self.assertEqual(w.owner_types(*approve, w.name)["exit"], 0)
                j = w.start()
                j.build(files={"app.py": "VALUE = 2\n", path: contract.replace('"target": 2000', '"target": 2500')})
                self.assertFalse(j.verify()["ok"])
                w.tick()
                [accept] = [a for a in w.asks() if a["pins"].get("option") == "accept_loosening"]
                self.assertEqual(w.press(accept, note="Relax the target.")[0], 201)
                w.tick()
                self.assertEqual([m["session_key"] for m in said if "recorded answer" in m["content"]], [chat])
