"""The record is backed up every day the factory runs, and only the owner can put an older one back."""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from functools import cached_property

from factonio import ledger
from tests._promise_world import Work, World, world

HOUR = 3600
OPTIONS = [{"id": "a", "label": "Option a", "consequence": "Goes on."}, {"id": "b", "label": "Option b", "consequence": "Stops."}]


class BackupCase(unittest.TestCase):
    def setUp(self) -> None:
        self.w: World = self.enterContext(world())

    @cached_property
    def j(self) -> Work:
        return self.w.start()

    def ask(self, question: str) -> str:
        asked = self.w.tool("factonio_ask_owner", workstream=self.j.id, question=question, why="It matters.", options=OPTIONS,
                            recommended="a")
        self.assertTrue(asked["ok"], asked)
        return str(asked["question_id"])

    def open_questions(self) -> set[str]:
        return {a["pins"]["question"] for a in self.w.asks(self.j.id) if a["kind"] == "decide"}

    def backups(self) -> list[Path]:
        return sorted((ledger.ledger_path().parent / "backups").glob("ledger-*.db"))

    def age(self, hours: float) -> None:
        """Make every backup this old, by its name and by its file time."""
        for path in self.backups():
            at = time.time_ns() - int(hours * HOUR * 1e9)
            old = path.with_name(re.sub(r"^ledger-\d+-", f"ledger-{at}-", path.name))
            path.rename(old)
            os.utime(old, ns=(at, at))

    def events(self, path: Path) -> list[str]:
        """The events in a ledger file, read without the product."""
        with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            return [str(row[0]) for row in db.execute("SELECT id FROM events ORDER BY seq")]

    def hours(self) -> float:
        """The age of the newest backup, as doctor states it."""
        [stated] = re.findall(r"(-?\d+(?:\.\d+)?) hours", self.doctor()[0]["detail"])
        return float(stated)

    def doctor(self) -> tuple[dict[str, Any], str]:
        """The ledger check, and every warning as one text."""
        told = self.w.owner("doctor")
        [check] = [c for c in told["checks"] if c["name"] == "ledger"]
        return check, " ".join(told["warnings"])


class TestEveryDay(BackupCase):
    def test_a_tick_makes_one_backup_a_day(self) -> None:
        self.ask("First?")
        for hours, wanted in ((0.0, 1), (0.0, 1), (23.0, 1), (25.0, 2), (0.0, 2)):
            self.age(hours)
            self.w.tick()
            self.assertEqual(len(self.backups()), wanted, f"backups aged {hours} hours before the tick")
            self.age(0)
        for made in self.backups():
            self.assertEqual(self.events(made), self.events(ledger.ledger_path()))

    def test_a_backup_made_by_a_tick_can_be_put_back(self) -> None:
        first = self.ask("First?")
        self.w.tick()
        self.ask("Second?")
        self.assertEqual(self.w.owner_types("ledger", "restore", str(self.backups()[0]))["exit"], 0)
        self.assertEqual(self.open_questions(), {first})

    def test_nothing_is_made_before_there_is_a_record(self) -> None:
        self.w.tick()
        self.assertEqual((self.backups(), ledger.ledger_path().exists()), ([], False))
        self.assertNotIn("backup", self.doctor()[1])

    def test_ticks_at_the_same_time_make_one_backup(self) -> None:
        from hermes_cli.plugins import invoke_hook

        self.ask("First?")
        start = threading.Barrier(4)

        def tick() -> None:
            start.wait(10)
            invoke_hook("on_kanban_dispatch_tick", board=None, dry_run=False)
        before = set(threading.enumerate())
        for _ in range(4):
            threading.Thread(target=tick).start()
        deadline = time.monotonic() + 30
        while (left := set(threading.enumerate()) - before) and time.monotonic() < deadline:
            for thread in left:
                thread.join(1)
        self.assertEqual(left, set())
        self.assertEqual(len(self.backups()), 1)

    def test_a_damaged_record_is_not_backed_up_and_the_good_backup_stays(self) -> None:
        self.ask("First?")
        self.w.tick()
        [good] = self.backups()
        self.age(25)
        [good] = self.backups()
        kept = good.read_bytes()
        path = ledger.ledger_path()
        for extra in ("-wal", "-shm"):
            path.with_name(path.name + extra).unlink(missing_ok=True)
        path.write_bytes(b"not a database" * 400)
        self.w.tick()
        self.assertEqual([p.read_bytes() for p in self.backups()], [kept])
        self.assertFalse(self.doctor()[0]["ok"])

    def test_a_backup_from_the_future_does_not_stop_the_next_one(self) -> None:
        """The clock was wrong once. That must not switch backups off until it is that late."""
        self.ask("First?")
        self.w.tick()
        self.age(-1000)
        for _ in range(3):
            self.w.tick()
            self.assertEqual(len(self.backups()), 2, "one is made, and that one counts for the day")

    def test_a_backup_that_fails_does_not_stop_the_tick(self) -> None:
        self.ask("First?")
        folder = ledger.ledger_path().parent / "backups"
        folder.write_text("in the way")
        with self.w.messages(accepted=False):
            self.assertEqual(self.w.press(self.w.ask("decide", self.j.id, option="a"))[0], 201)
        with self.w.messages() as told, self.assertLogs(level="ERROR") as logged:
            self.w.tick()
        self.assertIn("backup", " ".join(logged.output).lower(), "it was tried")
        self.assertEqual(len(told), 1, "the answer that was still owed is delivered")
        self.assertIn("backup", self.doctor()[1].lower())

    def test_doctor_says_how_old_the_newest_backup_is(self) -> None:
        self.ask("First?")
        self.w.tick()
        for hours, warns in ((1, False), (47, False), (49, True)):
            self.age(hours)
            check, warnings = self.doctor()
            self.assertTrue(check["ok"], check)
            self.assertRegex(check["detail"], r"(?i)backup")
            self.assertAlmostEqual(self.hours(), hours, delta=0.1)
            self.assertEqual("backup" in warnings.lower(), warns, (hours, warnings))
        self.w.owner("ledger", "backup")
        self.assertEqual(len(self.backups()), 2)
        self.assertAlmostEqual(self.hours(), 0, delta=0.1, msg="the newest one counts, not the oldest")
        self.assertNotIn("backup", self.doctor()[1].lower())


