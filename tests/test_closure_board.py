"""A matching tenant cannot close a Workstream on another board (#857)."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests.test_archive_board import _add, _Boards, _boards, _record, _state
from tests.test_close_archive import FakeGh
from tests.test_workstream_pause import OTHER, WS, _board, _open_holds, _status
from tests.test_workstream_pause import _rows as _trail_rows
from tests.test_workstream_done import _done
from tests.test_workstream_pause_stores import _cli


def _rows(name: str, ws: Any = WS) -> list[dict[str, Any]]:
    if name == "done":
        return [{"id": e.id, "decision": e.type, "result": e.data["kind"], "evidence": e.data} for e in _done(ws)]
    if name in ("archive_workstream", "close_change"):
        from tests.test_close_archive import _rows as actions
        return [r for r in reversed(actions(name)) if not ws or r["workstream"] == ws]
    return _trail_rows(name, ws)


class TestClosureBoard(unittest.TestCase):
    def test_same_name_on_another_board_does_not_authorize_closure(self) -> None:
        from factonio.orchestrator.workstream_done import mark_workstream_done
        from factonio.repos import close_archive

        for command, status in (("done", "done"), ("close-change", "ready")):
            with self.subTest(command=command), _boards() as b:
                self.assertNotEqual(b.default, b.other)
                for path in (b.default, b.other):
                    self.assertTrue(path.is_relative_to(b.home.resolve()))
                _record("start_workstream", b.default)
                owner, foreign = _add(None), _add("other", status=status)
                self.assertEqual(_status(owner), "ready")
                before = _state(b)
                gh = FakeGh({21: "OPEN"})
                with mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(b.other)), \
                        mock.patch("factonio.repos._run_gh", gh), \
                        mock.patch.object(close_archive, "_close_cleanup", wraps=close_archive._close_cleanup) as cleanup:
                    self.assertEqual(_status(foreign), status)
                    self.assertEqual(_cli("archive", WS).get("blocked_by"), "other_board")
                    if command == "done":
                        result = mark_workstream_done(WS)
                    else:
                        result = _cli("close-change", "acme/svc", "21", "--workstream", WS, "--archive-workstream")
                after = _state(b)
                rows = [(r["decision"], r["result"], r["evidence"]) for name in
                        ("done", "close_change", "archive_workstream") for r in _rows(name)
                        if r["result"] in ("done", "abandoned", "superseded", "archived")]
                with self.subTest(check="authority"):
                    self.assertEqual((result["ok"], result.get("blocked_by")), (False, "other_board"), result)
                    self.assertTrue(result["refused"])
                    if command == "close-change":
                        self.assertEqual((result["rc"], result["closed"], result["archived_card_ids"]), (1, False, []))
                    else:
                        self.assertEqual((result["done"], result["already_done"]), (False, False))
                with self.subTest(check="closure evidence"):
                    self.assertEqual(rows, [])
                with self.subTest(check="boards and events"):
                    self.assertEqual(_status(owner), "ready")
                    for key in before.keys() - {"trail"}:
                        self.assertEqual(after[key], before[key])
                with self.subTest(check="forge"):
                    self.assertEqual((gh.states, gh.mutations(), gh.deletes()), ({21: "OPEN"}, [], []))
                with self.subTest(check="cleanup"):
                    cleanup.assert_not_called()


REPO = "acme/svc"


def _publish(card: str, board: Optional[str], number: int = 21, repo: str = REPO) -> str:
    """Record that ``card``'s run published Change ``number``, so Close infers its Workstream."""
    with _board(board) as conn:
        conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) VALUES "
                     "(?, 'factonio', 'completed', 1, 2, 'completed', ?)",
                     (card, json.dumps({"repo": repo, "pr_number": number})))
        conn.commit()
        from tests._repo_fixtures import seed_build
        stream = conn.execute("SELECT tenant FROM tasks WHERE id=?", (card,)).fetchone()[0]
        seed_build(stream, card, card, repository=repo, created=1, seq=1, handoff=dict(pr_number=number))
    return card


