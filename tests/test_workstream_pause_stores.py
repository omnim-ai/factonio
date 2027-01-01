"""Workstream pause (#476 Unit 1), store boundary: one non-mutating health check of the board and the Decision Trail
in front of every pause, resume, start, status and Card creation, one ``state_unknown`` envelope naming the
Workstream and the store, no replacement of a lost ledger, archived Cards
as Workstream history, and ``paused: null`` in status whenever the state is unknown.

Every case drives the public owner CLI (`handle_cli`) or the agent tools with real stores, git and Mechanical
Verification (observed, never replaced).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import sqlite3
import sys
import unittest
from pathlib import Path
from typing import Any, Callable, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from tests.test_workstream_pause import WS, _board, _branch, _register_repo, _rows  # noqa: E402

OTHER = "acme-other-ws"


from factonio import ledger  # noqa: E402


def _cli(*argv: str) -> dict[str, Any]:
    """`hermes factonio <argv> --json` in process: its JSON plus ``rc``; an escaping exception fails the test."""
    from factonio.entrypoints.commands import handle_cli, setup_parser

    parser = argparse.ArgumentParser()
    setup_parser(parser)
    out, code = io.StringIO(), 0
    try:
        from tests._repo_fixtures import owner_terminal
        with contextlib.redirect_stdout(out), owner_terminal():
            handle_cli(parser.parse_args([*argv, "--json"]), PLUGIN_ROOT)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return {**json.loads(out.getvalue()), "rc": code}


def _tool(name: str, **args: Any) -> dict[str, Any]:
    from factonio.entrypoints.agent_tools import TOOL_SPECS, _json_tool_handler

    spec = next(s for s in TOOL_SPECS if s.name == f"factonio_{name}")
    return json.loads(_json_tool_handler(spec)(args))


def _card(conn: Any, title: str, *, ws: str = WS, assignee: str = "factonio") -> str:
    """A Card created straight through Hermes: no Trail entry is written for it."""
    from hermes_cli import kanban_db as kb

    return kb.create_task(conn, title=title, assignee=assignee, tenant=ws, skills=["factonio:define"])


def _count(path: Path, table: str) -> Any:
    if not path.exists():
        return None
    try:
        with contextlib.closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)) as conn:
            return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    except sqlite3.Error:
        return "unreadable"


def _stores(home: Path, *, digest: bool = False) -> dict[str, Any]:
    """Each store's presence, permission bits, row count and (``digest``: a store no SQLite connection holds) bytes."""

    out: dict[str, Any] = {}
    for path, table in ((home / "kanban.db", "tasks"), (ledger.ledger_path(), "events")):
        if not path.exists():
            out[path.name] = None
            continue
        out[path.name] = (oct(path.stat().st_mode & 0o777), _count(path, table),
                          hashlib.sha256(path.read_bytes()).hexdigest() if digest else None)
    return out


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Another writer holds ``path``'s write lock past both stores' (shortened) busy waits."""

    holder = sqlite3.connect(str(path))
    holder.execute("BEGIN IMMEDIATE")
    try:
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_BUSY_TIMEOUT_MS": "100"}), \
                mock.patch("factonio.ledger.store._WAIT", 0.1):
            yield
    finally:
        holder.rollback()
        holder.close()


@contextlib.contextmanager
def _read_only(path: Path) -> Iterator[None]:
    path.chmod(0o444)
    try:
        yield
    finally:
        for name in (path.name, f"{path.name}-wal", f"{path.name}-shm"):
            with contextlib.suppress(FileNotFoundError):
                path.with_name(name).chmod(0o600)


@contextlib.contextmanager
def _workstream() -> Iterator[dict[str, Any]]:
    """A started Workstream: a registered repository with a ``feat`` branch, a queued Card and its Trail entry."""
    from factonio import trail

    with isolated_hermes_home(stores=True) as home:
        repo, entry = _register_repo(home)
        head = _branch(repo, "feat")
        trail.log_decision("start_workstream", workstream=WS, phase="define", result="spawned")
        with _board() as conn:
            queued = _card(conn, "[define] queued")
        yield {"home": home, "repo": repo, "slug": entry["slug"], "head": head, "queued": queued}


def _commands(ctx: dict[str, Any]) -> dict[str, Callable[[], dict[str, Any]]]:
    """Every pause, resume, start, Verification and Card-creating surface of one Workstream."""
    slug = ctx["slug"]
    return {
        "pause": lambda: _cli("pause", WS),
        "resume": lambda: _cli("resume", WS),
        "start": lambda: _cli("start", slug, "Another request", "--mode", "quick"),
        "verify": lambda: _cli("verify", slug, "--workstream", WS, "--branch", "feat", "--head-sha", ctx["head"]),
        "spawn_build": lambda: _tool("spawn_build", repo=slug, workstream=WS, title="t", body="b"),
        "spawn_design": lambda: _tool("spawn_design", repo=slug, workstream=WS, provider="hermes"),
        "design_off": lambda: _tool("spawn_design", repo=slug, workstream=WS, provider="off"),
    }


class TestStoreBoundary(unittest.TestCase):
    """Review findings 1-4 and 10 (owner decision d_26a3bed82418): a damaged board or Trail refuses every command with
    ``{ok: false, workstream, blocked_by: state_unknown, error}`` naming the store, changes nothing (no row, no Card,
    no Mechanical Verification, no created, initialized or re-permissioned store), and status reports ``paused:
    null``."""

    def _assert_refused_everywhere(self, ctx: dict[str, Any], store: str, *, digest: bool = False,
                                   cold: bool = False) -> None:
        from hermes_cli import kanban_db_connect as kdc

        from factonio import orchestrator as O

        before = _stores(ctx["home"], digest=digest)
        for name, run in _commands(ctx).items():
            with self.subTest(command=name), mock.patch.object(O, "run_mechanical_verify",
                                                               wraps=O.run_mechanical_verify) as mv:
                if cold:
                    kdc._INITIALIZED_PATHS.clear()
                res = run()
                expected_ws = "local-svc-another-request" if name == "start" else WS
                self.assertEqual((res["ok"], res.get("blocked_by"), res.get("workstream")),
                                 (False, "state_unknown", expected_ws), res)
                self.assertIn(store, res["error"])
                if "rc" in res:
                    self.assertEqual(res["rc"], 1)
                mv.assert_not_called()
                self.assertEqual(_stores(ctx["home"], digest=digest), before)
        status = _cli("status", "--workstream", WS)
        self.assertEqual((status["rc"], status["paused"]), (0, None), status)
        self.assertIn(store, status["pause_error"])
        self.assertEqual(_stores(ctx["home"], digest=digest), before)

    def test_an_empty_board_is_never_initialized(self):
        with _workstream() as ctx:
            (ctx["home"] / "kanban.db").write_bytes(b"")
            self._assert_refused_everywhere(ctx, "board kanban.db is uninitialized", digest=True, cold=True)

    def test_a_missing_board_is_refused_naming_the_workstream_and_never_created(self):
        with _workstream() as ctx:
            (ctx["home"] / "kanban.db").unlink()
            self._assert_refused_everywhere(ctx, "board kanban.db is missing")

    def test_a_read_only_board_is_refused_and_keeps_its_permissions(self):
        with _workstream() as ctx, _read_only(ctx["home"] / "kanban.db"):
            self._assert_refused_everywhere(ctx, "board kanban.db is unreadable")

    def test_a_write_locked_board_is_refused(self):
        with _workstream() as ctx, _locked(ctx["home"] / "kanban.db"):
            self._assert_refused_everywhere(ctx, "board kanban.db is unreadable (database is locked)")

    def test_a_read_only_trail_is_refused_and_status_never_reports_not_paused(self):

        with _workstream() as ctx, _read_only(ledger.ledger_path()):
            self._assert_refused_everywhere(ctx, "Check ledger file permissions")

    def test_a_write_locked_trail_is_refused(self):

        with _workstream() as ctx, _locked(ledger.ledger_path()):
            self._assert_refused_everywhere(ctx, "The event ledger is busy")

    def test_an_incomplete_trail_schema_is_refused_and_never_repaired(self):

        for damage in ("DROP TABLE events", "ALTER TABLE events DROP COLUMN data"):
            with self.subTest(damage=damage), _workstream() as ctx:
                with contextlib.closing(sqlite3.connect(ledger.ledger_path())) as conn:
                    conn.execute(damage)
                    conn.commit()
                self._assert_refused_everywhere(ctx, "does not recognize the ledger schema")

    def test_no_hold_without_a_committed_pause(self):
        from factonio import ledger
        from tests.test_workstream_pause_state import _commit_denied, _open_holds, _status

        with _workstream() as ctx:
            before = _status(ctx["queued"])
            # Refuse the pause transaction, not the creation of the ledger schema.
            ledger.append(WS, lambda _: [ledger.New("note.recorded", "owner", {"text": "Before pause"})])
            with _commit_denied():
                result = _cli("pause", WS)
            self.assertEqual((result["rc"], result["ok"], result.get("blocked_by")), (1, False, "state_unknown"), result)
            self.assertFalse(result.get("paused"))
            self.assertEqual((_open_holds(), _status(ctx["queued"]), ledger.commands(["pause"])), ([], before, []))
            self.assertTrue(_cli("pause", WS)["ok"])
            self.assertTrue(_open_holds())
            self.assertEqual([e.stream for e in ledger.commands(["pause"])], [WS])

    def test_an_unopenable_spawn_lock_is_state_unknown_naming_the_workstream(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores file permissions")
        with _workstream() as ctx:
            lock = ctx["home"] / "kanban.db.factonio-spawn.lock"
            lock.touch()
            lock.chmod(0)
            try:
                for res in (_tool("spawn_build", repo=ctx["slug"], workstream=WS, title="t", body="b"),
                            _cli("pause", WS)):
                    self.assertEqual((res["ok"], res.get("blocked_by"), res.get("workstream")),
                                     (False, "state_unknown", WS), res)
                    self.assertIn("spawn lock", res["error"])
            finally:
                lock.chmod(0o600)


class TestWorkstreamLedgerCreation(unittest.TestCase):
    """A fresh install can start work, but a lost ledger must not be recreated by a Workstream operation."""

    @contextlib.contextmanager
    def _fresh_install(self) -> Iterator[dict[str, Any]]:
        from hermes_cli.kanban_db_connect import connect_closing


        with isolated_hermes_home(fresh=True) as home:
            with mock.patch("tests.test_workstream_pause.write_spec"):
                repo, entry = _register_repo(home)
            with connect_closing():
                pass
            self.assertFalse(ledger.ledger_path().exists())
            yield {"home": home, "slug": entry["slug"], "trail": ledger.ledger_path()}

    def test_a_fresh_start_that_records_no_entry_leaves_no_trail_behind(self):
        from hermes_cli import kanban_db as kb

        from tests.test_workstream_pause_state import _commit_denied

        faults = {"trail_commit": _commit_denied("ledger.db"),
                  "board_insert": mock.patch.object(kb, "create_task",
                                                    side_effect=sqlite3.OperationalError("disk I/O error"))}
        for name, fault in faults.items():
            with self.subTest(fault=name), self._fresh_install() as ctx:
                with fault:
                    res = _cli("start", ctx["slug"], "First request", "--mode", "quick")
                self.assertEqual((res["rc"], res["ok"], res.get("blocked_by"), res.get("workstream")),
                                 (1, False, "state_unknown", "local-svc-first-request"), res)
                if name == "trail_commit":
                    self.assertFalse(ctx["trail"].exists())
                else:
                    [(_, end)] = ledger.attempts(ledger.read(res["workstream"]), "build_card")
                    self.assertEqual(end.data["outcome"], "refused")
                self.assertEqual(_count(ctx["home"] / "kanban.db", "tasks"), 0)
                res = _cli("start", ctx["slug"], "First request", "--mode", "quick")  # still a fresh install
                self.assertEqual((res["rc"], res["ok"]), (0, True), res)
                expected = [res["task_id"], ""] if name == "board_insert" else [res["task_id"]]
                self.assertEqual([r["card_id"] for r in _rows("start_workstream", res["workstream"])], expected)
                ends = [end.data["outcome"] for _, end in ledger.attempts(ledger.read(res["workstream"]), "build_card") if end]
                self.assertEqual(ends, ["done", "refused"] if name == "board_insert" else ["done"])  # newest first

    def test_a_missing_trail_beside_a_card_of_the_same_workstream_is_lost_state(self):
        with self._fresh_install() as ctx:
            with _board() as conn:
                _card(conn, "[define] not ours", ws="local-svc-first-request", assignee="someone")
            res = _cli("start", ctx["slug"], "First request", "--mode", "quick")
            self.assertEqual((res["rc"], res.get("blocked_by")), (1, "state_unknown"), res)
            self.assertFalse(ctx["trail"].exists())

    def test_no_other_writer_recreates_a_missing_trail(self):
        from factonio import trail

        with _workstream() as ctx:
            path = ledger.ledger_path()
            for name in (path.name, f"{path.name}-wal", f"{path.name}-shm"):
                with contextlib.suppress(FileNotFoundError):
                    path.with_name(name).unlink()
            note = _tool("log_decision", workstream=WS, decision="note", why="a note")
            self.assertEqual((note["ok"], note.get("blocked_by")), (False, "state_unknown"), note)
            for res in (_tool("mark_done", workstream=WS),
                        _tool("spawn_design", repo=ctx["slug"], workstream=WS, provider="off")):
                self.assertFalse(res["ok"], res)
            with self.assertRaisesRegex(ledger.LedgerUnavailable, "ledger is missing"):
                trail.log_decision("note", workstream=OTHER, why="an incidental writer")
            self.assertFalse(path.exists())

    def test_a_repository_level_owner_write_cannot_replace_the_record_of_existing_cards(self):
        from factonio import trail
        from tests.test_trail import _no_worker_env

        with self._fresh_install() as ctx, _no_worker_env():
            with _board() as conn:
                _card(conn, "[define] missing start")
            with self.assertRaisesRegex(ledger.LedgerUnavailable, "ledger is missing"):
                trail.log_decision("note", why="a Repository-level note")
            res = _cli("specialists", "set", ctx["slug"], "sdk", "--name", "SDK", "--role", "required",
                       "--brief", "Flag removed methods.", "--confirm")
            self.assertEqual((res["rc"], res["ok"]), (1, False), res)
            self.assertFalse(ctx["trail"].exists())

    def test_a_repository_level_owner_write_creates_a_missing_trail_and_workstreams_stay_unknown(self):
        """An unscoped owner command can initialize the ledger. It cannot replace a lost start."""
        from factonio import trail
        from tests.test_trail import _no_worker_env

        for name in ("note", "specialists"):
            with self.subTest(write=name), self._fresh_install() as ctx, _no_worker_env():
                if name == "note":
                    row = trail.log_decision("note", why="a Repository-level note")
                    self.assertIsNone(row["workstream"])
                    self.assertEqual([e.id for e in ledger.read("factory")], [row["id"]])
                else:
                    res = _cli("specialists", "set", ctx["slug"], "sdk", "--name", "SDK", "--role", "required",
                               "--brief", "Flag removed methods.", "--confirm")
                    self.assertEqual((res["rc"], res["ok"], res["changed"]), (0, True, True), res)
                    self.assertEqual([(e.stream, e.id) for e in ledger.commands(["policy"]) if e.data["field"] == "specialist_reviewers"],
                                     [(f"repo:{ctx['slug']}", res["decision_id"])])
                self.assertTrue(ledger.present())
                with _board() as conn:
                    _card(conn, "[define] missing start")
                paused = _cli("pause", WS)
                self.assertEqual((paused["rc"], paused["blocked_by"]), (1, "state_unknown"), paused)
                self.assertEqual(_rows("pause_workstream", WS), [])


class TestWorkstreamHistory(unittest.TestCase):
    """Review findings 7 and 9: a Workstream with Cards on the board, archived ones included, but no Trail entry has
    lost history (``state_unknown``), and no note can make that unknown state read as known."""

    @contextlib.contextmanager
    def _lost_history(self, *, archived: bool) -> Iterator[dict[str, Any]]:
        from hermes_cli import kanban_db as kb

        from factonio import trail

        with isolated_hermes_home(stores=True) as home:
            from tests.test_workstream_pause import _known
            with mock.patch("tests.test_workstream_pause.write_spec"):
                _, entry = _register_repo(home)
            _known(OTHER)
            trail.log_decision("start_workstream", workstream=OTHER, phase="define", result="spawned")
            with _board() as conn:
                card = _card(conn, "[define] old")
                if archived:
                    kb.archive_task(conn, card)
            yield {"home": home, "slug": entry["slug"]}

    def test_archived_cards_are_history(self):
        with self._lost_history(archived=True) as ctx:
            before = _stores(ctx["home"])
            for res in (_tool("spawn_build", repo=ctx["slug"], workstream=WS, title="t", body="b"), _cli("pause", WS)):
                self.assertEqual((res["ok"], res.get("blocked_by"), res.get("workstream")),
                                 (False, "state_unknown", WS), res)
                self.assertIn("has Cards but no recorded start", res["error"])
            self.assertEqual(_stores(ctx["home"]), before)
            self.assertIsNone(_cli("status", "--workstream", WS)["paused"])

    def test_a_note_never_stands_in_for_lost_history(self):
        with self._lost_history(archived=False) as ctx:
            note = _tool("log_decision", workstream=WS, decision="note", why="first words")
            self.assertEqual((note["ok"], note.get("blocked_by"), note.get("workstream")),
                             (False, "state_unknown", WS), note)
            self.assertEqual(_rows("note"), [])
            build = _tool("spawn_build", repo=ctx["slug"], workstream=WS, title="t", body="b")
            self.assertEqual((build["ok"], build.get("blocked_by")), (False, "state_unknown"), build)
            other: Optional[dict[str, Any]] = _tool("log_decision", workstream=OTHER, decision="note", why="known")
            assert other is not None
            self.assertTrue(other["ok"], other)


if __name__ == "__main__":
    unittest.main()
