"""The record withholds secrets but keeps local paths. What it withholds must not change who may do what. Written by the reviewer: do not edit.

`R6`, `R14`, `R16` and `R39` of `docs/PROMISES.md`. A question whose text holds something private can be answered like any other, and is
asked once. Two promises that differ only in something private are two promises. And nothing on record lets a reader guess what was withheld.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import random
import re
import unittest
from typing import Any
from unittest import mock

from factonio import ledger
from factonio.config.config.settings import private_digest
from factonio.foundation import run_files
from factonio.ledger import events
from factonio.ledger.plans import same_promise
from tests._promise_world import Offer, World, world
from tests.test_plan_typed import TypedCase

HEADLINES = ("Should the token: be a header or a cookie?", "Use /etc/hosts here?", "Is password=hunter2 the one to keep?")
GOALS = ("The client sends `password: str`.", "Settings are read from /etc/app.toml.", "The secret: field is optional.")
AGENT_LANDS = {"hosted": True, "merge_policy": "auto", "publish_policy": "auto"}


def harsh(value: Any, *, writing: bool = False) -> Any:
    """Simulate a future rule withholding additional words, including one of Factonio's own."""
    if isinstance(value, dict):
        return {key: harsh(child) for key, child in value.items()}
    if isinstance(value, list):
        return [harsh(child) for child in value]
    if not isinstance(value, str):
        return value
    kept = str(events.__dict__["_kept"](value))
    for word in ("VALUE", "constant", "again"):
        kept = kept.replace(word, "[gone]")
    return kept


class PrivateCase(TypedCase):
    def plans_wait(self, w: World) -> None:
        self.assertEqual(w.owner_types("plan", "policy", w.name, "--set", "ask")["exit"], 0)

    def questions(self, w: World, stream: str) -> list[tuple[str, str | None]]:
        ended = {e.cause: e.type for e in ledger.read(stream) if e.type in ("decision.made", "decision.withdrawn")}
        return [(e.data["kind"], ended.get(e.id)) for e in ledger.read(stream) if e.type == "decision.asked"]

    def quiet(self, w: World, stream: str, kind: str) -> None:
        """Three turns later it is still the one question that was asked."""
        for _ in range(3):
            w.tick()
        self.assertEqual([q for q in self.questions(w, stream) if q[0] == kind], [(kind, None)])

    def answered(self, offer: Offer) -> None:
        got = offer.press("Known.") if offer.choice == "accept" else offer.press()
        self.assertTrue(got.taken, got)


