"""`units[].ci_freshness` of the `/v2` Workstream reads: clock-applied at each read, list and detail alike, read-only."""

from __future__ import annotations

import os
import unittest
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import isolated_hermes_home

API = "/api/plugins/factonio"
HEAD = "a" * 40
OTHER = "b" * 40
URL = "https://github.com/acme/sample/pull/7"
T0 = datetime(2026, 12, 18, 5, 52, 54, tzinfo=timezone.utc)
RUNNING = [{"name": "shard 5", "status": "running", "optional": False, "duration_s": None}]
PASSING = [{"name": "shard 5", "status": "pass", "optional": False, "duration_s": 12.0}]


def ms(at: datetime) -> int:
    return int(at.timestamp() * 1000)


def capture(at: datetime, checks: Optional[list[dict[str, Any]]] = None, *, ok: bool = True, head: str = HEAD,
            state: str = "OPEN") -> None:
    from factonio.trail.gate_snapshots import capture_gate_snapshot

    gate = {"ok": True, "repo": "acme/sample", "url": URL, "state": state, "head_sha": head,
            "head_rollup_state": "PENDING" if checks is RUNNING else "SUCCESS", "check_details": checks or []} \
        if ok else {"ok": False, "repo": "acme/sample", "error": "HTTP 502 bad gateway"}
    assert capture_gate_snapshot(gate, repo_slug="acme-sample", forge="github", change_id=7, url=URL, now=at)


@contextmanager
def seeded(build_at: datetime = T0 - timedelta(minutes=1)) -> Iterator[Path]:
    """An isolated home with ``acme/sample`` registered and Workstream ``ws-ci``: one Build of #7 at ``build_at`` and
    passing Code and Behavior Checks (all on `HEAD`)."""
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.repos import add_repo

    with isolated_hermes_home(stores=True) as home:
        repo = home / "dev" / "sample"
        (repo / ".git").mkdir(parents=True)
        add_repo("acme/sample", local_path=str(repo), clone=False, inspect_remote=False)
        with connect_closing(db_path=home / "kanban.db") as conn, mock.patch("time.time", return_value=build_at.timestamp()):
            task = kanban_db.create_task(conn, title="[build] Sample", assignee="factonio", tenant="ws-ci",
                                         skills=["factonio:build"], initial_status="running")
            assert kanban_db.complete_task(conn, task, summary="Built", fire_lifecycle_hook=False,
                                           metadata={"repo": "acme/sample", "pr_number": 7, "head_sha": HEAD})
            for lane in ("code", "behavior"):
                check = kanban_db.create_task(conn, title=f"[verify:{lane}] #7", assignee="factonio", tenant="ws-ci",
                                              skills=[f"factonio:verify-{lane}"], initial_status="running", parents=[task])
                assert kanban_db.complete_task(conn, check, summary="Verified", fire_lifecycle_hook=False, metadata={
                    "repo": "acme/sample", "pr_number": 7, "head_sha": HEAD, "verdict": "pass"})
        yield home


