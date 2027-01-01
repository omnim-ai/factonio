"""Issue #639 Unit 1 over `GET /v2/inbox`: an untargeted Build retires a rejection only for its own stamped
``- Repository:``. A same-slug Build stamped for another Repository never disables or removes the rejection, and
unrelated Units in either Repository never change which rejection a Build retires (the Workstream repository is not
a card's identity). Served counts and Countersign pins stay consistent for both rejection kinds."""

from __future__ import annotations

import json
import sqlite3
import unittest
from contextlib import closing, contextmanager
from typing import Any, Callable, Iterator, Optional

from tests import test_v2_specialists as v2s
from tests._env import isolated_hermes_home

API = "/api/plugins/factonio"
FOREIGN = "other/project"
Read = Callable[[], tuple[Optional[dict[str, Any]], int]]


def _register(home: Any, repo: str) -> None:
    from factonio.repos import add_repo

    local = home / repo.replace("/", "-")
    (local / ".git").mkdir(parents=True)
    add_repo(repo, local_path=str(local), clone=False, inspect_remote=False, max_retries=5)


def _needs(client: Any, ws: str, kind: str, sign_kind: str) -> tuple[Optional[dict[str, Any]], int]:
    """The ledger decision and its exact answer, checking all four attention counts."""
    from factonio.orchestrator.handoffs import check_questions
    check_questions()
    items = [i for i in client.get(f"{API}/v2/inbox").json()["items"] if i["workstream"] == ws]
    count = sum(1 for i in items if i["needs_you"])
    detail = client.get(f"{API}/v2/workstreams/{ws}").json()
    listed = [w for w in client.get(f"{API}/v2/workstreams").json()["workstreams"] if w["workstream"] == ws]
    status = client.get(f"{API}/status").json()["attention"]["need_you_count"]
    assert (detail["needs_you_count"], [w["needs_you_count"] for w in listed], status) == (count, [count], count), \
        (detail["needs_you_count"], listed, status, count)
    found = [i for i in items if i["kind"] == kind]
    if not found:
        return None, count
    [item] = found
    [sign] = [a for a in item["actions"] if a["kind"] == "decide" and a["pins"]["option"] == sign_kind]
    return {**item, "sign": sign}, count


class _Steps(unittest.TestCase):
    def walk(self, read: Read, add: Callable[[str, str, str, str], None], finish: Callable[[str], None],
             repo: str, unit: str) -> None:
        """Foreign same-slug Build, unrelated Units of either Repository, the foreign Build stopping: the rejection
        stays actionable with its pins; then an own-Repository retry is handled whatever unrelated work follows."""
        item, count = read()
        assert item is not None
        self.assertEqual((item["lane"], item["needs_you"], item["sign"]["enabled"]), ("needs_you", True, True))
        pins = item["sign"]["pins"]
        steps = [("foreign same-slug Build", lambda: add("t_frgn", FOREIGN, unit, "running")),
                 ("unrelated Unit in the home Repository", lambda: add("t_home2", repo, "unrelated-unit", "running")),
                 ("unrelated Unit in the foreign Repository", lambda: add("t_frgn2", FOREIGN, "other-unit", "running")),
                 ("foreign Build stops", lambda: finish("t_frgn")),
                 ("newest unrelated Unit is home again", lambda: add("t_home3", repo, "third-unit", "running"))]
        for name, step in steps:
            step()
            with self.subTest(name):
                now, now_count = read()
                assert now is not None
                self.assertEqual((now["lane"], now["needs_you"], now["sign"]["enabled"], now["sign"]["pins"]),
                                 ("needs_you", True, True, pins))
                self.assertEqual(now_count, count)
        add("t_retry", repo, unit, "running")
        for name, step in (("own retry", lambda: None),
                           ("later foreign unrelated Unit", lambda: add("t_frgn3", FOREIGN, "fourth-unit", "running")),
                           ("later home unrelated Unit", lambda: add("t_home4", repo, "fifth-unit", "running"))):
            step()
            with self.subTest(name):
                now, now_count = read()
                assert now is not None
                self.assertEqual((now["lane"], now["needs_you"], now["sign"]["enabled"], now["sign"]["pins"]),
                                 ("handled", False, False, pins))
                self.assertIn("Retry", now["sign"]["disabled_reason"])
                self.assertEqual(now_count, count - 1)