def _use(path: Path) -> Any:
    return mock.patch.dict(os.environ, HERMES_KANBAN_DB=str(path))


@contextlib.contextmanager
def _broken_trails() -> Iterator[Iterator[bool]]:
    """Yields the Trail corrupt, then missing (``True`` when missing); restores the healthy bytes afterwards."""
    from factonio.ledger import ledger_path

    path = ledger_path()
    healthy = path.read_bytes()

    def states() -> Iterator[bool]:
        for missing in (False, True):
            path.unlink(missing_ok=True)
            if not missing:
                path.write_bytes(b"not sqlite" * 100)
                path.chmod(0o600)
            yield missing
            assert path.exists() is not missing, "a refusal created or removed the Trail"
        path.write_bytes(healthy)
        path.chmod(0o600)

    yield states()


def _files(trail: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in trail.parent.glob(trail.name + "*")}


def _break_trail(trail: Path, how: str) -> None:
    """Leave ``trail`` missing, empty, corrupt or incomplete (a rollback-journal file: a read adds no side files)."""
    with contextlib.closing(sqlite3.connect(trail)) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
        if how == "incomplete":
            conn.execute("DROP TRIGGER no_update")
            conn.commit()
    for path in trail.parent.glob(trail.name + "*"):
        if how != "incomplete" or path != trail:
            path.unlink()
    if how in ("empty", "corrupt"):
        trail.write_bytes(b"" if how == "empty" else b"not sqlite" * 100)
        trail.chmod(0o600)


