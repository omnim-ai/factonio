"""A short-lived board writer must not starve a cold Workstream GET."""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, Optional
from unittest import mock

from tests import test_v2_owner_gates as gates
from tests._repo_fixtures import seed_mode
from tests._env import isolated_hermes_home
from tests.test_plan_review import WS, _owner
from tests.test_summary_api_enrichment import OTHER, WORKSTREAM, _seed_cards
from tests.test_v2_inbox import _seed_mixed
from tests.test_v2_workstreams import API, _client, _home

from factonio import ledger, metrics, trail
from factonio.foundation.store_kanban import read_snapshot
from factonio.orchestrator import pause, pause_owner, plan_review, repair_questions
from factonio.projections import memo, watermark
from factonio.projections.workstream_grains import VIEW
from factonio.ledger import store as event_store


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
            ledger.append(OTHER, lambda _: [])
            _, client = _client()
            before = state(client.get(route))
            self.assertEqual(before, (OTHER, "k0.t0", "waiting", 0))

        with isolated_hermes_home() as home:
            _seed_cards(home, time.time())
            ledger.append(OTHER, lambda _: [])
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
                self.assertEqual(before[OTHER]["framing_steps"][0]["latest"]["title"], "In the WAL")
                self.assertGreater(os.stat(f"{board}-wal").st_size, 0)
            during, fetches = self._get_during(client, "/v2/workstreams", lambda: _rename(board, "[define] Renamed"))
        self.assertEqual((rows(during), fetches), (before, 1))
        after = rows(client.get(f"{API}/v2/workstreams"))
        self.assertEqual((after[OTHER]["framing_steps"][0]["latest"]["title"], after[OTHER]["status"], after[OTHER]["running_count"]),
                         ("Renamed", "in_progress", 1))
        self.assertEqual(after[WORKSTREAM], before[WORKSTREAM])
        self.assertEqual(_files(home), files)

    def test_the_inbox_serves_one_decision_trail_view_and_the_next_get_the_decision(self) -> None:
        with _home() as home:
            _seed_mixed(home)
            _, client = _client()
            before, files = client.get(f"{API}/v2/inbox").json(), _files(home)
            from factonio.projections import ledger
            from tests.test_v2_foundation import _design_question

            read = ledger.read_questions

            def answer_after_snapshot() -> Any:
                snapshot = read()
                _design_question("ws-in", approve=True)
                return snapshot

            with mock.patch.object(ledger, "read_questions", side_effect=answer_after_snapshot) as reads:
                during = client.get(f"{API}/v2/inbox")
            self.assertEqual((during.status_code, reads.call_count), (200, 1), during.text)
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
            for store in (home / "kanban.db", ledger.ledger_path()):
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
        self.assertEqual(client.get(f"{API}{route}").json()["framing_steps"][0]["latest"]["title"], f"Board {times - 1}")


# Another process: a real reader held after its last query until told to finish.
_READER = """
import sys
from unittest import mock
from factonio import ledger as events_db
from factonio.ledger import store as event_store
from factonio.orchestrator import repair_questions
from factonio.projections import events, intervention_reads, ledger, watermark

def promise():
    try:
        repair_questions.read_facts("acme-api-other", "promise_change", "t_other", None)
    except repair_questions.Changed:
        return  # the board was read; this Define Card is not a waiting amendment
    raise AssertionError("the ordinary Define Card cannot offer a changed promise")

module, seam, read = {
    "events": (watermark, "watermark_on", lambda: events.changes_since(None)),
    "trail": (event_store, "_history", lambda: ledger.load_ledger(ledger.parse_query({}), {})),
    "card": (intervention_reads, "watermark_on", lambda: intervention_reads._card_facts("t_other", {})),
    "plan": (event_store, "_events", lambda: events_db.read("acme-api-other")),
    "promise": (repair_questions, "query_workstreams_cards", promise),
    "rows": (event_store, "_history", lambda: events_db.histories("note.recorded")),
}[sys.argv[1]]
query = getattr(module, seam)

def held(*args, **kwargs):
    result = query(*args, **kwargs)
    print("READY", flush=True)
    sys.stdin.readline()
    if sys.argv[2] == "fails":
        raise OSError("disk I/O")
    return result

with mock.patch.object(module, seam, side_effect=held):
    try:
        read()
    except (OSError, watermark.StoreUnavailableError):
        print("FAILED")
    else:
        print("SERVED")
"""


