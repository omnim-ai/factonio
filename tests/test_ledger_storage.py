"""Ledger boundaries not covered by the event contract."""

import multiprocessing
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests.storage_identity import StorageIdentity as StorageIdentity
from factonio import ledger
from factonio.setup.profile_setup import run_doctor


def _note(text: str) -> ledger.New:
    return ledger.New("note.recorded", "system", {"text": text})


def _start(n: int) -> int:
    def build(events: list[ledger.Event]) -> list[ledger.New]:
        with closing(sqlite3.connect(ledger.ledger_path(), timeout=0)) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
            else:
                raise AssertionError("the rule ran without a write lock")
        return [_note(str(n))] if not events else []

    return len(ledger.append("factory", build))


class TestActionAttention(unittest.TestCase):
    def test_attention_changes_without_a_tick_and_settlement_clears_the_inbox(self):
        from factonio import ledger
        from tests._promise_world import world

        with world(hosted=True) as w:
            stream = f"repo:{w.slug}"
            [request] = ledger.append(stream, lambda _: [ledger.New("action.requested", "system", {"kind": "tell_session"})])
            before = ledger.latest_id(attention=True)
            self.assertNotIn("stuck", dict(w.waiting()).values())
            with w.later(hours=1):
                self.assertNotEqual(before, ledger.latest_id(attention=True))
                self.assertIn("stuck", dict(w.waiting()).values())
                ledger.append(stream, lambda _: [ledger.New("action.settled", "system", {"outcome": "done"}, cause=request.id)])
                self.assertNotIn("stuck", dict(w.waiting()).values())


