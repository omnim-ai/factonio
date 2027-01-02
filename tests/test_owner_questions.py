"""One question, one answer: the owner's decision path, through what people and agents use. Written by the reviewer.

`S7` and `S9` of `docs/PROMISES.md` for the orchestrator's own questions, and `R13` to `R16` for every answer."""

from __future__ import annotations

import json
import unittest
from typing import Any
from unittest import mock

from tests._promise_world import SESSION, Work, World, actions, world

from factonio import ledger

OPTIONS = [{"id": "allow", "label": "Allow it", "consequence": "The Build may add one more target."},
           {"id": "refuse", "label": "Keep the limit", "consequence": "The Build narrows its change."}]


class QuestionCase(unittest.TestCase):
    maxDiff = 4000

    def setUp(self) -> None:
        self.w: World = self.enterContext(world())
        self.j: Work = self.w.start()

    def ask(self, **kw: Any) -> dict[str, Any]:
        return self.w.tool("factonio_ask_owner", **{
            "workstream": self.j.id, "question": "May the Build add one more mutation target?", "why": "The limit is reached.",
            "options": OPTIONS, "recommended": "allow", **kw})

    def refused(self, answer: dict[str, Any], about: str) -> None:
        """Refused, and the reason names ``about``."""
        self.assertFalse(answer.get("ok"), answer)
        self.assertRegex(str(answer.get("error")), rf"(?i)\b{about}")

    def items(self) -> list[dict[str, Any]]:
        return [i for i in self.w.api("GET", "/v2/inbox")[1]["items"] if i["kind"] == "decision"]

    def option(self, name: str) -> dict[str, Any]:
        return self.w.ask("decide", self.j.id, option=name)

    def made(self) -> list[ledger.Event]:
        return [e for e in ledger.read(self.j.id) if e.type == "decision.made"]