class TestOverlappingReads(unittest.TestCase):
    def test_a_reader_in_another_process_that_outlasts_a_detail_read_leaves_at_most_what_the_next_read_removes(self) -> None:
        both = ("kanban.db", "ledger.db")
        for reader, end, joined, commit, then in (
                ("events", "serves", both, None, "read"), ("trail", "serves", ("ledger.db",), None, "read"),
                ("card", "serves", both, None, "read"), ("plan", "serves", ("ledger.db",), None, "read"),
                ("promise", "serves", ("kanban.db",), None, "read"), ("rows", "serves", ("ledger.db",), None, "read"),
                ("card", "fails", both, None, "read"), ("events", "serves", both, "joined", "read"),
                ("events", "serves", both, "first", "read"), ("events", "serves", both, "joined", "write")):
            with self.subTest(reader=reader, end=end, commit=commit, then=then), _home() as home, \
                    contextlib.ExitStack() as cleanup:
                self._outlasted_by_another_process(home, cleanup, reader, end, joined, commit, then)

    def _outlasted_by_another_process(self, home: Path, cleanup: contextlib.ExitStack, reader: str, end: str,
                                      joined: tuple[str, ...], commit: Optional[str], then: str) -> None:
        """``commit``: to both stores before the reader opens them (``first``) or once it has read them (``joined``);
        ``then``: who closes the stores next, a quiet ``read`` or ``write``."""
        _seed_cards(home, time.time())
        _, client = _client()
        route = f"{API}/v2/workstreams/{OTHER}"
        stores = {path.name: path for path in (home / "kanban.db", ledger.ledger_path())}
        seed_mode(OTHER, "feature", "t_other")
        ledger.append(OTHER, lambda _: [ledger.New("note.recorded", "owner", {"text": "Other work"})])
        files, fetch, data = _files(home), metrics.thread_cards, [path.read_bytes() for path in stores.values()]
        self.assertEqual([f for f in files if f.endswith(("-wal", "-shm"))], [])
        others: list[subprocess.Popen[str]] = []

        def write(title: str) -> None:
            _rename(stores["kanban.db"], f"[define] {title}")
            trail.log_decision("note", workstream=OTHER, why=title)

        def start_then_fetch(*args: Any, **kwargs: Any) -> Any:
            if commit == "first":
                write("Newer")
            other = cleanup.enter_context(subprocess.Popen(
                [sys.executable, "-B", "-c", _READER, reader, end], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}))
            cleanup.callback(other.kill)
            self.assertEqual(other.stdout.readline(), "READY\n")
            others.append(other)
            if commit == "joined":
                write("Newer")
            return fetch(*args, **kwargs)

        with mock.patch.object(metrics, "thread_cards", side_effect=start_then_fetch):
            detail = client.get(route)
        self.assertEqual((detail.status_code, len(others)), (200, 1), detail.text)
        self.assertEqual(detail.json()["framing_steps"][0]["latest"]["title"], "Other work")
        out, _ = others[0].communicate("\n", timeout=30)
        self.assertEqual((out, others[0].returncode), ("SERVED\n" if end == "serves" else "FAILED\n", 0))
        # SQLite removes the pair only on a close that may write; the other process's ``mode=ro`` one may not.
        pairs = {str(stores[name].relative_to(home)) + suffix for name in joined for suffix in ("-wal", "-shm")}
        self.assertLessEqual(set(files), set(_files(home)))
        self.assertLessEqual(set(_files(home)) - set(files), pairs)
        if then == "write":
            write("Newest")
            self.assertEqual(_files(home), files)
        title = "Newest" if then == "write" else "Newer" if commit else "Other work"
        after = client.get(route)
        self.assertEqual((after.status_code, after.json()["framing_steps"][0]["latest"]["title"]), (200, title), after.text)
        self.assertEqual(_files(home), files)
        if not commit:
            self.assertEqual([path.read_bytes() for path in stores.values()], data)
        notes = [why for why in ("Newer", "Newest") if commit and (why == "Newer" or then == "write")]
        for name, sql, rows in (("kanban.db", "SELECT title FROM tasks WHERE id = 't_other'", [f"[define] {title}"]),
                                ("ledger.db", "SELECT json_extract(data, '$.text') FROM events WHERE json_extract(data, '$.code') = 'note' ORDER BY seq", notes)):
            with closing(sqlite3.connect(f"{stores[name].as_uri()}?immutable=1", uri=True)) as conn:
                self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual([row[0] for row in conn.execute(sql)], rows)

    def test_a_change_feed_read_that_outlasts_a_detail_read_leaves_no_sidecar(self) -> None:
        for commit in (False, True):
            with self.subTest(commit=commit), isolated_hermes_home() as home:
                self._detail_then_events(home, commit)

    def _detail_then_events(self, home: Path, commit: bool) -> None:
        """Detail pauses in its card fetch, ``/v2/events`` opens both stores and outlasts it."""
        _seed_cards(home, time.time())
        _, client = _client()
        memo.clear()
        files = _files(home)
        self.assertEqual([f for f in files if f.endswith(("-wal", "-shm"))], [])
        reached, resume = ({n: threading.Event() for n in ("detail", "events")} for _ in range(2))
        responses: dict[str, Any] = {}
        fetch, mark_on = metrics.thread_cards, watermark.watermark_on

        def pause(name: str) -> None:
            reached[name].set()
            self.assertTrue(resume[name].wait(30), f"{name} was never resumed")

        def paused_fetch(*args: Any, **kwargs: Any) -> Any:
            pause("detail")
            return fetch(*args, **kwargs)

        def paused_mark(*args: Any, **kwargs: Any) -> Any:
            mark = mark_on(*args, **kwargs)
            pause("events")
            return mark

        def get(name: str, path: str) -> threading.Thread:
            def run() -> None:
                responses[name] = client.get(f"{API}{path}")

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            self.assertTrue(reached[name].wait(30), f"{name} never reached its pause")
            return thread

        with mock.patch.object(metrics, "thread_cards", side_effect=paused_fetch), \
                mock.patch.object(watermark, "watermark_on", side_effect=paused_mark):
            try:
                detail = get("detail", f"/v2/workstreams/{OTHER}")
                if commit:
                    _rename(home / "kanban.db", "[define] Renamed")
                events = get("events", "/v2/events")
                for name, thread in (("detail", detail), ("events", events)):
                    resume[name].set()
                    thread.join(30)
                    self.assertFalse(thread.is_alive(), name)
            finally:
                for event in resume.values():
                    event.set()
        left = _files(home)  # before any other read
        self.assertEqual({n: r.status_code for n, r in responses.items()}, {"detail": 200, "events": 200})
        self.assertEqual(responses["detail"].json()["framing_steps"][0]["latest"]["title"], "Other work")
        self.assertEqual(left, files)

    def test_the_pause_reads_of_a_list_or_detail_that_outlast_a_scope_read_leave_no_sidecar(self) -> None:
        for pin, module, last_read in ((watermark.open_ledger_snapshot, ledger, "streams_with"),
                                       (watermark.pin_kanban, pause_owner, "board_file")):
            with self.subTest(last_read=last_read), isolated_hermes_home() as home, contextlib.ExitStack() as scope:
                _seed_cards(home, time.time())
                files, read = _files(home), getattr(module, last_read)
                scope.enter_context(pin())

                def scope_ends_first(*args: Any, read: Any = read, scope: Any = scope) -> Any:
                    scope.close()
                    return read(*args)

                with mock.patch.object(module, last_read, side_effect=scope_ends_first) as reads:
                    self.assertIn(OTHER, pause.listed_states([OTHER]))
                self.assertTrue(reads.called)
                self.assertEqual(_files(home), files)

    def test_a_read_that_fails_under_an_overlapping_one_is_released_with_it(self) -> None:
        with isolated_hermes_home() as home:
            _seed_cards(home, time.time())
            board, files = home / "kanban.db", _files(home)
            with contextlib.ExitStack() as other:
                with self.assertRaisesRegex(sqlite3.OperationalError, "disk I/O"), watermark.pin_kanban() as conn, \
                        read_snapshot(conn):
                    other.enter_context(watermark.open_kanban())
                    raise sqlite3.OperationalError("disk I/O")
                _rename(board, "[define] Newer")  # no snapshot is left to hold the checkpoint back
                with closing(sqlite3.connect(board, timeout=0)) as writer:
                    self.assertEqual(writer.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0], 0)
            self.assertEqual(_files(home), files)

    def test_an_idle_read_is_not_discarded_by_the_checkpoint_of_an_overlapping_one(self) -> None:
        """The commit reaches the board file only once the read that began on the idle board has finished."""
        with isolated_hermes_home() as home:
            _seed_cards(home, time.time())
            board, files = home / "kanban.db", _files(home)
            with watermark.open_kanban() as idle:
                assert idle is not None
                with watermark.pin_kanban():
                    _rename(board, "[define] Newer")
                title = idle.execute("SELECT title FROM tasks WHERE id = 't_other'").fetchone()[0]
            self.assertEqual((title, _files(home)), ("[define] Other work", files))
            with watermark.open_kanban() as after:
                assert after is not None
                self.assertEqual(after.execute("SELECT title FROM tasks WHERE id = 't_other'").fetchone()[0],
                                 "[define] Newer")


