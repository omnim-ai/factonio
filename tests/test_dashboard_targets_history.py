"""What the Dashboard of a bound Workstream still knows of its deliveries later: a Unit that merged on the fork, a release that
brought it upstream (its own, or one of another Workstream on the same branch), and what happens when that cannot be saved.
Fixtures and groups are those of `test_dashboard_targets`: ``-k DashboardTargetsFlow`` is normal use, ``-k DashboardTargetsGuard``
refusal, loss and recovery."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import subprocess
import unittest
from typing import Any, Iterator, Optional
from unittest import mock

from factonio import repos
from factonio.projections import memo
from tests._env import write_spec
from tests._repo_fixtures import _git, _set_repo_field, _trail_rows
from tests.test_dashboard_targets import _board, _Board, _Case as _Base, _effects, _forge_clock, FORGES
from tests.test_fork_publish import _failed
from tests.test_integration_workflow import _run

PROOF = "delivery_containment"


@contextlib.contextmanager
def _full_disk() -> Iterator[None]:
    with mock.patch("factonio.trail.gate_snapshots.atomic_write_json", side_effect=OSError(28, "No space left on device", "/home/me/x")):
        yield


@contextlib.contextmanager
def _unproven() -> Iterator[None]:
    """The Trail takes no proof of what a release contains."""
    with mock.patch("factonio.trail.log_decision_once", side_effect=sqlite3.OperationalError("disk I/O error")):
        yield


class _Case(_Base):
    def _plan(self, v: _Board, units: int) -> None:
        define = [c for c in v.fx.cards() if "[define]" in c.title][-1]
        v.fx.finish(define.id, planned_units=units, phase="define", workstream=v.ws)

    def _states(self, v: _Board) -> tuple[list[str], str, bool]:
        """The Units, the release and whether the Workstream is finished, once detail, list and Work index agree."""
        detail = v.detail()
        (row,) = [r for r in v.get("/v2/workstreams")["workstreams"] if r["workstream"] == v.ws]
        (shown,) = [r for g in v.get("/v2/work/active")["groups"] for r in g["rows"] if r["workstream"] == v.ws]
        self.assertEqual((row["finished"], shown["status_label"] == "Finished"), (detail["finished"],) * 2, shown)
        return [u["state"] for u in detail["units"]], detail["release"]["state"], detail["finished"]

    def _merged_outside(self, v: _Board, number: int = 7) -> None:
        v._ask(v.home)
        v.merge(v.changes[number - 7])

    def _continue_as(self, v: _Board, branch: str, start: Optional[str] = None) -> None:
        v.place(branch, start or v.fork("integ"))
        self.assertEqual(_run("integration-branch", v.ws, "--set", branch)[0], 0)
        v.follow(branch)

    def _collected(self, v: _Board, branch: str = "integ") -> None:
        v.follow(branch)
        v.head = v.fork(branch)
        v.finish(v.verify(branch, "main"))
        v.look()

    def _second(self, v: _Board, units: int = 1, title: str = "Second") -> str:
        """Another Workstream on the same integration branch, which ``v`` then is; the first one's name."""
        first, v.ws = v.ws, str(v.fx.start(title)["workstream"])
        write_spec(v.ws)
        self._plan(v, units)
        return first

    def _lost(self, v: _Board, *branches: str) -> None:
        """The owner deletes the local branches that are done with, Git prunes their commits, and the Dashboard starts again."""
        checkout = v.fx.checkout
        for branch in branches:
            _git(checkout, "branch", "-D", branch)
        _git(checkout, "reflog", "expire", "--expire=now", "--all")
        _git(checkout, "gc", "-q", "--prune=now")
        memo.clear()

    def _proven(self) -> list[dict[str, Any]]:
        return [m for r in _trail_rows(PROOF) for m in r["evidence"]["contains"]]


    @contextlib.contextmanager
    def _ancestry(self, *, fails: bool = False) -> Iterator[list[list[str]]]:
        """The `rev-list` calls made meanwhile; each times out when ``fails``."""
        calls, run = list[list[str]](), repos._run_git_ro

        def counted(args: list[str], **kw: Any) -> Any:
            if "rev-list" in args:
                calls.append(args)
                if fails:
                    raise subprocess.TimeoutExpired(args, 1)
            return run(args, **kw)

        with mock.patch("factonio.repos._run_git_ro", counted):
            yield calls

    def _asked(self) -> int:
        """How often one read of every Workstream without a memo asks Git what a release contains."""
        from factonio.projections.workstreams import load_views

        memo.clear()
        with self._ancestry() as calls:
            load_views()
        return len(calls)


