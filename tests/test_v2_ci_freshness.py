"""`units[].ci_freshness` of the `/v2` Workstream reads: clock-applied at each read, list and detail alike, read-only.

`TestTwoChangeWarmReads` is the self-contained warm-read API exercise (two completed remote Changes, no live board or
forge). From a checkout root, with the CI-pinned Hermes checkout at ``$HERMES``::

    t=$(mktemp -d) && env -i HOME="$t" TMPDIR="$t" PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 \\
        PYTHONPATH="src:.:$HERMES" python3 -m unittest -v tests.test_v2_ci_freshness.TestTwoChangeWarmReads

`TestTwoChangeSyntheticReads` is its equivalent for a read-only (Kanban-fenced) worker: no board is initialized and
nothing is persisted; the Cards and normalized gate snapshots are synthetic inputs of the real projection, served by
the real routes. Same command with ``TestTwoChangeSyntheticReads``.
"""

from __future__ import annotations

import os
import threading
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
def seeded(build_at: datetime = T0 - timedelta(minutes=1), changes: tuple[int, ...] = (7,),
           lanes: tuple[str, ...] = ("code", "behavior")) -> Iterator[Path]:
    """An isolated home with ``acme/sample`` registered and Workstream ``ws-ci``: per Change (#7 by default) one Build
    at ``build_at`` and passing Code and Behavior Checks (``lanes``; all on `HEAD`)."""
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
                for lane in lanes:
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


class TestSidebarCIHandoff(unittest.TestCase):
    """#744: from its finished Build through CI and its checks a Unit nobody opened reads as moving, on both mounted reads,
    warm and cold, and says so when CI can no longer be seen."""

    def _words(self, reads: _Reads, now: datetime) -> tuple[str, str]:
        """The Unit's mark and phrase, which are its Workstream's too (this home cannot say whether it is paused, as unknown as an unread CI)."""
        from factonio.projections import memo

        seen = []
        for cold in (False, True):
            if cold:
                memo.clear()
            with mock.patch("factonio.projections.ci_freshness.now_ms", return_value=ms(now)):
                detail = reads.client.get(f"{API}/v2/workstreams/ws-ci").json()
                [row] = reads.client.get(f"{API}/v2/workstreams").json()["workstreams"]
            for body in (detail, row):
                [unit] = body["units"]
                state = unit["sidebar"]["state"]
                header = body["sidebar"]["state"]["phrase"] if state["mark"] != "unknown" else state["phrase"]
                self.assertEqual((body["sidebar"]["header_mark"], header), (state["mark"], state["phrase"]))
                seen.append(state)
        self.assertEqual(seen, seen[:1] * 4)
        return seen[0]["mark"], seen[0]["phrase"]

    def test_ci_moves_from_the_finished_build_to_its_checks_without_a_waiting_flash(self) -> None:
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.projections import memo
        from factonio.trail import LiveCheckTracker

        def shards(done: int) -> list[dict[str, Any]]:
            names = [*(f"shard {n}" for n in range(1, 7)), "CodeQL"]
            return [{"name": n, "status": "pass" if i < done else "running", "optional": False, "duration_s": None} for i, n in enumerate(names)]

        with seeded(lanes=()) as home:
            reads, now = _Reads(), T0
            self.assertEqual(self._words(reads, now), ("unknown", "CI not read yet"))  # no Card is live and nobody asks the forge
            for done in range(7):
                now += timedelta(seconds=20)
                capture(now, shards(done))
                self.assertEqual(self._words(reads, now), ("move", f"CI · {done} of 7"))
                self.assertEqual(self._words(reads, now + timedelta(minutes=10)), ("move", f"CI · {done} of 7"))  # due again, not idle
            capture(now, ok=False)
            self.assertEqual(self._words(reads, now), ("stop", "Lost sight of CI"))
            capture(now, shards(6), head=OTHER)
            self.assertEqual(self._words(reads, now), ("stop", "Lost sight of CI"))
            capture(now, shards(7))
            self.assertEqual(self._words(reads, now), ("stop", "Verify never started"))  # CI ended and nobody claimed the Verify
            live = LiveCheckTracker.start(workstream="ws-ci", repo="acme/sample", repo_slug="acme-sample", target_mode="pr", pr_number=7, branch=None,
                                          base_branch="main", head_sha=HEAD, ci_policy="auto", ci_required=True)
            self.assertEqual(self._words(reads, now), ("move", "Mechanical checks"))
            live.update(handoff=True)
            self.assertEqual(self._words(reads, now), ("move", "Starting Verify"))
            with connect_closing(db_path=home / "kanban.db") as conn:
                [build] = conn.execute("SELECT id FROM tasks").fetchone()
                for lane in ("code", "behavior"):
                    card = kanban_db.create_task(conn, title=f"[verify:{lane}] #7", assignee="factonio", tenant="ws-ci", skills=[f"factonio:verify-{lane}"],
                                                 parents=[build], body="- Repository: `acme/sample`\n- Pull Request: `acme/sample#7`\n")
            live.clear()
            self.assertEqual(self._words(reads, now), ("move", "Starting Verify"))  # its Cards wait for a worker
            with connect_closing(db_path=home / "kanban.db") as conn, conn:
                conn.execute("UPDATE tasks SET status = 'running', started_at = ? WHERE id = ?", (int(now.timestamp()), card))
            memo.clear()  # such an edit leaves no event for a warm read to notice
            self.assertEqual(self._words(reads, now), ("move", "AI checks · 0 of 2"))


    def test_ci_is_being_checked_only_while_the_refresher_asks_the_forge_about_this_change(self) -> None:
        from factonio.repos import gate_refresh

        asked, answer = threading.Event(), threading.Event()

        def forge(*_a: Any, **_k: Any) -> dict[str, Any]:
            asked.set()
            answer.wait(10)
            return {"ok": True, "repo": "acme/sample", "url": URL, "state": "OPEN", "head_sha": HEAD, "head_rollup_state": "PENDING", "check_details": RUNNING}

        now = datetime.now(timezone.utc).replace(microsecond=0)
        with seeded(build_at=now - timedelta(minutes=5), lanes=()), mock.patch("factonio.repos.inspect_pr_gate", forge):
            reads = _Reads()
            self.assertEqual(self._words(reads, now), ("unknown", "CI not read yet"))
            for number, want in ((8, ("unknown", "CI not read yet")), (7, ("move", "Checking CI"))):  # another Change's read says nothing of this one
                target = {"forge": "github", "repo_slug": "acme-sample", "change_id": number, "head_sha": HEAD}
                asked.clear(), answer.clear()
                thread = gate_refresh.kick_gate_refresh_if_due([target])
                try:
                    self.assertTrue(asked.wait(10))
                    self.assertEqual(self._words(reads, now), want)
                finally:
                    answer.set()
                    assert thread is not None
                    thread.join(10)
            self.assertEqual(gate_refresh.gate_reads_under_way(), frozenset())
            self.assertEqual(self._words(reads, datetime.now(timezone.utc) + timedelta(seconds=1)), ("move", "CI · 0 of 1"))