class TestDoneOwningBoard(unittest.TestCase):
    def _refused(self, b: _Boards, *, here: Path, lives_on: Path, **kw: Any) -> None:
        from factonio.orchestrator.workstream_done import mark_workstream_done

        before = _state(b)
        for _ in range(2):  # a repeat cannot turn into success either
            res = mark_workstream_done(WS, **kw)
            self.assertEqual((res["ok"], res["done"], res["already_done"], res["refused"], res["db_error"]),
                             (False, False, False, True, False), res)
            self.assertEqual((res["blocked_by"], res["board"], res["workstream_board"], res["decision_id"]),
                             ("other_board", str(here), str(lives_on), None), res)
            self.assertIn("marking it Done", res["error"])
        self.assertEqual(_state(b), before)

    def _done(self, cards: list[str], **kw: Any) -> str:
        from factonio.orchestrator.workstream_done import mark_workstream_done

        res = mark_workstream_done(WS, **kw)
        self.assertEqual((res["ok"], res["done"], res["already_done"]), (True, True, False), res)
        self.assertNotIn("blocked_by", res)
        [row] = _rows("done")
        self.assertEqual((row["id"], row["result"], row["evidence"]["card_ids"]),
                         (res["decision_id"], "done", sorted(cards)))
        return str(res["decision_id"])

    def test_the_database_used_decides_not_its_name(self) -> None:
        with _boards() as b:
            _record("workstream_board", b.other)
            mine, _foreign = _add("other", status="done"), _add(None, status="done")
            self._refused(b, here=b.default, lives_on=b.other)
            link = b.home / "alias.db"
            link.symlink_to(b.default)
            with _use(link):
                self._refused(b, here=b.default, lives_on=b.other)
            link.unlink()
            link.symlink_to(b.other)
            with _use(link):  # another spelling of the owning board
                self._refused(b, here=b.default, lives_on=b.other, board="default")  # an explicit board wins over it
                self._done([mine])

    def test_a_stored_key_never_replays_on_another_board(self) -> None:
        from factonio.orchestrator.workstream_done import mark_workstream_done

        with _boards() as b:
            _record("start_workstream", b.default)
            mine = _add(None, status="done")
            _add("other", status="done")
            self._refused(b, here=b.other, lives_on=b.default, board="other", idempotency_key="k-1")
            done = self._done([mine], idempotency_key="k-1")  # the refused request reserved no key
            self._refused(b, here=b.other, lives_on=b.default, board="other", idempotency_key="k-1")
            self._refused(b, here=b.other, lives_on=b.default, board="other")
            with _broken_trails() as states:
                for _missing in states:
                    res = mark_workstream_done(WS, idempotency_key="k-1")
                    self.assertEqual((res["ok"], res["done"], res["db_error"], res["blocked_by"]),
                                     (False, False, True, "state_unknown"), res)
            again = mark_workstream_done(WS, idempotency_key="k-1")
            self.assertEqual((again["ok"], again["decision_id"], len(_rows("done"))), (True, done, 1))

    def test_live_cards_count_only_on_the_owning_board_and_one_decision_stands(self) -> None:
        from factonio.orchestrator.workstream_done import mark_workstream_done

        with _boards() as b:
            _record("start_workstream", b.default)
            mine, _foreign = _add(None), _add("other")
            before = _state(b)
            live = mark_workstream_done(WS)
            self.assertEqual((live["refused"], live["live_card_ids"], live.get("blocked_by")), (True, [mine], None))
            self.assertEqual(_state(b), before)
            with _board() as conn:
                conn.execute("UPDATE tasks SET status = 'done' WHERE id = ?", (mine,))
                conn.commit()
            with ThreadPoolExecutor(4) as pool:
                results = list(pool.map(lambda _: mark_workstream_done(WS), range(4)))
            [row] = _rows("done")
            self.assertEqual({(r["ok"], r["decision_id"]) for r in results}, {(True, row["id"])}, results)
            self.assertEqual(sorted(r["already_done"] for r in results), [False, True, True, True])
            self.assertEqual(row["evidence"]["card_ids"], [mine])
            self.assertEqual({k: v for k, v in _state(b).items() if k == "other"}, {"other": before["other"]})

    def test_history_that_names_no_board_uses_the_unnamed_one_or_any(self) -> None:
        with _boards() as b:
            _record("start_workstream")
            mine, _foreign = _add(None, status="done"), _add("other", status="done")
            self._refused(b, here=b.other, lives_on=b.default, board="other")
            self._done([mine])
        with _boards():  # An unowned Card cannot authorize Done on a different board.
            from factonio.orchestrator.workstream_done import mark_workstream_done
            card = _add("other", status="done")
            result = mark_workstream_done(WS, board="other")
            self.assertEqual((result["ok"], result["db_error"], result["blocked_by"]), (False, True, "state_unknown"))
            with _board("other") as conn:
                self.assertEqual(conn.execute("SELECT status FROM tasks WHERE id=?", (card,)).fetchone()[0], "done")
            self.assertEqual(_rows("done"), [])

    def test_a_board_claimed_after_the_preflight_still_refuses(self) -> None:
        from factonio.orchestrator import workstream_done as wd

        check = wd.require_archive_board
        with _boards() as b:
            _add("other", status="done")

            def claimed_meanwhile(*args: Any) -> None:
                check(*args)
                if not _rows("workstream_board"):
                    _record("workstream_board", b.default)

            with mock.patch.object(wd, "require_archive_board", side_effect=claimed_meanwhile):
                res = wd.mark_workstream_done(WS, board="other")
            self.assertEqual((res["ok"], res["refused"], res["blocked_by"]), (False, True, "other_board"), res)
            self.assertEqual(_rows("done"), [])

    def test_a_dangling_database_link_is_unreadable_not_unknown(self) -> None:
        from factonio.orchestrator.workstream_done import mark_workstream_done

        with _boards() as b:
            link = b.home / "alias.db"
            link.symlink_to(b.home / "absent.db")
            with _use(link):
                res = mark_workstream_done(WS)
            self.assertEqual((res["ok"], res["db_error"], res["not_found"]), (False, True, False), res)
            self.assertFalse((b.home / "absent.db").exists())

    def test_http_done_conflicts_without_host_paths(self) -> None:
        from hermes_cli.kanban_db_connect import connect_closing

        from tests.test_watchdog_metrics_api import _api

        with _boards() as b:
            client = _api()
            url = f"/api/plugins/factonio/workstreams/{WS}/done"
            _record("start_workstream", b.default)
            mine = _add(None, status="done")
            unnamed = b.home.parent / "srv" / "elsewhere.db"  # outside the Hermes home
            unnamed.parent.mkdir()
            with connect_closing(db_path=unnamed):
                pass
            for path, label in ((b.other, "board 'other'"), (unnamed, "an unnamed board")):
                before = _state(b)
                with self.subTest(board=label), _use(path):
                    reply = client.post(url, json={"confirmed": True, "idempotency_key": "k-1"})
                    error = (f"Workstream '{WS}' lives on board 'default', which its start or pause entry recorded: the "
                             f"Done on {label} is refused; run it on board 'default'.")
                    self.assertEqual((reply.status_code, reply.json()["detail"]), (409, {
                        "ok": False, "code": "conflict", "refused": True, "error": error, "message": error,
                        "live_card_ids": [], "open_unit_keys": []}))
                    self.assertEqual(_state(b), before)
            with _broken_trails() as states:
                for _missing in states:
                    reply = client.post(url, json={"confirmed": True})
                    self.assertEqual((reply.status_code, reply.json()["detail"]),
                                     (503, "a Factonio store is unreadable"))
            reply = client.post(url, json={"confirmed": True, "idempotency_key": "k-1"})
            self.assertEqual((reply.status_code, reply.json()["done"]), (200, True), reply.text)
            self.assertEqual(_rows("done")[0]["evidence"]["card_ids"], [mine])


