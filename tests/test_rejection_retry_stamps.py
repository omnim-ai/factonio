"""Issue #639 Unit 1: one stamp-only retirement rule over HTTP, for both rejection kinds. A rejection is retired exactly
when a Build whose own ``- Repository:`` stamp resolves to the rejection's Repository and whose own ``- Unit:`` stamp
equals its Unit was created after the governing round (board creation order), whatever that Build's status. So a
Unit of another Repository retrying onto the same unpublished branch neither retires nor revives anything
(t_72d53bd3#1), and archiving the newer Build keeps the old rejection retired, in a fresh process too (t_b05ab2ce#1).
`GET /v2/inbox`, item detail, `GET /status` attention and `GET /v2/workstreams` list and detail agree throughout."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

from tests import test_rejection_retry_fresh as fresh
from tests import test_v2_specialists as v2s
from tests.test_rejection_retry_repos import FOREIGN, _register

ACTIONABLE = ("needs_you", True, True)
HANDLED = ("handled", False, False)
SHARED = "retry-from-main"
_RESTART = """
import json, os, sys
from fastapi import FastAPI
from fastapi.testclient import TestClient
from dashboard.plugin_api import router
fixture = dict(os.environ)
from tests.test_rejection_retry_repos import API, _needs
os.environ.clear()  # importing `tests` isolates this process (`tests._env`); read the parent's persisted stores
os.environ.update(fixture)
app = FastAPI()
app.include_router(router, prefix=API)
with TestClient(app) as client:
    item, count = _needs(client, *sys.argv[1:4])
