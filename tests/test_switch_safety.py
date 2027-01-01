"""Additional offline cutoff checks. Run with python3 -B -m unittest tests.switch_safety."""

import errno
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from factonio import ledger
from factonio.harness.approval import load_approval_snapshot
from tests._env import PLUGIN_ROOT, isolated_hermes_home
from tests._promise_world import World, _host, world
from tests.test_promises import _harness
from tests.test_switch import OLD, Killed, SwitchCase, board


class TestSafety(SwitchCase):
    def add_trail(self):
        with closing(sqlite3.connect(self.trail())) as db, db:
            db.execute("CREATE TABLE decisions (id TEXT PRIMARY KEY, decision TEXT, why TEXT)")
            db.executemany("INSERT INTO decisions VALUES (?, ?, ?)", OLD)

    def test_no_write_before_the_switch_or_hidden_name_in_the_offer(self):
        w = self.old()
        with self.assertRaisesRegex(ledger.LedgerUnavailable, "ledger switch"):
            ledger.append("other", lambda _: [ledger.New("note.recorded", "system", {"text": "early"})])
        path = self.folder() / "repos.json"
        data = json.loads(path.read_text())
        data[w.slug]["default_branch"] = "holdout/never-display-me.md"
        path.write_text(json.dumps(data))
        def move():
            data[w.slug]["default_branch"] = "holdout/a-different-private-file.md"
            path.write_text(json.dumps(data))

        result = w.owner_types("ledger", "switch", meanwhile=move)
        self.assertNotEqual(result["exit"], 0)
        self.assertNotIn("never-display-me", str(result))
        self.assertFalse(ledger.ledger_path().exists())
        result = w.owner_types("ledger", "switch")
        self.assertEqual(result["exit"], 0, result)
        self.assertNotIn("a-different-private-file", str((result, self.eras())))

    def test_sidebar_uses_the_same_number_of_snapshots_after_the_switch(self):
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)

        def reads(count):
            with patch.object(ledger.store, "_snapshot", wraps=ledger.store._snapshot) as snapshot:
                self.assertEqual(len(w.api("GET", "/v2/workstreams")[1]["workstreams"]), count)
            return snapshot.call_count

        for i in range(2):
            w.start(title=f"Job {i}")
        small = reads(2)
        self.assertGreater(small, 0)
        self.assertLessEqual(small, 21)
        for i in range(2, 8):
            w.start(title=f"Job {i}")
        self.assertEqual(reads(8), small)

    def test_another_board_cannot_hide_work_or_resurrect_old_cards(self):
        from factonio.foundation import store_kanban as kb
        w = self.old()
        original = kb.resolve_kanban_db_path()
        other = original.with_name("other.db")
        with closing(sqlite3.connect(original)) as db, closing(sqlite3.connect(other)) as second, second:
            db.backup(second)
            second.execute("INSERT INTO tasks (id, title, status, assignee, created_at) VALUES ('t_more', 'One more', 'done', 'factonio', ?)",
                           (int(time.time()) + 60,))
            second.execute("UPDATE tasks SET status='running'")
        with patch.object(kb, "board_slugs", return_value=["other"]), patch.object(
                kb, "resolve_kanban_db_path", side_effect=lambda board=None: other if board == "other" else original):
            self.assertNotEqual(w.owner_types("ledger", "switch")["exit"], 0)
            with closing(sqlite3.connect(other)) as db, db:
                db.execute("UPDATE tasks SET status='done'")
            result = w.owner_types("ledger", "switch")
            self.assertEqual(result["exit"], 0, result)
            self.assertEqual(len(list(Path(result["backup"]).glob("kanban*.db"))), 2)
            with closing(kb.open_kanban_ro(other, strict=True)) as db:
                self.assertEqual(db.execute("SELECT id FROM tasks").fetchall(), [])

    def listed(self, w):
        return [s["workstream"] for s in w.api("GET", "/v2/workstreams")[1]["workstreams"]]

    def test_a_finished_card_stays_when_hermes_prunes_its_events(self):
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        j = w.start()
        self.assertTrue(j.build()["ok"])
        shown = w.api("GET", f"/v2/workstreams/{j.id}")[1]

        def prune(kb, conn):
            with conn:
                conn.execute("UPDATE task_events SET created_at = created_at - 3600")
            return kb.gc_events(conn, older_than_seconds=60)

        self.assertGreater(_host(prune), 0)
        self.assertEqual(self.listed(w), [j.id])
        after = w.api("GET", f"/v2/workstreams/{j.id}")[1]
        for part in ("status", "units", "actions"):
            self.assertEqual(after[part], shown[part], part)

    def test_deleted_cards_and_a_compacted_board_confuse_nothing(self):
        w = self.old()

        def age(kb, conn):
            with conn:
                conn.execute("UPDATE tasks SET created_at = created_at - 3600")

        def drop_newest(kb, conn):
            [card] = conn.execute("SELECT id FROM tasks ORDER BY rowid DESC LIMIT 1").fetchone()
            self.assertTrue(kb.delete_task(conn, card))

        _host(age)
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        _host(drop_newest)  # the next Card gets its row number
        j = w.start()
        self.assertEqual(self.listed(w), [j.id])
        _host(lambda kb, conn: conn.execute("VACUUM"))
        self.assertEqual(self.listed(w), [j.id])

    def test_a_key_from_before_never_brings_an_old_card_back(self):
        from factonio.config.config import kanban_spawn_lock
        from factonio.foundation import store_kanban as kb
        w = self.old()

        def keep_key(_, conn):
            with conn:
                conn.execute("UPDATE tasks SET idempotency_key='issue-7' WHERE status='done'")

        _host(keep_key)
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        j, before = w.start(), board()
        recorded = ledger.read(j.id)
        for tool, text in (("factonio_spawn_build", "body"), ("factonio_spawn_design", "brief")):
            said = w.tool(tool, repo=w.name, workstream=j.id, title="Again", idempotency_key="issue-7", **{text: "Set VALUE to 3."})
            self.assertFalse(said.get("ok"), said)
            self.assertIn("before the switch", said["error"], tool)
            self.assertEqual(ledger.read(j.id), recorded, tool)
        path = kb.resolve_kanban_db_path()
        with kanban_spawn_lock(path), kb.open_board(None) as conn:
            make = dict(workstream=j.id, title="[build] Again", assignee="factonio", skills=["factonio:build"])
            with self.assertRaisesRegex(kb.CardCreationRefused, "before the switch"):
                kb.create_workstream_task(conn, idempotency_key="issue-7", **make)
            self.assertEqual(board(), before)
            new = kb.create_workstream_task(conn, idempotency_key="issue-8", **make)
            self.assertEqual(kb.create_workstream_task(conn, idempotency_key="issue-8", **make), new, "a new key still replays")
        self.assertEqual(kb.find_idempotent_task(path, "issue-8"), new)

    def test_a_card_of_the_same_second_is_told_by_its_place(self):
        w = self.old()
        with patch("time.time", return_value=int(time.time())):
            self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
            j = w.start()
            self.assertEqual(self.listed(w), [j.id])

    def test_loss_without_even_a_lock_is_not_first_use(self):
        w = self.enterContext(world())
        j = w.start()
        before = board()
        copy = ledger.back_up()
        path = ledger.ledger_path()
        path.unlink()
        path.with_suffix(".lock").unlink()
        for response in (self.start(w), w.owner("pause", j.id), w.owner_types("resume", j.id),
                         w.owner("land-change", w.name, "1", "--expected-head-sha", "a" * 40)):
            self.assertIn(f"`hermes factonio ledger restore {copy.name}`", response["error"])  # the pages would hide a path
        w.tick()
        self.assertFalse(path.exists())
        self.assertEqual(board(), before)
        self.assertEqual(w.owner_types("ledger", "restore", copy.name)["exit"], 0)
        self.assertTrue(ledger.read(j.id))

    def test_open_actions_and_cards_are_all_named(self):
        w = self.enterContext(world())
        pending = ledger.append("one", lambda _: [ledger.New("action.requested", "system", {"kind": "tell_session"}) for _ in range(2)])
        self.add_trail()
        card = _host(lambda kb, db: kb.create_task(db, title="Busy", assignee="factonio"))
        before = board()
        w.tick()
        result = w.owner_types("ledger", "switch")
        for identity in [e.id for e in pending] + [card]:
            self.assertIn(identity, result["error"])
        self.assert_untouched(w, before)

    def test_a_paused_workstream_is_named_as_the_owner_knows_it(self):
        w = self.enterContext(world())
        j = w.start()
        self.assertEqual(w.owner_types("pause", j.id)["exit"], 0)
        self.add_trail()
        said = w.owner_types("ledger", "switch")
        self.assertIn(f"[pause] {j.id} (Card t_", said["error"])

    def test_a_refused_switch_or_a_first_write_that_failed_leaves_every_page_usable(self):
        """An empty guard file must not lock out a page that reads the record twice."""
        for how in ("refused", "interrupted"):
            with self.subTest(how=how), world() as w:
                if how == "refused":
                    self.assertIn("needs no switch", w.owner_types("ledger", "switch")["error"])
                else:
                    with patch.object(ledger.store, "_initialize", side_effect=OSError("disk full")), self.assertRaises(ledger.LedgerUnavailable):
                        ledger.append("other", lambda _: [ledger.New("note.recorded", "system", {"text": "first"})])
                self.assertEqual(ledger.ledger_path().with_suffix(".lock").stat().st_size, 0)
                began = time.monotonic()
                for page in ("/status", "/v2/workstreams", "/v2/inbox"):
                    self.assertEqual(w.api("GET", page)[0], 200, page)
                self.assertLess(time.monotonic() - began, 4, "nobody waited for a lock")
                self.assertTrue(w.start().build()["ok"])

    def test_the_audit_knows_the_switch(self):
        from factonio.trail import audit_trail_evidence
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        self.assertEqual(audit_trail_evidence()["findings"], [])
        self.assertEqual(w.api("GET", "/v2/inbox")[1]["summary"]["audit_count"], 0)

    def test_a_policy_changed_during_confirmation_is_not_imported(self):
        w = self.old()
        path = self.folder() / "repos.json"
        changed = json.loads(path.read_text())
        changed[w.slug]["merge_policy"] = "auto"
        result = w.owner_types("ledger", "switch", meanwhile=lambda: path.write_text(json.dumps(changed)))
        self.assertNotEqual(result["exit"], 0)
        self.assertTrue(self.trail().exists())
        self.assertEqual(self.eras(), [])

    def test_interrupted_return_preserves_the_new_history(self):
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        j = w.start()
        made = {e.id for e in ledger.read(j.id)}
        unlink = Path.unlink

        def stop(path, *args, **kwargs):
            if path == ledger.ledger_path():
                raise OSError("stopped after returning the Trail")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", stop):
            self.assertNotEqual(w.owner_types("ledger", "switch-back")["exit"], 0)
        self.assertTrue(self.trail().exists())
        self.assertFalse(self.start(w).get("ok"))
        done = w.owner_types("ledger", "switch-back")
        self.assertEqual(done["exit"], 0, done)
        with closing(sqlite3.connect(done["replaced"])) as db:
            self.assertLessEqual(made, {r[0] for r in db.execute("SELECT id FROM events")})
        self.assertFalse(ledger.ledger_path().exists())

    def interrupted(self, w, step):
        """Ended right before ``step(path)`` is true of a file that is moved."""
        rename = Path.rename

        def stop(path, target):
            if step(path):
                raise Killed
            return rename(path, target)

        with patch.object(Path, "rename", stop), self.assertRaises(Killed):
            w.owner_types("ledger", "switch")

    def test_after_an_interruption_it_takes_what_holds_now(self):
        w = self.old()
        self.interrupted(w, lambda path: path == self.trail())
        self.assertTrue(self.trail().exists())
        path = self.folder() / "repos.json"
        data = json.loads(path.read_text())
        data[w.slug]["merge_policy"] = "auto"
        path.write_text(json.dumps(data))
        _host(lambda kb, conn: kb.create_task(conn, title="Somebody's own", assignee="somebody"))
        done = w.owner_types("ledger", "switch")
        self.assertEqual(done["exit"], 0, done)
        [era] = self.eras()
        self.assertEqual([r["merge_policy"] for r in era["repositories"]], ["auto"])
        self.assertTrue(Path(done["backup"]).is_dir())
        self.assertTrue(w.start().id)

    def test_a_trail_that_comes_back_never_costs_the_new_record(self):
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        j = w.start()
        made = ledger.read(j.id)
        self.add_trail()
        with closing(sqlite3.connect(self.trail())) as db, db:
            db.execute("INSERT INTO decisions VALUES ('d_late', 'build', 'the version before ran again')")
        for action in ("switch", "switch-back"):
            said = w.owner_types("ledger", action)
            self.assertNotEqual(said["exit"], 0, action)
        self.assertIn("move that file away", w.owner_types("ledger", "switch")["error"])
        self.assertTrue(self.trail().exists())
        self.trail().unlink()
        self.assertEqual(ledger.read(j.id), made)

    def test_not_while_nobody_knows_whether_it_landed(self):
        w = self.old(hosted=True)
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        j = w.start()
        self.assertTrue(j.build(opens_pr=True)["ok"])
        j.review()
        w.landing_dies("before")
        w.owner_dies(*j.landing())
        said = w.owner_types("ledger", "switch-back")
        self.assertNotEqual(said["exit"], 0)
        self.assertIn("may have landed", said["error"])

    def test_a_board_that_moved_keeps_its_old_cards_apart(self):
        from factonio.foundation import store_kanban as kb
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        here, there = kb.resolve_kanban_db_path(), kb.resolve_kanban_db_path().with_name("moved.db")
        with closing(sqlite3.connect(here)) as db, closing(sqlite3.connect(there)) as copy, copy:
            db.backup(copy)
            copy.execute("INSERT INTO tasks (id, title, status, assignee, created_at) VALUES ('t_new', 'New', 'ready', 'factonio', ?)", (int(time.time()) + 60,))
        with closing(kb.open_kanban_ro(there, strict=True)) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM tasks")], ["t_new"])

    def test_failed_comparison_stops_before_publication(self):
        w = self.old()
        before = board()
        with patch("factonio.ledger.store.filecmp.cmp", return_value=False):
            self.assertNotEqual(w.owner_types("ledger", "switch")["exit"], 0)
        self.assert_untouched(w, before)

    def test_grants_need_approval_again_and_can_be_revoked(self):
        w = self.enterContext(world())
        _harness(w, "python3 -m unittest")
        self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
        approved = load_approval_snapshot()
        self.assertTrue(approved)
        self.add_trail()
        result = w.owner_types("ledger", "switch")
        self.assertEqual(result["exit"], 0, result)
        self.assertIn("approve every project's commands again", result["screen"])
        with closing(sqlite3.connect(Path(result["backup"]) / "ledger.db")) as db:
            self.assertGreater(db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        self.assertEqual(load_approval_snapshot(), {})
        self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
        self.assertEqual(load_approval_snapshot().keys(), approved.keys())
        self.assertEqual(w.owner_types("harness", "approve", w.name, "--revoke")["exit"], 0)
        self.assertEqual(load_approval_snapshot(), {})

    def test_install_backs_up_before_touching_the_profile(self):
        w = self.enterContext(world())
        w.start()
        with patch("hermes_cli.profiles.profile_exists", side_effect=RuntimeError("reached installer")):
            with self.assertRaisesRegex(RuntimeError, "reached installer"):
                w.owner("init")
        self.assertEqual(len(list((self.folder() / "backups").glob("ledger-*.db"))), 1)

    def test_waits_without_cards_are_part_of_confirmation(self):
        for kind in ("plan", "reviewed", "rejected"):
            with self.subTest(kind=kind), world(hosted=kind != "plan") as w:
                if kind == "plan":
                    self.assertTrue(w.owner_types("plan", "policy", w.name, "--set", "ask")["ok"])
                    j = w.start(mode="feature")
                    j.define()
                else:
                    j = w.start()
                    j.build(opens_pr=True)
                    j.review(code="reject" if kind == "rejected" else "pass")
                w.tick()
                self.assertTrue(w.waiting())
                self.add_trail()
                result = w.owner_types("ledger", "switch")
                self.assertEqual(result["exit"], 0, result)
                shown = result["screen"].split("Repositories")[0]
                self.assertIn(j.id, shown)
                self.assertIn(kind, shown)
                self.assertIn("will not carry over", shown)
                self.assertIn(result["archive"], shown)
                if kind != "plan":
                    self.assertIn("PR #41", shown)
                self.assertEqual(w.waiting(), [])

    def test_named_old_work_is_not_reported_missing(self):
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        for args in (("status", "--workstream"), ("pause",), ("archive",)):
            with self.subTest(args=args):
                self.assertIn("from before the switch", str(w.owner_types(*args, "old-finished")))
        j = w.start()
        self.assertEqual(w.owner("status", "--workstream", j.id)["exit"], 0)

    def test_owner_can_put_old_cards_away_without_git_or_a_record(self):
        w = self.old(live="ready")
        original = self.trail().read_bytes()
        for cmd in (w.agent_types, w.owner):
            self.assertNotEqual(cmd("archive", "old-live")["exit"], 0)
        self.assertIn("hermes factonio archive old-live", w.owner_types("ledger", "switch")["error"])
        with patch("subprocess.Popen", side_effect=AssertionError("no Git")):
            archived = w.owner_types("archive", "old-live")
        self.assertEqual(archived["exit"], 0, archived)
        self.assertEqual([r[3] for r in board() if r[1] == "old-live"], ["archived"])
        self.assertEqual(self.trail().read_bytes(), original)
        self.assertFalse(ledger.ledger_path().exists())
        self.assertFalse(self.start(w).get("ok"))
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)

    def test_late_trail_even_with_no_new_events(self):
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        self.add_trail()
        _host(lambda k, c: k.create_task(c, title="Board moved", assignee="other"))
        for action in ("switch", "switch-back"):
            refusal = w.owner_types("ledger", action)
            self.assertNotEqual(refusal["exit"], 0, action)
            self.assertIn(str(self.trail()), refusal["error"])
        self.trail().rename(self.folder() / "late.db")
        self.assertEqual(w.owner_types("ledger", "switch-back")["exit"], 0)
        self.assertEqual(self.trail().read_bytes(), (self.folder() / "late.db").read_bytes())

    def test_first_backup_survives_a_changed_board(self):
        w = self.enterContext(world())
        original = ledger.append("prior", lambda _: [ledger.New("note.recorded", "system", {"text": "keep"}) for _ in range(12)])
        self.add_trail()
        self.interrupted(w, lambda path: path == self.trail())
        _host(lambda k, c: k.create_task(c, title="Board moved", assignee="other"))
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        self.assertEqual(w.owner_types("ledger", "switch-back")["exit"], 0)
        self.assertEqual([r["type"] for r in self.recorded()], [e.type for e in original])

    def test_era_backup_is_immediate_and_recoverable(self):
        w = self.enterContext(world())
        ledger.append("other", lambda _: [ledger.New("note.recorded", "system", {"text": "prior"})])
        previous = ledger.back_up()
        self.add_trail()
        result = w.owner_types("ledger", "switch")
        self.assertEqual(result["exit"], 0, result)
        self.assertNotEqual(ledger.back_up(daily=True), previous)
        copy = Path(result["snapshot"])
        self.assertEqual(ledger.back_up(daily=True), copy)
        self.assertIn("different era", w.owner_types("ledger", "restore", str(previous))["error"])
        ledger.ledger_path().unlink()
        self.assertIn(copy.name, self.start(w)["error"])
        with self.assertRaisesRegex(ledger.LedgerUnavailable, "different era"):
            ledger.restore(previous)
        self.assertEqual(w.owner_types("ledger", "restore", str(copy))["exit"], 0)
        self.assertEqual(w.owner_types("ledger", "switch-back")["exit"], 0)
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        self.assertIn("different era", w.owner_types("ledger", "restore", str(copy))["error"])
        ledger.ledger_path().unlink()
        ledger.backup_age()
        for path in (self.folder() / "backups").glob("*.db"):
            if path not in (previous, copy):
                path.unlink()
        self.assertIn("no checked local backup", self.start(w)["error"])

    def test_missing_and_empty_trail(self):
        for state in ("missing", "empty"):
            with self.subTest(state=state):
                w = self.old()
                if state == "empty":
                    self.trail().write_bytes(b"")
                else:
                    self.trail().unlink()
                result = w.owner_types("ledger", "switch")
                self.assertEqual(result["exit"], 0, result)
                self.assertIn(state, result["screen"])
                self.assertIn("could not be read", result["screen"])
                if state == "empty":
                    self.assertEqual(Path(result["archive"]).read_bytes(), b"")
                self.assertTrue(w.start().id)

    def test_locks_and_rechecks_every_board(self):
        from factonio.foundation import store_kanban as kb
        w = self.old()
        a = kb.resolve_kanban_db_path()
        b = a.with_name("other.db")
        with closing(sqlite3.connect(a)) as db, closing(sqlite3.connect(b)) as other:
            db.backup(other)
        held = []
        backup = ledger.store.Cutoff._backup

        def intervene(state, *args):
            backup(state, *args)
            held.extend(kb.holds_spawn_lock(path) for path in (a, b))
            with closing(sqlite3.connect(b)) as db, db:
                db.execute("UPDATE tasks SET status='ready'")

        with patch.object(kb, "board_slugs", return_value=["other"]), patch.object(
                kb, "resolve_kanban_db_path", side_effect=lambda board=None: b if board == "other" else a), patch.object(
                    ledger.store.Cutoff, "_backup", intervene):
            result = w.owner_types("ledger", "switch")
        self.assertEqual(held, [True, True])
        self.assertNotEqual(result["exit"], 0)
        self.assertTrue(self.trail().exists())

    def test_back_names_unfinished_work(self):
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        j = w.start()
        ledger.append("outside", lambda _: [ledger.New("action.requested", "system", {"kind": "publish"})])
        said = w.owner_types("ledger", "switch-back", typed="no")["screen"]
        self.assertIn(j.id, said)
        self.assertIn("ready", said)
        self.assertIn("outside: Publication is unconfirmed", said)

    def test_full_disk_names_the_problem(self):
        w = self.old()
        with patch.object(ledger.store.Cutoff, "_backup", side_effect=OSError(errno.ENOSPC, "no space")):
            self.assertIn("disk is full", w.owner_types("ledger", "switch")["error"])
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)

    def test_future_card_does_not_hide_a_new_board(self):
        from hermes_cli.kanban_db_connect import connect_closing
        w = self.old()

        def future(_, conn):
            with conn:
                conn.execute("UPDATE tasks SET created_at=created_at+36000")

        _host(future)
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        with patch.dict(os.environ, HERMES_KANBAN_DB=str(w.home / "new.db")):
            with connect_closing():
                pass
            j = w.start()
            self.assertEqual(self.listed(w), [j.id])


