"""Archive must refuse a different board even when it contains a matching tenant (#850)."""

from __future__ import annotations

import os
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator, NamedTuple, Optional
from unittest import mock

from tests._env import isolated_hermes_home
from tests.test_workstream_pause import WS, _board, _open_holds, _register_repo, _rows, _status
from tests.test_workstream_pause_stores import _card, _cli


class TestArchiveBoard(unittest.TestCase):
    def test_archive_cli_refuses_the_other_board_before_any_effect(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_boards import create_board

        from factonio.orchestrator import spawn_build_card
        from factonio.repos import close_archive

        with isolated_hermes_home(stores=True) as home:
            _, repo = _register_repo(home)
            started = _cli("start", repo["slug"], "Board request", "--mode", "quick")
            self.assertEqual(started["rc"], 0, started)
            ws = started["workstream"]
            one = spawn_build_card(repo["slug"], ws, "one", "body")["task_id"]
            create_board("other")
            other = Path(kb.kanban_db_path(board="other")).resolve()
            self.assertTrue(other.is_relative_to(home.resolve()))
            self.assertNotEqual(other, Path(kb.kanban_db_path()).resolve())
            with self.assertRaises(ValueError) as refused:
                spawn_build_card(repo["slug"], ws, "two", "body", board="other")
            self.assertEqual(getattr(refused.exception, "blocked_by", None), "other_board")
            with _board("other") as conn:
                two = kb.create_task(conn, title="[build] two", assignee="factonio", tenant=ws,
                                     skills=["factonio:build"])
                self.assertEqual(kb.get_task(conn, two).status, "ready")
            self.assertEqual(_status(one), "ready")
            self.assertFalse(_rows("archive_workstream", ws))

            # The CLI has no board argument: select the real second database, not a mock.
            with mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(other)), \
                    mock.patch.object(close_archive, "sweep_archived_cards", wraps=close_archive.sweep_archived_cards) as sweep:
                self.assertEqual(Path(kb.kanban_db_path()).resolve(), other)
                result = _cli("archive", ws)

            with self.subTest(check="refusal"):
                self.assertEqual(result["rc"], 1, "Archive accepted the wrong board")
                self.assertEqual((result["ok"], result["refused"], result["archived"], result["already_archived"]),
                                 (False, True, False, False), result)
                self.assertEqual((result["archived_count"], result["archived_card_ids"]), (0, []))
                self.assertEqual(result.get("blocked_by"), "other_board", result)
                self.assertIn("board", result["error"].lower())
                self.assertNotIn("worktree_cleanup", result)
            with self.subTest(check="cards"), _board("other") as conn:
                self.assertEqual((_status(one), kb.get_task(conn, two).status), ("ready", "ready"))
                self.assertFalse(any(e.kind == "archived" for e in kb.list_events(conn, two)))
            with self.subTest(check="cleanup"):
                sweep.assert_not_called()
            with self.subTest(check="closure"):
                self.assertNotIn("archived", [r["result"] for r in _rows("archive_workstream", ws)])


class _Boards(NamedTuple):
    """Two real boards sharing one Decision Trail, and the spy around the real worktree sweep."""

    home: Path
    default: Path
    other: Path
    sweep: mock.Mock


@contextmanager
def _boards() -> Iterator[_Boards]:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_boards import create_board

    from factonio.repos import close_archive

    with isolated_hermes_home(stores=True) as home:
        create_board("other")
        default, other = (Path(os.path.realpath(p)) for p in (kb.kanban_db_path(), kb.kanban_db_path(board="other")))
        with mock.patch.object(close_archive, "sweep_archived_cards", wraps=close_archive.sweep_archived_cards) as sweep:
            yield _Boards(home, default, other, sweep)


def _add(board: Optional[str], ws: str = WS, status: str = "ready") -> str:
    with _board(board) as conn:
        card = _card(conn, "[build] unit", ws=ws)
        conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, card))
        conn.commit()
    return card