class TestAsking(QuestionCase):
    def test_a_question_shows_everything_the_owner_needs_and_offers_every_option(self) -> None:
        self.assertTrue(self.ask()["ok"])
        [item] = self.items()
        self.assertTrue(item["needs_you"])
        shown = json.dumps(item)
        for text in ("May the Build add one more mutation target?", "The limit is reached.", "Allow it", "Keep the limit",
                     "The Build narrows its change."):
            self.assertIn(text, shown)
        actions = [a for a in item["actions"] if a["kind"] == "decide"]
        self.assertEqual([(a["label"], a["enabled"]) for a in actions], [("Allow it", True), ("Keep the limit", True)])
        self.assertEqual([i["name"] for i in actions[0]["inputs"]], ["note"])
        self.assertFalse(actions[0]["inputs"][0]["required"])

    def test_the_same_question_is_asked_once(self) -> None:
        first, again = self.ask(), self.ask()
        self.assertEqual(first["question_id"], again["question_id"])
        self.assertEqual(len(self.items()), 1)
        self.assertNotEqual(self.ask(question="May it add two?")["question_id"], first["question_id"])

    def test_questions_that_differ_only_in_what_the_record_withholds_are_two(self) -> None:
        """A yes to deleting one folder was a yes to deleting another: both read "May I delete <path>?"."""
        other = [{**OPTIONS[0], "consequence": "Deletes /home/ann/old."}, OPTIONS[1]]
        pairs = (({"question": "May I delete /home/ann/old?"}, {"question": "May I delete /home/ann/photos?"}),
                 ({"why": "password=alpha1234secret is old."}, {"why": "password=beta9876secret is old."}),
                 ({"options": other}, {"options": [{**other[0], "consequence": "Deletes /home/ann/photos."}, OPTIONS[1]]}))
        for first, second in pairs:
            with self.subTest(first=first):
                one, again, two = self.ask(**first), self.ask(**first), self.ask(**second)
                self.assertEqual(one["question_id"], again["question_id"], "the same question is still asked once")
                self.assertNotEqual(one["question_id"], two["question_id"])
                answer = [a for i in self.items() for a in i["actions"] if a.get("kind") == "decide"
                          and two["question_id"] in json.dumps(a) and "refuse" in json.dumps(a)]
                self.assertEqual(self.w.press(answer[0])[0], 201)
                self.assertEqual(self.ask_state(one), "open")
                self.assertEqual(self.ask_state(two), "answered")
        record = json.dumps([e.data for e in ledger.read(self.j.id)])
        for path in ("/home/ann/old", "/home/ann/photos"):
            self.assertIn(path, record)
        for private in ("alpha1234secret", "beta9876secret"):
            self.assertNotIn(private, record)

    def test_owner_can_tell_the_two_paths_apart_before_answering(self):
        paths = ("/home/ann/photos", "/home/ann/old")
        ids = [self.ask(question=f"May I delete {path}?")["question_id"] for path in paths]
        items = self.items()
        self.assertEqual(len(items), 2)
        for identity, path in zip(ids, paths, strict=True):
            [item] = [i for i in items if identity in json.dumps(i)]
            self.assertIn(f"May I delete {path}?", json.dumps(item))

    def test_an_existing_question_survives_key_loss_without_authorizing_the_next_one(self):
        from factonio.config.config.settings import get_root_hermes_home_path
        from factonio.ledger.questions import bound_terms
        from factonio.verification.decision_host import terms_digest

        # Pre-change layout: visible fields, original mark, checksum of the saved terms.
        fields = dict(kind="question", question="Delete <path>?", why="An old draft.", options=OPTIONS,
                      recommended="allow", blocks="", original="a" * 64, session=SESSION, repo=self.w.slug)
        fields["digest"] = terms_digest(bound_terms(fields))
        [old] = ledger.append(self.j.id, lambda _: [ledger.New("decision.asked", "orchestrator", fields)])
        option = self.option("allow")
        first = self.ask(why="password=bluebird1")
        (get_root_hermes_home_path() / "plugin-data" / "factonio" / "digest-key" / "key").unlink()
        self.assertNotEqual(first["question_id"], self.ask(why="password=bluebird1")["question_id"])
        self.assertEqual(self.w.press(option)[0], 201)
        self.assertEqual(self.ask_state({"question_id": old.id}), "answered")
        self.assertEqual(self.made()[0].cause, old.id)
        self.assertEqual(self.ask_state(first), "open")

    def ask_state(self, asked: dict[str, Any]) -> str:
        return str(self.w.tool("factonio_ask_owner", workstream=self.j.id, status=asked["question_id"])["state"])

    def test_a_question_that_could_not_be_answered_is_not_asked(self) -> None:
        for bad in ({"options": []}, {"options": OPTIONS[:1]}, {"options": [OPTIONS[0], OPTIONS[0]]}, {"recommended": "maybe"},
                    {"question": " "}, {"why": ""}, {"workstream": "nobody"}, {"options": [{**OPTIONS[0], "label": ""}, OPTIONS[1]]}):
            with self.subTest(bad=str(bad)[:50]):
                self.refused(self.ask(**bad), next(iter(bad)))
        self.assertEqual(self.items(), [])
        self.assertTrue(self.ask()["ok"], "the same call without the mistake is asked")

    def test_the_orchestrator_can_take_back_a_question_that_no_longer_applies(self) -> None:
        asked = self.ask()
        option = self.option("allow")
        self.assertTrue(self.w.tool("factonio_ask_owner", workstream=self.j.id, withdraw=asked["question_id"],
                                    why="The limit was raised.")["ok"])
        self.assertEqual(self.items(), [])
        self.assertEqual(self.w.press(option)[0], 409)
        self.assertEqual(self.made(), [])