class TestItCanBeAnswered(PrivateCase):
    def test_a_workers_question(self) -> None:
        for headline in HEADLINES:
            with self.subTest(headline=headline):
                w: World = self.enterContext(world())
                j = w.start()
                w.question(j.ready("build").id, headline)
                self.quiet(w, j.id, "worker_question")
                self.answered(w.offers(j.id, "question")["b"])
                w.tick()
                self.assertEqual(len(j.cards("build", "ready")), 1, "the Card goes on")
                self.assertIn("Option b", w.said(j.last("build").id))

    def test_a_worker_can_ask_about_a_local_path(self) -> None:
        w: World = self.enterContext(world())
        card = w.start().ready("build").id
        fields = dict(kind="decision", headline="Which file?", why="Two exist.", recommendation={"option_id": "a", "why": "It is named."},
                      options=[{"id": i, "label": f"Option {i}", "consequence": f"Takes option {i}."} for i in "ab"])
        for text in ("Keep /home/ann/app.log?", "Write to ~/.config/app.toml?", "Read /var/log/app.log?", f"Use {w.repo}/app.py?"):
            with self.subTest(text=text):
                for asked in (dict(fields, headline=text), dict(fields, evidence=[{"label": "Seen", "detail": text}])):
                    said = w.work(card, "factonio_request_intervention", **asked)
                    self.assertTrue(said.get("ok"), said)
        self.assertTrue(w.work(card, "factonio_request_intervention", **dict(fields, headline="Should /admin lead to /login?"))["ok"])
        from factonio.config import config

        with mock.patch.object(config, "list_repos", side_effect=ValueError("The Repository record is damaged.")):
            self.assertTrue(w.work(card, "factonio_request_intervention", **fields)["ok"], "that keeps no worker from asking")

    def test_a_plan(self) -> None:
        for goal in GOALS:
            with self.subTest(goal=goal):
                w: World = self.enterContext(world())
                self.plans_wait(w)
                j = w.start(mode="feature")
                self.assertTrue(j.define(goal=goal)["ok"])
                self.quiet(w, j.id, "plan")
                self.assertFalse(j.spawn_build(unit="value").get("ok"), "the plan waits")
                self.answered(w.offers(j.id, "plan")["approve"])
                self.assertTrue(j.spawn_build(unit="value")["ok"])

    def test_a_rejection_and_the_repair_limit(self) -> None:
        w: World = self.enterContext(world(max_retries="1"))
        j = w.start()
        self.assertTrue(j.build(3)["ok"])
        j.review("reject", issue="It logs the password: in /var/log/app.log")
        self.quiet(w, j.id, "review_rejected")
        self.assertTrue(j.repair(4)["ok"])
        j.review("reject", issue="It still logs the token: in /var/log/app.log")
        w.tick()
        self.assertFalse(j.spawn_build("Again").get("ok"), "the limit is reached")
        self.assertTrue(j.assess(fix="Drop the token: from /var/log/app.log.")["ok"])
        w.tick()
        self.quiet(w, j.id, "retry_limit")
        self.answered(w.offers(j.id, "limit")["one more Build"])
        w.tick()
        self.assertEqual(len(j.cards("build", "ready")), 1)

    def test_a_landing_with_a_check_whose_name_is_withheld(self) -> None:
        w: World = self.enterContext(world(hosted=True, publish_policy="auto", merge_policy="ask"))
        assert w.forge is not None
        j = w.start()
        self.assertTrue(j.build(2, opens_pr=True)["ok"])
        j.review()
        w.forge.pr(j.change, checks={"lint (/opt/tools)": "SUCCESS", "secrets: gitleaks": "SUCCESS"})
        j.agent("land")
        self.quiet(w, j.id, "land")
        self.answered(w.offers(j.id, "question")["land"])
        self.assertEqual(w.forge.pr(j.change)["state"], "MERGED")

    def test_every_kind_when_the_record_withholds_an_ordinary_word(self) -> None:
        """Whatever the filter is, now or later: what is compared is what is on record."""
        self.enterContext(mock.patch.dict(events.__dict__, {"_kept": events.for_record}))
        self.enterContext(mock.patch.object(events, "for_record", harsh))
        w: World = self.enterContext(world(hosted=True, publish_policy="ask", merge_policy="ask"))
        self.plans_wait(w)
        j = w.start(mode="feature")
        w.question(j.ready("define").id, "Which constant is VALUE?")
        self.quiet(w, j.id, "worker_question")
        self.answered(w.offers(j.id, "question")["a"])
        w.tick()
        self.assertTrue(j.define()["ok"])
        self.quiet(w, j.id, "plan")
        self.answered(w.offers(j.id, "plan")["approve"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        self.assertTrue(j.build(2)["ok"])
        j.review("pass", unit="value")
        j.agent("publish", title="feat: one value", body="It was wrong.")  # withheld words are refused here, never rewritten
        self.quiet(w, j.id, "publish")
        done = w.offers(j.id, "question")["publish"].press()
        self.assertTrue(done.taken, done)
        w.tick()
        [change] = [r for e in ledger.read(j.id) if e.type == "action.settled" and (r := e.data.get("result", {}).get("change_id"))]
        j.change = change
        assert w.forge is not None
        w.forge.pr(change, checks={"constant: VALUE": "SUCCESS"})
        j.agent("land")
        self.quiet(w, j.id, "land")
        done = w.offers(j.id, "question")["land"].press()
        self.assertTrue(done.taken, done)
        self.assertEqual(w.forge.pr(change)["state"], "MERGED")


class TestTwoPromises(PrivateCase):
    def test_a_review_of_one_does_not_clear_the_other(self) -> None:
        same = "Settings are kept in ~/.config/a.toml."
        for other in ("Settings are kept in ~/.config/b.toml.", "Settings are kept in /opt/a.toml."):
            with self.subTest(other=other):
                w: World = self.enterContext(world(**AGENT_LANDS))
                j = w.start(mode="feature")
                self.assertTrue(j.define(goal=same)["ok"])
                self.assertTrue(j.spawn_build(unit="value")["ok"])
                self.assertTrue(j.build(2, opens_pr=True)["ok"])
                j.review(unit="value")
                j.replan(2, other)
                w.tick()
                self.assertFalse(j.agent("land").get("merged"), "nobody reviewed it against this promise")
                j.review(unit="value")
                self.assertTrue(j.agent("land").get("merged"), "its own review clears it")

    def test_what_has_no_fingerprint_is_not_known_to_be_the_same(self) -> None:
        def plan(**unit: Any) -> ledger.Event:
            return ledger.Event(1, "e_1", "s", 1, "plan.submitted", 1, "2027-01-01T00:00:00.000000Z", "worker", None, None, {"units": [dict(id="value", **unit)]})

        self.assertTrue(same_promise(plan(promise="a"), plan(promise="a"), "value"))
        for one, other in ((plan(), plan()), (plan(promise="a"), plan()), (plan(promise="a"), plan(promise="b")), (None, None)):
            self.assertFalse(same_promise(one, other, "value"))
        self.assertFalse(same_promise(plan(promise="a"), plan(promise="a"), "gone"))

    def test_what_landed_counts_again_when_the_promise_comes_back(self) -> None:
        one, two = "Settings are kept in ~/.config/a.toml.", "Settings are kept in ~/.config/b.toml."
        w: World = self.enterContext(world(**AGENT_LANDS))
        j = w.start(mode="feature")
        self.assertTrue(j.define(goal=one, units=("value", "other"))["ok"])
        marks = []
        for goal in (two, one):
            title = j.cards("define")[0].title.partition("] ")[2]
            self.assertTrue(w.tool("factonio_start", repo=w.name, request=goal, mode="feature", title=title)["ok"])
            self.assertTrue(j.define(goal=goal, units=("value", "other"))["ok"])
        for e in ledger.read(j.id):
            if e.type == "plan.submitted":
                marks.append({u["id"]: u["promise"] for u in e.data["units"]})
        self.assertEqual(marks[0], marks[2])
        self.assertNotEqual(marks[0]["value"], marks[1]["value"])


class TestNothingToGuessFrom(PrivateCase):
    """A reader of the record knows every word around a withheld one. A plain digest of the whole text would confirm a guess."""

    def test_no_fingerprint_on_record_is_a_plain_one_of_a_text_with_a_secret(self) -> None:
        """Every plain digest this process makes is watched, and so is every digest made from one."""
        plain, loose = hashlib.sha256, set()

        def sealed(data: bytes) -> bool:
            with contextlib.suppress(ValueError):
                text = run_files.unseal(data)
                from factonio.orchestrator.run_documents import seal
                return data == seal(text, private_digest(text))
            return False

        class Watched:
            def __init__(self, data: bytes = b"", **kw: Any) -> None:
                self.real, self.data = plain(data, **kw), bytes(data)

            def update(self, data: bytes) -> None:
                self.real.update(data)
                self.data += bytes(data)

            def digest(self) -> bytes:
                return self.real.digest()

            def hexdigest(self) -> str:
                made = self.real.hexdigest()
                text = self.data.decode("utf-8", "replace")
                if ("hunter2" in text and not sealed(self.data)) or any(d in text for d in loose):
                    loose.add(made)
                return made

        secret, asked = "The DB_PASSWORD=hunter2 stays.", "Keep this value? DB_PASSWORD=hunter2"
        self.assertNotIn("hunter2", events.for_record(secret) + events.for_record(asked), "Hermes hides both")
        self.enterContext(mock.patch.object(hashlib, "sha256", Watched))
        planted = hashlib.sha256(b"hunter2").hexdigest()  # the watch works
        w: World = self.enterContext(world(hosted=True, publish_policy="ask", merge_policy="ask", max_retries="1"))
        quick = w.start(secret, title="Quick one")
        w.question(quick.ready("build").id, asked)
        self.answered(w.offers(quick.id, "question")["a"])
        w.tick()
        self.assertTrue(quick.build(2)["ok"])
        quick.review()
        quick.agent("publish", title="feat: one value", body="It was wrong.")
        self.answered(w.offers(quick.id, "question")["publish"])
        self.plans_wait(w)
        j = w.start(secret, mode="feature")
        self.assertTrue(j.define(goal=secret)["ok"])
        self.answered(w.offers(j.id, "plan")["approve"])
        self.assertTrue(j.spawn_build(unit="value")["ok"])
        for value, build in ((3, j.build), (4, j.repair)):
            self.assertTrue(build(value)["ok"])
            j.review("reject", unit="value", issue=secret)
        w.tick()
        self.assertFalse(j.spawn_build("Again", unit="value").get("ok"), "the limit is reached")
        self.assertTrue(j.assess(fix=secret)["ok"])
        w.tick()
        self.answered(w.offers(j.id, "limit")["another approach"])
        w.tick()
        self.assertEqual(loose, {planted}, "no plain one is even made")
        for work in (quick, j):
            for e in ledger.read(work.id):
                found = [d for d in loose if d in json.dumps(e.data)]
                self.assertEqual(found, [], f"{e.type}: {json.dumps(e.data)[:1500]}")

    def digests(self, stream: str) -> set[str]:
        return set(re.findall(r"(?<![0-9a-f])[0-9a-f]{16,64}(?![0-9a-f])", json.dumps([e.data for e in ledger.read(stream)])))

    def test_the_mark_of_a_promise_says_nothing_about_it(self) -> None:
        seen = []
        for _ in range(2):
            with world() as w:
                j = w.start(mode="feature")
                self.assertTrue(j.define(goal="The password: is hunter2.")["ok"])
                [plan] = [e for e in ledger.read(j.id) if e.type == "plan.submitted"]
                seen.append(plan.data["units"][0]["promise"])
        self.assertNotEqual(*seen)

    def test_the_fingerprint_of_a_question_is_that_of_its_recorded_terms(self) -> None:
        w: World = self.enterContext(world())
        j = w.start()
        w.question(j.ready("build").id, "Keep this value? DB_PASSWORD=hunter2")
        [asked] = [e for e in ledger.read(j.id) if e.type == "decision.asked"]
        from factonio.ledger.questions import bound_terms

        text = json.dumps(bound_terms(asked.data), sort_keys=True, separators=(",", ":"))
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), asked.data["digest"])
        self.assertNotIn("hunter2", str(asked.data))

    def test_the_reason_for_done_cannot_be_confirmed(self) -> None:
        w: World = self.enterContext(world())
        j = w.start()
        self.assertTrue(j.build()["ok"])
        j.review()
        self.assertTrue(j.land()["merged"])
        why = "The password=hunter2 is gone."
        self.assertEqual(w.owner_types("done", j.id, "--why", why)["exit"], 0)
        guess = hashlib.sha256(json.dumps({"actor": "owner", "why": why}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertNotIn(guess, self.digests(j.id))


class TestTheRecordedForm(unittest.TestCase):
    def test_an_address_that_is_a_key_or_names_a_folder_here_is_never_recorded(self) -> None:
        """Whoever writes it, and whatever filter stood before: the record cannot be rewritten."""
        self.assertEqual(events.for_record("See https://a.test/?f=%68oldout/value.md"), "[withheld: barrier]")
        plain = "See https://docs.python.org/3/library/re.html#re.sub and /login and http://localhost:5173/@fs/home/ann/app.ts"
        self.assertEqual(events.for_record(plain), plain)

    def test_to_record_it_again_changes_nothing(self) -> None:
        """Otherwise a question could differ from its own record."""
        words = ["token:", "password=hunter2", "Bearer", "abc", "/etc/hosts", "~/a b", "https://u:p@h/x?sig=1", "`/home/ann/x y`", '"secret"', ":",
                 "=", "holdout/a.md", "[withheld: secret or unsafe reference]", "<path>", "<credential>@", "ghp_" + "a" * 20, "\n", "C:\\x y",
                 "is", "-----BEGIN PRIVATE KEY-----", "api_key", "'", '"', "`", "//", "secret", "file:///home/x"]
        rng = random.Random(0)
        texts = [" ".join(p) for p in itertools.permutations(words, 2)] + ["".join(rng.choices(words, k=rng.randint(2, 7))) for _ in range(20000)]
        for text in texts:
            once: dict[str, Any] = events.recorded({"text": text})
            self.assertEqual(events.recorded(once), once, text)


if __name__ == "__main__":
    unittest.main()
