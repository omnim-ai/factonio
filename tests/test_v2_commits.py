"""`GET /v2/inbox` and `GET /v2/workstreams` while other connections commit to the real stores: one projection per cold
scope, each response one committed state, the next read the newest one, and no failure stored or shared past recovery."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from typing import Any
from unittest import mock

from tests import test_land_gate_wiring as lg
from tests import test_projection_store as restarts
from tests import test_v2_specialists as fx
from tests import test_v2_workstreams as views
from tests._repo_fixtures import _set_repo_field

from factonio import trail
from factonio.foundation import store_snapshot
from factonio.orchestrator import pause_owner
from factonio.projections import memo
from factonio.projections import specialists as sp
from factonio.projections import status_shares, workstream_reads
from factonio.projections import workstreams as ws

ROUTES = ("/v2/inbox?scope=global&focus_session=sess_repro", "/v2/workstreams?scope=global&focus_session=sess_repro")
MODES = ("idle WAL", "active WAL", "rollback journal")
PEER, QUIET = "t-peer", "t-quiet"  # another Workstream building the same Change / one nothing here touches


class _Stores(fx._Home):
    REVIEWED = True  # the Repository has a specialist policy and a finished round

    def setUp(self) -> None:
        super().setUp()
        self.board = self.home / "kanban.db"
        insert = views._fixtures()[1]._insert_cards
        insert(self.board, PEER, [{**fx._build(), "id": "t_peer"}])
        insert(self.board, QUIET, [{**fx._build(pr=77), "id": "t_quiet"}])
        if self.REVIEWED:
            cards = lg._round(fx.POLICY)
            lg._finish(cards["sdk"], "pass", "sdk")
            lg._finish(cards["maint"], "pass", "maint")
        else:
            _set_repo_field("acme-sample", specialist_reviewers=[])
            trail.log_decision("approve_design", workstream=fx.WS, phase="design", why="", evidence={})
        restarts._restart()
        self._forget()
        self.addCleanup(self._forget)
        self.client = views._client()[1]

    def _forget(self) -> None:
        sp._RECORDS.clear()
        sp._INDEX.clear()
        restarts._restart()

    def _cold(self) -> None:
        shutil.rmtree(restarts._store_dir(), ignore_errors=True)
        self._forget()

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


class TestReadsDuringCommits(_Stores):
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
                with self._projections() as batches:
                    self.assertEqual((late, self._bodies()), ([after[0]], after))
                self.assertEqual(batches, [])  # the older read finished last and displaced nothing
                self.assertEqual(memo._FLIGHTS, {})

    def test_commits_that_keep_spoiling_the_copy_of_either_store_exhaust_one_budget_of_three(self) -> None:
        real, n = store_snapshot._copy, itertools.count(100)
        for at in (0, 1):
            for spoiled, status, copies in ((0, 200, 2), (2, 200, 4), (99, 503, 3 + at)):
                with self.subTest(store=("board", "Trail")[at], spoiled=spoiled), self._mode("idle WAL"):
                    self._forget()
                    taken, lost = [], []

                    def copy(conn: sqlite3.Connection, at: int = at, spoiled: int = spoiled, taken: list[int] = taken,
                             lost: list[int] = lost) -> sqlite3.Connection:
                        store = self._stores().index(conn.execute("PRAGMA database_list").fetchone()[2])
                        found = real(conn)
                        taken.append(store)
                        if store == at and len(lost) < spoiled:
                            lost.append(store)
                            self._commit(next(n))
                        return found

                    with mock.patch.object(store_snapshot, "_copy", side_effect=copy), self._projections() as batches:
                        body = self._get(ROUTES[0], status)
                    self.assertEqual((len(taken), len(batches)), (copies, status == 200))
                    if status == 503:
                        self.assertEqual((len(lost), body["detail"]["code"]), (3, "store_unavailable"))
                        self.assertNotIn(str(self.home), json.dumps(body))
                    self.assertEqual(self._bodies(), self._control())

    def test_a_commit_during_the_pause_read_keeps_the_pause_state_known(self) -> None:
        real, n = pause_owner.chunked_in_query, itertools.count(200)
        for mode in MODES:
            for commits in (0, 1, 2):
                with self.subTest(mode=mode, commits=commits), self._mode(mode):
                    left = [commits]

                    def lookup(*args: Any, left: list[int] = left, **kwargs: Any) -> Any:
                        if left[0]:
                            left[0] -= 1
                            self._commit(next(n))
                        return real(*args, **kwargs)

                    with mock.patch.object(pause_owner, "chunked_in_query", side_effect=lookup) as lookups:
                        listed = {w["workstream"]: w["paused"] for w in self._get(ROUTES[1])["workstreams"]}
                        detail = self._get(f"/v2/workstreams/{fx.WS}")["paused"]
                    self.assertEqual((listed[fx.WS], detail, lookups.call_count), (False, False, 2))

    def test_simultaneous_reads_leave_no_sidecar_beside_idle_stores(self) -> None:
        """Another read joins every WAL a connection of this one opens and outlives it, as a simultaneous one can."""
        connect, opened = sqlite3.connect, set[str]()
        with self._mode("idle WAL"), contextlib.ExitStack() as peers:
            before = [Path(p).read_bytes() for p in self._stores()]

            class Joined(sqlite3.Connection):
                def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
                    done = super().execute(sql, *args)
                    for path in stores:
                        if os.path.exists(f"{path}-wal"):
                            peer = peers.enter_context(contextlib.closing(connect(
                                f"file:{path}?mode=ro", uri=True, check_same_thread=False)))
                            peer.execute("SELECT 1 FROM sqlite_master").fetchone()
                    return done

            def joining(database: str, *args: Any, **kwargs: Any) -> sqlite3.Connection:
                opened.update(p for p in stores if Path(p).as_uri() in database)
                return connect(database, *args, **kwargs, factory=Joined)

            stores = self._stores()
            with mock.patch.object(sqlite3, "connect", side_effect=joining):
                for route in (*ROUTES, f"/v2/workstreams/{fx.WS}"):
                    self._get(route)
        self.assertEqual(opened, set(stores))
        for path, content in zip(stores, before, strict=True):
            self.assertEqual([p.name for p in Path(path).parent.glob(f"{Path(path).name}-*")], [])
            self.assertEqual(Path(path).read_bytes(), content)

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
        with unprovable, self._projections() as batches:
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

    @contextlib.contextmanager
    def _held_trail(self, mode: str) -> Iterator[Callable[[], None]]:
        """The Trail under another connection's exclusive lock mid-write; the call inside releases it."""
        with self._mode(mode), mock.patch.object(trail, "_BUSY_TIMEOUT_MS", 20), \
                mock.patch.object(store_snapshot, "_HELD_S", 0.02), \
                contextlib.closing(sqlite3.connect(trail.trail_db_path(), isolation_level=None,
                                                   check_same_thread=False)) as writer:
            writer.execute(f"PRAGMA locking_mode={'EXCLUSIVE' if mode == 'idle WAL' else 'NORMAL'}")
            writer.execute("BEGIN EXCLUSIVE")
            writer.execute("CREATE TABLE uncommitted (n INTEGER)")

            def release() -> None:
                if writer.in_transaction:
                    writer.execute("ROLLBACK")
                writer.close()

            yield release

    def test_a_trail_held_locked_leaves_workstreams_served_with_unknown_pause_and_the_inbox_unavailable(self) -> None:
        detail = f"/v2/workstreams/{fx.WS}"
        for mode in ("rollback journal", "idle WAL"):
            for warm in (False, True):
                with self.subTest(mode=mode, warm=warm):
                    self._forget()
                    healthy = [*self._bodies(), self._get(detail)]
                    if not warm:
                        self._cold()
                    with self._held_trail(mode) as release:
                        for _ in range(2):
                            listed = self._get(ROUTES[1])["workstreams"]
                            self.assertEqual([w["paused"] for w in listed], [None] * 3)
                            self.assertIsNone(self._get(detail)["paused"])
                            error = self._get(ROUTES[0], 503)["detail"]
                            self.assertEqual(error["code"], "store_unavailable")
                            self.assertNotIn(str(self.home), json.dumps(error))
                        release()
                        self.assertEqual([*self._bodies(), self._get(detail)], healthy)
                        self._forget()  # nor does a restart find anything the locked reads left
                        self.assertEqual([*self._bodies(), self._get(detail)], healthy)
                    self.assertEqual(list(trail.trail_db_path().parent.glob("trail.db-*")), [])

    def test_a_lock_released_while_workstreams_project_mixes_nothing_into_them(self) -> None:
        with self._held_trail("rollback journal") as release:
            listed = self._get(ROUTES[1])["workstreams"]
            locked = [{**w, "paused": False if w["workstream"] == fx.WS else None} for w in listed]
            self._cold()
            with self._projections(release) as batches:
                self.assertEqual(self._get(ROUTES[1])["workstreams"], locked)  # only the later pause read is healthy
            self.assertEqual(len(batches), 1)
            self.assertEqual(self._bodies(), self._control())

    def test_a_trail_lost_after_it_was_found_readable_fails_every_read(self) -> None:
        healthy = self._bodies()

        def lost(conn: Any, real: Any) -> Any:
            if conn is not None and conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'decisions'").fetchone():
                conn.close()
                raise sqlite3.OperationalError("database is locked")
            return real(conn)

        live, copied = (partial(lost, real=read) for read in (store_snapshot._live, store_snapshot._copy))
        with self._mode("active WAL"), mock.patch.object(store_snapshot, "_live", side_effect=live), \
                mock.patch.object(store_snapshot, "_copy", side_effect=copied):
            for route in (*ROUTES, f"/v2/workstreams/{fx.WS}"):
                self.assertEqual(self._get(route, 503)["detail"]["code"], "store_unavailable")
        self.assertEqual(self._bodies(), healthy)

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



