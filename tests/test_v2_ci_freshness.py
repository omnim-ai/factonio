"""`units[].ci_freshness` of the `/v2` Workstream reads: clock-applied at each read, list and detail alike, read-only.

`TestTwoChangeWarmReads` is the self-contained warm-read API exercise (two completed remote Changes, no live board or
forge). From a checkout root, with the CI-pinned Hermes checkout at ``$HERMES``::

    t=$(mktemp -d) && env -i HOME="$t" TMPDIR="$t" PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 \\
        PYTHONPATH="src:.:$HERMES" python3 -m unittest -v tests.test_v2_ci_freshness.TestTwoChangeWarmReads
"""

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
            state: str = "OPEN", change_id: int = 7) -> None:
    from factonio.trail.gate_snapshots import capture_gate_snapshot

    url = URL.replace("/7", f"/{change_id}")
    gate = {"ok": True, "repo": "acme/sample", "url": url, "state": state, "head_sha": head,
            "head_rollup_state": "PENDING" if checks is RUNNING else "SUCCESS", "check_details": checks or []} \
        if ok else {"ok": False, "repo": "acme/sample", "error": "HTTP 502 bad gateway"}
    assert capture_gate_snapshot(gate, repo_slug="acme-sample", forge="github", change_id=change_id, url=url, now=at)


@contextmanager
def seeded(build_at: datetime = T0 - timedelta(minutes=1), changes: tuple[int, ...] = (7,)) -> Iterator[Path]:
    """An isolated home with ``acme/sample`` registered and Workstream ``ws-ci``: per Change (#7 by default) one Build
    at ``build_at`` and passing Code and Behavior Checks (all on `HEAD`)."""
    from hermes_cli import kanban_db
    from hermes_cli.kanban_db_connect import connect_closing

    from factonio.repos import add_repo

    with isolated_hermes_home(stores=True) as home:
        repo = home / "dev" / "sample"
        (repo / ".git").mkdir(parents=True)
        add_repo("acme/sample", local_path=str(repo), clone=False, inspect_remote=False)
        with connect_closing(db_path=home / "kanban.db") as conn, mock.patch("time.time", return_value=build_at.timestamp()):
            for number in changes:
                task = kanban_db.create_task(conn, title=f"[build] Sample #{number}", assignee="factonio",
                                             tenant="ws-ci", skills=["factonio:build"], initial_status="running")
                assert kanban_db.complete_task(conn, task, summary="Built", fire_lifecycle_hook=False,
                                               metadata={"repo": "acme/sample", "pr_number": number, "head_sha": HEAD})
                for lane in ("code", "behavior"):
                    check = kanban_db.create_task(conn, title=f"[verify:{lane}] #{number}", assignee="factonio",
                                                  tenant="ws-ci", skills=[f"factonio:verify-{lane}"],
                                                  initial_status="running", parents=[task])
                    assert kanban_db.complete_task(conn, check, summary="Verified", fire_lifecycle_hook=False,
                                                   metadata={"repo": "acme/sample", "pr_number": number,
                                                             "head_sha": HEAD, "verdict": "pass"})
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

    def test_historical_evidence_names_the_head_it_observed_never_the_units_head(self) -> None:
        with seeded(build_at=T0):
            reads = _Reads()
            capture(T0 + timedelta(seconds=5), PASSING, head=OTHER)  # snapshot A predates expected revision B
            unit, row = reads.both(T0 + timedelta(seconds=6))
            gate = unit["merge_gate"]
            self.assertEqual((row["ci_freshness"]["state"], unit["ci_freshness"]["state"]), ("outdated", "outdated"))
            self.assertEqual((gate["head_sha"], gate["observed_head_sha"], gate["stale"]), (HEAD, OTHER, True))
            capture(T0 + timedelta(seconds=7), PASSING)  # control: an observation of the Unit's own head
            gate = reads.both(T0 + timedelta(seconds=8))[0]["merge_gate"]
            self.assertEqual((gate["head_sha"], gate["observed_head_sha"], gate["stale"]), (HEAD, HEAD, False))
            capture(T0 + timedelta(seconds=9), ok=False)  # a failed read records no head: none is inferred
            unit, _ = reads.both(T0 + timedelta(seconds=10))
            self.assertEqual((unit["ci_freshness"]["state"], unit["merge_gate"]["observed_head_sha"]), ("unavailable", None))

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