class TestTwoChangeWarmReads(unittest.TestCase):
    """Two completed remote Changes (#7, #8) of one Workstream through warm list and detail reads and the scoped
    refresh: each Change's freshness is its own (sibling isolation), and only valid scoped bodies are accepted."""

    _seeded = staticmethod(seeded)
    _capture = staticmethod(capture)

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
        with self._seeded(changes=(7, 8)):
            self._capture(T0, RUNNING, change_id=7)
            self._capture(T0, PASSING, change_id=8)
            reads = _Reads()
            first = self._by_key(reads, T0 + timedelta(seconds=1))
            self.assertEqual(sorted(first), ["7", "8"])
            sibling = served("fresh", T0, T0 + timedelta(seconds=180))
            self.assertEqual((first["7"], first["8"]), (served("fresh", T0, T0 + timedelta(seconds=25)), sibling))
            for _ in range(2):  # warm reads: #7 expires at its own deadline, #8 is untouched
                now = self._by_key(reads, T0 + timedelta(seconds=25))
                self.assertEqual((now["7"]["state"], now["8"]), ("expired", sibling))
            failed = T0 + timedelta(seconds=30)
            self._capture(failed, ok=False, change_id=7)  # #7's forge read fails: only #7 changes, keeping its last success
            now = self._by_key(reads, failed + timedelta(seconds=1))
            self.assertEqual((now["7"], now["8"]), (served("unavailable", T0, failed + timedelta(seconds=25)),
                                                          sibling))
            recovered = T0 + timedelta(seconds=60)
            self._capture(recovered, PASSING, change_id=7)
            now = self._by_key(reads, recovered + timedelta(seconds=1))
            self.assertEqual((now["7"], now["8"]),
                             (served("fresh", recovered, recovered + timedelta(seconds=180)), sibling))
            self.assertEqual(self._by_key(reads, T0 + timedelta(seconds=180))["8"]["state"], "expired")

    def test_scoped_refresh_answers_202_and_keeps_its_404_422_and_503(self) -> None:
        from factonio.projections.watermark import StoreUnavailableError

        with self._seeded(changes=(7, 8)):
            self._capture(T0, PASSING, change_id=7)
            self._capture(T0, PASSING, change_id=8)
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


