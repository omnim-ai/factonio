"""A short-lived board writer must not starve a cold Workstream GET."""

from __future__ import annotations

import os
import shutil
import sqlite3
import time
import unittest
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests.test_summary_api_enrichment import OTHER, WORKSTREAM, _seed_cards
from tests.test_v2_inbox import _seed_mixed
from tests.test_v2_workstreams import API, _client, _home

from factonio import metrics, trail
from factonio.foundation.store_kanban import StoreChangedError, read_snapshot
from factonio.projections import memo, watermark
from factonio.projections.workstream_grains import VIEW


class TestLiveReads(unittest.TestCase):
    def test_worker_commits_during_every_card_fetch(self) -> None:
        route = f"{API}/v2/workstreams/{OTHER}"
        keys = ("workstream", "version", "status", "running_count")

        def state(response: Any) -> tuple[Any, ...]:
            self.assertEqual(response.status_code, 200, response.text)
            row = response.json()
            return tuple(row[k] for k in keys)

        # Never prime the read under test with a successful response for its stores.
        with isolated_hermes_home() as control:
            _seed_cards(control, time.time())
            _, client = _client()
            before = state(client.get(route))
            self.assertEqual(before, (OTHER, "k0.t0", "waiting", 0))

        with isolated_hermes_home() as home:
            _seed_cards(home, time.time())
            _, client = _client()
            board = home / "kanban.db"
            for suffix in ("-wal", "-shm"):
                self.assertFalse(board.with_name(board.name + suffix).exists())
            fetch = metrics.thread_cards
            commits: list[int] = []

            def commit_then_fetch(*args: Any, **kwargs: Any) -> Any:
                # Schedule the writer between version and cards; never substitute read results.
                with closing(sqlite3.connect(board, timeout=1)) as writer:
                    writer.execute("UPDATE tasks SET status = 'running' WHERE id = 't_other'")
                    event = writer.execute("INSERT INTO task_events (task_id, kind, created_at) "
                                           "VALUES ('t_other', 'edited', ?)", (int(time.time()),))
                    writer.commit()
                    commits.append(int(event.lastrowid or 0))
                return fetch(*args, **kwargs)

            with mock.patch.object(metrics, "thread_cards", side_effect=commit_then_fetch):
                during = client.get(route)
            self.assertTrue(commits, "no overlapping commit")
            after = state(client.get(route))
            self.assertEqual(after, (OTHER, f"k{commits[-1]}.t0", "in_progress", 1))
            self.assertEqual(during.status_code, 200,
                             f"{len(commits)} commits; during={during.status_code} {during.text}; quiet={after}")
            self.assertEqual(len(commits), 1, "the GET restarted card projection")
            self.assertIn(state(during), (before, after))


def _rename(board: Path, title: str) -> None:
    """One ordinary worker commit from a short-lived connection: a displayed title, the status and an event."""
    with closing(sqlite3.connect(board, timeout=1)) as writer:
        writer.execute("UPDATE tasks SET title = ?, status = 'running' WHERE id = 't_other'", (title,))
        writer.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES ('t_other', 'edited', 1)")
        writer.commit()


def _files(home: Path) -> list[str]:
    """Every database file and sidecar under ``home``."""
    return sorted(str(p.relative_to(home)) for p in home.rglob("*.db*"))


def _views() -> list[Any]:
    """The memoized Workstream views."""
    return [key for key in memo._ENTRIES if isinstance(key, tuple) and key[0] == VIEW]