class TestAnswering(QuestionCase):
    def test_hidden_note_replays_only_for_the_identical_original(self):
        self.ask()
        option = self.option("allow")
        statuses = [self.w.press(option, note="password=" + s)[0] for s in ("bluebird1", "bluebird1", "bluebird2")]
        self.assertEqual(statuses, [201, 200, 409])
        self.assertEqual(len(self.made()), 1)
        self.assertNotIn("bluebird", str(self.made()))

    def test_any_option_can_be_chosen_with_a_note_and_the_question_is_gone(self) -> None:
        self.ask()
        code, body = self.w.press(self.option("refuse"), note="Drop the helper instead.")
        self.assertEqual(code, 201, body)
        [made] = self.made()
        self.assertEqual((made.actor, made.data["option"], made.data["note"]), ("owner", "refuse", "Drop the helper instead."))
        self.assertEqual(self.items(), [])
        told = json.dumps(self.w.api("GET", f"/v2/trail?workstream={self.j.id}")[1])
        self.assertIn("Keep the limit", told)

    def test_an_option_can_require_a_note_and_says_so_everywhere(self) -> None:
        """Only Factonio's own questions may demand one; the orchestrator cannot."""
        from factonio.orchestrator import decisions

        self.refused(self.ask(options=[{**OPTIONS[0], "needs_note": True}, OPTIONS[1]]), "options")
        prepare, authorize = decisions._KINDS["question"]

        def demanding(args: dict[str, Any]) -> dict[str, Any]:
            terms = prepare(args)
            return {**terms, "options": [terms["options"][0], {**terms["options"][1], "needs_note": True}]}
        with mock.patch.dict(decisions._KINDS, {"question": (demanding, authorize)}):
            self.assertTrue(self.ask()["ok"])
        refuse = self.option("refuse")
        self.assertEqual([self.option(o)["inputs"][0]["required"] for o in ("allow", "refuse")], [False, True])
        for note in ({}, {"note": "  \n"}):
            self.assertEqual(self.w.press(refuse, **note)[0], 422)
        pins = refuse["pins"]
        said = self.w.owner_types("decide", pins["question"], "--option", "refuse")
        self.assertNotEqual(said["exit"], 0)
        self.assertIn("needs a note", str(said["error"]))
        self.assertEqual(self.made(), [])
        self.assertEqual([self.w.press(refuse, note="Too many already.")[0] for _ in range(2)], [201, 200])
        self.assertEqual([e.data["note"] for e in self.made()], ["Too many already."])

    def test_a_second_press_is_the_same_answer_and_another_answer_is_refused(self) -> None:
        self.ask()
        allow, refuse = self.option("allow"), self.option("refuse")
        first, again = self.w.press(allow), self.w.press(allow)
        self.assertEqual((first[0], again[0], first[1]["decision_id"]), (201, 200, again[1]["decision_id"]))
        self.assertEqual(self.w.press(refuse)[0], 409)
        self.assertEqual([e.data["option"] for e in self.made()], ["allow"])

    def test_the_terminal_answers_the_same_question(self) -> None:
        asked = self.ask()
        shown = self.w.owner("questions")
        self.assertIn("May the Build add one more mutation target?", json.dumps(shown))
        done = self.w.owner_types("decide", asked["question_id"], "--option", "refuse", "--note", "No.")
        self.assertEqual(done["exit"], 0, done)
        self.assertEqual([(e.data["option"], e.data["note"]) for e in self.made()], [("refuse", "No.")])
        self.assertEqual(self.items(), [])

    def test_terms_that_were_not_shown_are_refused(self) -> None:
        self.ask()
        allow = self.option("allow")
        for pins in ({"digest": "0" * 64}, {"option": "both"}, {"question": "e_000000000000"}, {"stream": "elsewhere"}):
            with self.subTest(pins=pins):
                self.assertIn(self.w.press({**allow, "pins": {**allow["pins"], **pins}})[0], (404, 409, 422))
        self.assertEqual(self.w.api("POST", allow["endpoint"], allow["pins"])[0], 422, "it needs the owner's confirmation")
        self.assertEqual(self.made(), [])

    def test_only_the_owner_answers(self) -> None:
        asked = self.ask()
        allow = self.option("allow")
        with self.w.as_worker(self.j.ready("build").id):
            self.assertEqual(self.w.press(allow)[0], 403)
            self.refused(self.w.owner("decide", asked["question_id"], "--option", "allow"), "owner")
        self.refused(self.w.owner("decide", asked["question_id"], "--option", "allow"), "owner")  # an agent's own terminal
        self.assertFalse(self.w.tool("factonio_log_decision", decision="decision.made", why="ok", workstream=self.j.id).get("ok"))
        self.assertFalse([name for name in self.w.agent_tools() if "decide" in name or "answer" in name], "no agent has a tool to answer")
        self.assertEqual(self.made(), [])
        self.assertEqual(self.w.press(allow)[0], 201, "the owner still can")

    def test_a_worker_may_not_ask_the_owner_this_way(self) -> None:
        with self.w.as_worker(self.j.ready("build").id):
            self.refused(self.ask(), "worker")
        self.assertEqual(self.items(), [])