class TestLateReadsWithoutReviews(_Stores):
    """No review applies, so views are persisted and a later read shares what an older one still computes."""

    REVIEWED = False

    def test_an_older_read_that_finishes_last_keeps_the_newer_memo_grains_and_persisted_entries(self) -> None:
        for n, mode in enumerate(MODES):
            with self.subTest(mode=mode), self._mode(mode):
                before = self._control()
                self._cold()
                shared, late, real_await = threading.Event(), list[Any](), memo.Batch._await_others

                def awaited(batch: Any, real: Any = real_await, seen: threading.Event = shared) -> None:
                    if batch._waits:
                        seen.set()  # the newer read has published its own and now waits for the older one's
                    real(batch)

                newer = threading.Thread(target=lambda late=late: late.append(
                    views._client()[1].get(fx.API + ROUTES[1]).json()), daemon=True)

                def during(seen: threading.Event = shared, newer: threading.Thread = newer, n: int = n) -> None:
                    self._commit(n)
                    newer.start()
                    self.assertTrue(seen.wait(10))

                with mock.patch.object(memo.Batch, "_await_others", awaited), self._projections(during) as batches:
                    self.assertEqual(self._get(ROUTES[1]), before[1])
                    newer.join(10)
                self.assertEqual(batches, [sorted((fx.WS, PEER, QUIET)), [fx.WS]])
                after = self._control()
                self.assertEqual(late, [after[1]])
                fx._snapshot(pr=99)  # a Merge Gate write no view reads: reuse now rests on what each one recorded
                with self._projections() as batches:
                    self.assertEqual(self._bodies(), after)
                    self._forget()
                    self.assertEqual(self._bodies(), after)  # restarted: every persisted entry is the newest one
                self.assertEqual(batches, [])