class TestReviewRejectionByRepository(_Steps):
    @contextmanager
    def _i583(self) -> Iterator[tuple[Read, Callable[[str, str, str, str], None], Callable[[str], None]]]:
        """The i583 split panel of `tests.test_rejection_retry` on PR #634, both Repositories registered."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli.kanban_db import SCHEMA_SQL

        from dashboard.plugin_api import router
        from factonio.trail import capture_gate_snapshot
        from tests._repo_fixtures import seed_build

        ws, repo, slug, unit, panel = ("omnim-ai-factonio-i583", "omnim-ai/factonio", "omnim-ai-factonio",
                                       "reuse-active-verify", "vp_cef2ca580a")
        head = "41500cd48d7bbe4c15e0ac74ea36bda1e61cd2a4"
        target = {"repo": repo, "pr_number": 634, "head_sha": head}
        app = FastAPI()
        app.include_router(router, prefix=API)
        clock = [1797713600]
        with isolated_hermes_home() as home, closing(sqlite3.connect(home / "kanban.db")) as db, \
                TestClient(app) as client:
            db.executescript(SCHEMA_SQL)
            _register(home, repo)
            _register(home, FOREIGN)

            def card(cid: str, body: str, phase: str, at: int, meta: Optional[dict[str, Any]], status: str) -> None:
                db.execute("INSERT INTO tasks (id,title,body,assignee,status,tenant,skills,created_at,started_at) "
                           "VALUES (?,?,?,'factonio',?,?,?,?,?)",
                           (cid, f"[{phase}] {cid}", body, status, ws, json.dumps([f"factonio:{phase}"]), at, at))
                db.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,metadata) "
                           "VALUES (?,'factonio',?,?,?,?,?)", (cid, "completed" if meta else status, at,
                           at + 5 if meta else None, "completed" if meta else None, json.dumps(meta) if meta else None))
                db.commit()

            def build(cid: str, stamped: str, stamped_unit: str, status: str, meta: Any = None, at: int = 0) -> None:
                clock[0] += 10
                body = (f"## Factonio Build Card\n- Repository: `{stamped}`\n- Workstream: `{ws}`\n"
                        f"- Unit: `{stamped_unit}`\n- Default branch: `main`\n")
                card(cid, body, "build", at or clock[0], meta, status)
                seq = db.execute("SELECT rowid FROM tasks WHERE id=?", (cid,)).fetchone()[0]
                seed_build(ws, cid, stamped_unit, repository=stamped, created=at or clock[0], seq=seq, handoff=meta)

            def finish(cid: str) -> None:
                db.execute("UPDATE tasks SET status='blocked', result='stopped' WHERE id=?", (cid,))
                db.execute("UPDATE task_runs SET status='blocked', outcome='blocked', ended_at=started_at+5 "
                           "WHERE task_id=?", (cid,))
                db.commit()

            build("t_654ee448", repo, unit, "done", target, at=1797710271)
            lanes = []
            for vendor, verdict, code, behavior in (("openai", "reject", "t_1c90839f", "t_36ccb23a"),
                                                     ("anthropic", "pass", "t_6f1ca6a9", "t_d1b12a8d")):
                lanes.append({"vendor": vendor, "verify_code_task_id": code, "verify_behavior_task_id": behavior})
                for lane, cid in (("code", code), ("behavior", behavior)):
                    body = (f"## Factonio {lane.title()} Check Card\n- Repository: `{repo}`\n"
                            f"- Pull Request: `{repo}#634`\n- Expected HEAD SHA: `{head}`\n- Workstream: `{ws}`\n"
                            f"- Unit: `{unit}`\n"
                            f"- Verification panel: `{panel}` (rigor=`high`, vendor=`{vendor}`, model=`demo/model`)\n")
                    card(cid, body, f"verify-{lane}", 1797713173, {**target, "verdict": verdict}, "done")
            from tests._repo_fixtures import seed_check, seed_review

            for lane in lanes:
                lane.update(code_model={}, behavior_model={})
            seed_review(ws, {"code": "t_1c90839f", "behavior": "t_36ccb23a"}, repository=repo, unit=unit, head=head,
                        change=634, rigor="high", panel_id=panel, vendors=["openai", "anthropic"], panel_lanes=lanes)
            for lane in lanes:
                for kind in ("code", "behavior"):
                    seed_check(ws, lane[f"verify_{kind}_task_id"], "reject" if lane["vendor"] == "openai" else "pass")
            capture_gate_snapshot({"ok": True, "repo": repo, "head_sha": head, "state": "OPEN", "base_branch": "main"},
                                  repo_slug=slug, forge="github", change_id=634)
            self.repo, self.unit = repo, unit
            yield (lambda: _needs(client, ws, "decision", "accept_review"),
                   lambda cid, stamped, u, status: build(cid, stamped, u, status), finish)

    def test_only_a_build_stamped_for_the_changes_repository_retires_its_review_rejection(self):
        with self._i583() as (read, add, finish):
            self.walk(read, add, finish, self.repo, self.unit)


class TestSpecialistRejectionByRepository(v2s._Home, _Steps):
    def test_only_a_build_stamped_for_the_changes_repository_retires_its_specialist_rejection(self):
        from tests import test_land_gate_wiring as lg

        repo, unit = lg.REPO, "u-specialist"
        stamp = f"## Factonio Build Card\n- Repository: `{repo}`\n- Workstream: `{v2s.WS}`\n- Unit: `{unit}`\n"
        db = self.home / "kanban.db"
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE tasks SET body=? WHERE id='t_b21'", (stamp,))
            conn.commit()
        _register(self.home, FOREIGN)
        cards = v2s._review.specialist_round(v2s.POLICY, unit=unit, reviewed_base_branch="main")
        lg._finish(cards["sdk"], "reject", "sdk")
        offset = [1000]  # `_insert_cards` dates a card ``now - 1000 + offset``: after the roster round

        def add(cid: str, stamped: str, stamped_unit: str, status: str) -> None:
            offset[0] += 10
            body = f"## Factonio Build Card\n- Repository: `{stamped}`\n- Workstream: `{v2s.WS}`\n- Unit: `{stamped_unit}`\n"
            v2s.fx._fixtures()[1]._insert_cards(db, v2s.WS, [{"id": cid, "title": f"[build] {cid}", "status": status,
                                                              "skill": "factonio:build", "offset": offset[0],
                                                              "body": body}])
            from tests._repo_fixtures import seed_build
            with closing(sqlite3.connect(db)) as conn:
                created, seq = conn.execute("SELECT created_at, rowid FROM tasks WHERE id=?", (cid,)).fetchone()
            seed_build(v2s.WS, cid, stamped_unit, repository=stamped, created=int(created), seq=seq)

        def finish(cid: str) -> None:
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("UPDATE tasks SET status='blocked', result='stopped' WHERE id=?", (cid,))
                conn.commit()

        def read() -> tuple[Optional[dict[str, Any]], int]:
            v2s.memo.clear()
            return _needs(self._client(), v2s.WS, "decision", "accept_review")

        self.walk(read, add, finish, repo, unit)


if __name__ == "__main__":
    unittest.main()