class _SyntheticStore:
    """Workstream ``ws-ci`` with two completed remote Changes (#7, #8) of registered ``acme/sample`` from synthetic
    persistence inputs only: Cards and normalized gate snapshots built in memory (`build_gate_snapshot`, never a
    file), projected by the real `project_view` and served as the store read (`load_scope`) of the real `/v2` routes.
    No `kanban.db`, `trail.db` or snapshot file is opened or created. An unchanged store serves the same memoized view
    (a warm read); `capture` replaces a Change's snapshot, as a refresh would."""

    REGISTRY = {"acme-sample": {"repo": "acme/sample", "forge": "github", "local_path": "/nonexistent/sample"}}

    def __init__(self, build_at: datetime = T0 - timedelta(minutes=1)) -> None:
        self.cards = [card for number in (7, 8) for card in self._unit(number, build_at.timestamp())]
        self.snapshots: dict[int, dict[str, Any]] = {}
        self.version = 0
        self.views: list[Any] = []
        self.reproject()

    @staticmethod
    def _unit(number: int, at: float) -> list[dict[str, Any]]:
        pr = {"repo": "acme/sample", "number": number, "head_sha": HEAD}

        def card(cid: str, phase: str, offset: int, **kw: Any) -> dict[str, Any]:
            return {"id": cid, "title": f"[{phase}] Sample #{number}", "phase": phase, "status": "done",
                    "workstream": "ws-ci", "parents": [], "pr": pr, "local_target": None, "verdict": None,
                    "panel_id": None, "panel_vendor": None, "vendor": None, "model": None, "block_kind": None,
                    "unit": None, "created_at": at + offset, "started_at": at + offset,
                    "completed_at": at + offset + 5, **kw}

        build = f"t_b{number}"
        return [card(build, "build", 0), card(f"t_c{number}", "verify-code", 10, parents=[build], verdict="pass"),
                card(f"t_v{number}", "verify-behavior", 11, parents=[build], verdict="pass")]

    def capture(self, at: datetime, checks: Optional[list[dict[str, Any]]] = None, *, ok: bool = True,
                change_id: int = 7) -> None:
        from factonio.trail.gate_snapshots import build_gate_snapshot, public_gate_snapshot

        url = URL.replace("/7", f"/{change_id}")
        gate = {"ok": True, "repo": "acme/sample", "url": url, "state": "OPEN", "head_sha": HEAD,
                "head_rollup_state": "PENDING" if checks is RUNNING else "SUCCESS", "check_details": checks or []} \
            if ok else {"ok": False, "repo": "acme/sample", "error": "HTTP 502 bad gateway"}
        snap = public_gate_snapshot(build_gate_snapshot(
            gate, repo_slug="acme-sample", forge="github", change_id=change_id, url=url, entry_has_required_checks=None,
            source="change_gate", checked_at=at.isoformat(), previous=self.snapshots.get(change_id)))
        assert snap is not None
        self.snapshots[change_id] = snap
        self.reproject()

    def reproject(self) -> None:
        from factonio.metrics.card_repos import change_gate_targets, open_gate_targets
        from factonio.projections import workstreams

        self.version += 1
        meta = {"merged_prs": [], "change_gates": list(self.snapshots.values()), "governing_trail": [],
                "max_retries": 3, "repo": "acme/sample"}
        facts = workstreams.WorkstreamFacts(
            "ws-ci", self.cards, meta, merge_method="squash", registered_repo="acme-sample", version=f"k{self.version}",
            gate_targets=open_gate_targets(meta, change_gate_targets(self.cards, self.REGISTRY)))
        self.views = [workstreams.project_view(facts)]

    def load_scope(self, session_id: Optional[str] = None, only: Optional[str] = None, focus_session: Optional[str] = None,
                   unreadable_trail_absent: bool = False) -> Any:
        from factonio.projections.workstreams import ScopeRead

        del session_id, focus_session, unreadable_trail_absent
        views = [v for v in self.views if only in (None, v[0]["workstream"])]
        return ScopeRead(views, 0, [], [], None, tuple((v[0]["workstream"], f"k{self.version}") for v in views))

    @contextmanager
    def serving(self) -> Iterator["_Reads"]:
        """The real routes over this store in a fresh, store-less home; a GET that reaches the forge or the refresher
        fails the test."""
        boom = mock.Mock(side_effect=AssertionError("a read reached the forge"))
        with isolated_hermes_home(fresh=True) as home, ExitStack() as stack:
            for target in ("factonio.projections.workstreams.load_scope", "factonio.projections.workstreams.load_views"):
                stack.enter_context(mock.patch(target, self.load_scope if target.endswith("scope")
                                               else lambda session_id=None, only=None: self.load_scope(session_id, only).views))
            stack.enter_context(mock.patch("factonio.config.config.list_repos", return_value=self.REGISTRY))
            stack.enter_context(mock.patch("factonio.repos.inspect_pr_gate", boom))
            yield _Reads()
            self.persisted = sorted(str(path.relative_to(home)) for path in self.stores(home) if os.path.lexists(path))
        boom.assert_not_called()

    @staticmethod
    def stores(home: Path) -> set[Path]:
        """The active home's canonical store locations, each inside ``home``: its `kanban.db`, the board Factonio
        resolves (Hermes ``kanban_db_path``), `trail.db` and the gate snapshot directory."""
        from factonio.foundation.store_kanban import resolve_kanban_db_path
        from factonio.trail.gate_snapshots import gate_snapshots_dir
        from factonio.trail.store import trail_db_path

        paths = {home / "kanban.db", resolve_kanban_db_path(), trail_db_path(), gate_snapshots_dir()}
        outside = [str(path) for path in paths if not path.resolve().is_relative_to(home.resolve())]
        assert not outside, f"store locations outside the isolated home: {outside}"
        return paths