class TestStorage(unittest.TestCase):
    def setUp(self) -> None:
        self.home = self.enterContext(isolated_hermes_home(fresh=True))
        self.path = ledger.ledger_path()

    def test_only_decide_writes_the_owners_answer(self):
        import ast

        writers = []
        for root in (PLUGIN_ROOT / "src" / "factonio", PLUGIN_ROOT / "dashboard"):
            for path in root.rglob("*.py"):
                text = path.read_text(encoding="utf-8")
                if "decision.made" not in text:
                    continue
                for scope in ast.parse(text).body:
                    for node in ast.walk(scope):
                        if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "New":
                            args = [*node.args, *(k.value for k in node.keywords)]
                            if any(isinstance(v, ast.Constant) and v.value == "decision.made" for v in args):
                                writers.append((str(path.relative_to(PLUGIN_ROOT)), getattr(scope, "name", None)))
        self.assertEqual(writers, [("src/factonio/orchestrator/decisions.py", "decide")])

    def test_old_facts_are_not_subject_to_new_requirements_or_json_formatting(self):
        [first] = ledger.append("w", lambda _: [_note("one")])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO events SELECT 2,'e_123456789abc',stream,2,type,v,at,actor,id,key,? "
                       "FROM events WHERE seq=1", ('{ "old" : true }',))
        old = ledger.read("w")[1]
        self.assertEqual((old.cause, old.data), (first.id, {"old": True}))
        ledger.restore(ledger.back_up())
        self.assertEqual(ledger.read("w"), [first, old])

    def test_failure_after_yielding_a_proposal_preserves_the_exception_and_releases_the_lock(self):
        failure = sqlite3.OperationalError("rule failure")

        def build(events):
            yield _note("never stored")
            raise failure

        with self.assertRaises(sqlite3.OperationalError) as caught:
            ledger.append("w", build)
        self.assertIs(caught.exception, failure)
        self.assertEqual(ledger.append("w", lambda _: [_note("one")])[0].n, 1)

    def test_first_writers_share_one_history(self):
        with multiprocessing.get_context("fork").Pool(6) as pool:
            self.assertEqual(sum(pool.map(_start, range(12))), 1)
        self.assertEqual(len(ledger.read("factory")), 1)

    def test_replace_cannot_take_any_unique_field_with_recursion_off(self):
        [first] = ledger.append("w", lambda _: [ledger.New("note.recorded", "system", {"text": "a"}, key="k")])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA recursive_triggers=OFF")
            for conflict in ({"seq": first.seq}, {"id": first.id}, {"stream": "w"}, {"key": first.key}):
                values = {"seq": 2, "id": "e_123456789abc", "stream": "x", "key": None, **conflict}
                with self.subTest(conflict=conflict), self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT OR REPLACE INTO events SELECT :seq,:id,:stream,n,type,v,at,actor,cause,:key,data "
                               "FROM events WHERE seq=1", values)
        self.assertEqual(ledger.read("w"), [first])

    def test_cause_stays_in_stream_and_a_replay_does_not_spend_a_number(self):
        one = ledger.New("note.recorded", "worker", {"text": "first"}, key="a")
        [first] = ledger.append("repo:tools", lambda _: [one])
        two = ledger.New("note.recorded", "system", {"text": "next"}, cause=first.id)
        self.assertRaises(ValueError, ledger.append, "factory", lambda _: [two])
        replay, second = ledger.append("repo:tools", lambda _: [one, two])
        self.assertEqual((replay, second.n, second.cause), (first, 2, first.id))

    def test_each_value_is_cleaned_independently_but_keys_and_identifiers_survive(self):
        values = ["ghp_" + "a1B2" * 9, f"see {self.home}/notes", "runs/w/holdout/test.md"]
        safe = ["fix/issue-33", "t_02003456", "save-draft", "a" * 40]
        key = "runs/w/holdout/key"
        data = {"kind": "ci", key: [values, safe]}
        [saved] = ledger.append("w", lambda _: [ledger.New("observation.recorded", "worker", data)])
        self.assertNotIn(key, saved.data)
        [cleaned, identifiers] = next(v for k, v in saved.data.items() if k != "kind")
        self.assertEqual(identifiers, safe)
        self.assertEqual(cleaned[1], values[1])
        for index in (0, 2):
            self.assertNotIn(values[index], cleaned[index])

    def test_quoted_path_after_a_contraction_and_nested_scenario_references(self):
        text = "Don't use '/home/me/My Notes/plan.md', check /api/v2 instead."
        detail = "Read `runs/w/holdout/My File.md` before launching."
        for actor in ("owner", "orchestrator", "system", "worker"):
            data = {"text": text, "more": [{"detail": detail}]}
            [event] = ledger.append("w", lambda _, a=actor, d=data: [ledger.New("note.recorded", a, d)])
            self.assertEqual(event.data["text"], text)
            stored = event.data["more"][0]["detail"]
            self.assertNotIn("My File", stored)
            self.assertNotIn("before launching", stored)

    def test_backup_captures_wal_and_restore_waits_for_an_open_writer(self):
        ledger.append("w", lambda _: [_note("one")])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("SELECT * FROM events").fetchall()
            ledger.append("w", lambda _: [_note("two")])
            for suffix in ("", "-wal", "-shm"):
                self.assertEqual(Path(str(self.path) + suffix).stat().st_mode & 0o077, 0)
            copy = ledger.back_up()
            self.assertEqual(list((self.path.parent / "backups").iterdir()), [copy])
            db.execute("BEGIN IMMEDIATE")
            with patch.object(ledger.store, "_WAIT", 0.05):
                self.assertRaises(ledger.LedgerUnavailable, ledger.restore, copy)
                self.assertRaises(ledger.LedgerUnavailable, ledger.append, "w", lambda _: [])
        ledger.append("w", lambda _: [_note("three")])
        saved = ledger.restore(copy)
        self.assertEqual([e.data["text"] for e in ledger.read("w")], ["one", "two"])
        with closing(sqlite3.connect(saved)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone(), (3,))

    def test_restore_counts_divergent_events_and_refuses_a_swapped_file(self):
        ledger.append("w", lambda _: [_note("shared")])
        base = ledger.back_up()
        ledger.append("w", lambda _: [_note("left")])
        left = ledger.back_up()
        ledger.restore(base)
        ledger.append("w", lambda _: [_note("right")])
        shown = ledger.preview_restore(left)
        self.assertEqual(shown.lost, 1)
        base.replace(left)  # Different snapshot, same number of events to lose.
        self.assertRaises(ledger.LedgerUnavailable, ledger.restore, left, expected=shown)
        self.assertEqual([e.data["text"] for e in ledger.read("w")], ["shared", "right"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone(), ("wal",))

    def test_damaged_restore_binds_the_bytes_even_when_size_and_time_match(self):
        import os

        ledger.append("w", lambda _: [_note("one")])
        backup = ledger.back_up()
        self.path.write_bytes(b"first" * 1024)
        shown = ledger.preview_restore(backup)
        self.assertIsNone(shown.lost)
        stamp = self.path.stat().st_mtime_ns
        self.path.write_bytes(b"other" * 1024)
        os.utime(self.path, ns=(stamp, stamp))
        self.assertRaises(ledger.LedgerUnavailable, ledger.restore, backup, expected=shown)
        self.assertEqual(self.path.read_bytes(), b"other" * 1024)
        self.assertFalse(list(self.path.parent.glob("replaced-*.db")))

    def test_locks_unsafe_permissions_and_newer_schemas_are_not_damage(self):
        ledger.append("w", lambda _: [_note("one")])
        backup = ledger.back_up()
        shown = ledger.preview_restore(backup)

        def refused(reason):
            with self.assertRaisesRegex(ledger.LedgerUnavailable, reason):
                ledger.preview_restore(backup)
            with self.assertRaisesRegex(ledger.LedgerUnavailable, reason):
                ledger.restore(backup, expected=shown)
            self.assertFalse(list(self.path.parent.glob("replaced-*.db")))

        self.path.chmod(0o644)
        refused("permission")
        self.path.chmod(0o600)
        with closing(sqlite3.connect(self.path)) as db, patch.object(ledger.store, "_WAIT", 0.05):
            db.execute("BEGIN IMMEDIATE")
            refused("busy")
            db.rollback()
            db.execute("PRAGMA user_version=999")
        refused("newer")

    def test_future_backups_do_not_give_doctor_a_negative_age(self):
        ledger.append("w", lambda _: [_note("one")])
        with patch("time.time_ns", return_value=2100000000000000000):
            ledger.back_up()
        with patch("time.time_ns", return_value=2000000000000000000):
            self.assertIsNone(ledger.backup_age())
            ledger.back_up(daily=True)
            self.assertEqual(ledger.backup_age(), 0)

    def test_idle_open_connection_cannot_commit_to_the_replaced_file(self):
        ledger.append("w", lambda _: [_note("one")])
        copy = ledger.back_up()
        with closing(sqlite3.connect(self.path)) as stale:
            saved = ledger.restore(copy)
            with self.assertRaises(sqlite3.OperationalError):
                stale.execute("INSERT INTO events SELECT 2,'e_123456789abc',stream,2,type,v,at,actor,cause,key,data "
                              "FROM events WHERE seq=1")
                stale.commit()
        with closing(sqlite3.connect(saved)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone(), (1,))

    def test_a_backup_can_replace_a_lost_file_after_normal_reads(self):
        before = ledger.append("w", lambda _: [_note("one")])
        copy = ledger.back_up()
        self.assertEqual(ledger.read("w"), before)
        self.path.unlink()
        self.assertRaises(ledger.LedgerUnavailable, ledger.read, "w")
        ledger.restore(copy)
        self.assertEqual(ledger.read("w"), before)

    def test_bad_first_restore_does_not_make_a_new_home_look_damaged(self):
        self.assertRaises(ledger.LedgerUnavailable, ledger.restore, self.home / "absent.db")
        self.assertFalse(ledger.present())
        self.assertEqual(len(ledger.append("factory", lambda _: [_note("one")])), 1)

    def test_doctor_does_not_initialize_or_hide_lost_history(self):
        def line():
            report = run_doctor(PLUGIN_ROOT)
            [check] = [c for c in report["checks"] if c["name"] == "ledger"]
            return check["ok"], check["detail"]

        self.assertEqual(line(), (True, "not created yet"))
        self.assertFalse(self.path.exists())
        ledger.append("w", lambda _: [_note("a")])
        self.assertEqual(line(), (True, "present and readable"))
        self.path.unlink()
        ok, detail = line()
        self.assertFalse(ok)
        self.assertIn("restore", detail)
        self.assertNotIn(str(self.home), detail)
