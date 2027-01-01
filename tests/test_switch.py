"""The switch from the old Trail to the ledger, made once by the owner. Written by the reviewer: do not edit.

The plan, "The cutoff": everything is backed up and the backup is tried, the old Trail becomes a read-only archive, and the first event of
the new era is the owner's decision with what carries over. An old `trail.db` in its place means that nobody has switched yet.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import stat
import sys
import unittest
from pathlib import Path
from typing import Any, Iterator

from factonio import ledger
from factonio.ledger.events import TYPES
from tests._promise_world import World, _host, world

OLD = [("d_1", "start_workstream", "Kick off"), ("d_2", "spawn_build", "First try"), ("d_3", "land_change", "Landed")]
FILES = ("trail.db", "ledger.db", "repos.json")  # the board is Hermes's own file, elsewhere


class Killed(BaseException):
    """The process ended here."""


class _Kill:
    """Ends the product at its n-th change of a file below ``folder``. An audit hook cannot be taken away, only put to sleep."""
    left: int | None = None
    folder = ""
    installed = False

    @classmethod
    def hook(cls, event: str, args: tuple[Any, ...]) -> None:
        if cls.left is None or event not in ("os.rename", "os.link", "os.remove", "os.chmod", "sqlite3.connect", "open"):
            return
        if cls.folder not in str(args[0]) or event == "open" and not (isinstance(args[1], str) and set(args[1]) & set("wax+")):
            return
        cls.left -= 1
        if cls.left < 0:
            cls.left = None
            raise Killed(event, str(args[0]))

    @classmethod
    @contextlib.contextmanager
    def at(cls, n: int, folder: Path) -> Iterator[None]:
        if not cls.installed:
            sys.addaudithook(cls.hook)
            cls.installed = True
        cls.left, cls.folder = n, str(folder)
        try:
            yield
        finally:
            cls.left = None


def rows(path: Path) -> list[tuple[Any, ...]]:
    with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT id, decision, why FROM decisions ORDER BY id").fetchall()


def board() -> list[tuple[Any, ...]]:
    return list(_host(lambda kb, conn: [tuple(r) for r in conn.execute("SELECT id, tenant, title, status, assignee, body FROM tasks ORDER BY id")]))


class SwitchCase(unittest.TestCase):
    def old(self, *, live: str | None = None, **settings: str) -> World:
        """An installation as the version before left it: an old Trail, one finished and one archived Workstream, no ledger."""
        w: World = self.enterContext(world(**settings))
        for file in self.folder().glob("ledger.db*"):
            file.unlink()
        for file in self.folder().glob("trail.db*"):
            file.unlink()
        with contextlib.closing(sqlite3.connect(self.trail())) as db, db:
            db.execute("CREATE TABLE decisions (id TEXT PRIMARY KEY, decision TEXT, why TEXT)")
            db.executemany("INSERT INTO decisions VALUES (?, ?, ?)", OLD)

        def cards(kb: Any, conn: Any) -> None:
            for name, status in (("old-finished", "done"), (f"{w.slug}-set-value", "archived"), *((("old-live", live),) if live else ())):
                card = kb.create_task(conn, title="[build] From before", tenant=name, assignee="factonio", skills=["factonio:build"],
                                      body=f"- Repository: `{w.name}`\n")
                with conn:
                    conn.execute("UPDATE tasks SET status=? WHERE id=?", (status, card))

        _host(cards)
        return w

    def folder(self) -> Path:
        return ledger.ledger_path().parent

    def trail(self) -> Path:
        return self.folder() / "trail.db"

    def recorded(self) -> list[dict[str, Any]]:
        """Every event in the file itself: before the switch, Factonio refuses to read it."""
        file = self.folder() / "ledger.db"
        if not file.exists():
            return []
        with contextlib.closing(sqlite3.connect(file)) as db:
            return [{"seq": seq, "actor": actor, "type": kind, **json.loads(data)}
                    for seq, actor, kind, data in db.execute("SELECT seq, actor, type, data FROM events ORDER BY seq")]

    def eras(self) -> list[dict[str, Any]]:
        return [e for e in self.recorded() if e["type"] == "decision.made" and e["kind"] == "new_era"]

    def start(self, w: World) -> dict[str, Any]:
        return w.tool("factonio_start", repo=w.name, request="Set VALUE to 2.", mode="quick", title="Set value", body="Set VALUE to 2.")

    def assert_untouched(self, w: World, before: list[tuple[Any, ...]]) -> None:
        self.assertEqual(rows(self.trail()), OLD)
        self.assertTrue(self.trail().stat().st_mode & stat.S_IWUSR)
        self.assertEqual(board(), before)
        self.assertEqual(self.eras(), [])
        self.assertFalse(self.start(w).get("ok"), "nobody has switched")


class TestBeforeIt(SwitchCase):
    def test_nothing_starts_and_nothing_is_recorded(self) -> None:
        w = self.old()
        said = self.start(w)
        self.assertFalse(said.get("ok"))
        self.assertIn("hermes factonio ledger switch", said["error"], "it says what to do")
        w.tick()
        self.assertEqual(self.recorded(), [])
        with self.assertRaises(ledger.LedgerUnavailable):  # never "empty"
            ledger.histories(tuple(sorted(TYPES)))
        self.assertIn("hermes factonio ledger switch", str(w.owner("doctor")))

    def test_every_page_says_what_to_do(self) -> None:
        w = self.old()
        for page in ("/status", "/repos", "/v2/workstreams", "/v2/inbox", "/v2/trail", "/v2/insights", "/v2/work/active", "/v2/repos", "/v2/policy", "/v2/events"):
            with self.subTest(page):
                status, body = w.api("GET", page)
                self.assertEqual(status, 503)
                self.assertIn("hermes factonio ledger switch", str(body))
        status, body = w.api("GET", "/doctor")
        self.assertEqual(status, 200)
        self.assertIn("hermes factonio ledger switch", str(body))

    def test_a_new_installation_needs_none(self) -> None:
        w: World = self.enterContext(world())
        self.assertFalse(self.trail().exists())
        self.assertTrue(self.start(w)["ok"])
        said = w.owner_types("ledger", "switch")
        self.assertNotEqual(said["exit"], 0)
        self.assertEqual(self.eras(), [])


class TestTheSwitch(SwitchCase):
    def test_the_owner_sees_what_carries_over_and_confirms_it(self) -> None:
        w = self.old(merge_policy="auto")
        before = board()
        for typed in ("", "yes", "no"):
            shown = w.owner_types("ledger", "switch", typed=typed)
            self.assertNotEqual(shown["exit"], 0)
            self.assert_untouched(w, before)
        self.assertIn(w.name, shown["screen"])
        self.assertRegex(shown["screen"], r"(?i)merge.{0,12}auto")
        done = w.owner_types("ledger", "switch")
        self.assertEqual(done["exit"], 0, done)
        [era] = self.eras()
        self.assertEqual((era["seq"], era["actor"]), (1, "owner"), "it is the first thing on record, and the owner said it")
        [kept] = era["repositories"]
        self.assertEqual((kept["repo"], kept["merge_policy"]), (w.name, "auto"))
        self.assertIn("commands", era)

    def test_the_old_trail_becomes_an_archive_nobody_writes(self) -> None:
        w = self.old()
        done = w.owner_types("ledger", "switch")
        archive = Path(done["archive"])
        self.assertFalse(self.trail().exists())
        self.assertEqual(rows(archive), OLD)
        self.assertFalse(archive.stat().st_mode & 0o222)
        self.assertEqual(list(self.folder().glob("trail.db*")), [], "no side file stays behind")

    def test_everything_is_backed_up_first_and_the_backup_opens(self) -> None:
        w = self.old()
        before, settings = board(), (self.folder() / "repos.json").read_bytes()
        backup = Path(w.owner_types("ledger", "switch")["backup"])
        self.assertEqual(rows(backup / "trail.db"), OLD)
        self.assertEqual((backup / "repos.json").read_bytes(), settings)
        with contextlib.closing(sqlite3.connect(f"{(backup / 'kanban.db').as_uri()}?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT id, tenant, title, status, assignee, body FROM tasks ORDER BY id").fetchall(), before)

    def test_old_cards_are_left_alone_and_their_names_are_free(self) -> None:
        w = self.old(hosted=True, merge_policy="auto", publish_policy="auto")  # type: ignore[arg-type]
        before = board()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        w.tick()
        self.assertEqual(board(), before)
        self.assertEqual(w.api("GET", "/v2/workstreams")[1]["workstreams"], [])
        self.assertEqual(w.waiting(), [])
        j = w.start()
        self.assertEqual(j.id, f"{w.slug}-set-value", "work that was closed for the switch starts again from its issue")
        self.assertTrue(j.build(opens_pr=True)["ok"])
        j.review()
        w.tick()
        self.assertTrue(j.agent("land")["merged"])
        self.assertEqual([r for r in board() if r in before], before)

    def test_it_waits_for_work_in_progress_and_names_it(self) -> None:
        for status in ("ready", "running", "blocked", "triage"):
            with self.subTest(status=status):
                w = self.old(live=status)
                before = board()
                [card] = [r[0] for r in before if r[1] == "old-live"]
                said = w.owner_types("ledger", "switch")
                self.assertNotEqual(said["exit"], 0)
                self.assertIn(card, said["error"])
                self.assert_untouched(w, before)

    def test_only_the_owner_makes_it(self) -> None:
        w = self.old()
        before = board()
        for who in (w.owner, w.agent_types):
            said = who("ledger", "switch")
            self.assertNotEqual(said["exit"], 0)
            self.assertRegex(said["error"], r"(?i)owner")
        self.assertFalse([name for name in w.agent_tools() if "switch" in name])
        self.assert_untouched(w, before)

    def test_a_trail_that_cannot_be_read_is_not_thrown_away(self) -> None:
        w = self.old()
        damaged = b"not a database" * 99
        self.trail().write_bytes(damaged)
        side = self.trail().with_name("trail.db-wal")
        side.write_bytes(b"its last rows")
        said = w.owner_types("ledger", "switch", typed="no")
        self.assertNotEqual(said["exit"], 0)
        self.assertEqual((self.trail().read_bytes(), side.read_bytes()), (damaged, b"its last rows"))
        self.assertEqual(self.eras(), [])
        # The owner may go on without it. Nothing else would ever let them use Factonio again.
        said = w.owner_types("ledger", "switch")
        self.assertEqual(said["exit"], 0, said)
        self.assertIn("history is damaged", said["screen"])
        self.assertIn("could not be read well enough to tell what is waiting", said["screen"])
        kept = Path(said["archive"])
        self.assertEqual((kept.read_bytes(), kept.stat().st_mode & 0o222), (damaged, 0))
        self.assertEqual(kept.with_name(side.name).read_bytes(), b"its last rows")
        self.assertEqual((Path(said["backup"]) / "trail.db").read_bytes(), damaged)
        self.assertFalse(self.trail().exists() or side.exists())
        self.assertEqual(len(self.eras()), 1)
        self.assertEqual(w.owner_types("ledger", "switch-back")["exit"], 0)
        self.assertEqual(self.trail().read_bytes(), damaged)

    def test_a_second_time_changes_nothing(self) -> None:
        w = self.old()
        first = w.owner_types("ledger", "switch")
        again = w.owner_types("ledger", "switch")
        self.assertEqual(len(self.eras()), 1)
        self.assertEqual(rows(Path(first["archive"])), OLD)
        self.assertRegex(str(again), r"(?i)already")

    def test_ended_at_any_point_it_finishes_once(self) -> None:
        for n in range(200):
            w, over = self.old(), False
            with _Kill.at(n, self.folder()), contextlib.suppress(Killed):
                over = w.owner_types("ledger", "switch")["exit"] == 0
            w.tick()
            again = w.owner_types("ledger", "switch")
            self.assertTrue(again["exit"] == 0 or "already" in str(again).lower(), (n, again))
            self.assertEqual((len(self.eras()), self.trail().exists()), (1, False), n)
            archives = [p for p in self.folder().rglob("*.db") if p.name.startswith("trail") and not p.stat().st_mode & 0o222]
            self.assertEqual([rows(p) for p in archives], [OLD], n)
            self.assertTrue(self.start(w)["ok"], n)
            if over:
                self.assertGreater(n, 5, "the switch was really interrupted")
                return
        self.fail("it never finished")


class TestTheWayBack(SwitchCase):
    def test_until_something_landed(self) -> None:
        w = self.old(hosted=True, merge_policy="auto", publish_policy="auto")  # type: ignore[arg-type]
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        j = w.start()
        made = {e.id for e in ledger.read(j.id)}
        self.assertNotEqual(w.owner_types("ledger", "switch-back", typed="no")["exit"], 0)
        self.assertEqual(len(self.eras()), 1)
        back = w.owner_types("ledger", "switch-back")
        self.assertEqual(back["exit"], 0, back)
        self.assertEqual(rows(self.trail()), OLD)
        self.assertTrue(self.trail().stat().st_mode & stat.S_IWUSR, "the version before can write it again")
        self.assertFalse(self.start(w).get("ok"))
        kept = Path(back["replaced"])
        with contextlib.closing(sqlite3.connect(f"{kept.as_uri()}?mode=ro", uri=True)) as db:
            self.assertLessEqual(made, {r[0] for r in db.execute("SELECT id FROM events")}, "nothing that was recorded is lost")

    def test_not_after_something_landed(self) -> None:
        w = self.old(hosted=True, merge_policy="auto", publish_policy="auto")  # type: ignore[arg-type]
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        j = w.start()
        self.assertTrue(j.build(opens_pr=True)["ok"])
        j.review()
        w.tick()
        self.assertTrue(j.agent("land")["merged"])
        said = w.owner_types("ledger", "switch-back")
        self.assertNotEqual(said["exit"], 0)
        self.assertRegex(said["error"], r"(?i)landed")
        self.assertEqual(len(self.eras()), 1)
        self.assertFalse(self.trail().exists())


if __name__ == "__main__":
    unittest.main()