def _record(decision: str, board: Optional[Path] = None) -> None:
    from factonio import trail

    if decision in ("start_workstream", "workstream_board"):
        from factonio import ledger
        from factonio.foundation.store_kanban import board_id
        from factonio.orchestrator.pause_history import board_stamp
        stamp = board_stamp(str(board)) if board else board_id()
        ledger.append(WS, lambda _: [ledger.New("request.accepted", "orchestrator", dict(
            board=stamp, request="fixture", title=WS, mode=None, repo="", repository="", first_card=True))])
    trail.record_transition(decision, workstream=WS, phase="start", why="seed", result="recorded",
                            evidence={"board": str(board)} if board else {})


def _state(b: _Boards) -> dict[str, Any]:
    """Every Card status and event of both boards, every Trail row, and the sweeps so far."""
    from factonio import trail
    from factonio.foundation.store_kanban import open_kanban_ro

    out: dict[str, Any] = {"sweeps": b.sweep.call_count}
    for path in (b.default, b.other):
        conn = open_kanban_ro(path, strict=True)
        assert conn is not None
        with closing(conn):
            out[path.parent.name] = [[tuple(r) for r in conn.execute(sql)] for sql in (
                "SELECT id, status FROM tasks ORDER BY id", "SELECT task_id, kind FROM task_events ORDER BY id")]
    out["trail"] = [r["id"] for r in trail.query_decisions(limit=500)]
    return out