class _Exit:
    """A writer of ``path`` that commits (at ``begin``, else at the reads' ``at``-th touch of a store) and closes at that
    touch (else at the next one). A touch: ``stores`` opened, a statement on that connection run or its pages copied."""

    def __init__(self, path: str, stores: tuple[str, ...], at: int) -> None:
        self.path, self.stores, self.at = path, stores, at
        self.connect, self.touches, self.closed = sqlite3.connect, 0, False
        self.writer: Any = None

    def begin(self) -> None:
        self.writer = self.connect(self.path, timeout=2, check_same_thread=False)
        self.writer.execute("INSERT INTO exits VALUES (?)", (self.at,))
        self.writer.commit()

    def close(self) -> None:
        self.writer.close()
        self.closed = True

    def touch(self) -> None:
        self.touches += 1
        if self.writer is None and self.touches == self.at:
            self.begin()
        elif self.writer is not None and self.touches >= self.at and not self.closed:
            self.close()

    def watched(self, database: Any, *args: Any, **kwargs: Any) -> sqlite3.Connection:
        if not any(store in str(database) for store in self.stores):
            return self.connect(database, *args, **kwargs)
        touch = self.touch

        class Watched(sqlite3.Connection):
            def execute(self, *args: Any) -> sqlite3.Cursor:
                done = super().execute(*args)
                touch()
                return done

            def backup(self, *args: Any, **kwargs: Any) -> None:
                super().backup(*args, **kwargs)
                touch()

        conn = self.connect(database, *args, **kwargs, factory=Watched)
        touch()
        return conn