class TestTheLastCheck(QuestionCase):
    def test_what_records_an_answer_refuses_everyone_but_the_owner_itself(self) -> None:
        """Every surface checks who asks before it gets here. This is the check that a surface cannot forget."""
        from factonio.orchestrator.decisions import decide
        from factonio.verification.decision_host import Caller

        self.ask()
        pins = self.option("allow")["pins"]
        owner = {"surface": "desktop", "worker": False, "automation": (), "interactive": True}
        for wrong in ({"worker": True}, {"worker": None}, {"automation": ("agent",)}, {"automation": None}, {"interactive": False},
                      {"interactive": None}, {"surface": "slack"}, {"surface": ""}, {"surface": "cli"}):
            with self.subTest(wrong=wrong), self.assertRaises(PermissionError):
                decide(pins["stream"], pins["question"], "allow", "", pins["digest"], Caller(**{**owner, **wrong}))
        self.assertEqual(self.made(), [])
        decide(pins["stream"], pins["question"], "allow", "", pins["digest"], Caller(**owner))
        self.assertEqual(len(self.made()), 1)

    def test_a_terminal_that_types_the_right_confirmation_must_still_be_the_owners(self) -> None:
        from factonio.orchestrator.decisions import confirmation, decide
        from factonio.runtime import decision_host
        from factonio.verification.decision_host import INTENT_PREFIX_CHARS, Caller, HostFacts, intent_digest

        self.ask()
        pins = self.option("allow")["pins"]
        terms = (pins["stream"], pins["question"], "allow", "", pins["digest"])
        right = intent_digest(confirmation(*terms))[:INTENT_PREFIX_CHARS]
        owner = {"surface": "cli", "worker": False, "automation": (), "interactive": True}
        host = HostFacts(hermes_version="1.0.6", host_admission=True, process_ancestry=True, keyed_injection=True)
        with mock.patch.object(decision_host, "host_facts", return_value=host):
            for wrong in ({"worker": True}, {"worker": None}, {"automation": ("agent",)}, {"automation": None}, {"interactive": False}):
                with self.subTest(wrong=wrong), self.assertRaises(PermissionError):
                    decide(*terms, Caller(**{**owner, **wrong}), typed=right)
            for typed in (None, "", "x" * len(right)):
                with self.subTest(typed=typed), self.assertRaises(PermissionError):
                    decide(*terms, Caller(**owner), typed=typed)
            self.assertEqual(self.made(), [])
            decide(*terms, Caller(**owner), typed=right)
        self.assertEqual(len(self.made()), 1)


