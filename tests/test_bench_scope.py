"""`tools/bench_scope.py` and its workload: the seeded evidence families, the reads and work counts one child records, and
a parent run that keeps every attempt, failed ones included, over an untouched seed. No timing is asserted."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

from tests._env import PLUGIN_ROOT, isolated_hermes_home

for _path in (PLUGIN_ROOT / "src", PLUGIN_ROOT / "tools"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import bench_scope as bench  # noqa: E402
import bench_scope_seed as workload  # noqa: E402
import bench_scope_writes as contention  # noqa: E402
from factonio.projections import memo, specialists  # noqa: E402

SIZE = 16


def _attempt(side: str, sample: int, outcome: str = "ok", wall: float = 1.0, **over: Any) -> dict[str, Any]:
    return {"case": "inbox", "state": "cold", "request": "inbox", "side": side, "sample": sample, "warmup": sample < 0,
            "outcome": outcome, "wall_s": wall, "cpu_s": wall, "margin_s": 30 - wall, **over}


class TestChild(unittest.TestCase):
    """One seeded home, read in this process as a benchmark child reads its copy."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.enterClassContext(isolated_hermes_home(fresh=True))
        home = Path(os.environ["HOME"])
        cls.enterClassContext(mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(home / "cache")}))
        cls.home, cls.facts = home, workload.seed_home(SIZE, 322)

    def setUp(self) -> None:
        memo.clear()
        specialists._RECORDS.clear()

    def _child(self, *argv: str) -> dict[str, Any]:
        out = io.StringIO()
        with mock.patch.object(tempfile, "gettempdir", return_value=str(self.home / "tmp")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(bench.main([argv[0], "--code", str(PLUGIN_ROOT), *argv[1:]]), 0)
        result: dict[str, Any] = json.loads(out.getvalue())
        return result

    def test_the_workload_grows_every_history_family_with_the_workstreams(self) -> None:
        self.assertEqual((self.facts["workstreams"], self.facts["focus"]), (SIZE, 4))
        self.assertEqual(self.facts["trail_rows"], SIZE * workload.TRAIL_ROWS)
        self.assertGreaterEqual(self.facts["cards"], SIZE * workload.CARDS)
        for slug in ("acme-alpha", "acme-beta"):
            for decision in ("spawn_verify", "publish_change", "land_change", "countersign_specialist"):
                self.assertGreater(self.facts["families"][f"{slug}:{decision}"], 0, (slug, decision))

    def test_the_control_reads_every_scenario_completely(self) -> None:
        found = self._child("_control", "--expected", json.dumps(self.facts))
        self.assertEqual({k for k, ok in found["valid"].items() if not ok}, set())
        self.assertEqual(set(found["review_states"]), {"blocked", "pass", "countersigned"})
        self.assertEqual(set(found["review_actions"]), {"countersign_specialists", "revoke_countersign"})
        self.assertGreater(found["history_rounds"], 0)

    def test_work_counts_one_history_pass_per_repository_and_family(self) -> None:
        cold, warm = self._child("_run", "--case", "work", "--phase", "fresh")["attempts"]
        self.assertEqual((cold["state"], warm["state"], cold["digest"]), ("cold", "warm", warm["digest"]))
        for attempt in (cold, warm):
            reads = {k: n for k, n in attempt["work"].items() if "_reads:" in k}
            self.assertEqual(reads, {f"{family}_reads:{repo}": 1 for family in ("rounds", "landings")
                                     for repo in ("acme/alpha", "acme/beta")})  # never the policy-free control
            self.assertEqual((attempt["work"]["round_index_builds"], attempt["work"]["card_read_calls"]), (2, 1))
        self.assertEqual((cold["work"]["projection_size"], warm["work"].get("projection_size")), (SIZE, None))

    def test_each_request_case_serves_the_same_complete_bodies(self) -> None:
        digests: dict[str, set[str]] = {"inbox": set(), "workstreams": set()}
        for case in ("inbox", "workstreams", "pair"):
            for phase, states in (("fresh", ["cold", "warm"]), ("restart", ["restart"])):
                attempts = self._child("_run", "--case", case, "--phase", phase)["attempts"]
                self.assertEqual([(a["state"], a["request"]) for a in attempts],
                                 [(s, name) for s in states for name in bench.CASES[case]])
                for attempt in attempts:
                    self.assertEqual((attempt["outcome"], attempt["items"]), ("ok", attempt["unique"]))
                    digests[attempt["request"]].add(attempt["digest"])
        self.assertEqual([len(d) for d in digests.values()], [1, 1])
        self.assertEqual(self._child("_run", "--case", "scope", "--phase", "restart")["attempts"][0]["items"], SIZE)

    def test_a_store_outside_the_disposable_home_is_refused(self) -> None:
        with self.assertRaisesRegex(bench.SetupError, "outside its disposable directory"):
            bench.locations(PLUGIN_ROOT, self.home / "elsewhere")

    def test_a_failed_request_is_recorded_as_a_failed_attempt(self) -> None:
        with mock.patch.dict(bench.PATHS, {"inbox": "/v2/inbox?scope=session"}):
            [found] = bench.run_case("inbox", "restart")["attempts"]
        self.assertEqual((found["outcome"], found["status"]), ("error", 422))
        self.assertEqual(bench.timed("x", mock.Mock(side_effect=OSError))["error"], "OSError")


class TestSeedOwnership(unittest.TestCase):
    """`seed_home` writes only into a home it claimed fresh; anything already there is refused and left as it was."""

    @contextlib.contextmanager
    def _home(self) -> Iterator[Path]:
        with isolated_hermes_home(fresh=True):
            yield Path(os.environ["HOME"])

    def _refused(self, home: Path, why: str) -> None:
        def tree() -> dict[str, Any]:
            return {str(p.relative_to(home)): p.read_bytes() if p.is_file() else p.is_symlink() for p in home.rglob("*")}

        before = tree()
        with self.assertRaisesRegex(RuntimeError, why):
            workload.seed_home(1, 322)
        self.assertEqual(tree(), before)

    def test_each_preexisting_store_is_refused_alone_and_nothing_is_written(self) -> None:
        import verify_fixture_store as store

        with self._home():
            labels = list(store.destinations())
        self.assertEqual(set(labels), {"board", "Decision Trail", "Repository registry", "Merge Gate snapshots"})
        for label in labels:
            with self.subTest(label), self._home() as home:
                path = Path(store.destinations()[label])
                path.parent.mkdir(parents=True, exist_ok=True)
                if label == "Merge Gate snapshots":
                    path.mkdir()
                    path = path / "old.json"
                path.write_text(json.dumps({"acme-alpha": {"repo": "acme/alpha", "specialist_reviewers": workload.POLICY}}))
                self._refused(home, f"the {label} already exists")

    def test_any_other_file_in_the_home_is_refused(self) -> None:
        for name in (".hermes/config.yaml", ".hermes/kanban.db-wal", ".hermes/plugin-data/factonio/repos.json.lock",
                     "cache/factonio/views.db"):
            with self.subTest(name), self._home() as home:
                (home / name).parent.mkdir(parents=True, exist_ok=True)
                (home / name).write_text("synthetic")
                self._refused(home, "already holds a file")
        with self._home() as home, tempfile.TemporaryDirectory() as other:
            (home / "cache").symlink_to(other)
            self._refused(home, "already holds a file")

    def test_a_store_outside_the_home_is_refused(self) -> None:
        for name, stores in (("HERMES_KANBAN_DB", ("kanban.db",)),
                             ("HERMES_HOME", ("plugin-data/factonio/trail.db", "plugin-data/factonio/repos.json"))):
            with self.subTest(name), self._home() as home, tempfile.TemporaryDirectory() as other:
                for store in stores:
                    (Path(other) / store).parent.mkdir(parents=True, exist_ok=True)
                    (Path(other) / store).write_text("live")
                target = str(Path(other) / "kanban.db") if name == "HERMES_KANBAN_DB" else other
                with mock.patch.dict(os.environ, {name: target}):
                    self._refused(home, "inside the disposable home")
                self.assertEqual({(Path(other) / store).read_text() for store in stores}, {"live"})
                self.assertEqual(sum(p.is_file() for p in Path(other).rglob("*")), len(stores))

    def test_a_shared_home_is_refused(self) -> None:
        with self._home() as home:
            home.chmod(0o755)
            self._refused(home, "private directory")

    def test_only_one_of_two_seeders_proceeds_and_a_seeded_home_stays_as_it_is(self) -> None:
        with self._home() as home:
            real = os.open

            def raced(path: Any, *args: Any, **kwargs: Any) -> int:
                if Path(path).name == workload.CLAIM and not (home / workload.CLAIM).exists():
                    (home / workload.CLAIM).write_text("the other seeder")
                return real(path, *args, **kwargs)

            with mock.patch.object(workload.os, "open", side_effect=raced), \
                    self.assertRaisesRegex(RuntimeError, "another process is seeding"):
                workload.seed_home(1, 322)
            self.assertEqual([p.name for p in home.rglob("*") if p.is_file()], [workload.CLAIM])
        with self._home() as home:
            self.assertEqual(workload.seed_home(1, 322)["workstreams"], 1)
            self._refused(home, "already exists")

    def test_the_parent_never_adopts_an_existing_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = bench.new_home(Path(tmp) / "seed")
            self.assertEqual(home.stat().st_mode & 0o777, 0o700)
            with self.assertRaises(FileExistsError):
                bench.new_home(home)


class TestPages(unittest.TestCase):
    def _pages(self, *bodies: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
        http = mock.Mock()
        http.get.side_effect = [mock.Mock(json=mock.Mock(return_value=body)) for body in bodies]
        return bench.pages(http, "scope=global"), [call.args[0].partition("?")[2] for call in http.get.call_args_list]

    def test_every_page_is_followed_by_its_cursor(self) -> None:
        rows, queries = self._pages({"workstreams": [1], "has_more": True, "next_cursor": "a+b"},
                                    {"workstreams": [2], "has_more": False, "next_cursor": None})
        self.assertEqual((rows, queries), ([1, 2], ["scope=global", "scope=global&before=a%2Bb"]))

    def test_a_missing_or_repeated_cursor_fails_while_more_pages_are_claimed(self) -> None:
        def page(rows: list[int], **cursor: Any) -> dict[str, Any]:
            return {"workstreams": rows, "has_more": True, **cursor}

        for bodies in ([page([1])], [page([1], next_cursor=None)], [page([1], next_cursor=" ")],
                       [page([1], next_cursor="a"), page([1], next_cursor="a")],
                       [page([1], next_cursor="a"), page([2], next_cursor="b"), page([1], next_cursor="a")],
                       [page([], next_cursor="a")]):
            with self.subTest(bodies), self.assertRaisesRegex(bench.SetupError, "next_cursor"):
                self._pages(*bodies)


class TestParent(unittest.TestCase):
    def test_a_child_is_confined_and_keeps_only_the_worker_marker(self) -> None:
        inherited = os.pathsep.join([str(PLUGIN_ROOT / "src"), "/opt/hermes"])
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_1", "HERMES_PROFILE": "x", "PYTHONPATH": inherited,
                                          "FACTONIO_BASE_REF": "main"}):
            env = bench.child_env(Path("/c"), Path("/h"))
        self.assertEqual((env["HERMES_KANBAN_TASK"], env["HERMES_KANBAN_DB"], env["HERMES_DISABLE_LAZY_INSTALLS"]),
                         ("t_1", "/h/.hermes/kanban.db", "1"))
        self.assertFalse({"HERMES_PROFILE", "FACTONIO_BASE_REF"} & set(env))
        self.assertEqual(env["PYTHONPATH"], os.pathsep.join(["/c/src", "/c", "/opt/hermes"]))

    def test_a_dead_or_hung_child_owes_every_attempt_as_a_failure(self) -> None:
        dead = subprocess.CompletedProcess([], 1, "", "boom")
        for effect, outcome in ((subprocess.TimeoutExpired("x", 1), "timeout"), (None, "error")):
            with mock.patch.object(bench.subprocess, "run", side_effect=effect, return_value=dead):
                result = bench.spawn(Path("/c"), Path("/h"), "_run")
            found = bench.failed_attempts("pair", "fresh", result)
            self.assertEqual([(a["state"], a["request"], a["outcome"]) for a in found],
                             [(s, r, outcome) for s in ("cold", "warm") for r in ("inbox", "workstreams")])
            with self.assertRaises(bench.SetupError):
                bench.required(result, "seeding")

    def test_a_body_unlike_its_control_is_wrong_and_never_counts_as_a_success(self) -> None:
        controls = {"head": {"bodies": {"inbox": {"digest": "a"}}}}
        self.assertEqual([bench.judged(_attempt("head", 0, digest=d), controls)["outcome"] for d in "ab"], ["ok", "wrong"])

    def test_the_summary_keeps_misses_and_failures_and_matches_only_successful_samples(self) -> None:
        [row] = bench.summarize([
            _attempt("base", -1, wall=99), _attempt("base", 0, wall=40), _attempt("base", 1, wall=10),
            _attempt("base", 2, "error"), _attempt("head", 0, wall=10), _attempt("head", 1, "wrong"),
            _attempt("head", 2, wall=2)])
        self.assertEqual((row["base"]["attempts"], row["base"]["ok"], row["base"]["deadline_misses"]), (3, 2, 1))
        self.assertEqual((row["base"]["worst_margin_s"], row["base"]["wall_s"]["median"]), (-10, 25))
        self.assertEqual(row["head"]["outcomes"], {"ok": 2, "wrong": 1})
        self.assertEqual((row["matched"]["samples"], row["matched"]["saved_s"]), ([0], [30]))
        [failed] = bench.summarize([_attempt("base", 0, "timeout"), _attempt("head", 0)])
        self.assertEqual((failed["matched"], "wall_s" in failed["base"]), (None, False))

    def test_a_dead_child_is_unmeasured_not_a_deadline_miss(self) -> None:
        dead = [{**a, "sample": 0, "warmup": False, "side": "head", "state": "cold"}
                for a in bench.failed_attempts("inbox", "restart", {"failure": "error"})]
        [row] = bench.summarize([*dead, _attempt("head", 1, wall=31)])
        self.assertEqual({k: row["head"][k] for k in ("attempts", "deadline_misses", "unmeasured", "outcomes")},
                         {"attempts": 2, "deadline_misses": 1, "unmeasured": 1, "outcomes": {"error": 1, "ok": 1}})

    def test_parity_needs_a_base(self) -> None:
        side = {"bodies": {n: {"digest": n} for n in bench.PATHS}, "digests": {"pages": "p"}}
        other = {**side, "digests": {"pages": "q"}}
        self.assertIsNone(bench.parity({"head": side}))
        self.assertEqual(bench.parity({"base": side, "head": other}), {"inbox": True, "workstreams": True, "pages": False})

    def test_an_unknown_revision_reports_the_setup_error_privately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()):
            out = Path(tmp) / "r.json"
            out.write_text("old")
            out.chmod(0o644)
            self.assertEqual(bench.main(["steady", "--head", "no-such-ref", "--sizes", "4", "--out", str(out)]), 1)
            self.assertIn("not a commit", json.loads(out.read_text())["setup_error"])
            self.assertEqual(out.stat().st_mode & 0o777, 0o600)
            for bad in (["--sizes", "0", "--head", "HEAD"], ["--sizes", "4"]):
                with self.assertRaises(SystemExit):
                    bench.main(["steady", *bad, "--out", str(out)])
            with self.assertRaises(SystemExit):
                bench.main(["writes", "--head", "HEAD", "--sizes", f"8,{contention.MIN_SIZE - 1}", "--out", str(out)])

    def test_a_full_disk_is_a_setup_error_that_keeps_the_attempts_already_made(self) -> None:
        made = [_attempt("head", -1, digest="a")]
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(bench, "export_revision"), \
                mock.patch.object(bench.shutil, "copytree", side_effect=lambda _image, home: home.mkdir()), \
                mock.patch.object(bench, "CASES", {"inbox": ("inbox",)}), \
                mock.patch.object(bench, "spawn", return_value={"bodies": {"inbox": {"digest": "a"}}}), \
                mock.patch.object(bench, "sample", side_effect=[made, OSError(28, "No space left on device")]):
            out = Path(tmp) / "r.json"
            self.assertEqual(bench.main(["steady", "--head", "HEAD", "--sizes", "4", "--out", str(out)]), 1)
            report = json.loads(out.read_text())
        self.assertIn("No space left", report["setup_error"])
        self.assertEqual([a["outcome"] for a in report["sizes"][0]["attempts"]], ["ok"])

    def test_attempts_of_a_finished_phase_survive_a_restart_that_cannot_start(self) -> None:
        fresh = {"attempts": [{"case": "inbox", "state": s, "request": "inbox", "outcome": "ok", "digest": "a"}
                              for s in ("cold", "warm")]}
        control = {"bodies": {"inbox": {"digest": "a"}}}
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(bench, "export_revision"), mock.patch.object(bench, "CASES", {"inbox": ("inbox",)}), \
                mock.patch.object(bench, "spawn", side_effect=[{}, control, fresh, OSError(11, "cannot fork")]):
            out = Path(tmp) / "r.json"
            self.assertEqual(bench.main(["steady", "--head", "HEAD", "--sizes", "4", "--out", str(out)]), 1)
            report = json.loads(out.read_text())
        self.assertIn("cannot fork", report["setup_error"])
        self.assertEqual([(a["state"], a["outcome"]) for a in report["sizes"][0]["attempts"]],
                         [("cold", "ok"), ("warm", "ok")])

    def test_a_paired_run_alternates_the_revisions_over_one_untouched_seed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bench, "CASES", {"pair": bench.CASES["pair"]}), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            out = Path(tmp) / "r.json"
            self.assertEqual(bench.main(["steady", "--base", "HEAD", "--head", "HEAD", "--sizes", "4", "--samples", "1",
                                         "--out", str(out)]), 0)
            report = json.loads(out.read_text())
        [size] = report["sizes"]
        self.assertEqual((size["image_untouched"], set(size["parity"].values())), (True, {True}))
        self.assertEqual({a["outcome"] for a in size["attempts"]}, {"ok"}, size["attempts"])
        firsts = {a["sample"]: a["side"] for a in size["attempts"] if a["position"] == 0}
        self.assertEqual((len(size["attempts"]), firsts), (24, {-1: "head", 0: "base"}))
        self.assertEqual([(r["state"], r["request"], r["matched"]["samples"]) for r in size["summary"]],
                         [(s, r, [0]) for s in ("cold", "warm", "restart") for r in ("inbox", "workstreams")])


