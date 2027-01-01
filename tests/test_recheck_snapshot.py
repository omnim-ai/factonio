"""`POST /v2/inbox/{item_id}/recheck` while a worker commits between the target's queries and the end of that read."""

from __future__ import annotations

import json
import shutil
import threading
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest import mock

from tests import test_v2_inbox as ti
from tests import test_v2_interventions as iv
from tests import test_v2_workstreams as fx

from factonio import ledger, trail

CALLERS = 6


def _seed(home: Path) -> str:
    """Two blocked cards, ``t_rc`` and the unrelated ``t_other``; every store idle. The item id of ``t_rc``."""
    from hermes_cli.kanban_db_connect import connect_closing

    ti._register(home)
    local = home / "dev" / "sample"
    shutil.rmtree(local)
    iv._git_checkout(local)
    with connect_closing(db_path=home / "kanban.db") as conn:
        for offset, card in enumerate(("t_rc", "t_other")):
            iv._drift(home, conn, card, [local], offset=offset)
    for store in (home / "kanban.db", ledger.ledger_path()):  # an open WAL would hide the overlap
        assert not store.with_name(f"{store.name}-wal").exists(), store
    return str(iv._items()["t_rc"]["id"])


def _comment(home: Path) -> None:
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(db_path=home / "kanban.db") as conn:
        kanban_db.add_comment(conn, "t_other", "owner", "Unrelated reply")


def _note(_home: Path) -> None:
    trail.log_decision("note", card_id="t_other", why="Unrelated note")


def _comments(_home: Path) -> int:
    return int(iv._items()["t_other"]["intervention"]["replies_since"])


def _notes(_home: Path) -> int:
    return [r["why"] for r in trail.query_decisions(card_id="t_other")].count("Unrelated note")


class TestRecheckSnapshot(unittest.TestCase):
    def test_a_commit_during_the_target_read_leaves_six_callers_one_recorded_result(self) -> None:
        cases: dict[str, tuple[Callable[[Path], None], Callable[[Path], int]]] = {
            "ledger.db": (_note, _notes), "kanban.db": (_comment, _comments)}
        for store, (commit, committed) in cases.items():
            with self.subTest(store=store), fx._home() as home:
                self._six_callers(home, commit, committed)

    def _six_callers(self, home: Path, commit: Callable[[Path], None], committed: Callable[[Path], int]) -> None:
        item_id = _seed(home)
        self.assertEqual(committed(home), 0)
        api = fx._client()[0]
        ctl, load_inbox, barrier = api._control_actions, api._load_inbox, threading.Barrier(CALLERS)
        query, commits = ctl._intervention_reads.card_trail_rows, []

        def load_then_meet(*args: Any) -> Any:  # no caller's inbox read overlaps the target read
            inbox = load_inbox(*args)
            barrier.wait(30)
            return inbox

        def query_then_commit(*args: Any) -> Any:  # the first target read, both stores still open
            rows = query(*args)
            if not commits:
                commits.append((git.call_count, write.call_count))
                commit(home)
            return rows

        with mock.patch.object(api, "_load_inbox", load_then_meet), \
                mock.patch.object(ctl, "_modified_now", wraps=ctl._modified_now) as git, \
                mock.patch.object(ctl._trail, "log_decision_once", wraps=ctl._trail.log_decision_once) as write, \
                mock.patch.object(ctl._intervention_reads, "card_trail_rows", query_then_commit), \
                ThreadPoolExecutor(CALLERS) as pool:
            out = list(pool.map(lambda _: iv._recheck(item_id, {}), range(CALLERS)))
        self.assertEqual(commits, [(0, 0)])  # committed once, before any git check or append
        self.assertEqual([r for r in out if r[0] != 200], [])
        self.assertEqual({(b["check"], b["checked_ms"]) for _, b in out}, {("cleared", out[0][1]["checked_ms"])})
        self.assertEqual(sorted(b["throttled"] for _, b in out), [False] + [True] * (CALLERS - 1))
        self.assertEqual((git.call_count, write.call_count, len(iv._rows("t_rc"))), (1, 1, 1))
        self.assertEqual(committed(home), 1)

    def test_a_store_corrupt_at_the_target_read_is_unavailable_and_nothing_is_checked(self) -> None:
        for name in ("ledger.db", "kanban.db"):
            with self.subTest(store=name), fx._home() as home:
                item_id = _seed(home)
                api = fx._client()[0]
                ctl = api._control_actions
                store = ledger.ledger_path() if name == "ledger.db" else home / name
                saved = store.read_bytes()

                def load_then_corrupt(*args: Any, load: Callable[..., Any] = api._load_inbox, store: Path = store) -> Any:
                    inbox = load(*args)
                    store.write_bytes(b"\x00garbage" * 512)
                    return inbox

                with mock.patch.object(api, "_load_inbox", load_then_corrupt), \
                        mock.patch.object(ctl, "_modified_now", wraps=ctl._modified_now) as git:
                    status, body = iv._recheck(item_id, {})
                store.write_bytes(saved)
                self.assertEqual((status, body["detail"]["code"], git.called), (503, "store_unavailable", False))
                self.assertNotIn(str(home), json.dumps(body))
                self.assertEqual(iv._rows("t_rc"), [])


if __name__ == "__main__":
    unittest.main()