class TestCommitsDuringReads(unittest.TestCase):
    def _get_during(self, client: Any, path: str, act: Callable[[], None]) -> tuple[Any, int]:
        """A memo-cold GET of ``path`` with ``act`` run before each card fetch; the response and the fetch count."""
        fetch, fetches = metrics.thread_cards, []

        def act_then_fetch(*args: Any, **kwargs: Any) -> Any:
            fetches.append(1)
            act()
            return fetch(*args, **kwargs)

        memo.clear()
        with mock.patch.object(metrics, "thread_cards", side_effect=act_then_fetch):
            return client.get(f"{API}{path}"), len(fetches)

    def test_the_list_serves_one_view_and_the_next_get_the_commit(self) -> None:
        for active_wal in (False, True):
            with self.subTest(active_wal=active_wal), _home() as home:
                self._list_during_a_commit(home, active_wal)

    def _list_during_a_commit(self, home: Path, active_wal: bool) -> None:
        _seed_cards(home, time.time())
        _, client = _client()
        board = home / "kanban.db"

        def rows(response: Any) -> dict[str, Any]:
            self.assertEqual(response.status_code, 200, response.text)
            return {r["workstream"]: r for r in response.json()["workstreams"]}

        before, files = rows(client.get(f"{API}/v2/workstreams")), _files(home)
        with closing(sqlite3.connect(board)) as holder:
            if active_wal:
                holder.execute("SELECT 1 FROM tasks").fetchone()
                _rename(board, "[define] In the WAL")
                before = rows(client.get(f"{API}/v2/workstreams"))
                self.assertEqual(before[OTHER]["title"], "In the WAL")
                self.assertGreater(os.stat(f"{board}-wal").st_size, 0)
            during, fetches = self._get_during(client, "/v2/workstreams", lambda: _rename(board, "[define] Renamed"))
        self.assertEqual((rows(during), fetches), (before, 1))
        after = rows(client.get(f"{API}/v2/workstreams"))
        self.assertEqual((after[OTHER]["title"], after[OTHER]["status"], after[OTHER]["running_count"]),
                         ("Renamed", "in_progress", 1))
        self.assertEqual(after[WORKSTREAM], before[WORKSTREAM])
        self.assertEqual(_files(home), files)

    def test_the_inbox_serves_one_decision_trail_view_and_the_next_get_the_decision(self) -> None:
        with _home() as home:
            _seed_mixed(home)
            _, client = _client()
            before, files = client.get(f"{API}/v2/inbox").json(), _files(home)
            during, fetches = self._get_during(client, "/v2/inbox", lambda: trail.log_decision(
                "approve_design", workstream="ws-in", phase="design", card_id="t_ds", actor="human", why="ok"))
            self.assertEqual((during.status_code, fetches), (200, 1), during.text)
            self.assertEqual(during.json(), before)
            after = client.get(f"{API}/v2/inbox").json()
            self.assertEqual([i for i in before["items"] if i not in after["items"]],
                             [i for i in before["items"] if i["kind"] == "approve_design"])
            self.assertEqual((before["summary"]["need_you_count"], after["summary"]["need_you_count"]), (2, 1))
            self.assertEqual(_files(home), files)

    def test_a_failed_read_is_503_and_releases_both_stores(self) -> None:
        with _home() as home:
            _seed_cards(home, time.time())
            _, client = _client()
            files = _files(home)
            res, _ = self._get_during(client, "/v2/inbox", mock.Mock(side_effect=sqlite3.OperationalError("disk I/O")))
            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"))
            self.assertEqual((_files(home), _views()), (files, []))
            for store in (home / "kanban.db", trail.trail_db_path()):
                with closing(sqlite3.connect(store, timeout=0)) as conn:
                    conn.execute("BEGIN EXCLUSIVE")

    def test_a_replaced_board_is_reread_or_fails_closed_never_served_as_a_commit(self) -> None:
        for times, status in ((1, 200), (3, 503)):
            with self.subTest(replaced=times), _home() as home:
                self._detail_during_replacements(home, times, status)

    def _detail_during_replacements(self, home: Path, times: int, status: int) -> None:
        _seed_cards(home, time.time())
        _, client = _client()
        board, copies = home / "kanban.db", [home / f"copy{n}" for n in range(times)]
        for n, copy in enumerate(copies):
            shutil.copy(board, copy)
            _rename(copy, f"[define] Board {n}")

        def replace() -> None:
            if copies:
                os.replace(copies.pop(0), board)

        route = f"/v2/workstreams/{OTHER}"
        res, fetches = self._get_during(client, route, replace)
        self.assertEqual((res.status_code, fetches), (status, 2 if status == 200 else 3), res.text)
        if status == 503:
            self.assertEqual((res.json()["detail"]["code"], _views()), ("store_unavailable", []))
        self.assertEqual(client.get(f"{API}{route}").json()["title"], f"Board {times - 1}")


class TestPinnedStore(unittest.TestCase):
    def _title(self, conn: Any) -> str:
        return str(conn.execute("SELECT title FROM tasks WHERE id = 't_other'").fetchone()[0])

    def test_overlapping_reads_keep_their_own_view_and_leave_no_sidecar(self) -> None:
        with isolated_hermes_home() as home:
            _seed_cards(home, time.time())
            board = home / "kanban.db"
            files, first, second = _files(home), watermark.pin_kanban(), watermark.pin_kanban()
            a = first.__enter__()
            with read_snapshot(a):
                self.assertEqual(self._title(a), "[define] Other work")
                _rename(board, "[define] Newer")
                b = second.__enter__()
                self.assertEqual((self._title(a), self._title(b)), ("[define] Other work", "[define] Newer"))
            first.__exit__(None, None, None)
            second.__exit__(None, None, None)
            self.assertEqual(_files(home), files)

    def test_an_idle_read_changes_no_byte_and_cannot_write(self) -> None:
        with isolated_hermes_home() as home:
            _seed_cards(home, time.time())
            board = home / "kanban.db"
            state = (board.read_bytes(), board.stat().st_mtime_ns, _files(home))
            with watermark.pin_kanban() as conn:
                assert conn is not None
                self._title(conn)
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("DELETE FROM tasks")
            self.assertEqual((board.read_bytes(), board.stat().st_mtime_ns, _files(home)), state)

    def test_a_store_without_a_wal_snapshot_keeps_the_guarded_read(self) -> None:
        """A rollback-journal reader would make the writer wait: the commit goes through and the read is discarded."""
        with isolated_hermes_home() as home:
            _seed_cards(home, time.time())
            board = home / "kanban.db"
            with closing(sqlite3.connect(board)) as conn:
                conn.execute("PRAGMA journal_mode=DELETE")
            with self.assertRaises(StoreChangedError), watermark.pin_kanban() as pinned, read_snapshot(pinned):
                self._title(pinned)
                _rename(board, "[define] Newer")

    def test_an_interrupted_rollback_is_left_to_the_writer(self) -> None:
        with isolated_hermes_home() as home:
            _seed_cards(home, time.time())
            journal = home / "kanban.db-journal"
            journal.write_bytes(b"left by a crashed writer")
            with watermark.pin_kanban() as conn:
                self.assertEqual(self._title(conn), "[define] Other work")
            self.assertEqual(journal.read_bytes(), b"left by a crashed writer")


if __name__ == "__main__":
    unittest.main()