class TestCloseOwningBoard(unittest.TestCase):
    def setUp(self) -> None:
        from factonio.repos import close_archive

        self.gh = FakeGh({21: "OPEN"}, ref_err="gh: Not Found (HTTP 404)")
        cleanup = mock.patch.object(close_archive, "_close_cleanup", wraps=close_archive._close_cleanup)
        self.cleanup = cleanup.start()
        self.addCleanup(cleanup.stop)

    def _close(self, number: int = 21, *, repo: str = REPO, wide: bool = True, **kw: Any) -> dict[str, Any]:
        from factonio.repos import close_pr

        with mock.patch("factonio.repos._run_gh", self.gh):
            return close_pr(repo, number, archive_workstream=wide, **kw)

    def _untouched(self, res: dict[str, Any], blocked_by: str) -> None:
        self.assertEqual((res["ok"], res["closed"], res["pr_closed"], res["refused"], res["db_error"], res["blocked_by"]),
                         (False, False, False, blocked_by == "other_board", blocked_by == "state_unknown", blocked_by), res)
        self.assertEqual((res["archived_card_ids"], res["archived_count"], res["running_card_ids"]), ([], 0, []), res)
        self.assertNotIn("worktree_cleanup", res)
        self.assertEqual(self.gh.calls, [])
        self.cleanup.assert_not_called()

    def _refused(self, b: _Boards, *, here: Path, lives_on: Path, **kw: Any) -> None:
        before = _state(b)
        for _ in range(3):
            res = self._close(**kw)
            self._untouched(res, "other_board")
            self.assertEqual((res["workstream"], res["board"], res["workstream_board"]), (WS, str(here), str(lives_on)))
        self.assertEqual(_state(b), before)

    def test_the_database_written_decides_for_every_kind_of_close(self) -> None:
        with _boards() as b:
            _record("start_workstream", b.default)
            _add(None)
            _publish(_add("other", status="running"), "other")
            for kw in ({}, {"workstream": WS}, {"workstream": WS, "delete_branch": True},
                       {"reason": "superseded", "superseded_by_pr": 22}):
                for state in ("OPEN", "CLOSED"):
                    with self.subTest(kw=kw, state=state):
                        self.gh.states[21] = state
                        self._refused(b, here=b.other, lives_on=b.default, board="other", **kw)
            link = b.home / "alias.db"
            link.symlink_to(b.other)
            for target in ({"board": "default", "db_path": b.other}, {"db_path": link}):
                with self.subTest(target=target):
                    self._refused(b, here=b.other, lives_on=b.default, **target)

    def test_a_scope_inferred_from_an_archived_card_is_refused(self) -> None:
        with _boards() as b:
            _record("start_workstream", b.default)
            _publish(_add("other", status="archived"), "other")
            _add("other")
            with _use(b.other):
                self._refused(b, here=b.other, lives_on=b.default)

    def test_a_gitlab_close_is_refused_before_the_forge(self) -> None:
        from factonio.adapters.forges.gitlab import GitLabForgeAdapter
        from factonio.repos import add_repo
        from tests._repo_fixtures import _commit, _git, _git_env

        with _boards() as b:
            checkout = b.home / "work" / "gl"
            checkout.mkdir(parents=True)
            _git(checkout, "init", "-q", "-b", "main")
            with _git_env():
                _commit(checkout, {"README.md": "hi\n"}, "init")
            add_repo("https://gitlab.com/grp/sub/app", local_path=str(checkout), clone=False, inspect_remote=False)
            _record("start_workstream", b.default)
            _publish(_add("other"), "other", 3, "grp/sub/app")
            before = _state(b)
            with mock.patch.object(GitLabForgeAdapter, "inspect_change") as inspect, \
                    mock.patch.object(GitLabForgeAdapter, "close_change") as close:
                res = self._close(3, repo="grp-sub-app", board="other", delete_branch=True)
            self._untouched(res, "other_board")
            self.assertEqual((inspect.call_count, close.call_count, _state(b)), (0, 0, before))

    def test_an_unreadable_trail_refuses_before_the_forge_and_stays_as_it_was(self) -> None:
        with _boards() as b:
            _record("start_workstream", b.default)
            card = _add(None)
            with _broken_trails() as states:
                for missing in states:
                    for attempt in range(2):
                        with self.subTest(missing=missing, attempt=attempt):
                            self._untouched(self._close(workstream=WS), "state_unknown")
                            self.assertEqual(_status(card), "ready")
            before = _state(b)
            with mock.patch("factonio.foundation.host_bindings._ARCHIVE_GATE", []):
                self._untouched(self._close(workstream=WS), "state_unknown")
            self.assertEqual(_state(b), before)

    def test_the_owning_board_closes_once_and_archives_its_workstream_with_the_hold_last(self) -> None:
        from factonio.orchestrator import pause_workstream

        with _boards() as b:
            _record("start_workstream")
            cards = sorted([_publish(_add(None, status="done"), None), _add(None)])
            unrelated, _foreign = _add(None, ws=OTHER), _publish(_add("other"), "other")
            self.assertTrue(pause_workstream(WS)["ok"])  # a pause alone does not prohibit Archive
            [hold] = _open_holds()
            self._refused(b, here=b.other, lives_on=b.default, board="other")
            self.assertEqual(_open_holds(), [hold])
            foreign = _state(b)["other"]
            first, again = self._close(), self._close()
            self.assertEqual((first["ok"], first["workstream"], first["archived_card_ids"]), (True, WS, cards), first)
            self.assertEqual((again["ok"], again["pr_already_closed"], again["archived_card_ids"]), (True, True, []), again)
            self.assertEqual((self.gh.states, len(self.gh.mutations())), ({21: "CLOSED"}, 1))
            self.assertEqual(([_status(c) for c in (*cards, hold, unrelated)], _state(b)["other"]),
                             (["archived"] * 3 + ["ready"], foreign))
            with _board() as conn:
                order = [r[0] for r in conn.execute("SELECT task_id FROM task_events WHERE kind = 'archived' ORDER BY id")]
            self.assertEqual((sorted(order[:-1]), order[-1]), (cards, hold))
            self.assertEqual(sorted(r["evidence"]["archived_card_ids"] for r in _rows("close_change")), [[], cards])
            self.assertEqual([c.args[2] for c in self.cleanup.call_args_list], [b.default] * 2)

    def test_history_that_names_no_board_and_a_running_card_keep_their_outcomes(self) -> None:
        with _boards():
            card = _add("other", status="running")
            res = self._close(workstream=WS, board="other")
            self.assertEqual((res["refused"], res["running_card_ids"], res.get("blocked_by")), (True, [card], None), res)
            self.assertEqual(self.gh.calls, [])
            with _board("other") as conn:
                conn.execute("UPDATE tasks SET status = 'ready'")
                conn.commit()
            res = self._close(workstream=WS, board="other")
            self.assertEqual((res["ok"], res["archived_card_ids"]), (True, [card]), res)
            self.assertEqual(_rows("workstream_board"), [])  # Close claims no origin

    def test_the_checked_file_is_the_one_archived_when_its_link_moves(self) -> None:
        with _boards() as b:
            _record("start_workstream", b.default)
            mine, _foreign = _add(None), _add("other")
            foreign = _state(b)["other"]
            link = b.home / "alias.db"
            link.symlink_to(b.default)
            gh = self.gh

            def moving(args: list[str], **kw: Any) -> Any:
                link.unlink()
                link.symlink_to(b.other)
                return gh(args, **kw)

            self.gh = moving  # type: ignore[assignment]
            res = self._close(workstream=WS, db_path=link)
            self.assertEqual((res["ok"], res["archived_card_ids"], _status(mine)), (True, [mine], "archived"), res)
            self.assertEqual((_state(b)["other"], self.cleanup.call_args.args[2]), (foreign, b.default))

    def test_a_change_only_close_has_no_board_gate_and_keeps_its_siblings(self) -> None:
        for broken in (False, True):
            with self.subTest(broken=broken), _boards() as b:
                _record("start_workstream", b.default)
                self.gh.states[21] = "OPEN"
                target, sibling = _publish(_add("other"), "other"), _publish(_add("other"), "other", 22)
                calls, cleanups = list(self.gh.calls), self.cleanup.call_count
                with _broken_trails() if broken else contextlib.nullcontext(iter(())) as states:
                    next(states, None)
                    res = self._close(wide=False, board="other")
                if broken:
                    self.assertEqual((self.gh.calls, self.cleanup.call_count), (calls, cleanups))
                    self.assertEqual((res["ok"], res["archived_card_ids"], res["db_error"], res["blocked_by"]),
                                     (False, [], True, "state_unknown"), res)
                else:
                    self.assertEqual((res["ok"], res["archived_card_ids"]), (True, [target]), res)
                with _board("other") as conn:
                    left = [r[0] for r in conn.execute("SELECT id FROM tasks WHERE status = 'ready' ORDER BY rowid")]
                self.assertEqual(left, [target, sibling] if broken else [sibling])

    def test_an_unresolved_scope_and_a_dangling_link_still_refuse(self) -> None:
        with _boards() as b:
            for ws in (WS, OTHER):
                _publish(_add(None, ws=ws), None)
            link = b.home / "alias.db"
            link.symlink_to(b.home / "absent.db")
            before = _state(b)
            several, none, dangling = self._close(), self._close(99), self._close(workstream=WS, db_path=link)
            for res, error in ((several, "2 workstreams"), (none, "needs a workstream"), (dangling, "unreadable")):
                self.assertEqual((res["refused"], res.get("blocked_by")), (True, None), res)
                self.assertIn(error, res["error"])
            after = _state(b)
            self.assertEqual(self.gh.calls, [])
            self.assertEqual({k: v for k, v in after.items() if k != "trail"},
                             {k: v for k, v in before.items() if k != "trail"})

    def test_a_refusal_before_the_board_gate_never_creates_or_repairs_the_trail(self) -> None:
        from factonio.ledger import ledger_path

        with _boards() as b:
            _record("start_workstream", b.default)
            mine = _publish(_add(None), None, 30)
            for ws in (WS, OTHER):
                _publish(_add("other", ws=ws), "other")
            corrupt = b.home / "corrupt.db"
            corrupt.write_bytes(b"not sqlite" * 100)
            refusals: dict[str, dict[str, Any]] = {
                "2 workstreams": {},
                "needs a workstream": {"number": 99},
                "kanban.db is unreadable": {"workstream": WS, "db_path": corrupt},
                "only valid with reason": {"workstream": WS, "superseded_by_pr": 22},
                "archive_workstream must be": {"workstream": WS, "wide": "yes"},
                "registered slug": {"workstream": WS, "repo": "unregistered"},
            }
            trail = ledger_path()

            def refuse(error: str) -> dict[str, Any]:
                res = self._close(**{"board": "other", **refusals[error]})
                self.assertEqual((res["ok"], res["refused"], res.get("blocked_by")), (False, True, None), res)
                self.assertIn(error, res["error"])
                return res

            def files() -> dict[str, bytes]:
                return {p.name: p.read_bytes() for p in trail.parent.glob(trail.name + "*")}

            healthy = {error: refuse(error) for error in refusals}
            self.assertEqual([(r["result"], r["why"]) for r in reversed(_rows("close_change", None))],
                             [("refused", res["error"]) for res in healthy.values()])  # a healthy Trail logs each
            with contextlib.closing(sqlite3.connect(trail)) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("PRAGMA journal_mode=DELETE")
            before = {k: v for k, v in _state(b).items() if k != "trail"}
            whole = trail.read_bytes()
            with contextlib.closing(sqlite3.connect(trail)) as conn:
                conn.execute("DROP TRIGGER no_update")
                conn.commit()
            for broken, content in (("missing", None), ("empty", b""), ("corrupt", b"not sqlite" * 100),
                                    ("incomplete", trail.read_bytes())):
                for error in refusals:
                    with self.subTest(trail=broken, refusal=error):
                        for path in trail.parent.glob(trail.name + "*"):
                            path.unlink()
                        if content is not None:
                            trail.write_bytes(content)
                            trail.chmod(0o600)
                        kept = files()
                        if error in ("2 workstreams", "needs a workstream"):
                            # Scope is no longer inferred from Cards. Neither answer is knowable without the ledger.
                            self._untouched(self._close(**{"board": "other", **refusals[error]}), "state_unknown")
                        else:
                            self.assertEqual(refuse(error), healthy[error])
                        self.assertEqual(files(), kept)
                        self._untouched(self._close(workstream=WS, board="other"), "state_unknown")
                        self.assertEqual(files(), kept)
            for path in trail.parent.glob(trail.name + "*"):
                path.unlink()
            trail.write_bytes(whole)
            trail.chmod(0o600)
            self.assertEqual({k: v for k, v in _state(b).items() if k != "trail"}, before)
            self._refused(b, here=b.other, lives_on=b.default, board="other", workstream=WS)
            self.gh.states[30] = "OPEN"
            res = self._close(30)
            self.assertEqual((res["ok"], res["archived_card_ids"], self.gh.states[21]), (True, [mine], "OPEN"), res)

    def _change_only_closes(self, b: _Boards, names: dict[str, str], **kw: Any) -> dict[str, Any]:
        """Each kind of Change-only Close once, in order, on board ``other``: its result, the forge and cleanup calls it
        made, then every Card status and event on both boards. Card ids read as the names below."""
        gh = self.gh = FakeGh({21: "OPEN", 22: "OPEN", 23: "OPEN", 24: "MERGED", 25: "OPEN"})
        self.cleanup.reset_mock()
        out: dict[str, Any] = {}
        for case, number, args in (
            ("no match", 22, {}), ("match", 21, {}), ("again", 21, {}), ("running", 23, {}), ("merged", 24, {}),
            ("invalid", 22, {"superseded_by_pr": 21}), ("unregistered", 22, {"repo": "unregistered"}),
            ("unreadable board", 22, {"db_path": b.home / "corrupt.db"}), ("forge error", 25, {}),
        ):
            gh.close_rc, calls = int(case == "forge error"), len(gh.calls)
            res = self._close(number, wide=False, **{"board": "other", **args, **kw})
            out[case] = [res, gh.calls[calls:], self.cleanup.call_count]
        out["forge"], out["boards"] = sorted(gh.states.items()), []
        for board in (None, "other"):
            with _board(board) as conn:
                out["boards"].append([[list(r) for r in conn.execute(sql)] for sql in (
                    "SELECT id, status FROM tasks ORDER BY rowid", "SELECT task_id, kind FROM task_events ORDER BY id")])
        text = json.dumps(out).replace(str(b.home), "HOME")
        for card, name in names.items():
            text = text.replace(card, name)
        return dict(json.loads(text))

    def test_a_change_only_close_requires_a_healthy_ledger_before_any_mutation(self) -> None:
        from factonio.ledger import ledger_path

        expected: dict[str, Any] = {}
        for trail in ("healthy", "missing", "empty", "corrupt", "incomplete"):
            with self.subTest(trail=trail), _boards() as b:
                _record("start_workstream", b.default)
                (b.home / "corrupt.db").write_bytes(b"not sqlite" * 100)
                names = {_publish(_add("other"), "other"): "target", _publish(_add("other"), "other", 26): "sibling",
                         _publish(_add("other", status="running"), "other", 23): "running", _add(None): "elsewhere"}
                path = ledger_path()
                if trail != "healthy":
                    _break_trail(path, trail)
                    kept = _files(path)
                got = self._change_only_closes(b, names)
                if trail == "healthy":
                    expected = got
                    rows = [(r["result"], r["evidence"]["change_id"], r["workstream"] or None)
                            for r in reversed(_rows("close_change", None))]
                    self.assertEqual(rows, [
                        ("abandoned", 22, None), ("abandoned", 21, WS), ("abandoned", 21, WS), ("refused", 23, WS),
                        ("refused", 24, None), ("refused", 22, None), ("refused", 22, None), ("refused", 22, None),
                        ("error", 25, None)])
                    continue
                self.assertEqual(got["forge"], [[21, "OPEN"], [22, "OPEN"], [23, "OPEN"], [24, "MERGED"], [25, "OPEN"]])
                self.assertEqual(got["boards"], [
                    [[["elsewhere", "ready"]], [["elsewhere", "created"]]],
                    [[["target", "ready"], ["sibling", "ready"], ["running", "running"]],
                     [["target", "created"], ["sibling", "created"], ["running", "created"]]]])
                self.assertEqual(set(got), set(expected))
                for case in got.keys() - {"forge", "boards"}:
                    result, calls, cleanups = got[case]
                    self.assertEqual((result["ok"], result["closed"], result["archived_card_ids"], calls, cleanups),
                                     (False, False, [], [], 0), case)
                    if case in ("invalid", "unregistered", "unreadable board"):
                        self.assertEqual(result, expected[case][0])
                    else:
                        self.assertEqual((result["refused"], result["db_error"], result["blocked_by"]),
                                         (False, True, "state_unknown"), case)
                self.assertEqual(_files(path), kept)
                self.gh, wide = FakeGh({22: "OPEN"}), {"workstream": WS, "board": "other"}
                self.cleanup.reset_mock()
                self._untouched(self._close(22, **wide), "state_unknown")  # nothing the closes left opens the gate
                self.assertEqual(_files(path), kept)
                if trail == "missing":  # A used home cannot be mistaken for an unused one.
                    from factonio import ledger, trail as trail_api
                    with self.assertRaisesRegex(ledger.LedgerUnavailable, "ledger is missing"):
                        trail_api.log_decision("note", repo_slug=REPO, why="seed")
                    self.assertEqual(_files(path), kept)
        self.assertEqual({case: expected[case][0]["ok"] for case in expected if case not in ("forge", "boards")}, {
            "no match": True, "match": True, "again": True, "running": False, "merged": False, "invalid": False,
            "unregistered": False, "unreadable board": False, "forge error": False})
        self.assertEqual(expected["forge"], [[21, "CLOSED"], [22, "CLOSED"], [23, "OPEN"], [24, "MERGED"], [25, "OPEN"]])
        self.assertEqual([statuses for statuses, _events in expected["boards"]], [
            [["elsewhere", "ready"]], [["target", "archived"], ["sibling", "ready"], ["running", "running"]]])


if __name__ == "__main__":
    unittest.main()