class TestCheckpointsDuringGuardedReads(unittest.TestCase):
    """A commit and a checkpoint land after a real query of an owner's guarded read, while another connection holds the
    store's empty WAL: the read keeps its snapshot, so an unchanged plan or promise stays available."""

    @contextlib.contextmanager
    def _checkpoint_after(self, module: Any, seam: str, store: Path, commit: Callable[[], Any],
                          due: Callable[[], Any] = lambda: True) -> Iterator[None]:
        """Run ``commit`` and a passive checkpoint of ``store`` after each query ``module.seam`` made once ``due``."""
        query, checkpoints = getattr(module, seam), []
        with closing(sqlite3.connect(store, check_same_thread=False)) as keeper:
            keeper.execute("SELECT 1 FROM sqlite_master").fetchone()
            self.assertEqual(os.stat(f"{store}-wal").st_size, 0)

            def commit_after_query(*args: Any, **kwargs: Any) -> Any:
                result = query(*args, **kwargs)
                if due():
                    commit()
                    checkpoints.append(keeper.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()[1])
                return result

            with mock.patch.object(module, seam, side_effect=commit_after_query):
                yield
        self.assertTrue(checkpoints and all(checkpoints), checkpoints)  # frames of the commit were in the WAL

    def _heartbeat(self, card: str) -> None:
        with closing(sqlite3.connect(os.environ["HERMES_KANBAN_DB"], timeout=1)) as writer:
            writer.execute("INSERT INTO task_events (task_id, kind, created_at) VALUES (?, 'heartbeat', 1)", (card,))
            writer.commit()

    def test_plan_status_stays_available_and_a_genuine_error_does_not(self) -> None:
        with _owner() as fx:
            card = fx.defined()
            fx.policy("ask")
            quiet = fx.status()
            self.assertEqual((quiet["ok"], quiet["state"]), (True, "awaiting"), quiet)
            query = event_store._events

            def note(unrelated: bool = False) -> None:
                # The writer also reads the stream. Hold only the reader's snapshot.
                with mock.patch.object(event_store, "_events", query):
                    if unrelated:
                        trail.log_decision("note", workstream=WS, why="Unrelated note")
                    else:
                        ledger.append(WS, lambda _: [ledger.New("note.recorded", "owner", {"text": "Note"})])

            for path, commit in (
                (Path(os.environ["HERMES_KANBAN_DB"]), lambda: self._heartbeat(card)),
                (ledger.ledger_path(), lambda: note(True)),
                (ledger.ledger_path(), note),
            ):
                with self.subTest(store=path.name), self._checkpoint_after(event_store, "_events", path, commit):
                    self.assertEqual(fx.status(), quiet)
                self.assertEqual(fx.status(), quiet)
            with mock.patch.object(event_store, "_events", side_effect=sqlite3.OperationalError("disk I/O error")):
                self.assertFalse(fx.status()["ok"])

    def test_an_approval_is_recorded_once_and_reported_with_its_decision(self) -> None:
        with _owner() as fx:
            card = fx.defined()
            fx.policy("ask")
            version = fx.status()["version"]
            with self._checkpoint_after(plan_review, "observe_plan", Path(os.environ["HERMES_KANBAN_DB"]),
                                        lambda: self._heartbeat(card), due=fx.decisions):
                result = fx.choose("approve")
            [row] = fx.decisions()
            self.assertEqual((result["ok"], result.get("state"), result.get("version"), result.get("decision_id")),
                             (True, "approved", version, row["id"]), result)
            self.assertEqual(fx.status()["state"], "approved")

    def test_a_valid_promise_approval_is_recorded_on_the_first_request(self) -> None:
        case = gates.TestPromiseGate()
        case.setUp()
        self.addCleanup(case.doCleanups)
        with case.waiting():
            sent = dict(gates.body(case.offers()["approve_promise"]), note="Approved as shown.")
            with mock.patch.object(repair_questions, "query_workstreams_cards", side_effect=sqlite3.OperationalError("disk I/O")):
                case.refused(case.api.post(gates.PROMISE, sent), 503, "store_unavailable")
            self.assertEqual(case.made(), [])
            with self._checkpoint_after(repair_questions, "query_workstreams_cards", Path(os.environ["HERMES_KANBAN_DB"]),
                                        lambda: self._heartbeat("t_am"), due=lambda: not case.made()):
                done = case.recorded(case.api.post(gates.PROMISE, sent))
            self.assertEqual([row.id for row in case.made()], [done["decision_id"]])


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
            with self.assertRaises(watermark.StoreChangedError), watermark.pin_kanban() as pinned, read_snapshot(pinned):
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