NAMES = ("add-password-reset", "token-refresh", "cookie-banner", "secret-santa", "access-key-list")


def _unpack(home, name):
    with zipfile.ZipFile(PLUGIN_ROOT / "tests/fixtures/switch" / name) as z:
        for entry in z.namelist():
            z.extract(entry, home)


class TestReturn(SwitchCase):
    def test_running_card_can_be_reclaimed(self):
        w = self.old(live="running")
        card = next(r[0] for r in board() if r[1] == "old-live")
        for args in (("ledger", "switch"), ("archive", "old-live")):
            self.assertIn(f"hermes kanban reclaim {card}", w.owner_types(*args)["error"])
        self.assertTrue(_host(lambda kb, db: kb.reclaim_task(db, card)))
        self.assertEqual(w.owner_types("archive", "old-live")["exit"], 0)
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)

    def test_bounded_board_lock(self):
        import fcntl
        import threading
        from factonio.foundation import store_kanban as kb
        w = self.old()
        path = kb.resolve_kanban_db_path()
        with path.with_name(path.name + ".factonio-spawn.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            release = threading.Timer(14, lambda: fcntl.flock(lock, fcntl.LOCK_UN))
            release.start()
            try:
                start = time.monotonic()
                r = w.owner_types("ledger", "switch")
                self.assertIn("Waiting for another process", r["screen"])
                self.assertIn("still holds a lock", r["error"])
                self.assertLess(time.monotonic() - start, 13)
            finally:
                release.cancel()
                release.join()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)

    def test_unfamiliar_and_design_are_named_without_a_filter_collision(self):
        with isolated_hermes_home(fresh=True) as home:
            w = World(home, "local/app", None)
            _unpack(home, "6-wait.zip")
            with closing(sqlite3.connect(self.trail())) as db, db:
                db.executemany("INSERT INTO decisions(id,ts,workstream,decision,result) VALUES (?,CURRENT_TIMESTAMP,?,?,?)", [
                    ("d_design", "screen", "spawn_design", "spawned"), ("d_misc", "other", "future_decision", "new")])
            r = w.owner_types("ledger", "switch")
            self.assertEqual(r["exit"], 0, r)
            self.assertIn("screen: A design needs approval.", r["screen"])
            self.assertIn("other: This Workstream is not recorded as finished.", r["screen"])

    def test_the_owner_reads_settings_and_no_data_format(self):
        w = self.old(merge_policy="auto")
        screen = w.owner_types("ledger", "switch")["screen"]
        [line] = [x for x in screen.splitlines() if x.strip().startswith(w.name + ":")]
        for words in ("merge policy auto", "publish policy ask", "plan approval ", "design approval ", "max retries ", "reviewers: "):
            self.assertIn(words, line)
        self.assertNotRegex(screen, r'[{}\[\]]|": ')

    def test_only_new_work_brings_a_finished_workstream_back(self):
        """A copy of a real Trail named 34 finished Workstreams: somebody had added a note, or a check ran again after the merge."""
        land = [("publish_change", "published", 81), ("land_change", "merged", 81)]
        cases = {"noted": [*land, ("merge_pr81_part_a", "adopted", 81), ("ci_flake_rerun", "adopted", None)],
                 "checked-again": [*land, ("change_gate", "blocked", 81), ("change_gate", "ready", 81), ("mechanical_verify", "fail", 81)],
                 "archived": [("odd", "new", None), ("archive_workstream", "archived", None), ("note", "adopted", None)],
                 "build-after": [*land, ("spawn_build", "spawned", None)], "define-after": [*land, ("start_workstream", "spawned", None)],
                 "pr-after": [*land, ("publish_change", "published", 82)], "never-ended": [("note", "adopted", None)]}
        with isolated_hermes_home(fresh=True) as home:
            w = World(home, "local/app", None)
            _unpack(home, "6-wait.zip")
            rows = [(f"d_{name}{i}", name, name, kind, result, json.dumps({"change_id": pr} if pr else {}))
                    for name, steps in cases.items() for i, (kind, result, pr) in enumerate(steps)]
            with closing(sqlite3.connect(self.trail())) as db, db:
                db.executemany("INSERT INTO decisions(id,ts,workstream,repo_slug,decision,result,evidence_json) "
                               "VALUES (?,CURRENT_TIMESTAMP,?,?,?,?,?)", rows)
            self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
            named = {row["workstream"] for row in self.eras()[0]["waiting"]} & set(cases)
            self.assertEqual(named, {"build-after", "define-after", "pr-after", "never-ended"})

    def test_delivery_matches_the_project_and_change_even_without_a_name(self):
        with isolated_hermes_home(fresh=True) as home:
            w = World(home, "local/app", None)
            _unpack(home, "6-wait.zip")
            with closing(sqlite3.connect(self.trail())) as db, db:
                db.executemany("INSERT INTO decisions(id,ts,workstream,repo_slug,decision,result,evidence_json) "
                               "VALUES (?,CURRENT_TIMESTAMP,?,?,?,?,?)", [
                    ("d_a", "already-landed", "app", "publish_change", "published", '{"change_id":73}'),
                    ("d_b", "different-repo", "lib", "publish_change", "published", '{"change_id":73}'),
                    ("d_c", "", "app", "merge_pr", "merged", '{"pr_number":73}'),
                    ("d_d", "also-delivered", "app", "publish_change", "published", '{"change_id":74}'),
                    ("d_e", "delivery", "app", "land_change", "merged", '{"change_id":74}')])
            r = w.owner_types("ledger", "switch")
            self.assertEqual(r["exit"], 0, r)
            self.assertIn("different-repo PR #73", r["screen"])
            self.assertNotIn("already-landed", r["screen"])
            self.assertNotIn("also-delivered", r["screen"])

    def test_ledger_lock_notice(self):
        import fcntl
        w = self.old()
        with ledger.ledger_path().with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            r = w.owner_types("ledger", "switch")
            self.assertIn("Waiting for another process", r["screen"])
            self.assertIn("busy", r["error"])

    def test_lost_after_return(self):
        w = self.old()
        for action in ("switch", "switch-back"):
            self.assertEqual(w.owner_types("ledger", action)["exit"], 0)
        self.trail().unlink()
        self.assertIn("hermes factonio ledger switch", self.start(w)["error"])
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        self.assertTrue(self.start(w)["ok"])

    def test_return_interrupted_before_publication(self):
        w = self.old()
        first = w.owner_types("ledger", "switch")
        rename = Path.rename

        def stop(path, target):
            if target == self.trail():
                raise Killed
            return rename(path, target)

        with patch.object(Path, "rename", stop), self.assertRaises(Killed):
            w.owner_types("ledger", "switch-back")
        for _ in range(2):
            self.assertEqual(ledger.back_up(daily=True), Path(first["snapshot"]))
        self.assertEqual(w.owner_types("ledger", "restore", first["snapshot"])["exit"], 0)
        self.assertEqual(w.owner_types("ledger", "switch-back")["exit"], 0)

    def test_return_interrupted_after_publication(self):
        with isolated_hermes_home(fresh=True) as home:
            w = World(home, "local/app", None)
            _unpack(home, "6-wait.zip")
            self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
            unlink = Path.unlink

            def stop(path, *args, **kwargs):
                if path == ledger.ledger_path():
                    raise Killed
                return unlink(path, *args, **kwargs)

            with patch.object(Path, "unlink", stop), self.assertRaises(Killed):
                w.owner_types("ledger", "switch-back")
            with closing(sqlite3.connect(self.trail())) as db, db:
                db.execute("INSERT INTO decisions(id,ts,workstream,decision) VALUES ('d_more',CURRENT_TIMESTAMP,'continued','new_kind')")
            result = w.owner_types("ledger", "switch")
            self.assertEqual(result["exit"], 0, result)
            self.assertIn("continued: This Workstream is not recorded as finished", result["screen"])

    def test_wal_survives_both_interruptions(self):
        w = self.old()
        # The schema isn't a complete Trail, but SQLite can still read its four rows. Leave three in the WAL.
        with closing(sqlite3.connect(self.trail())) as db, db:
            db.execute("DELETE FROM decisions WHERE id <> 'd_1'")
        subprocess.run([sys.executable, "-c", "import os,sqlite3,sys; db=sqlite3.connect(sys.argv[1]); "
                        "db.execute('pragma journal_mode=WAL'); db.executemany('insert into decisions(id) values (?)',"
                        "[('b',),('c',),('d',)]); db.commit(); os._exit(0)", str(self.trail())], check=True)
        parts = {p.name: p.read_bytes() for p in self.folder().glob("trail.db*")}
        self.assertIn("trail.db-wal", parts)
        rename = Path.rename

        def stop(path, target):
            if target == self.trail():
                self.assertTrue(target.with_name("trail.db-wal").exists(), "the main file alone would lose its newest rows")
            if path == self.trail() or target == self.trail():
                raise Killed
            return rename(path, target)

        for action in ("switch", "switch-back"):
            with patch.object(Path, "rename", stop), self.assertRaises(Killed):
                w.owner_types("ledger", action)
            result = w.owner_types("ledger", action)
            self.assertEqual(result["exit"], 0, result)
            folder = Path(result["archive"]).parent if action == "switch" else self.folder()
            self.assertEqual({p.name: p.read_bytes() for p in folder.glob("trail.db*")}, parts)
        with closing(sqlite3.connect(self.trail())) as db:
            self.assertEqual(db.execute("SELECT id FROM decisions ORDER BY rowid").fetchall(), [("d_1",), ("b",), ("c",), ("d",)])

    def test_schema_text_and_storage_damage(self):
        for bad in ("CAST(x'ff' AS TEXT)", "x'ff'", "'[]'", None):
            with self.subTest(bad=bad), isolated_hermes_home(fresh=True) as home:
                w = World(home, "local/app", None)
                _unpack(home, "6-wait.zip")
                with closing(sqlite3.connect(self.trail())) as db, db:
                    if bad:
                        db.execute("INSERT INTO decisions(id,ts,workstream,decision,evidence_json) VALUES "
                                   f"('d_bad',CURRENT_TIMESTAMP,'hurt','start_workstream',{bad})")
                    else:
                        db.execute("ALTER TABLE decisions RENAME COLUMN decision TO broken")
                before = self.trail().read_bytes()
                r = w.owner_types("ledger", "switch")
                self.assertEqual(r["exit"], 0, r)
                self.assertIn("history is damaged", r["screen"])
                if bad:
                    self.assertIn("local-app-old-change: A reviewed change", r["screen"])
                    self.assertIn("hurt: This Workstream is not recorded as finished", r["screen"])
                self.assertEqual(Path(r["archive"]).read_bytes(), before)

    def test_switch_back_ledger_matrix(self):
        from factonio.orchestrator.cutoff import preview
        w = self.old()
        self.assertEqual(w.owner_types("ledger", "switch")["exit"], 0)
        for name in NAMES:
            expected = set()
            for kind in ("worker_question", "question", "design", "plan", "retry_limit", "merge_only", "promise_change",
                         "review_rejected", "commands", "journey_loosened", "publish", "land", "publication"):
                ask = ledger.New("decision.asked", "system", dict(kind=kind, question="?", why="", options=[],
                                 blocks="", recommended="", digest="", facts={"change_id": 49}))
                ledger.append(name, lambda _, ask=ask: [ask])
                expected.add((kind, 49))
            ledger.append(name, lambda _: [ledger.New("attempt.reported", "worker", dict(unit=1, head="a", branch="secret-santa")),
                ledger.New("round.opened", "system", dict(unit=2, head="b", base="c", lanes=["code"], pr_number=41)),
                ledger.New("check.reported", "worker", dict(lane="code", verdict="pass", findings=[]), cause=ledger.PREVIOUS),
                ledger.New("round.opened", "system", dict(unit=3, head="c", base="d", lanes=["code"], pr_number=42)),
                ledger.New("round.opened", "system", dict(unit=4, head="d", base="e", lanes=["code"], pr_number=43)),
                ledger.New("check.reported", "worker", dict(lane="code", verdict="reject", findings=[]), cause=ledger.PREVIOUS),
                ledger.New("action.requested", "system", dict(kind="publish")),
                ledger.New("action.settled", "system", dict(outcome="done", result={"change_id": 57}), cause=ledger.PREVIOUS),
                ledger.New("observation.recorded", "system", {"kind": "pause"})])
            expected.update({("build", None), ("land", 41), ("checking", 42), ("review_rejected", 43), ("published", 57), ("pause", None)})
            ledger.append(name + "-done", lambda _: [ledger.New("observation.recorded", "system", {"kind": "done"})])
            ledger.append(name + "-later", lambda _: [ledger.New("observation.recorded", "system", {"kind": "done"}),
                           ledger.New("observation.recorded", "system", {"kind": "new_kind"})])
            ledger.append(name + "-other", lambda _: [ledger.New("observation.recorded", "system", {"kind": "new_kind"})])
        facts = preview("switch-back")
        for name in NAMES:
            self.assertEqual({(r["reason"], r["pr"]) for r in facts["waiting"] if r["workstream"] == name}, expected)
            self.assertIn(dict(workstream=name + "-other", reason="unfinished", pr=None), facts["waiting"])
            self.assertIn(dict(workstream=name + "-later", reason="unfinished", pr=None), facts["waiting"])
            self.assertNotIn(name + "-done", {row["workstream"] for row in facts["waiting"]})
        self.assertEqual(w.owner_types("ledger", "switch-back")["exit"], 0)