print(json.dumps([None if item is None else [item["lane"], item["needs_you"], item["sign"]["enabled"]], count]))
"""


def _stamp(repo: str, workstream: str, unit: str, head: str, branch: Optional[str] = None) -> str:
    local = f"- Local branch target: `{branch}` (base=`main`, head=`{head}`)\n" if branch else ""
    return f"## Factonio Build Card\n- Repository: `{repo}`\n- Workstream: `{workstream}`\n- Unit: `{unit}`\n{local}"


_Base = unittest.TestCase if TYPE_CHECKING else object


class _Rule(_Base):
    """Both boards: ``start`` settles one actionable rejection, ``build`` adds a newer Build Card with ``body``."""

    KIND: str
    SIGN: str
    WS: str
    REPO: str
    UNIT: str
    HEAD: str
    store: Any  # the `kanban.db` path

    def start(self) -> None:
        raise NotImplementedError

    def build(self, body: str, meta: Optional[dict[str, Any]] = None) -> str:
        raise NotImplementedError

    def set(self, cid: str, column: str, value: str) -> None:
        with closing(sqlite3.connect(self.store)) as conn:
            conn.execute(f"UPDATE tasks SET {column}=? WHERE id=?", (value, cid))
            conn.commit()

    def body_for(self, repo: str, unit: str, branch: Optional[str] = None) -> str:
        return _stamp(repo, self.WS, unit, self.HEAD, branch)

    def observe(self) -> tuple[Optional[tuple[Any, ...]], int, Optional[dict[str, Any]]]:
        """``((lane, needs_you, Countersign enabled) or None, Needs you count, the Countersign action)``."""
        item, count = fresh._read(self, self.reader(), self.WS, self.KIND, self.SIGN)
        if item is None:
            return None, count, None
        return (item["lane"], item["needs_you"], item["sign"]["enabled"]), count, item["sign"]

    def reader(self) -> Any:
        raise NotImplementedError

    def restarted(self) -> tuple[Optional[tuple[Any, ...]], int]:
        """`observe` from a fresh process over the same persisted stores."""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
        out = subprocess.run([sys.executable, "-B", "-c", _RESTART, self.WS, self.KIND, self.SIGN], env=env,
                             capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        state, count = json.loads(out.stdout.strip().splitlines()[-1])
        return (None if state is None else tuple(state)), count

    def test_another_repositorys_unit_on_the_same_branch_neither_retires_nor_revives(self) -> None:
        self.start()
        state, count, sign = self.observe()
        assert sign is not None
        self.assertEqual((state, count), (ACTIONABLE, 1))
        pins = sign["pins"]
        foreign = self.build(self.body_for(FOREIGN, "unrelated-unit", SHARED))
        for status, _ in fresh.STATES:  # the foreign Unit alone retires nothing, whatever its status
            self.set(foreign, "status", status)
            state, count, sign = self.observe()
            assert sign is not None
            self.assertEqual((state, count, sign["pins"]), (ACTIONABLE, 1, pins))
        own = self.build(self.body_for(self.REPO, self.UNIT, SHARED))
        for status, pending in fresh.STATES:
            self.set(own, "status", status)
            for branch in (SHARED, "distinct-branch"):
                with self.subTest(status=status, foreign_branch=branch):
                    self.set(foreign, "body", self.body_for(FOREIGN, "unrelated-unit", branch))
                    state, count, sign = self.observe()
                    if not pending:
                        self.assertEqual((state, count, sign), (None, 0, None))
                        continue
                    assert sign is not None
                    self.assertEqual((state, count, sign["pins"]), (HANDLED, 0, pins))
                    self.assertIn("Retry", sign["disabled_reason"])

    def _archive(self, body: str, meta: Optional[dict[str, Any]] = None) -> None:
        self.start()
        self.assertEqual(self.observe()[:2], (ACTIONABLE, 1))
        retry = self.build(body, meta)
        self.set(retry, "status", "running")
        self.assertEqual(self.observe()[:2], (HANDLED, 0))
        self.set(retry, "status", "archived")
        self.assertEqual(self.observe(), (None, 0, None))
        self.assertEqual(self.restarted(), (None, 0))

    def test_an_archived_targetless_retry_keeps_the_rejection_retired(self) -> None:
        self._archive(self.body_for(self.REPO, self.UNIT))

    def test_an_archived_shared_branch_retry_keeps_the_rejection_retired(self) -> None:
        self.build(self.body_for(self.REPO, "u-sibling", SHARED))  # another Unit on the same branch
        self._archive(self.body_for(self.REPO, self.UNIT, SHARED))

    def test_an_archived_replacement_change_retry_keeps_the_rejection_retired(self) -> None:
        self._archive(self.body_for(self.REPO, self.UNIT), {"repo": self.REPO, "pr_number": 900, "head_sha": self.HEAD})


class TestReviewRejectionStampRule(_Rule, fresh._PanelBoard):
    KIND, SIGN, WS, REPO, UNIT, HEAD = ("decision", "accept_review", fresh.WS, fresh.REPO, fresh.UNIT,
                                        fresh.HEAD)

    def setUp(self) -> None:
        super().setUp()
        self.home = os.environ["HERMES_HOME"]
        self.store = os.path.join(self.home, "kanban.db")
        self.at = 1797713600
        _register(Path(self.home), FOREIGN)

    def reader(self) -> Any:
        return self.client

    def start(self) -> None:
        self.card("t_654ee448", fresh.BUILD, "build", 1797710271, fresh.TARGET)
        self.panel("vp_cef2ca580a", 1797713173, fresh.FIRST)
        self.gate()

    def build(self, body: str, meta: Optional[dict[str, Any]] = None) -> str:
        self.at += 1
        cid = f"t_r{self.at}"
        self.card(cid, body, "build", self.at, meta)
        return cid


class TestSpecialistRejectionStampRule(_Rule, fresh._SpecialistBoard):
    KIND, SIGN, WS, REPO, UNIT, HEAD = ("decision", "accept_review", v2s.WS, v2s.lg.REPO,
                                        fresh.SPECIALIST_UNIT, v2s.SHA)

    def setUp(self) -> None:
        super().setUp()
        self.store = self.db
        _register(self.home, FOREIGN)

    def reader(self) -> Any:
        return self._client()

    def start(self) -> None:
        v2s.lg._finish(v2s._review.specialist_round(v2s.POLICY, unit=self.UNIT, reviewed_base_branch="main")["sdk"], "reject", "sdk")

    def build(self, body: str, meta: Optional[dict[str, Any]] = None) -> str:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            cid = kb.create_task(conn, title="[build] retry", body=body, assignee="factonio", tenant=v2s.WS,
                                 skills=["factonio:build"])
            at, seq = conn.execute("SELECT created_at, rowid FROM tasks WHERE id=?", (cid,)).fetchone()
        from factonio.verification.review_correction import assessment_stamps
        from tests._repo_fixtures import seed_build
        repo, stream, unit = assessment_stamps(body)
        assert repo and stream == self.WS
        seed_build(stream, cid, unit, repository=repo, created=at, seq=seq, handoff=meta)
        if meta is not None:
            now = int(time.time())
            with closing(sqlite3.connect(self.db)) as conn:
                conn.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                             "VALUES (?,'factonio','completed',?,?,'completed',?)", (cid, now, now, json.dumps(meta)))
                conn.commit()
        return str(cid)


if __name__ == "__main__":
    unittest.main()