class TestWrites(unittest.TestCase):
    """Real bursts of the writer beside this process's reads of one seeded home, and how attempts are judged."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.enterClassContext(isolated_hermes_home(fresh=True))
        home = Path(os.environ["HOME"])
        (home / "tmp").mkdir()
        cls.enterClassContext(mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(home / "cache"), "TMPDIR": str(home / "tmp")}))
        cls.home = home
        workload.seed_home(SIZE, 322)

    def setUp(self) -> None:
        memo.clear()
        specialists._RECORDS.clear()

    def _beside(self, mode: str, writes: str, first: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """``(attempts, commits)`` of both phases beside a writer thread whose sequence starts at step ``first``."""
        for signal in (self.home / "tmp").glob("writes-*"):
            signal.unlink()
        done: list[dict[str, Any]] = []
        real = contention.apply_step

        def step(n: int, *args: Any) -> str:
            return real(first + n, *args)

        with mock.patch.object(contention, "apply_step", side_effect=step):
            writer = threading.Thread(target=lambda: done.append(contention.write(mode, writes, SIZE)), daemon=True)
            writer.start()
            contention._wait("ready")
            attempts = [a for phase in ("fresh", "restart") for a in bench.run_case("workstreams", phase, writes)["attempts"]]
            writer.join(30)
        return attempts, done[0]["commits"]

    def test_each_burst_lands_inside_its_read_and_every_body_is_a_committed_prefix(self) -> None:
        def body() -> str:
            memo.clear()
            return str(bench.request(bench.client(), "workstreams")["digest"])

        for first, mode in ((0, "idle"), (3, "active")):
            with self.subTest(mode=mode):
                before = body()
                attempts, commits = self._beside(mode, "one", first)
                self.assertEqual([(c["burst"], c["store"], c["error"]) for c in commits], [
                    (state, "trail" if (first + n) % 2 else "board", None) for n, state in enumerate(contention.BURSTS)])
                self.assertEqual([a["state"] for a in attempts], [s for phase in contention.STATES.values() for s, _ in phase])
                self.assertEqual([a["outcome"] for a in attempts], ["ok"] * 6)
                self.assertEqual({a["scope_attempts"] for a in attempts}, {1})
                self.assertEqual([bool(a["sidecars"]) for a in attempts[:5]], [mode == "active"] * 5)
                digests = [a["digest"] for a in attempts]
                self.assertEqual((digests[0], digests[1], digests[3], digests[5]), (before, digests[2], digests[4], body()))
                self.assertEqual(len(set(digests)), 4)
                self.assertTrue(all(a["acquired"] <= c["start"] for a, c in zip(attempts[::2], commits, strict=True)))

    def test_a_revision_bump_and_a_failed_commit_are_logged_and_change_no_body(self) -> None:
        attempts, commits = self._beside("idle", "bump", 0)
        self.assertEqual({(c["step"], c["store"], c["error"]) for c in commits}, {(None, "trail user_version", None)})
        self.assertEqual(len({a["digest"] for a in attempts}), 1)
        with mock.patch.object(contention, "_board_step", side_effect=OSError), \
                mock.patch.object(contention, "_trail_step", side_effect=OSError):
            _, commits = self._beside("idle", "one", 0)
        self.assertEqual(contention.writer_summary(commits),
                         {"attempted": 3, "committed": 0, "errors": ["OSError"] * 3, "slowest_s": None})

    def test_an_attempt_is_judged_by_the_prefixes_current_while_it_ran(self) -> None:
        prefixes = [{"inbox": d} for d in "abc"]
        commits = [{"step": n, "start": at, "end": at + 0.1, "error": None} for n, at in enumerate((2.0, 3.0))]

        def judge(state: str = "cold", digest: str = "a", started: float = 1.0, outcome: str = "ok", writes: str = "one",
                  projections: Any = ((1.5, 3.5, 4),)) -> tuple[Any, ...]:
            found = contention.judged({"request": "inbox", "state": state, "digest": digest, "started": started, "wall_s": 3.0,
                                       "outcome": outcome, "projections": projections, "acquired": started}, commits, prefixes,
                                      writes)
            return found["outcome"], found["prefixes"], found["overlap"]

        self.assertEqual(judge(), ("ok", [0], 2))
        self.assertEqual(judge(digest="c"), ("ok", [2], 2))
        self.assertEqual(judge(digest="z"), ("wrong", [], 2))
        self.assertEqual(judge("cold_after", "b", 5.0), ("wrong", [], 0))  # stale once the writer has stopped
        self.assertEqual(judge("cold_after", "c", 5.0), ("ok", [2], 0))
        self.assertEqual(judge(projections=((1.0, 1.5, 4),)), ("invalid_setup", [0], 0))
        self.assertEqual(judge(writes="repeated"), ("invalid_setup", [0], 2))
        self.assertEqual(judge("warm", writes="repeated", projections=()), ("ok", [0], 2))
        self.assertEqual(judge(outcome="error"), ("error", [], 2))
        commits[0]["error"] = "OSError"  # from here on no prefix names what is committed
        self.assertEqual(judge("cold_after", "z", 5.0), ("invalid_setup", [], 0))
        dead = {"request": "inbox", "state": "cold", "outcome": "timeout"}
        self.assertEqual(contention.judged(dead, commits, prefixes, "one"), dead)

    def test_a_missing_signal_ends_the_wait(self) -> None:
        with mock.patch.object(contention, "WAIT_S", 0.0), self.assertRaises(TimeoutError):
            contention._wait("never")

    def test_a_run_judges_every_attempt_against_controls_of_the_whole_sequence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(contention, "PLANS", (("idle", "one", ("pair",)),)), \
                mock.patch.object(contention, "STEPS", 3), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            out = Path(tmp) / "r.json"
            self.assertEqual(bench.main(["writes", "--head", "HEAD", "--base", "HEAD", "--sizes", "8", "--samples", "1", "--out",
                                         str(out)]), 0)
            [size] = json.loads(out.read_text())["sizes"]
        self.assertEqual((size["image_untouched"], size["prefix_parity"]), (True, {"first": True, "last": True}))
        self.assertEqual(size["commits_visible"]["workstreams"], 4)
        self.assertEqual((len(size["attempts"]), len(size["writers"])), (48, 4))
        self.assertLessEqual({a["outcome"] for a in size["attempts"]}, {"ok", "invalid_setup"}, size["attempts"])
        self.assertEqual({(w["attempted"], w["committed"]) for w in size["writers"]}, {(3, 3)})

    def test_a_writer_that_dies_is_a_setup_error_that_keeps_the_attempts(self) -> None:
        out: dict[str, Any] = {"attempts": [], "writers": []}
        labels = {"side": "head", "case": "inbox", "mode": "idle", "writes": "one", "size": 4}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(bench, "spawn", return_value={"failure": "error"}), \
                mock.patch.object(bench, "argv", return_value=[sys.executable, "-c", "raise SystemExit('boom')"]):
            image = bench.new_home(Path(tmp) / "image")
            with self.assertRaisesRegex(bench.SetupError, "boom"):
                bench.write_trial(image, PLUGIN_ROOT, Path(tmp), [], out, labels)
        self.assertEqual([a["state"] for a in out["attempts"]], [s for phase in contention.STATES.values() for s, _ in phase])


if __name__ == "__main__":
    unittest.main()