class TestLastWriterExits(_Stores):
    """The last writer of a WAL store closes at every point a read touches that store: SQLite removes its sidecars and
    checkpoints it exactly as with no reader, so a read never outlives it on the source."""

    def _left(self, path: str) -> tuple[bytes, list[str]]:
        """The main file without its header (whose change counter follows each writer) and the sidecars beside it."""
        return Path(path).read_bytes()[100:], sorted(p.name for p in Path(path).parent.glob(f"{Path(path).name}-*"))

    def _alone(self, path: str, at: int) -> tuple[bytes, list[str]]:
        alone = _Exit(path, (), at)
        alone.begin()
        self.assertTrue(os.path.exists(f"{path}-wal"))
        alone.close()
        return self._left(path)

    def _every_exit(self, routes: tuple[str, ...]) -> None:
        with self._mode("idle WAL"):
            for path in self._stores():
                with contextlib.closing(sqlite3.connect(path)) as conn:
                    conn.execute("CREATE TABLE exits (n INTEGER)")
                    conn.commit()
            seeds = {path: Path(path).read_bytes() for path in self._stores()}
            for route, path, before in itertools.product(routes, self._stores(), (True, False)):
                with self.subTest(route=route, store=Path(path).name, writer_open_before=before):
                    self._restore(seeds)
                    expected, at = self._get(route), 1
                    while self._exit_at(at, path, before, route, expected, seeds):
                        at += 1
                    self.assertGreater(at, 3)

    def _exit_at(self, at: int, path: str, before: bool, route: str, expected: Any, seeds: dict[str, bytes]) -> bool:
        """Whether the read still had an ``at``-th touch for the writer to leave at."""
        self._restore(seeds)
        alone = self._alone(path, at)
        self._restore(seeds)
        self._forget()
        leaving = _Exit(path, self._stores(), at)
        if before:
            leaving.begin()
        with mock.patch.object(sqlite3, "connect", side_effect=leaving.watched):
            self.assertEqual(self._get(route), expected)
        if leaving.closed:
            self.assertEqual(self._left(path), alone, f"the writer left at touch {at}")
            return True
        if leaving.writer is not None:
            leaving.close()
        return False

    def _restore(self, seeds: dict[str, bytes]) -> None:
        for path, seed in seeds.items():
            for end in ("", "-wal", "-shm"):
                Path(f"{path}{end}").unlink(missing_ok=True)
            Path(path).write_bytes(seed)

    def test_at_any_point_of_a_read_it_leaves_what_it_leaves_alone(self) -> None:
        self._every_exit((*ROUTES, f"/v2/workstreams/{fx.WS}"))

    def test_at_any_point_of_a_paused_detail_it_leaves_what_it_leaves_alone(self) -> None:
        from factonio import orchestrator

        self.assertTrue(orchestrator.pause_workstream(fx.WS)["ok"])
        detail = f"/v2/workstreams/{fx.WS}"
        self.assertTrue(self._get(detail)["pause"]["decision_id"])
        self._every_exit((detail,))