class TestPuttingOneBack(BackupCase):
    def setUp(self) -> None:
        super().setUp()
        self.first = self.ask("First?")
        made = self.w.owner("ledger", "backup")
        self.assertEqual(made["exit"], 0, made)
        [self.backup] = self.backups()
        self.second, self.third = self.ask("Second?"), self.ask("Third?")

    def restore(self, typed: str | None = None) -> dict[str, Any]:
        return self.w.owner_types("ledger", "restore", str(self.backup), typed=typed)

    def test_the_owner_sees_what_is_lost_and_confirms_it(self) -> None:
        self.assertRegex(self.restore("no")["screen"], r"\b2 events?", "it names how many events are not in the backup")
        self.ask("Fourth?")
        done = self.restore()
        self.assertEqual(done["exit"], 0, done)
        self.assertRegex(done["screen"], r"\b3 events?")
        self.assertEqual(self.open_questions(), {self.first})
        self.ask("After it?")
        self.assertEqual(len(self.open_questions()), 2, "the record goes on from there")

    def test_what_was_replaced_is_kept(self) -> None:
        files, events = set(ledger.ledger_path().parent.rglob("*.db")), self.events(ledger.ledger_path())
        start, attempt, action, receipt, settled, *asked = ledger.read(self.j.id)
        self.assertEqual(start.type, "request.accepted")
        self.assertEqual([attempt.type, action.type, receipt.type, settled.type],
                         ["attempt.started", "action.requested", "observation.recorded", "action.settled"])
        self.assertEqual((attempt.cause, action.cause, receipt.cause, settled.cause), (start.id, attempt.id, action.id, action.id))
        self.assertEqual([e.type for e in asked], ["decision.asked"] * 3)
        self.assertEqual(events, [e.id for e in (start, attempt, action, receipt, settled, *asked)])
        self.restore()
        [kept] = set(ledger.ledger_path().parent.rglob("*.db")) - files
        self.assertEqual(self.events(kept), events)

    def test_anything_else_typed_changes_nothing(self) -> None:
        code = re.findall(r"Type (\S+) to confirm", self.restore("no")["screen"])[-1]
        for typed in ("", "yes", "restore", "x" * len(code), code[:-1], code[1:] + code[0]):
            with self.subTest(typed=typed):
                self.assertNotEqual(self.restore(typed)["exit"], 0)
        self.assertEqual(self.open_questions(), {self.first, self.second, self.third})

    def test_only_the_owner_puts_one_back(self) -> None:
        refused = self.w.owner("ledger", "restore", str(self.backup))
        self.assertNotEqual(refused["exit"], 0)
        self.assertRegex(refused["error"], r"(?i)owner")
        with self.w.as_worker(self.j.ready("build").id):
            for argv in (("ledger", "restore", str(self.backup)), ("ledger", "backup")):
                refused = self.w.owner(*argv)
                self.assertNotEqual(refused["exit"], 0)
                self.assertRegex(refused["error"], r"(?i)owner|worker")
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(self.open_questions(), {self.first, self.second, self.third})
        self.assertFalse([name for name in self.w.agent_tools() if "backup" in name or "restore" in name])

    def test_what_changed_after_it_was_shown_is_not_lost_unseen(self) -> None:
        """Another question arrives while the owner reads the confirmation: the count shown is no longer true."""
        late: list[str] = []
        done = self.w.owner_types("ledger", "restore", str(self.backup), meanwhile=lambda: late.append(self.ask("Meanwhile?")))
        self.assertNotEqual(done["exit"], 0, done)
        self.assertEqual(len(late), 1, "it arrived after the confirmation was shown")
        self.assertEqual(self.open_questions(), {self.first, self.second, self.third, *late})

    def test_a_file_that_is_no_backup_is_refused(self) -> None:
        bad = self.w.home / "bad.db"
        bad.write_bytes(b"not a database" * 400)
        for path in (bad, self.w.home / "missing.db"):
            with self.subTest(path=path.name):
                self.assertNotEqual(self.w.owner_types("ledger", "restore", str(path))["exit"], 0)
        self.assertEqual(self.open_questions(), {self.first, self.second, self.third})

    def test_a_lost_record_can_be_put_back(self) -> None:
        path = ledger.ledger_path()
        for extra in ("", "-wal", "-shm"):
            path.with_name(path.name + extra).unlink(missing_ok=True)
        self.assertEqual(self.restore()["exit"], 0)
        self.assertEqual(self.open_questions(), {self.first})

    def test_a_damaged_record_can_be_put_back(self) -> None:
        """What doctor tells the owner to do. Nobody can count what is lost then, so it says that instead of a number."""
        path = ledger.ledger_path()
        for extra in ("-wal", "-shm"):
            path.with_name(path.name + extra).unlink(missing_ok=True)
        path.write_bytes(b"not a database" * 400)
        self.assertFalse(self.doctor()[0]["ok"])
        for typed in ("", "yes"):
            self.assertNotEqual(self.restore(typed)["exit"], 0)
        self.assertEqual(path.read_bytes(), b"not a database" * 400)
        done = self.restore()
        self.assertEqual(done["exit"], 0, done)
        self.assertRegex(done["screen"], r"(?i)cannot be (read|counted)")
        self.assertEqual(self.open_questions(), {self.first})
        self.assertTrue(self.doctor()[0]["ok"])
        kept = [p for p in path.parent.rglob("*.db") if p != path and p.read_bytes() == b"not a database" * 400]
        self.assertEqual(len(kept), 1, "the damaged file is kept for someone who can read more of it")

    def test_side_files_of_a_lost_record_are_not_thrown_away(self) -> None:
        path = ledger.ledger_path()
        path.unlink()
        for kind in ("-wal", "-shm", "-journal"):
            with self.subTest(kind=kind):
                side = path.with_name(path.name + kind)
                side.write_bytes(b"the last events, perhaps")
                side.chmod(0o600)
                told = self.restore()
                self.assertNotEqual(told["exit"], 0)
                self.assertIn(side.name, told["error"])
                self.assertEqual("can hold events" in told["error"], kind == "-wal")
                self.assertRegex(told["error"], r"(?i)close every program.*move.*keep")
                self.assertNotRegex(told["error"], r"(?i)delete|remove")
                self.assertEqual((side.read_bytes(), path.exists()), (b"the last events, perhaps", False))
                side.rename(self.w.home / f"kept{kind}")
        self.assertEqual(self.restore()["exit"], 0, "what it said to do works")
        self.assertEqual(self.open_questions(), {self.first})

    def test_one_unreadable_event_does_not_block_the_way_back(self) -> None:
        with contextlib.closing(sqlite3.connect(ledger.ledger_path())) as db, db:
            db.execute("INSERT INTO events (id, stream, n, type, v, at, actor, cause, key, data) VALUES "
                       "('e_00000000000a', ?, 99, 'note.recorded', 1, '2026-12-30T00:00:00.000000Z', 'owner', NULL, NULL, '{')", (self.j.id,))
        self.assertFalse(self.doctor()[0]["ok"])
        self.assertEqual(self.restore()["exit"], 0)
        self.assertEqual(self.open_questions(), {self.first})


if __name__ == "__main__":
    unittest.main()
