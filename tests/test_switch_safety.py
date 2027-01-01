"""Additional offline cutoff checks. Run with python3 -B -m unittest tests.switch_safety."""

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from factonio import ledger
from factonio.harness.approval import load_approval_snapshot
from tests._promise_world import _host, world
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
        result = w.owner_types("ledger", "switch")
        self.assertNotEqual(result["exit"], 0)
        self.assertNotIn("never-display-me", str(result))
        self.assertFalse(ledger.ledger_path().exists())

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
            self.assertIn("hermes factonio ledger restore", response["error"])
        w.tick()
        self.assertFalse(path.exists())
        self.assertEqual(board(), before)
        self.assertEqual(w.owner_types("ledger", "restore", str(copy))["exit"], 0)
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

    def test_grants_carry_once_and_can_be_revoked(self):
        w = self.enterContext(world())
        _harness(w, "python3 -m unittest")
        self.assertEqual(w.owner_types("harness", "approve", w.name)["exit"], 0)
        approved = load_approval_snapshot()
        self.assertTrue(approved)
        self.add_trail()
        result = w.owner_types("ledger", "switch")
        self.assertEqual(result["exit"], 0, result)
        self.assertIn("python3 -m unittest", result["screen"])
        with closing(sqlite3.connect(Path(result["backup"]) / "ledger.db")) as db:
            self.assertGreater(db.execute("SELECT count(*) FROM events").fetchone()[0], 0)
        self.assertEqual(load_approval_snapshot(), approved)
        self.assertEqual(w.owner_types("harness", "approve", w.name, "--revoke")["exit"], 0)
        self.assertEqual(load_approval_snapshot(), {})

    def test_install_backs_up_before_touching_the_profile(self):
        w = self.enterContext(world())
        w.start()
        with patch("hermes_cli.profiles.profile_exists", side_effect=RuntimeError("reached installer")):
            with self.assertRaisesRegex(RuntimeError, "reached installer"):
                w.owner("init")
        self.assertEqual(len(list((self.folder() / "backups").glob("ledger-*.db"))), 1)
