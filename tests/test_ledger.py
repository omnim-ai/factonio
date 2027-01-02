"""The event ledger: what every rule that reads it relies on. Written by the reviewer, not by its author."""

from __future__ import annotations

import json
import multiprocessing
import os
import sqlite3
import stat
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home

from factonio import ledger
from factonio.foundation.vocabulary import StateUnknown

NOTE = "note.recorded"


def note(text: str = "hello", **kw: Any) -> ledger.New:
    return ledger.New(NOTE, "orchestrator", {"text": text}, **kw)


def _race(args: tuple[str, int]) -> str:
    home, n = args
    os.environ["HERMES_HOME"] = home

    def once(events: list[ledger.Event]) -> list[ledger.New]:
        return [] if events else [note(str(n))]
    return "won" if ledger.append("w", once) else "lost"


class LedgerCase(unittest.TestCase):
    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home(fresh=True))
        self.path = ledger.ledger_path()

    def raw(self, sql: str, *args: Any) -> list[Any]:
        with closing(sqlite3.connect(self.path)) as conn, conn:
            return conn.execute(sql, args).fetchall()


class TestAppend(LedgerCase):
    def test_events_are_numbered_in_their_own_stream_and_read_back_as_written(self) -> None:
        first, second = ledger.append("w", lambda _: [note("a"), note("b")])
        [other] = ledger.append("x", lambda _: [note("c")])
        self.assertEqual([(e.stream, e.n, e.type, e.v, e.actor, e.data) for e in (first, second, other)], [
            ("w", 1, NOTE, 1, "orchestrator", {"text": "a"}), ("w", 2, NOTE, 1, "orchestrator", {"text": "b"}),
            ("x", 1, NOTE, 1, "orchestrator", {"text": "c"})])
        self.assertLess(first.seq, second.seq)
        self.assertRegex(first.id, r"^e_[0-9a-f]{12}$")
        self.assertRegex(first.at, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")
        self.assertEqual(ledger.read("w"), [first, second])
        self.assertEqual(ledger.read("nobody"), [])

    def test_a_rule_sees_exactly_what_its_events_follow(self) -> None:
        ledger.append("w", lambda _: [note("a")])
        seen: list[int] = []

        def rule(events: list[ledger.Event]) -> list[ledger.New]:
            seen.append(len(events))
            with self.assertRaises(sqlite3.OperationalError), closing(sqlite3.connect(self.path, timeout=0)) as conn:
                conn.execute("BEGIN IMMEDIATE")  # nobody else can write between the read and the append
            return [note("b")]
        ledger.append("w", rule)
        self.assertEqual((seen, len(ledger.read("w"))), ([1], 2))

    def test_a_rule_can_read_the_ledger_also_for_the_very_first_event(self) -> None:
        with mock.patch("factonio.ledger.store._WAIT", 0.2):
            ledger.append("w", lambda _: [note(str(len(ledger.read("x"))))])
        self.assertEqual([e.data["text"] for e in ledger.read("w")], ["0"])

    def test_a_rule_that_refuses_writes_nothing(self) -> None:
        class Refused(Exception):
            pass

        def rule(_: list[ledger.Event]) -> list[ledger.New]:
            raise Refused
        self.assertRaises(Refused, ledger.append, "w", rule)
        self.assertRaises(ValueError, ledger.append, "w", lambda _: [note("a"), ledger.New("made.up", "system", {})])
        self.assertEqual(ledger.read("w"), [])
        self.assertEqual(len(ledger.append("w", lambda _: [note("later")])), 1, "the lock was released")

    def test_a_rules_own_failure_is_not_blamed_on_the_ledger(self) -> None:
        for failure in (FileNotFoundError("a rule's file"), sqlite3.OperationalError("a rule's store")):
            def rule(_: list[ledger.Event], failure: Exception = failure) -> list[ledger.New]:
                raise failure
            with self.subTest(failure=type(failure).__name__), self.assertRaises(type(failure)) as caught:
                ledger.append("w", rule)
            self.assertIs(caught.exception, failure)
        self.assertEqual(ledger.read("w"), [])

    def test_one_append_can_name_an_event_it_just_wrote_as_the_cause(self) -> None:
        first, second = ledger.append("w", lambda _: [note("a"), note("b", cause=ledger.PREVIOUS)])
        self.assertEqual((first.cause, second.cause), (None, first.id))
        self.assertRaises(ValueError, ledger.append, "w", lambda _: [note("c", cause="e_000000000000")])
        self.assertRaises(ValueError, ledger.append, "w", lambda _: [note("c", cause=ledger.PREVIOUS)])

    def test_the_same_key_is_one_event(self) -> None:
        [first] = ledger.append("w", lambda _: [note("a", key="k")])
        [again] = ledger.append("w", lambda _: [note("a", key="k")])
        self.assertEqual((again, len(ledger.read("w"))), (first, 1))
        with self.assertRaises(ledger.KeyReused):
            ledger.append("w", lambda _: [note("something else", key="k")])
        with self.assertRaises(ledger.KeyReused):
            ledger.append("x", lambda _: [note("a", key="k")])

    def test_many_processes_at_once_agree_on_one_winner(self) -> None:
        ledger.append("other", lambda _: [note()])  # the file exists
        with multiprocessing.get_context("fork").Pool(8) as pool:
            for _ in range(3):
                won = pool.map(_race, [(str(self.home), i) for i in range(24)])
        self.assertEqual(len(ledger.read("w")), 1)
        self.assertLessEqual(won.count("won"), 1)


class TestTheClosedList(LedgerCase):
    GOOD: dict[str, dict[str, Any]] = {
        "request.accepted": {"repo": "acme", "repository": "acme/app", "board": "b", "mode": "bug", "request": "Fix it", "title": "Fix"},
        "plan.submitted": {"version": "v", "units": [], "criteria": [], "non_goals": []},
        "plan.adopted": {"version": "v"},
        "attempt.started": {"unit": None, "number": 1, "charge": 0},
        "attempt.reported": {"unit": None, "head": "a" * 40, "branch": "b"},
        "round.opened": {"unit": None, "head": "a" * 40, "base": "b" * 40, "lanes": ["code"]},
        "check.reported": {"lane": "code", "verdict": "pass", "findings": []},
        "observation.recorded": {"kind": "ci"},
        "action.requested": {"kind": "publish"},
        "action.settled": {"outcome": "done"},
        "decision.asked": {"kind": "question", "question": "Which?", "why": "Two exist.", "options": [], "recommended": None,
                           "blocks": [], "digest": "d"},
        "decision.withdrawn": {"reason": "moved"},
        "decision.made": {"kind": "question", "option": "a", "note": "", "digest": "d"},
        NOTE: {"text": "t"},
    }

    def test_these_are_all_the_types_and_each_needs_its_facts(self) -> None:
        self.assertEqual(set(ledger.TYPES), set(self.GOOD))
        for kind, data in self.GOOD.items():
            with self.subTest(kind=kind):
                actor = "owner" if kind == "decision.made" else "system"
                [event] = ledger.append(f"s-{kind}", lambda _, k=kind, d=data, a=actor: [ledger.New(k, a, d)])  # type: ignore[misc]
                self.assertEqual(event.data, data)
                for missing in data:
                    less = {k: v for k, v in data.items() if k != missing}
                    self.assertRaises(ValueError, ledger.append, "bad", lambda _, k=kind, d=less, a=actor: [ledger.New(k, a, d)])
        self.assertEqual(ledger.read("bad"), [])

    def test_only_the_owner_makes_a_decision_and_actors_are_known(self) -> None:
        for actor in ("orchestrator", "worker", "system"):
            self.assertRaises(ValueError, ledger.append, "w",
                              lambda _, a=actor: [ledger.New("decision.made", a, self.GOOD["decision.made"])])
        self.assertRaises(ValueError, ledger.append, "w", lambda _: [ledger.New(NOTE, "somebody", {"text": "t"})])

    def test_what_cannot_be_stored_faithfully_is_refused(self) -> None:
        for data in ({"text": "t", "x": float("nan")}, {"text": "t", "x": object()}, {"text": "t", 1: "x"}, {"text": "t", "x": [{1: "y"}]}, ["text"]):
            with self.subTest(data=str(data)[:40]):
                self.assertRaises((ValueError, TypeError), ledger.append, "w", lambda _, d=data: [ledger.New(NOTE, "system", d)])
        for stream in ("", " w", "w\n", "a/b", "../x"):
            self.assertRaises(ValueError, ledger.append, stream, lambda _: [note()])
        self.assertEqual(ledger.read("w"), [])


class TestNeverRewritten(LedgerCase):
    def test_the_store_itself_refuses_an_edit_and_a_delete(self) -> None:
        ledger.append("w", lambda _: [note("a")])
        for sql in ("UPDATE events SET data = '{}'", "DELETE FROM events", "INSERT OR REPLACE INTO events SELECT * FROM events"):
            with self.subTest(sql=sql[:6]), self.assertRaises(sqlite3.DatabaseError):
                self.raw(sql)
        self.assertEqual([e.data["text"] for e in ledger.read("w")], ["a"])

    def test_only_its_owner_can_read_the_file(self) -> None:
        ledger.append("w", lambda _: [note()])
        for path in self.path.parent.glob("ledger.db*"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0, path.name)


class TestRefuseWhenUnsure(LedgerCase):
    def test_a_damaged_ledger_stops_reads_and_writes_and_is_left_as_it_is(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_bytes(b"not a database at all" * 200)
        before = self.path.read_bytes()
        for call in (lambda: ledger.read("w"), lambda: ledger.append("w", lambda _: [note()])):
            with self.assertRaises(ledger.LedgerUnavailable) as caught:
                call()
            self.assertIsInstance(caught.exception, StateUnknown)
            self.assertNotIn(str(self.home), str(caught.exception))
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_ledger_that_was_there_and_is_gone_is_not_an_empty_one(self) -> None:
        ledger.append("w", lambda _: [note()])
        for path in self.path.parent.glob("ledger.db*"):
            path.unlink()
        self.assertRaises(ledger.LedgerUnavailable, ledger.read, "w")
        self.assertRaises(ledger.LedgerUnavailable, ledger.append, "w", lambda _: [note()])

    def test_a_ledger_from_a_newer_factonio_is_refused(self) -> None:
        ledger.append("w", lambda _: [note()])
        self.raw("PRAGMA user_version = 999")
        self.assertRaises(ledger.LedgerUnavailable, ledger.read, "w")

    def test_an_old_event_stays_readable_whatever_is_kept_out_of_new_ones(self) -> None:
        """The rules for what may be written change over time. History written under older rules must not stop the factory."""
        [event] = ledger.append("w", lambda _: [note("a")])
        old = {"text": "written before /home/someone/x was replaced"}
        self.raw("INSERT INTO events (id, stream, n, type, v, at, actor, cause, key, data) VALUES (?, 'w', 2, ?, 1, ?, 'worker', NULL, NULL, ?)",
                 "e_00000000000a", NOTE, event.at, json.dumps(old, sort_keys=True))
        self.assertEqual([e.data for e in ledger.read("w")], [{"text": "a"}, old])
        self.assertEqual(ledger.append("w", lambda _: [note("b")])[0].n, 3)

    def test_an_unreadable_event_is_never_skipped(self) -> None:
        ledger.append("w", lambda _: [note("a"), note("b")])
        with closing(sqlite3.connect(self.path)) as conn, conn:
            for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
                conn.execute(f'DROP TRIGGER "{name}"')
            conn.execute("UPDATE events SET data = '{broken' WHERE n = 1")
        self.assertRaises(ledger.LedgerUnavailable, ledger.read, "w")


class TestKeptOut(LedgerCase):
    def test_credentials_paths_and_hidden_scenarios_never_reach_the_file(self) -> None:
        token = "ghp_" + "a1B2" * 9
        text = f"Used {token} from {self.home}/notes, see runs/w/holdout/value.md"
        [event] = ledger.append("w", lambda _: [ledger.New("observation.recorded", "worker", {
            "kind": "x", "detail": text, "more": [{"deep": text}]})])
        stored = json.dumps(event.data) + "".join(p.read_bytes().decode("latin-1") for p in self.path.parent.glob("ledger.db*"))
        for secret in (token, str(self.home), "holdout/value.md"):
            self.assertNotIn(secret, stored)
        self.assertEqual(event.data["kind"], "x")

    def test_what_is_replaced_leaves_the_rest_of_the_sentence(self) -> None:
        token = "ghp_" + "a1B2" * 9
        for sentence in (f"The helper in {self.home}/app/helper.py is not needed.",
                         "Read '/home/someone/My Files/plan.md' first, then stop."):
            [note] = ledger.append("w", lambda _, s=sentence: [ledger.New("note.recorded", "owner", {"text": s})])  # type: ignore[misc]
            self.assertEqual(note.data["text"], sentence)
        for text, gone, kept in (
                (f"Used {token} to check, then dropped the helper.", token, ("Used «redacted", "then dropped the helper.")),
                ("Compare runs/w/holdout/value.md, then take option b.", "holdout/value", ("[withheld: barrier]",))):
            with self.subTest(text=text[:30]):
                [event] = ledger.append("w", lambda _, t=text: [ledger.New("note.recorded", "owner", {"text": t})])  # type: ignore[misc]
                self.assertNotIn(gone, event.data["text"])
                for words in kept:
                    self.assertIn(words, event.data["text"])

    def test_one_deep_fact_cannot_stop_later_reads(self) -> None:
        deep: Any = "x"
        for _ in range(300):
            deep = [deep]
        with self.assertRaisesRegex(ValueError, "nested more than 100 levels"):
            ledger.append("w", lambda _: [ledger.New("note.recorded", "owner", {"text": "ok", "more": deep})])
        self.assertEqual(list(ledger.read("w")), [])
        ledger.append("w", lambda _: [ledger.New("note.recorded", "owner", {"text": "ok", "more": [[["x"]]]})])
        self.assertEqual(len(list(ledger.read("w"))), 1)

    def test_ordinary_words_and_addresses_are_kept_as_written(self) -> None:
        for text in ("Drop the holdout idea and ship it.", "Use /api/v2/decide, not /api/v1.", "See https://example.com/a/b for why.",
                     "Tokens are counted per run; the secret is patience.", "Fix src/factonio/ledger/store.py and docs/PROMISES.md."):
            with self.subTest(text=text):
                [event] = ledger.append("w", lambda _, t=text: [ledger.New("note.recorded", "owner", {"text": t})])  # type: ignore[misc]
                self.assertEqual(event.data["text"], text)

    def test_a_worker_that_names_a_hidden_scenario_leaves_nothing_of_the_text(self) -> None:
        [event] = ledger.append("w", lambda _: [ledger.New("note.recorded", "worker", {
            "text": "In runs/w/holdout/value.md the zeppelin lands at noon."})])
        self.assertNotIn("zeppelin", event.data["text"])

    def test_an_identifier_is_never_altered(self) -> None:
        [event] = ledger.append("w", lambda _: [ledger.New("round.opened", "system", {
            "unit": "save-draft", "head": "a" * 40, "base": "b" * 40, "lanes": ["code", "behavior"]})])
        self.assertEqual((event.data["unit"], event.data["head"]), ("save-draft", "a" * 40))


class TestBackup(LedgerCase):
    def test_a_backup_taken_while_in_use_restores_every_event(self) -> None:
        ledger.append("w", lambda _: [note("a"), note("b", key="k")])
        before, copy = ledger.read("w"), ledger.back_up()
        self.assertEqual(stat.S_IMODE(copy.stat().st_mode) & 0o077, 0)
        ledger.append("w", lambda _: [note("after the backup")])
        lost = ledger.restore(copy)
        self.assertEqual(ledger.read("w"), before)
        self.assertEqual(lost.exists(), True, "what it replaced is kept beside it")
        self.assertEqual(ledger.append("w", lambda _: [note("c")])[0].n, 3)

    def test_a_backup_that_is_damaged_or_not_a_ledger_replaces_nothing(self) -> None:
        ledger.append("w", lambda _: [note("a")])
        bad = Path(self.home) / "bad.db"
        for content in (b"", b"junk" * 500):
            bad.write_bytes(content)
            self.assertRaises(ledger.LedgerUnavailable, ledger.restore, bad)
        with closing(sqlite3.connect(bad.with_name("other.db"))) as conn, conn:
            conn.execute("CREATE TABLE decisions (id TEXT)")
        self.assertRaises(ledger.LedgerUnavailable, ledger.restore, bad.with_name("other.db"))
        self.assertEqual([e.data["text"] for e in ledger.read("w")], ["a"])

    def test_old_backups_make_room_and_the_newest_stay(self) -> None:
        ledger.append("w", lambda _: [note()])
        with mock.patch.object(ledger, "KEEP_BACKUPS", 3):
            made = [ledger.back_up() for _ in range(5)]
        self.assertEqual([p.exists() for p in made], [False, False, True, True, True])


if __name__ == "__main__":
    unittest.main()