class TestTwoChangeSyntheticReads(TestTwoChangeWarmReads):
    """`TestTwoChangeWarmReads`'s two completed Changes, warm list / detail reads and scoped refresh responses over
    `_SyntheticStore`: no board initialization, so a Kanban-fenced (read-only) worker can run it."""

    store: _SyntheticStore

    @contextmanager
    def _seeded(self, build_at: datetime = T0 - timedelta(minutes=1), changes: tuple[int, ...] = (7,)) -> Iterator[None]:
        self.assertEqual(changes, (7, 8))
        self.store = _SyntheticStore(build_at)
        with self.store.serving():
            yield
        self.assertEqual(self.store.persisted, [], "a synthetic read persisted a store")

    def _capture(self, at: datetime, checks: Optional[list[dict[str, Any]]] = None, *, ok: bool = True,
                 change_id: int = 7, **_: Any) -> None:
        self.store.capture(at, checks, ok=ok, change_id=change_id)

    def test_the_synthetic_store_is_projected_not_persisted(self) -> None:
        with self._seeded(changes=(7, 8)):
            self._capture(T0, RUNNING, change_id=7)
            reads = _Reads()
            unit, = (u for u in reads.client.get(f"{API}/v2/workstreams/ws-ci").json()["units"]
                     if u["change"]["change_id"] == 8)
            self.assertEqual(unit["ci_freshness"], served("missing", None, T0 - timedelta(minutes=1)))  # no snapshot of #8
            self.assertEqual([a["endpoint"] for a in unit["actions"] if a["kind"] == "refresh_gate"],
                             ["/changes/acme-sample/8/refresh-gate"])

    def test_a_store_written_during_the_exercise_fails_it(self) -> None:
        """Negative controls: the board, `trail.db` or a gate snapshot written during an otherwise clean exercise
        fails `_seeded` and is reported alone; it is created with plain I/O and Factonio's own writers, never a
        fenced Kanban connection."""
        import sqlite3
        from contextlib import closing

        from factonio.foundation.store_kanban import resolve_kanban_db_path
        from factonio.trail.gate_snapshots import write_gate_snapshot

        from tests._env import init_trail_store

        def board() -> Path:
            with closing(sqlite3.connect(resolve_kanban_db_path())) as conn:
                conn.execute("CREATE TABLE tasks (id TEXT)")
            return resolve_kanban_db_path()

        writers = {"kanban.db": board, "plugin-data/factonio/trail.db": init_trail_store,
                   "plugin-data/factonio/pr-gates": lambda: write_gate_snapshot(self.store.snapshots[7]).parent}
        for name, write in writers.items():
            with self.subTest(store=name):
                with self.assertRaisesRegex(AssertionError, "a synthetic read persisted a store"):
                    with self._seeded(changes=(7, 8)):
                        self._capture(T0, RUNNING, change_id=7)
                        self.assertEqual(_Reads().client.get(f"{API}/v2/workstreams/ws-ci").status_code, 200)
                        self.assertTrue(write().exists())
                self.assertEqual(self.store.persisted, [name])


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