class TestLateReads(_Stores):
    """Overlapping reads of an older and a newer state, whichever captures or finishes first: what the newer one kept
    stays, and the next read, warm or restarted, projects nothing. Event ids that fall or repeat change nothing."""

    REVIEWED = False
    CHANGES = ("append", "delete", "replace")

    def _change(self, change: str) -> None:
        if change == "replace":
            copied = self.home / "replacement.db"
            with contextlib.closing(sqlite3.connect(self.board)) as source, contextlib.closing(sqlite3.connect(copied)) as copy:
                source.backup(copy)
                copy.execute("UPDATE tasks SET title = title || '!' WHERE id = 't_b21'")
                copy.commit()
            os.replace(copied, self.board)
            return
        with contextlib.closing(sqlite3.connect(self.board, timeout=2)) as conn:
            conn.execute("DELETE FROM task_events WHERE id = (SELECT MAX(id) FROM task_events)" if change == "delete" else
                         "INSERT INTO task_events (task_id, kind, created_at) VALUES ('t_b21', 'claimed', 9)")
            conn.execute("UPDATE tasks SET title = title || '!' WHERE id = 't_b21'")
            conn.commit()

    def _seed_event(self) -> None:
        with contextlib.closing(sqlite3.connect(self.board, timeout=2)) as conn:
            conn.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES ('t_b21', 'created', 8)")
            conn.commit()

    def _cases(self) -> Iterator[str]:
        for mode, change in itertools.product(MODES, self.CHANGES):
            if (mode, change) != ("active WAL", "replace"):  # its writer would keep the replaced file open
                with self.subTest(mode=mode, change=change):
                    self._seed_event()
                    with self._mode(mode):
                        self._cold()
                        yield change

    def _reuses_everything(self) -> None:
        after = self._control()
        with self._projections() as batches:
            self.assertEqual(self._bodies(), after)
            self._forget()
            self.assertEqual(self._bodies(), after)  # restarted: the persisted entries are the newer ones too
        self.assertEqual(batches, [])

    @contextlib.contextmanager
    def _paused_at(self, owner: Any, name: str, during: Callable[[], None]) -> Iterator[None]:
        """``during`` runs once, right after the first call of ``owner.name`` returned."""
        real, once = getattr(owner, name), [during]

        def call(*args: Any, **kwargs: Any) -> Any:
            found = real(*args, **kwargs)
            if once:
                once.pop()()
            return found

        with mock.patch.object(owner, name, call):
            yield

    def test_an_older_read_that_finishes_last_displaces_nothing(self) -> None:
        for owner, name in ((store_snapshot, "_capture"), (store_snapshot.Tries, "instant"), (ws, "watermark_on"), (ws, "restore")):
            for change in self._cases():
                with self.subTest(older_read_waits_after=name):
                    def newer(change: str = change) -> None:
                        self._change(change)
                        reader = threading.Thread(target=self._bodies)
                        reader.start()
                        reader.join(20)
                        self.assertFalse(reader.is_alive())

                    with self._paused_at(owner, name, newer):
                        self._get(ROUTES[1])
                    self._reuses_everything()

    def test_a_newer_read_that_began_first_and_finishes_last_is_kept(self) -> None:
        for change in self._cases():
            older_projected, committed = threading.Event(), threading.Event()
            real, first = ws._project_batch, threading.get_ident()

            def project(*args: Any, real: Any = real, first: int = first, projected: threading.Event = older_projected,
                        committed: threading.Event = committed) -> Any:
                if threading.get_ident() != first and not committed.is_set():
                    projected.set()
                    self.assertTrue(committed.wait(20))
                return real(*args)

            older = threading.Thread(target=self._bodies)

            def overtaken(older: threading.Thread = older, projected: threading.Event = older_projected,
                          committed: threading.Event = committed, change: str = change) -> None:
                older.start()  # begins after this read, and captures before it
                self.assertTrue(projected.wait(20))
                self._change(change)
                committed.set()
                older.join(20)

            with mock.patch.object(ws, "_project_batch", side_effect=project), self._paused_at(ws, "store_identities", overtaken):
                self._get(ROUTES[1])
            self._reuses_everything()

    def test_a_state_found_again_by_a_later_read_outlives_a_slow_read_of_the_one_between(self) -> None:
        def title(value: str) -> None:
            with contextlib.closing(sqlite3.connect(self.board, timeout=2)) as conn:
                conn.execute("UPDATE tasks SET title = ? WHERE id = 't_b21'", (value,))
                conn.execute("INSERT INTO task_events (id, task_id, kind, created_at) VALUES (900, 't_b21', 'edited', 9)" if value
                             == "[build] Between" else "DELETE FROM task_events WHERE id = 900")
                conn.commit()

        for restarted in (False, True):
            for mode in MODES:
                with self.subTest(mode=mode, restarted=restarted), self._mode(mode):
                    title("[build] Kept")
                    self._cold()
                    self._bodies()
                    if restarted:
                        self._forget()  # the later read finds that state in the persisted entries
                    title("[build] Between")

                    def later() -> None:
                        title("[build] Kept")
                        reader = threading.Thread(target=self._bodies)
                        reader.start()
                        reader.join(20)

                    with self._projections(later):
                        self._get(ROUTES[1])
                    self._reuses_everything()
                    with mock.patch.object(ws, "persist"):
                        self._forget()
                        self.assertIsNotNone(status_shares.status_shares(ws.load_scope().mark))  # `GET /status` reuses them


    def test_an_older_capture_that_a_later_begun_read_holds_displaces_nothing(self) -> None:
        """This read begins first and copies its WAL last, so it holds the newer state; the other one finishes last."""
        real, first = ws._project_batch, threading.get_ident()
        captured, release = threading.Event(), threading.Event()

        def read() -> Any:
            return ws.load_scope(only=fx.WS)  # alone: reads share the Workstreams that no commit touched

        def project(*args: Any) -> Any:
            if threading.get_ident() != first:
                captured.set()
                self.assertTrue(release.wait(20))
            return real(*args)

        older = threading.Thread(target=read)

        def overtaken() -> None:
            self._change("append")
            older.start()
            self.assertTrue(captured.wait(20))
            self._change("append")

        with self._mode("active WAL"):
            self._change("append")  # so the WAL holds frames, and is copied after the main file
            self._cold()
            with mock.patch.object(ws, "_project_batch", side_effect=project):
                with self._paused_at(store_snapshot, "_back_up", overtaken):
                    newer = read()
                release.set()
                older.join(20)
            with self._projections() as batches:
                self.assertEqual(read().views, newer.views)
                self._forget()
                self.assertEqual(read().views, newer.views)
            self.assertEqual(batches, [])

    def test_a_persisted_state_that_a_later_read_reused_stays_when_memory_has_dropped_it(self) -> None:
        def title(value: str) -> None:
            with contextlib.closing(sqlite3.connect(self.board, timeout=2)) as conn:
                conn.execute("UPDATE tasks SET title = ? WHERE id = 't_b21'", (value,))
                conn.execute("DELETE FROM task_events WHERE id = 900" if value == "[build] Kept" else
                             "INSERT INTO task_events (id, task_id, kind, created_at) VALUES (900, 't_b21', 'edited', 9)")
                conn.commit()

        def later() -> None:
            title("[build] Kept")
            reader = threading.Thread(target=self._bodies)
            reader.start()
            reader.join(20)
            for n in range(memo.MAX_ENTRIES):
                memo.get_or_compute(("other", n), 0, lambda: None)

        with self._mode("idle WAL"):
            title("[build] Kept")
            self._cold()
            self._bodies()
            title("[build] Between")
            with self._projections(later):
                self._get(ROUTES[1])
            with mock.patch.object(ws, "persist"):
                self._forget()
                self.assertIsNotNone(status_shares.status_shares(ws.load_scope().mark))