class _Reads:
    def __init__(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from dashboard.plugin_api import router

        app = FastAPI()
        app.include_router(router, prefix=API)
        self.client = TestClient(app)

    def both(self, now: datetime) -> tuple[dict[str, Any], dict[str, Any]]:
        """``(detail unit, list unit)`` of #7 read at ``now`` (the Dashboard clock)."""
        with mock.patch("factonio.projections.ci_freshness.now_ms", return_value=ms(now)):
            detail = self.client.get(f"{API}/v2/workstreams/ws-ci")
            listed = self.client.get(f"{API}/v2/workstreams")
        assert detail.status_code == 200 and listed.status_code == 200, (detail.text, listed.text)
        unit, = detail.json()["units"]
        row, = next(w for w in listed.json()["workstreams"] if w["workstream"] == "ws-ci")["units"]
        return unit, row

    def freshness(self, now: datetime) -> Any:
        unit, row = self.both(now)
        assert unit["ci_freshness"] == row["ci_freshness"], (unit["ci_freshness"], row["ci_freshness"])
        return unit["ci_freshness"]


def served(state: str, last_ok: Optional[datetime], refresh_at: datetime) -> dict[str, Any]:
    return {"state": state, "last_ok_ms": None if last_ok is None else ms(last_ok), "refresh_at_ms": ms(refresh_at)}


class TestCiFreshnessCore(unittest.TestCase):
    def test_served_applies_the_clock_to_clock_free_facts(self) -> None:
        from factonio.projections.ci_freshness import page_key, served as at

        fresh = {"state": "fresh", "last_ok_ms": 1_000, "checked_ms": 1_000, "due_ms": 26_000}
        self.assertEqual(at(fresh, 25_999), {"state": "fresh", "last_ok_ms": 1_000, "refresh_at_ms": 26_000})
        self.assertEqual(at(fresh, 26_000)["state"], "expired")
        self.assertEqual(at(fresh, 999), {"state": "expired", "last_ok_ms": 1_000, "refresh_at_ms": 999})  # future-dated
        missing = {"state": "missing", "last_ok_ms": None, "checked_ms": None, "due_ms": 3}
        self.assertEqual(at(missing, 5), {"state": "missing", "last_ok_ms": None, "refresh_at_ms": 3})  # stable
        self.assertEqual(at(missing, 2)["refresh_at_ms"], 2)  # never later than the read
        self.assertEqual(at({**missing, "due_ms": None}, 5)["refresh_at_ms"], 5)
        for state in ("unavailable", "outdated"):  # never turned into an age state
            self.assertEqual(at({**fresh, "state": state}, 90_000)["state"], state)
        self.assertIsNone(at(None, 5))
        self.assertNotEqual(page_key({"w": {"u": at(fresh, 1)}}), page_key({"w": {"u": at(fresh, 26_000)}}))
        self.assertEqual(page_key({"w": {"u": None}}), page_key({"w": {"u": None}}))


class TestCiFreshnessReads(unittest.TestCase):
    def test_age_alone_expires_warm_reads_at_the_refresher_ttl(self) -> None:
        with seeded():
            capture(T0, RUNNING)
            reads = _Reads()
            pending = T0 + timedelta(seconds=25)
            self.assertEqual(reads.freshness(T0 + timedelta(seconds=24.999)), served("fresh", T0, pending))
            for _ in range(2):  # warm (memoized) reads with unchanged files still expire on time
                self.assertEqual(reads.freshness(pending), served("expired", T0, pending))
            unit, _ = reads.both(T0 + timedelta(hours=2))
            self.assertEqual((unit["merge_gate"]["stale"], unit["merge_gate"]["snapshot_ms"]), (False, ms(T0)))
            settled = T0 + timedelta(minutes=3)
            capture(settled, PASSING)  # a replaced snapshot takes effect on the next read
            self.assertEqual(reads.freshness(settled + timedelta(seconds=179)),
                             served("fresh", settled, settled + timedelta(seconds=180)))
            self.assertEqual(reads.freshness(settled + timedelta(seconds=180)),
                             served("expired", settled, settled + timedelta(seconds=180)))
            from factonio.projections import memo

            memo.clear()  # a cold (restored) read serves the very same answer
            self.assertEqual(reads.freshness(settled + timedelta(seconds=180)),
                             served("expired", settled, settled + timedelta(seconds=180)))

    def test_a_deadline_at_each_read_replaces_the_rendered_list_page_instead_of_adding_entries(self) -> None:
        from factonio.projections import memo

        with seeded():
            capture(T0 + timedelta(hours=1), RUNNING)  # future-dated: due at every read's own clock
            reads = _Reads()
            memo.clear()
            for second in range(5):
                now = T0 + timedelta(seconds=second)
                self.assertEqual(reads.freshness(now)["refresh_at_ms"], ms(now))
            pages = [k for k in memo._ENTRIES if isinstance(k, tuple) and k[:1] == ("v2_workstreams_page",)]
            self.assertEqual(len(pages), 1)

    def test_a_failed_read_is_unavailable_and_keeps_only_the_last_success(self) -> None:
        with seeded():
            failed = T0 + timedelta(minutes=1)
            capture(failed, ok=False)  # before any success: no invented time
            reads = _Reads()
            self.assertEqual(reads.freshness(failed), served("unavailable", None, failed + timedelta(seconds=25)))
            capture(T0 + timedelta(minutes=2), PASSING)
            again = T0 + timedelta(minutes=3)
            capture(again, ok=False)
            self.assertEqual(reads.freshness(again + timedelta(minutes=5)),
                             served("unavailable", T0 + timedelta(minutes=2), again + timedelta(seconds=25)))

    def test_another_head_or_a_pre_build_observation_is_outdated(self) -> None:
        with seeded(build_at=T0):
            reads = _Reads()
            capture(T0 + timedelta(seconds=5), RUNNING, head=OTHER)
            self.assertEqual(reads.freshness(T0 + timedelta(seconds=6))["state"], "outdated")
            capture(T0 - timedelta(seconds=30), PASSING)  # this HEAD, observed before the Build started
            found = reads.freshness(T0 + timedelta(seconds=6))
            self.assertEqual((found["state"], found["last_ok_ms"]), ("outdated", ms(T0 - timedelta(seconds=30))))

    def test_missing_is_due_since_the_unit_and_settled_or_merged_work_has_no_target(self) -> None:
        from factonio import trail

        with seeded() as home:
            reads = _Reads()
            now = T0 + timedelta(hours=1)
            self.assertEqual(reads.freshness(now), served("missing", None, T0 - timedelta(minutes=1)))
            self.assertEqual(reads.freshness(now + timedelta(seconds=5)), reads.freshness(now))  # identical re-reads
            capture(T0, PASSING, state="CLOSED")
            self.assertIsNone(reads.freshness(now))
            capture(T0, PASSING)
            self.assertEqual(reads.freshness(now)["state"], "expired")
            trail.log_decision("land_change", workstream="ws-ci", repo_slug="acme-sample", phase="merge", why="merged",
                               evidence={"change_id": 7, "repo": "acme/sample"}, result="merged")
            self.assertIsNone(reads.freshness(now))
            self.assertTrue((home / "kanban.db").exists())

    def test_reads_never_query_or_kick_the_forge_and_write_nothing(self) -> None:
        from factonio.trail.gate_snapshots import gate_snapshots_dir

        with seeded():
            capture(T0, RUNNING)
            reads = _Reads()
            files = {p.name: os.stat(p).st_mtime_ns for p in gate_snapshots_dir().iterdir()}
            boom = mock.Mock(side_effect=AssertionError("GET reached the forge"))
            with ExitStack() as stack:
                stack.enter_context(mock.patch("factonio.repos.inspect_pr_gate", boom))
                stack.enter_context(mock.patch("factonio.repos.kick_gate_refresh_if_due", boom))
                self.assertEqual(reads.freshness(T0 + timedelta(hours=1))["state"], "expired")
            self.assertEqual({p.name: os.stat(p).st_mtime_ns for p in gate_snapshots_dir().iterdir()}, files)
            boom.assert_not_called()


class TestScopedRefreshPersists(unittest.TestCase):
    def _post(self, reads: _Reads) -> dict[str, Any]:
        from factonio.repos import gate_refresh

        res = reads.client.post(f"{API}/v2/refresh", json={"workstream": "ws-ci"})
        self.assertEqual(res.status_code, 202, res.text)
        thread = gate_refresh._WORKER["thread"]
        if thread is not None:
            thread.join(10)
        return dict(res.json())

    def test_a_due_scoped_refresh_persists_success_failure_and_recovery(self) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        answers: list[dict[str, Any]] = []

        def forge(*_a: Any, **_k: Any) -> dict[str, Any]:
            return answers.pop(0)

        ok = {"ok": True, "repo": "acme/sample", "url": URL, "state": "OPEN", "head_sha": HEAD,
              "head_rollup_state": "SUCCESS", "check_details": PASSING}
        with seeded(build_at=now - timedelta(hours=3)), mock.patch("factonio.repos.inspect_pr_gate", forge):
            capture(now - timedelta(hours=2), RUNNING)
            reads = _Reads()
            self.assertEqual(reads.freshness(now)["state"], "expired")
            answers.append({"ok": False, "repo": "acme/sample", "error": "HTTP 503 service unavailable"})
            self.assertTrue(self._post(reads)["gate_refresh_kicked"])
            failed = reads.freshness(datetime.now(timezone.utc))
            self.assertEqual((failed["state"], failed["last_ok_ms"]), ("unavailable", ms(now - timedelta(hours=2))))
            capture(now - timedelta(minutes=1), ok=False)  # an aged failure is due again: the next kick recovers
            answers.append(ok)
            self.assertTrue(self._post(reads)["gate_refresh_kicked"])
            unit, _ = reads.both(datetime.now(timezone.utc))
            self.assertEqual(unit["ci_freshness"]["state"], "fresh")
            self.assertGreaterEqual(unit["ci_freshness"]["last_ok_ms"], ms(now))
            self.assertEqual([c["value"] for c in unit["merge_gate"]["cells"] if c["key"] == "ci"], ["Passed"])
            self.assertFalse(self._post(reads)["gate_refresh_kicked"])  # nothing due: a no-op, not an observation
            self.assertEqual(answers, [])


if __name__ == "__main__":
    unittest.main()