class TestDashboardTargetsFlowHistory(_Case):
    def test_a_unit_merged_outside_stays_delivered_when_the_branch_is_continued(self) -> None:
        for forge, config in FORGES.items():
            for read, held in (("before", True), ("after", True), ("before", False)):
                with self.subTest(forge=forge, read=read, continued=held), _forge_clock(60), _board(config) as v:
                    self._plan(v, 2)
                    pins, unit = v.ready_to_land()["pins"], v.unit
                    self._merged_outside(v)
                    if read == "before":
                        self.assertEqual(v.refresh(7, pins)[0], 200)
                    v.follow("integ")
                    self._continue_as(v, "integ2", None if held else v.integ)
                    if read == "after":
                        v.drop("integ")  # nobody needs it any more, and the merge was never read
                        self.assertTrue(repos.refresh_change_gate(v.fx.slug, 7, target_repo=config["fork_repo"])[0])
                    self.assertEqual(self._states(v), (["merged"], "waiting", False))
                    self.assertEqual(v.detail()["units"][0]["change"]["change_id"], 7)
                    v.finish(v.verify(unit[0], "integ2", unit="one"))
                    v.look()
                    self.assertEqual(v.offers(enabled=False), [])  # it is on the fork already
                    v.deliver("two", 8, "integ2")
                    v.merged_upstream(7, v.release("integ2"))
                    self.assertEqual(self._states(v), (["merged"] * 2, "merged", held))
                    self.assertEqual("work.txt" in _git(v.fx.bares["origin"], "ls-tree", "--name-only", "main").split(), held)

    def test_a_change_that_grew_settles_its_unit_at_the_commit_that_merged(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _forge_clock(60), _board(config) as v:
                self._plan(v, 1)
                pins, opened = v.ready_to_land()["pins"], v.unit[1]
                self._grow(v)
                self._merged_outside(v)
                self.assertEqual(v.refresh(7, pins)[0], 200)
                v.look()
                self.assertEqual((self._states(v), v.offers(enabled=False)), ((["merged"], "waiting", False), []))
                self.assertNotEqual(v.unit[1], opened)
                self.assertEqual(v.detail()["units"][0]["change"]["head_sha"], v.unit[1])
                v.follow("integ")
                v.merged_upstream(7, v.release())
                self.assertEqual(self._states(v), (["merged"], "merged", True))

    def _grow(self, v: _Board) -> None:
        """The Unit gets one more commit, which passes locally and goes to the branch of its open Change."""
        retry = v.fx.build(v.ws, seed_branch=v.unit[0])["task_id"]
        v.unit = v.commit(v.unit[0], "more")
        v.built(retry, *v.unit, "integ")
        v.verified()
        v.place(*v.unit)

    def test_a_release_of_another_workstream_on_the_branch_delivers_for_both(self) -> None:
        for forge, config in FORGES.items():
            for outside in (True, False):
                with self.subTest(forge=forge, outside=outside), _forge_clock(60), _board(config) as v:
                    self._plan(v, 1)
                    self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                    v.follow("integ")
                    first = self._second(v)
                    v.deliver("two", 8)
                    pins, (v.ws, second) = v.release(), (first, v.ws)
                    self.assertEqual(self._states(v), (["merged"], "waiting", False))  # an open one delivers nothing
                    v.ws = second
                    if outside:
                        v.merged_upstream(7, pins)
                    else:
                        self.assertEqual(v.refresh(7, pins)[0], 200)
                        v.done("Land #7")
                    for v.ws in (second, first):
                        self.assertEqual((self._states(v), v.offers(enabled=False)), ((["merged"], "merged", True), []))
                    self._collected(v)  # one more passing round of the commit that is upstream already
                    self.assertEqual((self._states(v), v.offers(enabled=False)), ((["merged"], "merged", True), []))
                    v.add_work()
                    v.follow("integ")
                    v.combined()
                    self.assertEqual(v.offer("Publish upstream")["terms"]["head_sha"], v.head)  # this one is not
                    self.assertFalse(self._states(v)[2])

    def test_an_earlier_round_of_the_branch_does_not_wait_once_a_later_release_carried_it(self) -> None:
        with _forge_clock(60), _board() as v:
            self._plan(v, 1)
            self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
            self._collected(v)
            v.offer("Publish upstream")
            first = self._second(v)
            v.deliver("two", 8)
            v.merged_upstream(7, v.release())
            v.ws = first
            v.look()
            self.assertEqual((self._states(v), v.offers(enabled=False)), ((["merged"], "merged", True), []))

    def test_an_open_release_of_another_workstream_is_joined_and_settles_both_once_landed(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _forge_clock(60), _board(config) as v:
                self._plan(v, 1)
                self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                v.follow("integ")
                first = self._second(v)
                v.deliver("two", 8)
                pins, (v.ws, second) = v.release(), (first, v.ws)
                made = len(v.creates)
                self._collected(v)
                self.assertEqual(self._refresh_as(v, first, pins), 404)  # not its own Change
                status, res = v.confirm(v.offer("Publish upstream"))
                self.assertEqual((status, res["change_id"], len(v.creates)), (200, 7, made), res)
                self.assertEqual(self._refresh_as(v, first, v.fx.status(first)), 200)
                v.ws = second
                self.assertEqual(v.refresh(7, pins)[0], 200)
                v.done("Land #7")
                for v.ws in (first, second):
                    self.assertEqual((self._states(v), v.offers(enabled=False)), ((["merged"], "merged", True), []))

    def _refresh_as(self, v: _Board, ws: str, bound: dict[str, Any]) -> int:
        scope = {"target": "upstream", "target_repo": v.upstream, "base_branch": "main",
                 "binding_revision": v.fx.status(ws)["binding_revision"] if "target" in bound else bound["binding_revision"]}
        return v.post(f"/changes/{v.fx.slug}/7/refresh-gate", {"workstream": ws, **scope})[0]

    def test_what_was_delivered_stays_delivered_after_git_prunes_it(self) -> None:
        for forge, config in FORGES.items():
            for how in ("landed", "read", "fork read last"):
                with self.subTest(forge=forge, how=how), _forge_clock(60), _board(config) as v:
                    self._plan(v, 2)
                    land = v.ready_to_land()
                    if how == "fork read last":
                        self._merged_outside(v)
                    else:
                        self.assertEqual(v.confirm(land)[0], 200)
                    v.follow("integ")
                    v.deliver("two", 8)
                    pins = v.release()
                    if how == "landed":
                        self.assertEqual(v.refresh(7, pins)[0], 200)
                        v.done("Land #7")
                        v.follow("integ")
                    else:
                        v.merged_upstream(7, pins)
                    if how == "fork read last":
                        self.assertFalse(self._states(v)[2])
                        self.assertEqual(v.refresh(7, land["pins"])[0], 200)
                    self.assertTrue(self._states(v)[2])
                    kept = _trail_rows(PROOF)
                    self._lost(v, "integ")
                    self.assertEqual(self._states(v), (["merged"] * 2, "merged", True))
                    v.on["gate"] = v.on["view"] = _failed
                    self.assertEqual(v.refresh(7, pins)[0], 502)
                    v.on.clear()
                    for _ in range(2):  # nor does another look, which finds nothing new
                        self.assertEqual(v.refresh(7, pins)[0], 200)
                    self.assertEqual((_trail_rows(PROOF), self._states(v)[2]), (kept, True))

    def test_the_reads_of_a_shared_branch_do_not_grow_with_its_workstreams(self) -> None:
        from factonio import trail
        from factonio.projections.workstreams import load_views

        def cold() -> tuple[int, int, int]:
            """``(Trail statements about deliveries, Git calls, Workstreams)`` of one read without a memo."""
            ran, calls, connect, run = list[str](), [], sqlite3.connect, repos._run_git

            def traced(database: Any, *args: Any, **kw: Any) -> sqlite3.Connection:
                conn = connect(database, *args, **kw)
                if trail.trail_db_path().name in str(database):
                    conn.set_trace_callback(ran.append)
                return conn

            def counted(args: list[str], **kw: Any) -> Any:
                calls.append(args)
                return run(args, **kw)

            memo.clear()
            with mock.patch("sqlite3.connect", traced), mock.patch("factonio.repos._run_git", counted):
                views = load_views()
            return sum("land_change" in s and "evidence_json" in s for s in ran), len(calls), len(views)

        with _forge_clock(60), _board() as v:
            self._plan(v, 1)
            self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
            v.follow("integ")
            before = cold()
            first = self._second(v)
            v.deliver("two", 8)
            v.merged_upstream(7, v.release())
            for i in range(3):
                v.fx.start(f"More {i}")
            for i in range(200):
                trail.log_decision("land_change", workstream=f"other-{i}", repo_slug="acme-other", result="merged", evidence={"change_id": i})
            self.assertEqual((before[1:], cold()), ((0, 1), (before[0], 0, 5)))
            v.ws = first
            self.assertTrue(self._states(v)[2])


    def test_a_combined_round_of_an_earlier_branch_is_no_unit_and_holds_nothing(self) -> None:
        for forge, config in FORGES.items():
            for verdict in ("pass", "reject"):
                with self.subTest(forge=forge, verdict=verdict), _forge_clock(60), _board(config) as v:
                    self._plan(v, 2)
                    self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                    v.follow("integ")
                    v.head = v.fork("integ")
                    v.finish(v.verify("integ", "main"), verdict=verdict)
                    v.look()
                    self.assertEqual((self._states(v)[1], self._rejected(v)), ("verified" if verdict == "pass" else "verifying", verdict == "reject"))
                    self._continue_as(v, "integ2")
                    self.assertEqual((self._states(v), self._rejected(v), v.detail()["status"]), ((["merged"], "waiting", False), False, "waiting"))
                    v.deliver("two", 8, "integ2")
                    v.merged_upstream(7, v.release("integ2"))
                    self.assertEqual((self._states(v), self._rejected(v)), ((["merged"] * 2, "merged", True), False))
                    self.assertEqual(v.offers(enabled=False), [])

    def _rejected(self, v: _Board) -> bool:
        return any(i["kind"] == "review_rejection" for i in v.get("/v2/inbox")["items"] if i["workstream"] == v.ws)

    def test_a_combined_round_at_a_commit_of_its_own_is_delivered_by_the_release_that_contains_it(self) -> None:
        for forge, config in FORGES.items():
            for whose in ("sibling", "own"):
                with self.subTest(forge=forge, whose=whose), _forge_clock(60), _board(config) as v:
                    self._plan(v, 1 if whose == "sibling" else 2)
                    self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                    v.follow("integ")
                    pins = v.release() if whose == "own" else None
                    self._own_commit(v)
                    self._collected(v)
                    first = self._second(v) if whose == "sibling" else v.ws
                    v.deliver("two", 8)
                    v.merged_upstream(7, pins or v.release())
                    v.ws = first
                    units = ["merged"] * (1 if whose == "sibling" else 2)
                    v.look()
                    self.assertEqual((self._states(v), v.offers(enabled=False)), ((units, "merged", True), []))
                    self._lost(v, "integ")
                    self.assertEqual((self._states(v), v.offers(enabled=False), self._asked()), ((units, "merged", True), [], 0))
                    self._own_commit(v, "again")
                    self._collected(v)
                    self.assertEqual(v.offer("Publish upstream")["terms"]["head_sha"], v.head)  # no release contains this one
                    self.assertEqual(self._states(v)[1:], ("verified", False))

    def _own_commit(self, v: _Board, text: str = "own") -> None:
        """The owner commits to the integration branch itself."""
        _git(v.fx.seed, "fetch", "-q", "fork")
        v.fx.advance("fork", "integ", text, start="fork/integ")

    def test_what_a_release_contains_is_asked_once_for_all_workstreams_of_its_branch(self) -> None:
        for forge, config in FORGES.items():
            for owed in ("later units", "unproven"):
                with self.subTest(forge=forge, owed=owed), _forge_clock(60), _board(config) as v:
                    self._plan(v, 1)
                    self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                    v.follow("integ")
                    names, asked = [v.ws], []
                    if owed == "later units":
                        v.merged_upstream(7, v.release())
                        self.assertEqual(self._asked(), 0)
                    for number in range(8, 12):
                        self._second(v, title=f"More {number}")
                        names.append(v.ws)
                        v.deliver(f"unit{number}", number)
                        asked.append(self._asked())
                    if owed == "later units":
                        self.assertEqual(asked, [1] * 4)
                    else:
                        pins = v.release()
                        with self._ancestry(fails=True):
                            v.merged_upstream(7, pins)
                        self.assertEqual((self._proven(), self._asked()), ([], 1))
                    for v.ws in names:
                        finished = owed == "unproven" or v.ws == names[0]
                        self.assertEqual(self._states(v), (["merged"], "merged" if finished else "waiting", finished))
                    if owed == "unproven":
                        self.assertEqual((v.refresh(7, pins)[0], self._asked()), (200, 0))  # the next look keeps the proof


class TestDashboardTargetsGuardHistory(_Case):
    def test_a_late_read_from_before_a_merge_never_undoes_it(self) -> None:
        for forge, config in FORGES.items():
            for target in ("integration", "upstream"):
                with self.subTest(forge=forge, target=target), _forge_clock(60), _board(config) as v:
                    self._plan(v, 1)
                    land = v.ready_to_land()  # an open read before any merge offers it
                    pins = land["pins"]
                    if target == "upstream":
                        self.assertEqual(v.confirm(land)[0], 200)
                        pins = v.release()
                    with self._late_open_read(v, target):
                        v._ask(v.home if target == "integration" else v.upstream)
                        v.merge(v.changes[0])
                        self.assertEqual(v.refresh(7, pins)[0], 200)
                        merged = self._states(v)
                    v.look()
                    self.assertEqual(merged, (["merged"], "waiting", False) if target == "integration" else (["merged"], "merged", True))
                    self.assertEqual((self._states(v), v.offers(enabled=False)), (merged, []))
                    if target == "integration":
                        v.follow("integ")
                        v.merged_upstream(7, v.release())
                        self.assertEqual(self._states(v), (["merged"], "merged", True))

    @contextlib.contextmanager
    def _late_open_read(self, v: _Board, target: str) -> Iterator[None]:
        """The gate of Change 7 on ``target`` is read before the body and saved after it."""
        import threading

        from factonio.trail import gate_snapshots

        write, read, resume = gate_snapshots.write_gate_snapshot, threading.Event(), threading.Event()

        def late(snapshot: Any) -> Any:
            if threading.current_thread() is old:
                read.set()
                resume.wait(60)
            return write(snapshot)

        old = threading.Thread(target=lambda: v.gate(target=target))
        with mock.patch("factonio.trail.gate_snapshots.write_gate_snapshot", late):
            old.start()
            self.assertTrue(read.wait(30))
            try:
                yield
            finally:
                resume.set()
                old.join(60)

    def test_only_a_merge_of_the_same_change_outlives_another_answer(self) -> None:
        from factonio.trail import capture_gate_snapshot, read_gate_snapshot

        def read(state: Any, *, repo: str = "acme/app", **facts: Any) -> Any:
            gate = {"ok": state is not None, "repo": repo, "state": state, "head_sha": "a" * 40, "base_branch": "main", **facts}
            shown = capture_gate_snapshot(gate, repo_slug="acme-app", forge="github", change_id=7, strict=True)
            self.assertEqual(shown, read_gate_snapshot("acme-app", 7))
            return shown

        with _board():
            self.assertEqual([read(s)["state"] for s in ("OPEN", "CLOSED", "OPEN")], ["open", "closed", "open"])
            read("MERGED", merge_commit_sha="b" * 40)
            for state in ("OPEN", "CLOSED", "OTHER", None, "MERGED"):
                with self.subTest(state=state):
                    shown = read(state)
                    self.assertEqual((shown["state"], shown["merge"]["merge_commit_sha"], shown["ok"]), ("merged", "b" * 40, state is not None))
            self.assertEqual(read("OPEN", repo="acme/other")["state"], "open")  # the slug names another project now

    def test_a_refresh_waits_for_another_delivery_no_longer_than_it_may(self) -> None:
        import threading
        import time

        from factonio.repos.gate_refresh import refresh_change_gate, UnsavedRefresh
        from factonio.trail.reserved_rows import deliveries_held

        with _board() as v:
            pins = v.ready_to_land()["pins"]
            self._merged_outside(v)
            held, release = threading.Event(), threading.Event()

            def hold() -> None:
                with deliveries_held():
                    held.set()
                    release.wait(30)

            holder = threading.Thread(target=hold)
            holder.start()
            self.assertTrue(held.wait(10))
            started = time.monotonic()
            result = refresh_change_gate(v.fx.slug, 7, target_repo="me/app", timeout_s=1)
            took = time.monotonic() - started
            with mock.patch("factonio.repos.gate_refresh.REFRESH_TIMEOUT_S", 1):
                status, res = v.refresh(7, pins)
            release.set()
            holder.join(30)
            self.assertEqual((type(result), result.ok, status, res["detail"]["ok"]), (UnsavedRefresh, False, 503, False))
            self.assertLess(took, 5)
            self.assertEqual((v.refresh(7, pins)[0], self._states(v)[0]), (200, ["merged"]))

    def test_a_rejected_combined_round_of_the_branch_bound_now_needs_the_owner(self) -> None:
        with _forge_clock(60), _board() as v:
            self._plan(v, 2)
            self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
            v.follow("integ")
            self._continue_as(v, "integ2")
            v.deliver("two", 8, "integ2")
            v.finish(v.verify("integ2", "main"), verdict="reject")
            v.look()
            self.assertEqual(self._states(v), (["merged"] * 2, "verifying", False))
            self.assertIn("review_rejection", [i["kind"] for i in v.get("/v2/inbox")["items"] if i["workstream"] == v.ws and i["needs_you"]])

    def test_a_unit_from_an_earlier_integration_branch_is_still_a_unit(self) -> None:
        from factonio.projections.delivery import Delivery
        from factonio.verification.delivery_target import DeliveryBinding

        def was(branch: str, *stages: Any) -> bool:
            rounds = [{"decision": "spawn_verify", "workstream": "w", "evidence": {"branch": branch, "stage": s}} for s in stages]
            return Delivery(DeliveryBinding("bound", branch="now"), rounds=rounds, branches=frozenset({"before", "now"})
                            ).was_combined({"kind": "local", "key": f"local:{branch}"})

        for branch, stages, said in (("before", (), True), ("before", ("combined",), True), ("before", ("direct",), True), ("before", ("combined", "unit"), False),
                                     ("other", (), False), ("other", ("unit",), False), ("other", ("combined",), True), ("now", ("combined",), False)):
            with self.subTest(branch=branch, stages=stages):
                self.assertIs(was(branch, *stages), said)

    def test_a_missing_commit_of_one_workstream_changes_no_answer_for_another(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _forge_clock(60), _board(config) as v:
                self._plan(v, 1)
                self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                v.follow("integ")
                first = self._second(v)
                v.deliver("two", 8)
                second = v.ws
                self._second(v, title="Third")
                v.deliver("three", 9)
                pins = v.release()
                with self._ancestry(fails=True):
                    v.merged_upstream(7, pins)
                from factonio import trail
                row = [r for r in _trail_rows("land_change") if r["workstream"] == second][-1]
                trail.log_decision("land_change", workstream=second, repo_slug=v.fx.slug, result="merged",
                                   evidence={**row["evidence"], "change_id": 40, "head_sha": "e" * 40, "landed_sha": "f" * 40})
                for v.ws, finished in ((first, True), (second, False)):
                    memo.clear()
                    self.assertEqual(self._states(v)[2], finished)

    def test_only_the_published_change_at_the_verified_commit_settles_a_unit(self) -> None:
        for forge, config in FORGES.items():
            for wrong in ("head", "base", "source", "project"):
                with self.subTest(forge=forge, wrong=wrong), _forge_clock(60), _board(config) as v:
                    self._plan(v, 1)
                    pins = v.ready_to_land()["pins"]
                    v._ask(v.home)
                    if wrong == "head":
                        _git(v.fx.seed, "fetch", "-q", "fork")
                        v.fx.advance("fork", v.unit[0], "theirs", start=f"fork/{v.unit[0]}")
                    elif wrong == "base":
                        v.place("side", v.integ)
                        v.changes[0]["base"] = "side"
                    v.merge(v.changes[0])
                    if wrong in ("head", "base"):
                        self.assertEqual(v.refresh(7, pins)[0], 200)
                    else:
                        said = {"head_branch": "elsewhere"} if wrong == "source" else {"head_repository": "you/app"}
                        gate = {**repos.inspect_fork_change(v.fx.slug, 7, config["fork_repo"]), **said}
                        with mock.patch("factonio.repos.inspect_fork_change", return_value=gate):
                            self.assertEqual(v.refresh(7, pins)[0], 200)
                    v.look()
                    self.assertEqual(self._states(v), (["done"], "waiting", False))

    def test_a_proof_counts_only_for_exactly_its_change_and_project(self) -> None:
        from factonio.verification.delivery_history import merge_of, proof_evidence, proven_in

        sha = {name: name * 40 for name in "abcd"}
        fork = {"host": "github.com", "target": "integration", "target_repo": "me/app", "source_repo": "me/app", "source_branch": "u", "base_branch": "integ",
                "change_id": 7, "head_sha": sha["a"], "landed_sha": sha["b"]}
        up = {**fork, "target": "upstream", "target_repo": "acme/app", "source_branch": "integ", "base_branch": "main", "head_sha": sha["c"], "landed_sha": sha["d"]}

        def merge(facts: dict[str, Any], **other: Any) -> Any:
            found = merge_of({**facts, **other}, {**facts, **other})
            assert found is not None
            return found

        def kept(evidence: Any) -> Any:
            return proven_in([{"decision": PROOF, "evidence": json.loads(json.dumps(evidence))}])

        proof = proof_evidence(merge(up), [merge(fork)])
        self.assertTrue(merge(up).brought(merge(fork), kept(proof)))
        for other in ({"change_id": 8}, {"target_repo": "you/app"}, {"host": "ghe.example"}, {"landed_sha": sha["d"], "head_sha": sha["d"]}):
            with self.subTest(other=other):
                self.assertFalse(merge(up).brought(merge(fork, **other), kept(proof)))
        for other in ({"change_id": 8}, {"target_repo": "you/app"}, {"head_sha": sha["d"]}):
            with self.subTest(release=other):
                self.assertFalse(merge(up, **other).brought(merge(fork), kept(proof)))
        for bad in ({}, {"release": proof["release"]}, {**proof, "release": None}, {**proof, "contains": proof["contains"][0]},
                    {**proof, "contains": [{**proof["contains"][0], "sha": "b"}, None]}, {**proof, "release": {**proof["release"], "change_id": True}}):
            with self.subTest(bad=bad):
                self.assertEqual(kept(bad), frozenset())
        early = {**fork, "landed_sha": None}  # the forge names the commit it landed as only later
        self.assertTrue(merge(up).brought(merge(fork), kept(proof_evidence(merge(up), [merge(early)]))))

    def test_what_was_never_proven_stays_owed_after_git_prunes_it(self) -> None:
        for forge, config in FORGES.items():
            for lost in ("rewound", "unproven"):
                with self.subTest(forge=forge, lost=lost), _forge_clock(60), _board(config) as v:
                    self._plan(v, 2)
                    self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                    v.follow("integ")
                    if lost == "rewound":
                        v.place("integ", v.integ)
                        v.follow("integ")
                    v.deliver("two", 8)
                    pins = v.release()
                    with mock.patch("factonio.repos.delivery_proof.contained_commits", return_value=frozenset()) if lost == "unproven" \
                            else contextlib.nullcontext():
                        v.merged_upstream(7, pins)
                    self.assertEqual((self._states(v)[2], self._proven()), (lost == "unproven", []))  # Git still shows it
                    self._lost(v, "integ")
                    self.assertEqual(self._states(v), (["merged"] * 2, "merged", False))
                    self.assertEqual((v.refresh(7, pins)[0], self._states(v)[2]), (200, False))

    def test_a_missing_merge_of_another_workstream_does_not_keep_what_is_there_from_being_proven(self) -> None:
        with _forge_clock(60), _board() as v:
            self._plan(v, 2)
            self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
            v.follow("integ")
            v.deliver("two", 8)
            pins = v.release()
            lost = {**_trail_rows("land_change")[0]["evidence"], "workstream": "gone", "change_id": 40, "head_sha": "e" * 40, "landed_sha": "f" * 40}
            from factonio import trail
            trail.log_decision("land_change", workstream="gone", repo_slug=v.fx.slug, result="merged", evidence=lost)
            v.merged_upstream(7, pins)
            self.assertEqual({m["change_id"] for m in self._proven()}, {7})  # the release is at the merge of Change 8 itself
            self._lost(v, "integ")
            self.assertTrue(self._states(v)[2])

    def test_a_snapshot_that_cannot_be_saved_is_a_store_failure_on_either_target(self) -> None:
        for forge, config in FORGES.items():
            with self.subTest(forge=forge), _board(config) as v:
                land = v.ready_to_land()
                self._unsaved_then_saved(v, land["pins"], v.unit[1])
                release = v.landed(land)
                self.assertEqual(v.confirm(release)[0], 200)
                self.assertEqual(v.refresh(7, release["pins"])[0], 200)
                self._unsaved_then_saved(v, release["pins"], v.head)

    def _unsaved_then_saved(self, v: _Board, pins: dict[str, Any], head: str) -> None:
        before = _effects(v)
        with _full_disk():
            status, res = v.refresh(7, pins, expected_head_sha=head)
            unscoped = v.post(f"/changes/{v.fx.slug}/7/refresh-gate", {})[0]
        detail = res["detail"]
        self.assertEqual((status, detail["ok"], detail["head_sha_matches"], unscoped), (503, False, None, 502), res)
        self.assertEqual((detail["snapshot"]["ok"], detail["snapshot"]["ready_to_merge"], detail["snapshot"]["ci"]["checks"]), (False, False, []))
        self.assertNotIn("/home/me", json.dumps(res))
        self._safe(v, res)
        v.on["gate"] = v.on["view"] = _failed
        for disk in (contextlib.nullcontext(), _full_disk()):  # the forge is what failed, whatever the disk does
            with disk:
                status, res = v.refresh(7, pins, expected_head_sha=head)
            self.assertEqual((status, res["detail"]["ok"]), (502, False), res)
            self._safe(v, res)
        v.on.clear()
        status, res = v.refresh(7, pins, expected_head_sha=head)
        self.assertEqual((status, res["ok"], res["head_sha_matches"], res["snapshot"]["head_sha"], _effects(v)), (200, True, True, head, before), res)

    def test_every_caller_of_one_refresh_learns_that_it_was_not_saved(self) -> None:
        import threading

        from factonio.repos.gate_refresh import refresh_change_gate, UnsavedRefresh

        with _board() as v:
            v.ready_to_land()
            read, joined, results = repos.inspect_fork_change, threading.Event(), []

            def slow(*args: Any) -> Any:
                joined.wait(10)
                return read(*args)

            with mock.patch("factonio.repos.inspect_fork_change", slow), _full_disk():
                threads = [threading.Thread(target=lambda: results.append(refresh_change_gate(v.fx.slug, 7, target_repo="me/app"))) for _ in range(3)]
                for thread in threads:
                    thread.start()
                threading.Timer(0.3, joined.set).start()
                for thread in threads:
                    thread.join(30)
            self.assertEqual([type(r) for r in results], [UnsavedRefresh] * 3)

    def test_a_merge_is_kept_only_together_with_its_proof(self) -> None:
        for forge, config in FORGES.items():
            for how in ("landed", "read"):
                with self.subTest(forge=forge, how=how), _forge_clock(60), _board(config) as v:
                    self._plan(v, 2)
                    self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                    v.follow("integ")
                    v.deliver("two", 8)
                    pins = v.release()
                    if how == "landed":
                        self.assertEqual(v.refresh(7, pins)[0], 200)
                        land = v.offer("Land #7")
                        with _unproven():
                            status, res = v.confirm(land)
                        self.assertEqual((status, res["detail"]["ok"], res["detail"]["merged"]), (503, False, True), res)
                    else:
                        v._ask(v.upstream)
                        v.merge(v.changes[0])
                        with _unproven():
                            status, res = v.refresh(7, pins)
                            self.assertIn("The Change is merged", res["detail"]["error"])
                            self.assertFalse(v.gate()["ok"])  # nor does the agent's own look call it a success
                        self.assertEqual((status, res["detail"]["ok"]), (503, False), res)
                    self._safe(v, res)
                    merges = len(v.merges)
                    self.assertEqual((self._states(v)[1:], self._proven()), (("published", False), []))
                    self.assertEqual((v.confirm(land) if how == "landed" else v.refresh(7, pins))[0], 200)
                    self.assertEqual(len(v.merges), merges)
                    self.assertEqual([m["change_id"] for m in self._proven()], [7])
                    self._lost(v, "integ")
                    self.assertEqual(self._states(v), (["merged"] * 2, "merged", True))

    def test_a_unit_and_its_release_read_at_the_same_time_are_proven(self) -> None:
        import threading

        from factonio.repos.gate_refresh import refresh_change_gate
        from factonio.trail import gate_snapshots

        write, both = gate_snapshots.write_gate_snapshot, threading.Barrier(2)

        def together(snapshot: Any) -> Any:
            with contextlib.suppress(threading.BrokenBarrierError):
                both.wait(2)  # neither waits here for the other once only one at a time can be
            return write(snapshot)

        with _forge_clock(60), _board() as v:
            self._plan(v, 2)
            v.ready_to_land()
            self._merged_outside(v)
            v.follow("integ")
            v.deliver("two", 8)
            v.release()
            v._ask(v.upstream)
            v.merge(v.changes[0])
            done: list[bool] = []
            reads = [threading.Thread(target=lambda fork=fork: done.append(refresh_change_gate(v.fx.slug, 7, target_repo=fork)[0]))
                     for fork in ("me/app", None)]
            with mock.patch("factonio.trail.gate_snapshots.write_gate_snapshot", together):
                for read in reads:
                    read.start()
                for read in reads:
                    read.join(60)
            self.assertEqual((done, [m["change_id"] for m in self._proven()]), ([True] * 2, [7]))
            self._lost(v, "integ")
            self.assertTrue(self._states(v)[2])

    def test_another_branch_or_repository_delivers_for_nobody_here(self) -> None:
        with _forge_clock(60), _board() as v:
            self._plan(v, 1)
            self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
            v.follow("integ")
            first = self._second(v)
            self._continue_as(v, "integ2", v.integ)
            v.deliver("two", 8, "integ2")
            v.merged_upstream(7, v.release("integ2"))
            self.assertTrue(self._states(v)[2])
            v.ws = first
            self.assertEqual(self._states(v), (["merged"], "waiting", False))

    def test_a_release_held_by_the_rigor_asked_now_is_not_ready_to_land(self) -> None:
        for forge, config in FORGES.items():
            for policy in ("ask", "auto"):
                with self.subTest(forge=forge, policy=policy), _board(config) as v:
                    self.assertEqual(v.confirm(v.ready_to_land())[0], 200)
                    pins = v.release()
                    self.assertEqual(v.refresh(7, pins)[0], 200)
                    v.look()
                    _set_repo_field(v.fx.slug, merge_policy=policy)
                    for rigor, ready in (("standard", True), ("high", False), ("standard", True)):
                        _set_repo_field(v.fx.slug, default_rigor=rigor)
                        review = v.detail()["release"]["review"]
                        self.assertEqual((review["merge_gate"]["ready_to_land"], bool(v.offers())), (ready, ready and policy == "ask"))


if __name__ == "__main__":
    unittest.main()