class TestDetailUnderCommits(_Stores):
    """The detail's one refresh of an idle store that moved, when writers also spoil that second capture."""

    def setUp(self) -> None:
        super().setUp()
        self.commits = itertools.count(300)

    def _read(self, spoiled: int, read: Callable[[], Any]) -> Any:
        real, n, left = store_snapshot._copy, self.commits, [0]

        def begin() -> None:
            self._commit(next(n))
            left[0] = spoiled

        def copy(conn: sqlite3.Connection) -> sqlite3.Connection:
            found = real(conn)
            if left[0]:
                left[0] -= 1
                self._commit(next(n))
            return found

        with mock.patch.object(store_snapshot, "_copy", side_effect=copy), self._projections(begin) as batches:
            return read(), batches

    def test_it_serves_the_commit_when_it_can_and_its_first_whole_read_when_it_cannot(self) -> None:
        route = f"/v2/workstreams/{fx.WS}"
        for spoiled, reads in ((0, 2), (2, 2), (3, 1)):
            with self.subTest(spoiled=spoiled), self._mode("idle WAL"):
                self._cold()
                before = self._get(route)
                self._cold()
                body, batches = self._read(spoiled, lambda: self._get(route))
                self.assertEqual(len(batches), reads)
                self.assertEqual(body == before, reads == 1)
                after = self._get(route)
                self._cold()
                self.assertEqual(after, self._get(route))

    def test_a_board_held_exclusively_after_the_first_whole_read_does_not_discard_it(self) -> None:
        from factonio.foundation.vocabulary import StateUnknown
        from factonio.orchestrator.pause_owner import pending_decisions

        route = f"/v2/workstreams/{fx.WS}"

        def hold() -> None:
            holder = held.enter_context(contextlib.closing(sqlite3.connect(self.board, timeout=2, check_same_thread=False)))
            holder.execute("PRAGMA locking_mode = EXCLUSIVE")
            holder.execute("UPDATE tasks SET title = title || '!' WHERE id = 't_b21'")
            holder.commit()

        with self._mode("idle WAL"), mock.patch.object(store_snapshot, "_HELD_S", 0.02), \
                mock.patch("factonio.orchestrator.detail_pause_fields", return_value={}):  # a later read of its own
            self._cold()
            before = self._get(route)
            self._cold()
            with contextlib.ExitStack() as held, self._projections(hold):
                self.assertEqual(self._get(route), before)
            self._cold()
            with contextlib.ExitStack() as held, self._projections(hold), self.assertRaises(StateUnknown):
                pending_decisions(fx.WS, None)

    def test_a_fault_of_the_second_read_and_an_owner_actions_count_still_fail(self) -> None:
        from factonio.orchestrator.pause_owner import pending_decisions
        from factonio.foundation.vocabulary import StateUnknown

        route = f"/v2/workstreams/{fx.WS}"
        with self._mode("idle WAL"):
            self._cold()
            with self.assertRaises(StateUnknown):
                self._read(3, lambda: pending_decisions(fx.WS, None))
            self.assertIsInstance(pending_decisions(fx.WS, None), int)
            self._cold()

            def damaged(*_args: Any) -> None:
                raise sqlite3.DatabaseError("disk I/O error")

            def fail_next() -> None:
                self._commit(400)
                stack.enter_context(mock.patch.object(store_snapshot, "_copy", side_effect=damaged))

            with contextlib.ExitStack() as stack, self._projections(fail_next):
                self.assertEqual(self._get(route, 503)["detail"]["code"], "store_unavailable")

    def test_a_store_whose_state_cannot_be_asked_is_unavailable_not_an_error(self) -> None:
        with mock.patch.object(ws, "_stat_token", side_effect=PermissionError(13, "denied", str(self.board))):
            error = self._get(f"/v2/workstreams/{fx.WS}", 503)["detail"]
        self.assertEqual(error["code"], "store_unavailable")
        self.assertNotIn(str(self.home), json.dumps(error))