class TestArchiveOwningBoard(unittest.TestCase):
    def _refused(self, b: _Boards, *, here: Path, lives_on: Path, **target: Any) -> dict[str, Any]:
        from factonio.repos import archive_workstream

        before = _state(b)
        for _ in range(3):  # a repeat cannot turn into success either
            res = archive_workstream(WS, **target)
            self.assertEqual((res["ok"], res["archived"], res["already_archived"], res["refused"], res["blocked_by"]),
                             (False, False, False, True, "other_board"), res)
            self.assertEqual((res["archived_count"], res["archived_card_ids"], res["running_card_ids"]), (0, [], []))
            self.assertEqual((res["board"], res["workstream_board"]), (str(here), str(lives_on)))
            self.assertNotIn("worktree_cleanup", res)
        self.assertEqual(_state(b), before)
        return res

    def _archives(self, cards: list[str], **target: Any) -> dict[str, Any]:
        from factonio.repos import archive_workstream

        res = archive_workstream(WS, **target)
        self.assertEqual((res["ok"], res["archived"], res["archived_card_ids"]), (True, True, sorted(cards)), res)
        self.assertNotIn("blocked_by", res)
        return res

    def test_the_database_written_decides_not_the_board_name(self) -> None:
        with _boards() as b:
            _record("start_workstream", b.default)
            mine, _foreign = _add(None), _add("other")
            self._refused(b, here=b.other, lives_on=b.default, board="other")
            self._refused(b, here=b.other, lives_on=b.default, board="default", db_path=b.other)
            link = b.home / "alias.db"
            link.symlink_to(b.other)
            self._refused(b, here=b.other, lives_on=b.default, db_path=link)
            link.unlink()
            link.symlink_to(b.default)  # another spelling of the owning board, under the other board's name
            self._archives([mine], board="other", db_path=link)

    def test_archived_or_running_foreign_cards_are_refused_as_the_wrong_board(self) -> None:
        for status in ("archived", "running"):
            with self.subTest(status=status), _boards() as b:
                _record("start_workstream", b.default)
                _add(None)
                _add("other", status=status)
                self._refused(b, here=b.other, lives_on=b.default, board="other")

    def test_a_named_owning_board_archives_once_and_a_repeat_only_retries_cleanup(self) -> None:
        with _boards() as b:
            _record("workstream_board", b.other)  # what the Workstream's first Card records
            cards = [_add("other"), _add("other", status="done")]
            unrelated, _foreign = _add("other", ws="acme-unrelated"), _add(None)
            self._refused(b, here=b.default, lives_on=b.other)
            with mock.patch("factonio.repos.close_archive.get_repo", return_value={"slug": "svc", "path": str(b.home)}):
                self._archives(cards, board="other", repo_spec="acme/svc")
                again = self._archives([], board="other", repo_spec="acme/svc")
            self.assertEqual((again["already_archived"], again["archived_count"], b.sweep.call_count), (True, 0, 2))
            [row] = _rows("archive_workstream")
            self.assertEqual((row["result"], row["evidence"]["archived_card_ids"]), ("archived", sorted(cards)))
            with _board("other") as conn:
                left = conn.execute("SELECT id FROM tasks WHERE status != 'archived'").fetchall()
            self.assertEqual([r[0] for r in left], [unrelated])

    def test_a_pause_entry_outranks_the_board_used_when_none_is_named(self) -> None:
        from factonio.orchestrator import pause_workstream

        with _boards() as b:
            _record("start_workstream")
            card, _foreign = _add(None), _add("other")
            self.assertTrue(pause_workstream(WS)["ok"])
            [hold] = _open_holds()
            with mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(b.other)):
                self._refused(b, here=b.other, lives_on=b.default)
            self.assertEqual(self._archives([card])["archived_hold_ids"], [hold])

    def test_an_old_start_entry_means_the_board_used_when_none_is_named(self) -> None:
        with _boards() as b:
            _record("start_workstream")
            card, _foreign = _add(None), _add("other")
            self._refused(b, here=b.other, lives_on=b.default, board="other")
            self._archives([card])

    def test_a_readable_trail_naming_no_board_archives_but_an_unreadable_one_refuses(self) -> None:
        from factonio.repos import archive_workstream
        from factonio.ledger import ledger_path

        with _boards() as b:
            card = _add("other")
            from factonio import ledger
            ledger.append("factory", lambda _: [])
            trail_db = ledger_path()
            healthy = trail_db.read_bytes()
            for broken in (b"not sqlite" * 100, None):
                with self.subTest(broken=broken is not None):
                    trail_db.unlink()
                    if broken is not None:
                        trail_db.write_bytes(broken)
                    for _ in range(2):
                        res = archive_workstream(WS, board="other")
                        self.assertEqual((res["ok"], res["archived"], res["db_error"], res["blocked_by"]),
                                         (False, False, True, "state_unknown"), res)
                    with _board("other") as conn:
                        self.assertEqual(conn.execute("SELECT status FROM tasks").fetchone()[0], "ready")
                    b.sweep.assert_not_called()
                    if broken is None:
                        self.assertFalse(trail_db.exists())
                    trail_db.write_bytes(healthy)
                    trail_db.chmod(0o600)
            with mock.patch("factonio.foundation.host_bindings._ARCHIVE_GATE", []):
                self.assertEqual(archive_workstream(WS, board="other")["blocked_by"], "state_unknown")
            self._archives([card], board="other")
            self.assertEqual(_rows("workstream_board"), [])  # Archive claims no origin

    def test_http_archive_conflicts_without_host_paths(self) -> None:
        from tests.test_watchdog_metrics_api import _api

        from factonio.ledger import ledger_path

        with _boards() as b:
            client = _api()
            url = f"/api/plugins/factonio/workstreams/{WS}/archive"
            _record("start_workstream", b.default)
            _add(None)
            _add("other")
            before = _state(b)
            with mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(b.other)):
                reply = client.post(url, json={"confirmed": True})
            error = (f"Workstream '{WS}' lives on board 'default', which its start or pause entry recorded: the archive "
                     "on board 'other' is refused; run it on board 'default'.")
            self.assertEqual((reply.status_code, reply.json()["detail"]), (409, {
                "ok": False, "archived": False, "refused": True, "running_card_ids": [], "code": "conflict",
                "error": error, "message": error}))
            self.assertEqual(_state(b), before)
            ledger_path().write_bytes(b"not sqlite" * 100)
            reply = client.post(url, json={"confirmed": True})
            self.assertEqual((reply.status_code, reply.json()["detail"]), (503, "a Factonio store is unreadable"))


if __name__ == "__main__":
    unittest.main()