# This program runs in a separate interpreter importing only the exported version and its own CLI fixture.
_OLD = '''
import json, os, sys
from pathlib import Path
from tests._repo_fixtures import _cli, _git_env, _git, _commit, _complete
from hermes_cli.kanban_db_connect import connect_closing
home = Path(sys.argv[1])
os.environ.update(HERMES_HOME=str(home), HERMES_KANBAN_DB=sys.argv[2], HERMES_KANBAN_BOARD="default")
with connect_closing():
    pass
repo = home / "app"
cli = _cli()
def call(*args):
    code, out, err = cli(*args, "--json")
    assert code == 0, (args, out, err)
    answer = json.loads(out)
    assert answer["ok"], answer
    return answer
with _git_env():
    if not repo.exists():
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        _commit(repo, {"app.py": "VALUE=1"}, "init")
        call("add", "--local", "--path", str(repo))
    for mode in sys.argv[3:]:
        if mode == "open":
            call("start", "local/app", "What is VALUE?", "--title", "Old job", "--mode", "investigate")
        if mode == "again":
            call("status")
            call("start", "local/app", "Next job", "--title", "Next job")
        if mode == "finish":
            with connect_closing() as db:
                card = db.execute("SELECT id FROM tasks WHERE status='ready'").fetchone()[0]
            _complete(card, None, report="VALUE is one.")
            assert call("status")["cards"][0]["status"] == "done"
        if mode == "wait":
            j = call("start", "local/app", "Set VALUE to two.", "--title", "Old change", "--mode", "quick")
            _git(repo, "checkout", "-b", "feature")
            sha = _commit(repo, {"app.py": "VALUE=2"}, "change")
            _git(repo, "checkout", "main")
            _complete(j["task_id"], None, branch="feature", head_sha=sha)
            res = call("verify", "local/app", "--workstream", j["workstream"], "--branch", "feature", "--head-sha", sha,
                       "--impl-card-id", j["task_id"])
            for key in ("verify_code_task_id", "verify_behavior_task_id"):
                _complete(res[key], "pass", head_sha=sha)
            assert all(c["status"] == "done" for c in call("status")["cards"])
        if mode == "matrix":
            from factonio.orchestrator import spawn_design_card
            from factonio.trail.decisions import log_decision
            seed = call("start", "local/app", "First change", "--title", "Seed", "--mode", "quick")
            _complete(seed["task_id"], None, branch="feature", head_sha="b" * 40)
            log_decision("archive_workstream", workstream=seed["workstream"], result="archived")
            for name, decisions in json.loads(os.environ["SWITCH_CASES"]).items():
                for kind, result, evidence in decisions:
                    if kind == "spawn_design":
                        design = spawn_design_card("local/app", name, provider="hermes")
                        _complete(design["task_id"], None, phase="design", approval_policy="ask")
                    elif kind == "quick":
                        job = call("start", "local/app", "Set VALUE.", "--title", name.removeprefix("local-app-"), "--mode", "quick")
                        assert job["workstream"] == name, job
                        _complete(job["task_id"], None, branch="token-refresh", head_sha="a" * 40)
                    else:
                        log_decision(kind, workstream=name, repo_slug="local-app", result=result, evidence=evidence)
        if mode == "approve":
            from factonio.harness import approve_harness
            call("harness", "init", "local/app")
            _commit(repo, {}, "project commands")
            assert approve_harness("local/app")["ok"]
'''


