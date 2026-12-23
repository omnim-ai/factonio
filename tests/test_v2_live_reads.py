"""A short-lived board writer must not starve a cold Workstream GET."""

from __future__ import annotations

import sqlite3
import time
import unittest
from contextlib import closing
from typing import Any
from unittest import mock

from tests._env import isolated_hermes_home
from tests.test_summary_api_enrichment import OTHER, _seed_cards
from tests.test_v2_workstreams import API, _client

from factonio import metrics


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