class TestGoingOn(QuestionCase):
    def test_the_session_that_asked_is_told_the_answer_once(self) -> None:
        with self.w.messages() as told:
            self.ask()
            allow = self.option("allow")
            self.w.press(allow, note="Only this once.")
            self.w.press(allow, note="Only this once.")
            self.w.tick()
        self.assertEqual(len(told), 1)
        said = str(told[0])
        self.assertIn(SESSION, said)
        for text in ("Allow it", "Only this once."):
            self.assertIn(text, said)
        kinds = [(e.type, e.data.get("kind") or e.data.get("outcome")) for e in actions(self.j.id)]
        self.assertEqual(kinds, [("action.requested", "tell_session"), ("action.settled", "done")])

    def test_an_answer_that_could_not_be_delivered_is_kept_and_delivered_later(self) -> None:
        self.ask()
        with self.w.messages(accepted=False):
            self.assertEqual(self.w.press(self.option("allow"))[0], 201)
        self.assertEqual(len(self.made()), 1, "the answer stands whatever happens to the message")
        with self.w.messages() as told:
            self.w.tick()
            self.w.tick()
        self.assertEqual(len(told), 1)

    def test_a_paused_workstream_can_be_answered_and_is_told_when_it_resumes(self) -> None:
        self.ask()
        self.assertTrue(self.w.owner("pause", self.j.id)["paused"])
        with self.w.messages() as told:
            self.assertEqual(self.w.press(self.option("allow"))[0], 201)
            self.w.tick()
            self.assertEqual(told, [], "a paused Workstream is not set going by an answer")
            self.assertEqual(self.w.owner_types("resume", self.j.id)["exit"], 0)
            self.w.tick()
        self.assertEqual(len(told), 1)

    def test_a_finished_workstream_asks_the_owner_nothing(self) -> None:
        asked = self.ask()["question_id"]
        allow = self.option("allow")
        self.j.build()
        self.j.review()
        self.assertTrue(self.j.land()["merged"])
        self.assertTrue(self.w.owner_types("done", self.j.id)["done"])
        finished = [e.id for e in ledger.read(self.j.id)]
        self.assertEqual([e.id for e in ledger.read(self.j.id) if e.type == "decision.asked"], [asked])
        self.assertEqual((self.items(), self.w.waiting(), self.j.shown()["status"]), ([], [], "done"))
        self.assertEqual(self.w.press(allow)[0], 409, "an old screen cannot answer for finished work")
        self.refused(self.ask(question="And one more?"), "finished")
        self.assertEqual([e.id for e in ledger.read(self.j.id)], finished, "nothing was added, not even the refused question")
        self.assertEqual(self.w.owner("questions")["questions"], [])
        self.assertEqual(self.w.tool("factonio_ask_owner", workstream=self.j.id, status=asked)["state"], "finished")

    def test_a_published_change_that_landed_finishes_it_too(self) -> None:
        w: World = self.enterContext(world(hosted=True))
        j = w.start()
        self.assertTrue(w.tool("factonio_ask_owner", workstream=j.id, question="Anything?", why="To know.", options=OPTIONS, recommended="allow")["ok"])
        allow = w.ask("decide", j.id, option="allow")
        j.build()
        j.review()
        self.assertTrue(j.publish()["published"])
        self.assertTrue(j.land()["merged"])
        self.assertEqual(j.shown()["status"], "done")
        self.assertEqual(w.press(allow)[0], 409)
        self.assertNotEqual(w.owner_types("decide", allow["pins"]["question"], "--option", "allow")["exit"], 0)
        self.assertEqual([e for e in ledger.read(j.id) if e.type == "decision.made" and e.data["kind"] == "question"], [])

    def test_work_that_is_archived_while_the_owner_answers_takes_no_answer(self) -> None:
        self.ask()
        allow, real = self.option("allow"), ledger.append

        def append(*args: Any, **kw: Any) -> Any:
            self.j.archive()
            return real(*args, **kw)
        with mock.patch.object(ledger, "append", append):
            self.assertEqual(self.w.press(allow)[0], 409)
        self.assertEqual(self.made(), [])

    def test_an_answer_can_be_looked_up_and_cited(self) -> None:
        asked = self.ask()
        before = self.w.tool("factonio_ask_owner", workstream=self.j.id, status=asked["question_id"])
        self.assertEqual(before["state"], "open")
        self.w.press(self.option("refuse"), note="No.")
        after = self.w.tool("factonio_ask_owner", workstream=self.j.id, status=asked["question_id"])
        self.assertEqual((after["state"], after["option"], after["note"]), ("answered", "refuse", "No."))


if __name__ == "__main__":
    unittest.main()