def _old(root, home, *modes):
    subprocess.run([sys.executable, "-B", "-c", _OLD, str(home), os.environ["HERMES_KANBAN_DB"], *modes], cwd=root,
                   env={**os.environ, "PYTHONPATH": str(root / "src")}, check=True, timeout=40)


class TestUpgrades(SwitchCase):
    versions = {5: "1dd42ab2001653e820db777133d9358c82c7193e", 6: "5480fdab90c8e347cdb3e08ba05a72a3a08a2971"}

    def history(self):
        with closing(sqlite3.connect(self.trail())) as db:
            return db.execute("SELECT * FROM decisions ORDER BY rowid").fetchall()

    def upgrade(self, root, version, mode):
        with isolated_hermes_home(fresh=True) as home:
            w = World(home, "local/app", None)
            if root:
                _old(root, home, *({"finished": ("open", "finish"), "approve": ("open", "finish", "approve")}.get(mode, (mode,))))
            else:
                with zipfile.ZipFile(PLUGIN_ROOT / "tests/fixtures/switch" / f"{version}-{mode}.zip") as archive:
                    for name in archive.namelist():
                        archive.extract(name, home)
            before = self.history()
            self.assertTrue(before)
            self.assertNotEqual(w.owner("start", w.name, "No new work")["exit"], 0)
            if mode == "open":
                refusal = w.owner_types("ledger", "switch")
                self.assertNotEqual(refusal["exit"], 0)
                self.assertIn("previous version", refusal["error"])
                self.assertEqual(self.history(), before)
                if root:
                    _old(root, home, "finish")
                else:
                    self.assertEqual(w.owner_types("archive", "local-app-old-job")["exit"], 0)
            before = self.history()
            result = w.owner_types("ledger", "switch")
            self.assertEqual(result["exit"], 0, result)
            if mode == "wait":
                self.assertIn("local-app-old-change: A reviewed change", result["screen"])
            if mode == "approve":
                self.assertTrue((self.folder() / "harness_approvals.json").is_file())
                self.assertEqual(load_approval_snapshot(), {})
            self.assertEqual(w.owner_types("ledger", "switch-back")["exit"], 0)
            self.assertEqual(self.history(), before)
            if root:
                _old(root, home, "again")
                self.assertEqual(self.history()[:len(before)], before)
                self.assertGreater(len(self.history()), len(before))

    def test_a_bad_entry_does_not_hide_other_answers_or_allow_a_stale_confirmation(self):
        with isolated_hermes_home(fresh=True) as home:
            w = World(home, "local/app", None)
            with zipfile.ZipFile(PLUGIN_ROOT / "tests/fixtures/switch/6-wait.zip") as archive:
                for name in archive.namelist():
                    archive.extract(name, home)
            def append(*events):
                with closing(sqlite3.connect(self.trail())) as db, db:
                    db.executemany("INSERT INTO decisions(id, ts, workstream, decision, result, evidence_json) "
                                   "VALUES (?, CURRENT_TIMESTAMP, ?, ?, ?, ?)", events)

            append(("d_bad", "other", "start_workstream", "spawned", "{"),
                   ("d_worker", "question", "intervention_request", "asked", '{}'),
                   ("d_assessment", "retry", "spawn_assessment", "spawned", '{}'),
                   ("d_limit", "limited", "merge_only_request", "asked", '{"change_id":65}'))

            def change():
                append(("d_pub", "published", "publish_change", "published", '{"pr_number":92}'))

            result = w.owner_types("ledger", "switch", meanwhile=change)
            self.assertIn("limited PR #65: The repair limit", result["screen"])
            self.assertIn("retry: The repair limit", result["screen"])
            self.assertIn("question: A worker needs an answer", result["screen"])
            self.assertIn("could not be read", result["screen"])
            self.assertIn("A reviewed change", result["screen"])
            self.assertNotEqual(result["exit"], 0)
            self.assertTrue(self.trail().exists())
            again = w.owner_types("ledger", "switch")
            self.assertIn("PR #92: A published change", again["screen"])
            self.assertEqual(again["exit"], 0, again)

    def test_trail_matrix(self):
        publish = ("publish_change", "published", {"change_id": 71})
        landed = ("land_change", "merged", {"change_id": 71})
        other = ("new_kind", "unknown", {})
        cases = [
            ("design", [("spawn_design", "spawned", {})]), ("build", [("quick", "", {})]),
            ("plan", [("start_workstream", "spawned", {"skill": "factonio:define"})]),
            ("plan", [("plan_decision", "recorded", {"choice": "hold"})]),
            ("revision", [("request_design_revision", "recorded", {})]),
            ("retry_limit", [("spawn_assessment", "spawned", {})]),
            ("merge_only", [("merge_only_request", "asked", {})]),
            ("worker_question", [("intervention_request", "recorded", {})]),
            ("promise_change", [("intervention_request", "recorded", {"kind": "promise_change"})]),
            ("review_rejected", [("specialist_result", "reject", {})]),
            ("review_rejected", [("verify_panel_consensus", "reject", {})]),
            ("checking", [("spawn_verify", "spawned", {})]), ("checks", [("mechanical_verify", "fail", {})]),
            ("blocked", [("change_gate", "blocked", {})]), ("pause", [("pause_workstream", "paused", {})]),
            ("published", [("publish_change", "published", {"change_id": 72})]),
            ("unfinished", [other]), (None, [publish, landed, other]),
            ("published", [("publish_change", "published", {"change_id": 70}), publish, landed]),
            ("blocked_card", [("intervention_request", "recorded", {"kind": "blocker"})]),
            ("land", [("change_gate", "ready", {"pr_number": 21})]),
            ("unfinished", [("spawn_design", "spawned", {}), ("approve_design", "approved", {})]),
            ("unfinished", [("intervention_request", "recorded", {}), ("worker_answer", "answered", {})]),
            ("unfinished", [("spawn_assessment", "spawned", {}), ("retry_limit_decision", "recorded", {})]),
            ("unfinished", [("plan_decision", "approved", {"choice": "approve"})]),
            (None, [publish, landed]), (None, [other, ("archive_workstream", "archived", {})]),
            (None, [other, ("close_workstream", "done", {})]), ("unfinished", [publish, ("close_change", "abandoned",
                {"change_id": 71, "change_closed": True})]),
        ]
        matrix = {f"local-app-{name}-{i}": rows for name in NAMES for i, (_, rows) in enumerate(cases)}
        for version, revision in self.versions.items():
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp, isolated_hermes_home(fresh=True) as home:
                root = Path(tmp)
                if subprocess.run(["git", "cat-file", "-e", revision], cwd=PLUGIN_ROOT, capture_output=True).returncode == 0:
                    subprocess.run(["git", "archive", "-o", str(root / "old.tar"), revision], cwd=PLUGIN_ROOT, check=True)
                    with tarfile.open(root / "old.tar") as archive:
                        archive.extractall(root, filter="data")
                    with patch.dict(os.environ, SWITCH_CASES=json.dumps(matrix)):
                        _old(root, home, "matrix")
                else:
                    _unpack(home, f"{version}-matrix.zip")
                path = self.folder() / "repos.json"
                data = json.loads(path.read_text())
                data["local-app"]["plan_approval"] = "ask"
                path.write_text(json.dumps(data))
                w = World(home, "local/app", None)
                r = w.owner_types("ledger", "switch")
                self.assertEqual(r["exit"], 0, r)
                actual = {row["workstream"]: row["reason"] for row in self.eras()[0]["waiting"]}
                self.assertEqual(actual, {f"local-app-{name}-{i}": why for name in NAMES for i, (why, _) in enumerate(cases) if why})
                self.assertIn(f"{len(actual)} Workstreams", r["screen"])
                self.assertIn("local-app-access-key-list-18 PR #70", r["screen"])
                self.assertNotIn("PR #71", r["screen"].split("local-app-access-key-list-18")[1].splitlines()[0])
                self.assertEqual(w.owner_types("ledger", "switch-back")["exit"], 0)

    def test_real_releases_or_saved_homes(self):
        for version, revision in self.versions.items():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                available = subprocess.run(["git", "cat-file", "-e", revision], cwd=PLUGIN_ROOT, capture_output=True).returncode == 0
                if available:
                    subprocess.run(["git", "archive", "-o", str(root / "old.tar"), revision], cwd=PLUGIN_ROOT, check=True)
                    with tarfile.open(root / "old.tar") as archive:
                        archive.extractall(root, filter="data")
                else:
                    print(f"Using saved Trail {version} homes: {revision} not in this clone.")
                for mode in ("open", "finished", "wait", *(("approve",) if version == 6 else ())):
                    with self.subTest(version=version, mode=mode):
                        self.upgrade(root if available else None, version, mode)
