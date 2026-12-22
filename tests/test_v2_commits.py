"""`GET /v2/inbox` and `GET /v2/workstreams` while other connections commit to the real stores: one projection per cold
scope, each response one committed state, the next read the newest one, and no failure stored or shared past recovery."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from typing import Any
from unittest import mock

from tests import test_land_gate_wiring as lg
from tests import test_projection_store as restarts
from tests import test_v2_specialists as fx
from tests import test_v2_workstreams as views

from factonio import trail
from factonio.foundation import store_snapshot
from factonio.projections import memo
from factonio.projections import specialists as sp
from factonio.projections import workstreams as ws

ROUTES = ("/v2/inbox?scope=global&focus_session=sess_repro", "/v2/workstreams?scope=global&focus_session=sess_repro")
MODES = ("idle WAL", "active WAL", "rollback journal")
PEER, QUIET = "t-peer", "t-quiet"  # another Workstream building the same Change / one nothing here touches


class TestReadsDuringCommits(fx._Home):
    def setUp(self) -> None:
        super().setUp()
        self.board = self.home / "kanban.db"
        insert = views._fixtures()[1]._insert_cards
        insert(self.board, PEER, [{**fx._build(), "id": "t_peer"}])
        insert(self.board, QUIET, [{**fx._build(pr=77), "id": "t_quiet"}])
        cards = lg._round(fx.POLICY)
        lg._finish(cards["sdk"], "pass", "sdk")
        lg._finish(cards["maint"], "pass", "maint")
        restarts._restart()
        self._forget()
        self.addCleanup(self._forget)
        self.client = views._client()[1]

    def _forget(self) -> None:
        sp._RECORDS.clear()
        sp._INDEX.clear()
        restarts._restart()

    def _stores(self) -> tuple[str, str]:
        return str(self.board), str(trail.trail_db_path())

    @contextlib.contextmanager
    def _mode(self, mode: str) -> Iterator[None]:
        with contextlib.ExitStack() as held:
            for path in self._stores():
                conn = sqlite3.connect(path)
                conn.execute(f"PRAGMA journal_mode={'DELETE' if mode == 'rollback journal' else 'WAL'}")
                conn.execute("SELECT 1 FROM sqlite_master").fetchone()
                if mode == "active WAL":
                    held.callback(conn.close)
                else:
                    conn.close()
                self.assertEqual(os.path.exists(f"{path}-wal"), mode == "active WAL")
            yield

    def _commit(self, n: int) -> None:
        """One ordinary commit per store: a Card starts running with its event, and a Trail row is appended."""
        with contextlib.closing(sqlite3.connect(self.board, timeout=2)) as conn:
            conn.execute("INSERT INTO tasks (id, title, assignee, status, tenant, session_id, skills, created_at) VALUES "
                         "(?, ?, 'factonio', 'running', ?, 'sess_repro', '[\"factonio:build\"]', ?)",
                         (f"t_new{n}", f"[build] New {n}", fx.WS, 2_000_000_000 + n))
            conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES (?, 'created', ?)", (f"t_new{n}", n))
            conn.commit()
        self.assertIsNotNone(trail.log_decision("approve_design", workstream=fx.WS, phase="design", why="", evidence={}))

    def _bodies(self) -> list[Any]:
        return [self._get(route) for route in ROUTES]

    def _get(self, route: str, status: int = 200) -> Any:
        res = self.client.get(fx.API + route)
        self.assertEqual(res.status_code, status, res.text)
        return res.json()

    def _control(self) -> list[Any]:
        """Both bodies of the committed state, read by a process that never read before; the caller's memory is kept."""
        held = (memo._ENTRIES.copy(), sp._RECORDS.copy(), sp._INDEX.copy(), ws.GRAINS.copy())
        with mock.patch.object(ws, "restore"), mock.patch.object(ws, "persist"):
            self._forget()
            bodies = self._bodies()
        self._forget()
        for now, before in zip((memo._ENTRIES, sp._RECORDS, sp._INDEX, ws.GRAINS), held, strict=True):
            now.update(before)  # type: ignore[attr-defined]
        return bodies

    @contextlib.contextmanager
    def _projections(self, during: Callable[[], None] = lambda: None) -> Iterator[list[list[str]]]:
        """Every batch projected inside; ``during`` runs once, after the read has begun and before it projects."""
        real, batches = ws._project_batch, []

        def project(names: list[str], *args: Any) -> Any:
            batches.append(sorted(names))
            if len(batches) == 1:
                during()
            return real(names, *args)

        with mock.patch.object(ws, "_project_batch", side_effect=project):
            yield batches

    def test_commits_during_a_cold_read_neither_restart_nor_mix_it_and_the_next_read_serves_them(self) -> None:
        n = 0
        for mode in MODES:
            for commits in (1, 3):
                for at, route in enumerate(ROUTES):
                    with self.subTest(mode=mode, commits=commits, route=route), self._mode(mode):
                        before = self._control()[at]
                        self._forget()
                        first = n

                        def write(first: int = first, commits: int = commits) -> None:
                            for k in range(commits):
                                self._commit(first + k)

                        n += commits
                        with self._projections(write) as batches:
                            self.assertEqual(self._get(route), before)
                        self.assertEqual(batches, [sorted((fx.WS, PEER, QUIET))])
                        after = self._control()
                        self.assertNotEqual(after[at], before)
                        with self._projections() as batches:
                            self.assertEqual(self._bodies(), after)
                        self.assertEqual(batches, [[fx.WS]])  # the others are reused
                        self._forget()  # a restart keeps only the persisted cache
                        self.assertEqual(self._bodies(), after)

    def test_a_commit_during_a_warm_read_neither_fails_nor_repeats_it(self) -> None:
        real = sp.review_versions
        for n, mode in enumerate(MODES):
            with self.subTest(mode=mode), self._mode(mode):
                before, reads = self._bodies()[0], list[int]()

                def versions(*args: Any, n: int = n, reads: list[int] = reads, **kwargs: Any) -> Any:
                    reads.append(n)
                    self._commit(n)
                    return real(*args, **kwargs)

                with mock.patch.object(sp, "review_versions", side_effect=versions), self._projections() as batches:
                    self.assertEqual(self._get(ROUTES[0]), before)
                self.assertEqual((reads, batches), ([n], []))
                self.assertEqual(self._bodies(), self._control())

    def test_overlapping_reads_project_once_and_a_read_after_the_commit_sees_it_before_they_finish(self) -> None:
        for n, mode in enumerate(MODES):
            with self.subTest(mode=mode), self._mode(mode):
                before = self._control()
                self._forget()
                waiting, results, real_await = threading.Event(), {}, memo.Batch._await_others
                late: list[Any] = []

                def read(at: int, into: dict[int, Any] = results) -> None:
                    into[at] = views._client()[1].get(fx.API + ROUTES[at])

                def awaited(batch: Any, real: Any = real_await, seen: threading.Event = waiting) -> None:
                    if batch._waits:
                        seen.set()
                    real(batch)

                follower = threading.Thread(target=read, args=(1,), daemon=True)

                def during(seen: threading.Event = waiting, late: list[Any] = late,
                           follower: threading.Thread = follower, n: int = n) -> None:
                    follower.start()
                    self.assertTrue(seen.wait(10))
                    self._commit(n)
                    late.append(self._get(ROUTES[0]))

                with mock.patch.object(memo.Batch, "_await_others", awaited), self._projections(during) as batches:
                    read(0)
                    follower.join(10)
                self.assertEqual([results[at].json() for at in (0, 1)], before)
                everything = sorted((fx.WS, PEER, QUIET))
                self.assertEqual(batches, [everything, everything])  # the overlapping pair, then the newer state
                after = self._control()
                self.assertEqual((late, self._bodies()), ([after[0]], after))  # the older read finished last
                self.assertEqual(memo._FLIGHTS, {})

    def test_a_review_another_workstream_records_during_the_read_reaches_the_next_one(self) -> None:
        def review(workstream: str) -> str:
            [unit] = self._get(f"/v2/workstreams/{workstream}")["units"]
            return str(unit["specialist_review"]["state"])

        def reject() -> None:
            cards = lg._round(fx.POLICY)
            lg._finish(cards["sdk"], "reject", "sdk", findings=["removed Client.close"])
            lg._finish(cards["maint"], "pass", "maint")

        self._forget()
        with self._projections(reject) as batches:
            self._get(ROUTES[1])
        self.assertEqual(len(batches), 1)
        with self._projections() as batches:
            bodies = self._bodies()
        self.assertEqual(batches, [sorted((fx.WS, PEER))])
        self.assertEqual(bodies, self._control())
        self.assertEqual(review(PEER), review(fx.WS))

    def test_an_unprovable_or_damaged_store_fails_every_caller_and_the_next_healthy_read_recovers(self) -> None:
        healthy = self._bodies()
        path = trail.trail_db_path()
        good = path.read_bytes()
        tokens = iter(range(10**6))
        unprovable = mock.patch.object(store_snapshot, "file_token", side_effect=lambda _path: next(tokens))
        with unprovable, mock.patch.object(store_snapshot, "_WATCH_S", 0.01), self._projections() as batches:
            for route in ROUTES:
                detail = self._get(route, 503)["detail"]
                self.assertEqual(detail["code"], "store_unavailable")
                self.assertNotIn(str(self.home), json.dumps(detail))
        self.assertEqual(batches, [])
        path.write_bytes(b"damaged" * 1000)
        for _ in range(2):
            self.assertEqual(self._get(ROUTES[0], 503)["detail"]["code"], "store_unavailable")
        self.assertEqual({w["paused"] for w in self._get(ROUTES[1])["workstreams"]}, {None})  # no readable Trail exists
        path.write_bytes(good)
        self.assertEqual(self._bodies(), healthy)

    def test_a_failed_projection_reaches_its_overlapping_reader_and_stores_nothing(self) -> None:
        healthy = self._control()
        self._forget()
        waiting, results, real_await = threading.Event(), {}, memo.Batch._await_others

        def read(at: int) -> None:
            results[at] = views._client()[1].get(fx.API + ROUTES[at]).status_code

        follower = threading.Thread(target=read, args=(1,), daemon=True)

        def fail() -> None:
            follower.start()
            self.assertTrue(waiting.wait(10))
            raise sqlite3.DatabaseError("database disk image is malformed")

        with mock.patch.object(memo.Batch, "_await_others", lambda b: (b._waits and waiting.set(), real_await(b))), \
                self._projections(fail):
            read(0)
            follower.join(10)
        self.assertEqual(results, {0: 503, 1: 503})
        self.assertEqual([key for key in memo._ENTRIES if key[0] == "v2_workstream"], [])  # type: ignore[index]
        self.assertEqual(self._bodies(), healthy)

    def test_a_trail_locked_past_the_timeout_is_unavailable_not_absent(self) -> None:
        with self._mode("rollback journal"), contextlib.closing(sqlite3.connect(trail.trail_db_path())) as writer, \
                mock.patch.object(trail, "_BUSY_TIMEOUT_MS", 20):
            writer.execute("BEGIN EXCLUSIVE")
            writer.execute("DELETE FROM decisions WHERE 0")
            with contextlib.closing(sqlite3.connect(self.board)):
                (trail.trail_db_path().with_name("trail.db-journal")).touch()
                self.assertEqual(self._get(ROUTES[1], 503)["detail"]["code"], "store_unavailable")
            writer.rollback()
        self.assertEqual(len(self._get(ROUTES[1])["workstreams"]), 3)

    def test_a_store_replaced_during_the_read_is_never_mixed_into_it_nor_served_from_it(self) -> None:
        before, copied = self._control()[1], self.home / "replacement.db"
        self._forget()
        with contextlib.closing(sqlite3.connect(self.board)) as source, contextlib.closing(sqlite3.connect(copied)) as copy:
            source.backup(copy)
            copy.execute("UPDATE tasks SET title = '[define] Replaced', skills = '[\"factonio:define\"]' WHERE id = 't_quiet'")
            copy.commit()  # the same ids, events and versions
        with self._projections(lambda: os.replace(copied, self.board)) as batches:
            self.assertEqual(self._get(ROUTES[1]), before)
        self.assertEqual(len(batches), 1)
        after = self._control()
        self.assertNotEqual(after[1], before)
        self.assertEqual(self._bodies(), after)

    def test_a_store_replaced_while_it_is_opened_is_opened_again(self) -> None:
        expected, identities = self._control(), iter([("a", "a"), ("b", "a")])
        self._forget()
        real = ws.store_identities
        with mock.patch.object(ws, "store_identities", side_effect=lambda: next(identities, None) or real()), \
                self._projections() as batches:
            self.assertEqual(self._get(ROUTES[1]), expected[1])
        self.assertEqual(len(batches), 1)