class TestTwoChangeWarmReads(unittest.TestCase):
    """Two completed remote Changes (#7, #8) of one Workstream through warm list and detail reads and the scoped
    refresh: each Change's freshness is its own (sibling isolation), and only valid scoped bodies are accepted."""

    @staticmethod
    def _by_key(reads: _Reads, now: datetime) -> dict[str, Any]:
        with mock.patch("factonio.projections.ci_freshness.now_ms", return_value=ms(now)):
            detail = reads.client.get(f"{API}/v2/workstreams/ws-ci")
            listed = reads.client.get(f"{API}/v2/workstreams")
        assert detail.status_code == 200 and listed.status_code == 200, (detail.text, listed.text)
        rows = {u["key"].rsplit("#", 1)[-1]: u["ci_freshness"] for w in listed.json()["workstreams"] if w["workstream"] == "ws-ci"
                for u in w["units"]}
        units = {u["key"].rsplit("#", 1)[-1]: u["ci_freshness"] for u in detail.json()["units"]}
        assert rows == units, (rows, units)  # list and detail agree on every Unit
        return units

    def test_warm_reads_keep_each_changes_observation_and_deadline_apart(self) -> None:
        with seeded(changes=(7, 8)):
            capture(T0, RUNNING, change_id=7)
            capture(T0, PASSING, change_id=8)
            reads = _Reads()
            first = self._by_key(reads, T0 + timedelta(seconds=1))
            self.assertEqual(sorted(first), ["7", "8"])
            sibling = served("fresh", T0, T0 + timedelta(seconds=180))
            self.assertEqual((first["7"], first["8"]), (served("fresh", T0, T0 + timedelta(seconds=25)), sibling))
            for _ in range(2):  # warm reads: #7 expires at its own deadline, #8 is untouched
                now = self._by_key(reads, T0 + timedelta(seconds=25))
                self.assertEqual((now["7"]["state"], now["8"]), ("expired", sibling))
            failed = T0 + timedelta(seconds=30)
            capture(failed, ok=False, change_id=7)  # #7's forge read fails: only #7 changes, keeping its last success
            now = self._by_key(reads, failed + timedelta(seconds=1))
            self.assertEqual((now["7"], now["8"]), (served("unavailable", T0, failed + timedelta(seconds=25)),
                                                          sibling))
            recovered = T0 + timedelta(seconds=60)
            capture(recovered, PASSING, change_id=7)
            now = self._by_key(reads, recovered + timedelta(seconds=1))
            self.assertEqual((now["7"], now["8"]),
                             (served("fresh", recovered, recovered + timedelta(seconds=180)), sibling))
            self.assertEqual(self._by_key(reads, T0 + timedelta(seconds=180))["8"]["state"], "expired")

    def test_scoped_refresh_answers_202_and_keeps_its_404_422_and_503(self) -> None:
        from factonio.projections.watermark import StoreUnavailableError

        with seeded(changes=(7, 8)):
            capture(T0, PASSING, change_id=7)
            capture(T0, PASSING, change_id=8)
            reads = _Reads()
            before = self._by_key(reads, T0 + timedelta(seconds=1))
            post = reads.client.post
            with mock.patch("factonio.repos.kick_gate_refresh_if_due", return_value=None) as kick:
                ok = post(f"{API}/v2/refresh", json={"workstream": "ws-ci"})
                self.assertEqual((ok.status_code, sorted(ok.json())), (202, ["gate_refresh_kicked", "summaries_kicked"]))
                self.assertIs(ok.json()["gate_refresh_kicked"], False)  # nothing started: a no-op acknowledgement
                self.assertEqual(sorted(t["change_id"] for t in kick.call_args.args[0]), [7, 8])
                kick.return_value = object()
                self.assertIs(post(f"{API}/v2/refresh", json={"workstream": "ws-ci"}).json()["gate_refresh_kicked"], True)
                unknown = post(f"{API}/v2/refresh", json={"workstream": "ws-nope"})
                invalid = post(f"{API}/v2/refresh", json={"workstream": 7})
                with mock.patch("factonio.projections.workstreams.load_views",
                                side_effect=StoreUnavailableError("store unavailable")):
                    down = post(f"{API}/v2/refresh", json={"workstream": "ws-ci"})
            self.assertEqual([(r.status_code, r.json()["detail"]["code"]) for r in (unknown, invalid, down)],
                             [(404, "not_found"), (422, "invalid_request"), (503, "store_unavailable")])
            self.assertEqual(kick.call_count, 2)
            # Neither an acknowledgement nor an error is an observation: both Changes read as before.
            self.assertEqual(self._by_key(reads, T0 + timedelta(seconds=1)), before)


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