class TestMissingTrail(_Stores):
    def test_a_missing_trail_is_missing_to_every_reader_whatever_lies_beside_it(self) -> None:
        path, tries = trail.trail_db_path(), store_snapshot.Tries()
        path.unlink()
        path.with_name(f"{path.name}.missing").touch()
        with ws.pinned_stores(False, tries) as (_, tconn):
            stand_in = ws.unlent_trail_db(tconn, tries)
        self.assertEqual(workstream_reads._retry_trail(None, [fx.WS], stand_in), {fx.WS: []})

    def test_a_trail_that_appears_during_a_read_that_captured_none_is_not_mixed_into_it(self) -> None:
        for decision, evidence in (("start_workstream", {"spec": "spec.md", "mode": "quick"}), ("close_workstream", {})):
            trail.log_decision(decision, workstream=fx.WS, why="w", evidence=evidence)
        path = trail.trail_db_path()
        content = path.read_bytes()
        for route in (*ROUTES, f"/v2/workstreams/{fx.WS}"):
            with self.subTest(route=route), mock.patch("factonio.orchestrator.listed_paused", return_value={}), \
                    mock.patch("factonio.orchestrator.detail_pause_fields", return_value={}):  # a later read of its own
                path.unlink()
                self._cold()
                missing = self._get(route)
                self._cold()
                with self._projections(lambda: path.write_bytes(content) and None):
                    body = self._get(route)
                after = self._get(route)
                self.assertNotEqual(after, missing)
                self.assertEqual(body, missing if route in ROUTES else after)  # a detail is read again
                self.assertEqual(self._bodies(), self._control())
