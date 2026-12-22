"""Real `hermes factonio` CLI subprocesses on the owner-only surfaces (`harness approve`, `cache prune`,
`specialists set|remove`, `pause`, `resume`).

The worker-context refusal controls always run, Kanban workers included (the worker-ancestor ones need Linux
`/proc`). The owner-context flows (register ->
approve -> setup -> check -> cache status / prune) run only outside a Kanban worker, since `in_worker_context()`
refuses them by design; ``FACTONIO_REQUIRE_OWNER_CLI_TESTS=1`` (set in CI) turns that skip into a failure.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Iterator

from tests._env import BEHAVIOR_PLUGIN_CONFIG, PLUGIN_ROOT, isolated_hermes_home
from tests._harness_fixtures import _commit_all, _git, _make_repo

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.config.config import in_worker_context  # noqa: E402
from factonio.harness import bootstrap_verify_harness  # noqa: E402

CLI = (sys.executable, "-m", "hermes_cli.main", "factonio")
CLI_TIMEOUT = 300
# The setup step: fills the `node_modules` dep_cache tree from deps.lock and writes into the shared tool cache.
INSTALL = """import os
os.makedirs("node_modules/pkg", exist_ok=True)
open("node_modules/pkg/index.js", "w").write(open("deps.lock").read())
os.makedirs(os.environ["FIXTURE_CACHE_DIR"], exist_ok=True)
open(os.path.join(os.environ["FIXTURE_CACHE_DIR"], "blob"), "w").write("x" * 100)
"""
# Holds a shared flock on argv[1] until stdin closes (a live run using a cache root).
HOLD_LOCK = """import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_SH)
print("locked", flush=True)
sys.stdin.read()
"""
# Runs argv (JSON) with env (JSON) and exits with its code: an ancestor whose own environment marks a worker.
RELAY = "import json, subprocess, sys; sys.exit(subprocess.run(json.loads(sys.argv[1]), env=json.loads(sys.argv[2])).returncode)"
OWNER_ONLY_SKIP = ("owner-context CLI e2e runs outside Kanban worker context (enforced in CI via "
                   "FACTONIO_REQUIRE_OWNER_CLI_TESTS=1)")
# A hook command: appends argv[2] (`start`: then holds until argv[1]/<ident>.release exists, bounded, and appends
# `end`) with its granted browser label and pid to argv[1]/log.jsonl. `ident` names the branch tip it runs from.
HOLD = """import json, os, pathlib, sys, time
marks = pathlib.Path(sys.argv[1])
who = pathlib.Path("ident").read_text(encoding="utf-8").strip()
def log(event):
    line = json.dumps({"who": who, "event": event, "t": time.time(), "pid": os.getpid(),
                       "label": os.environ.get("FACTONIO_RESOURCE_BROWSER")})
    fd = os.open(marks / "log.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    os.write(fd, (line + chr(10)).encode())
    os.close(fd)
log(sys.argv[2])
deadline = time.time() + 240
while sys.argv[2] == "start" and not (marks / (who + ".release")).exists():
    if time.time() > deadline:
        sys.exit(3)
    time.sleep(0.05)
if sys.argv[2] == "start":
    log("end")
"""
SLOT_SETTINGS = (BEHAVIOR_PLUGIN_CONFIG + "  entries:\n    factonio:\n      settings:\n        resources:\n"
                 "          browser: {slots}\nsecurity:\n  allow_lazy_installs: false\n")
# The owner's `PUT /v2/resources` through the real Dashboard router, one request per JSON body in argv[1].
OWNER_PUT = """import json, sys
from fastapi import FastAPI
from fastapi.testclient import TestClient
from dashboard import plugin_api
app = FastAPI()
app.include_router(plugin_api.router)
with TestClient(app) as client:
    print(json.dumps([[r.status_code, r.json()] for r in
                      (client.put("/v2/resources", json=body) for body in json.loads(sys.argv[1]))]))
"""


def _tree(top: Path) -> dict[str, tuple[int, int, int]]:
    """Every path below ``top`` (never followed) with its mode, size and mtime: any write changes it."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(top):
        for name in [*dirnames, *filenames]:
            st = os.lstat(os.path.join(dirpath, name))
            out[os.path.relpath(os.path.join(dirpath, name), top)] = (st.st_mode, st.st_size, st.st_mtime_ns)
    return out


class _Hermes:
    """A disposable HERMES_HOME with the plugin enabled, plus a registered throwaway git fixture repo whose
    committed v3 harness has one no-op hook, a `dep_cache` setup step and a ``FIXTURE_CACHE_DIR`` tool cache."""

    def __init__(self, home: Path, fixtures: Path) -> None:
        self.home = home
        (home / "plugins").mkdir()
        (home / "plugins" / "factonio").symlink_to(PLUGIN_ROOT)
        (home / "config.yaml").write_text(BEHAVIOR_PLUGIN_CONFIG + "security:\n  allow_lazy_installs: false\n",
                                         encoding="utf-8")
        self.data = home / "plugin-data" / "factonio"
        self.repo = repo = _make_repo(fixtures)
        assert bootstrap_verify_harness(str(repo), hooks=[
            {"name": "arch", "kind": "architecture", "command": "true"}])["written"]
        path = repo / ".factonio" / "harness.json"
        argv = [sys.executable, "install.py"]
        manifest = {**json.loads(path.read_text(encoding="utf-8")), "setup_steps": [{"cwd": ".", "argv": argv}],
                    "regenerable_dirs": ["node_modules"],
                    "dep_cache": {"trees": [{"installer": argv, "dir": "node_modules", "lockfiles": ["deps.lock"]}]},
                    "cache_env": {"FIXTURE_CACHE_DIR": "{cache_dir}/fixture"}}
        path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (repo / "install.py").write_text(INSTALL, encoding="utf-8")
        (repo / "deps.lock").write_text("v1", encoding="utf-8")
        (repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
        _commit_all(repo, "harness")
        code, res = self.run("add", "--local", "--path", str(repo))
        assert code == 0 and res["ok"], res
        self.slug = res["repo"]["slug"]

    def env(self, **extra: str) -> dict[str, str]:
        """The test environment without any ``HERMES_*`` variable (no worker marker), pointed at this home."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")}
        return {**env, "HERMES_HOME": str(self.home), "HERMES_KANBAN_DB": str(self.home / "kanban.db"),
                "HERMES_DISABLE_LAZY_INSTALLS": "1", "PYTHONDONTWRITEBYTECODE": "1", **extra}

    def run(self, *argv: str, **extra: str) -> tuple[int, Any]:
        """``hermes factonio <argv> --json`` in a real subprocess: ``(exit code, parsed stdout)``."""
        proc = subprocess.run([*CLI, *argv, "--json"], env=self.env(**extra), capture_output=True, text=True,
                              timeout=CLI_TIMEOUT, check=False)
        try:
            return proc.returncode, json.loads(proc.stdout)
        except json.JSONDecodeError:
            raise AssertionError(f"{argv}: exit {proc.returncode}, non-JSON stdout {proc.stdout[-2000:]!r}, "
                                 f"stderr {proc.stderr[-2000:]!r}") from None

    def via_worker_ancestor(self, *argv: str) -> tuple[int, Any]:
        """``hermes factonio <argv> --json`` with no ``HERMES_KANBAN_TASK`` / ``HERMES_PROFILE`` and this disposable
        ``HERMES_HOME``, spawned by a parent process whose own environment carries ``HERMES_KANBAN_TASK``."""
        child = self.env()
        self.assert_no_worker_marker(child)
        proc = subprocess.run([sys.executable, "-c", RELAY, json.dumps([*CLI, *argv, "--json"]), json.dumps(child)],
                              env={**child, "HERMES_KANBAN_TASK": "t_probe"}, capture_output=True, text=True,
                              timeout=CLI_TIMEOUT, check=False)
        return proc.returncode, json.loads(proc.stdout)

    @staticmethod
    def assert_no_worker_marker(env: dict[str, str]) -> None:
        assert not {"HERMES_KANBAN_TASK", "HERMES_PROFILE"} & set(env), env

    def approvals(self) -> dict[str, Any]:
        path = self.data / "harness_approvals.json"
        return json.loads(path.read_text(encoding="utf-8"))["approvals"] if path.exists() else {}


def _remove_home(home: Path) -> None:
    """Remove ``home`` (read-only snapshot directories included), retrying while a detached Hermes helper process
    that outlives its CLI call still writes below it."""
    for _ in range(40):
        for dirpath, _dirs, _files in os.walk(home):
            with contextlib.suppress(OSError):  # a helper may remove it meanwhile
                os.chmod(dirpath, stat.S_IRWXU, follow_symlinks=False)
        try:
            shutil.rmtree(home)
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.25)
    shutil.rmtree(home)


@contextlib.contextmanager
def _hermes() -> Iterator[_Hermes]:
    """The subprocesses' HERMES_HOME lives outside `isolated_hermes_home` (which holds the fixture repo) so its
    cleanup can wait for detached Hermes helpers; both are removed unconditionally."""
    with isolated_hermes_home() as fixtures:
        home = Path(tempfile.mkdtemp(prefix="factonio-owner-cli-"))
        try:
            yield _Hermes(home, fixtures)
        finally:
            _remove_home(home)


@contextlib.contextmanager
def _lock_holder(path: Path) -> Iterator[None]:
    """A live child subprocess holding a shared flock on ``path`` until the block exits."""
    with subprocess.Popen([sys.executable, "-c", HOLD_LOCK, str(path)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, text=True) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        try:
            assert proc.stdout.readline().strip() == "locked"
            yield
        finally:
            proc.stdin.close()
            proc.wait(timeout=30)


class TestWorkerContextRefusal(unittest.TestCase):
    """Always runs: the owner-only CLI commands fail closed in a worker context and change nothing."""

    def _assert_refused(self, h: _Hermes, run: Any, name: str) -> None:
        before = (_tree(h.data), _tree(h.repo), h.approvals())
        for argv in (("harness", "approve", h.slug), ("cache", "prune", "--deps", "--orphans", "--work",
                                                       "--tool-caches"), ("pause", "acme-ws"), ("resume", "acme-ws")):
            code, res = run(*argv)
            self.assertEqual((code, res["ok"]), (1, False), (name, argv, res))
            self.assertIn("owner-only", res["error"], (name, argv))
        self.assertEqual((_tree(h.data), _tree(h.repo), h.approvals()), before, name)

    def test_a_worker_marker_refuses_approve_and_prune_with_zero_mutations(self) -> None:
        with _hermes() as h:
            orphan = h.data / "caches" / "0123456789abcdef"
            orphan.mkdir(parents=True)
            (orphan / "blob").write_text("keep", encoding="utf-8")
            self._assert_refused(h, lambda *argv: h.run(*argv, HERMES_KANBAN_TASK="t_probe"), "env marker")
            self.assertEqual(h.approvals(), {})
            self.assertTrue((orphan / "blob").is_file())

    @unittest.skipUnless(os.path.isdir("/proc"), "ancestor-environ check requires Linux /proc")
    def test_a_worker_ancestor_refuses_approve_and_prune_with_zero_mutations(self) -> None:
        with _hermes() as h:
            self._assert_refused(h, h.via_worker_ancestor, "ancestor marker")
            self.assertEqual(h.approvals(), {})

    @unittest.skipUnless(os.path.isdir("/proc"), "ancestor-environ check requires Linux /proc")
    def test_a_cleared_env_with_a_disposable_home_still_reads_as_worker_context_under_a_worker_ancestor(self) -> None:
        probe = "from factonio.config.config import in_worker_context; print(in_worker_context())"
        with _hermes() as h:
            child = {**h.env(), "PYTHONPATH": os.pathsep.join(filter(None, [
                str(PLUGIN_ROOT / "src"), os.environ.get("PYTHONPATH")]))}
            h.assert_no_worker_marker(child)
            proc = subprocess.run([sys.executable, "-c", RELAY, json.dumps([sys.executable, "-c", probe]),
                                   json.dumps(child)], env={**child, "HERMES_KANBAN_TASK": "t_probe"},
                                  capture_output=True, text=True, timeout=CLI_TIMEOUT, check=True)
            self.assertEqual(proc.stdout.strip(), "True")

    def test_a_worker_marker_refuses_a_specialist_countersign_and_its_revoke_with_zero_mutations(self) -> None:
        with _hermes() as h:
            before = (_tree(h.data), _tree(h.repo))
            sign = ("countersign", h.slug, "feat/x", "--expected-head-sha", "a" * 40, "--specialist", "sdk",
                    "--policy-revision", "b" * 64, "--why", "accept", "--confirm")
            for argv in (sign, ("countersign", h.slug, "feat/x", "--revoke", "d_0123456789ab", "--why", "no",
                                "--confirm")):
                code, res = h.run(*argv, HERMES_KANBAN_TASK="t_probe")
                self.assertEqual((code, res["ok"]), (1, False), (argv, res))
                self.assertIn("owner-only", res["error"], argv)
            self.assertEqual((_tree(h.data), _tree(h.repo)), before)
            self.assertFalse((h.data / "trail.db").exists())

    def test_a_worker_marker_or_ancestor_refuses_specialist_policy_writes_with_zero_mutations(self) -> None:
        with _hermes() as h:
            before = (_tree(h.data), _tree(h.repo))
            writes = (("specialists", "set", h.slug, "sdk", "--name", "SDK", "--role", "required", "--brief", "B",
                       "--confirm"), ("specialists", "remove", h.slug, "sdk", "--confirm"))
            runners: list[tuple[str, Any]] = [("env marker", lambda *argv: h.run(*argv, HERMES_KANBAN_TASK="t_probe"))]
            if os.path.isdir("/proc"):  # without /proc there is no ancestry to probe (see the skips above)
                runners.append(("ancestor marker", h.via_worker_ancestor))
            for name, run in runners:
                for argv in writes:
                    code, res = run(*argv)
                    self.assertEqual((code, res["ok"]), (1, False), (name, argv, res))
                    self.assertIn("owner-only", res["error"], (name, argv))
            self.assertEqual((_tree(h.data), _tree(h.repo)), before)
            self.assertFalse((h.data / "trail.db").exists())

    def test_a_worker_marker_or_ancestor_refuses_done_with_zero_mutations(self) -> None:
        with _hermes() as h:
            before = _tree(h.data)
            runners: list[tuple[str, Any]] = [("env marker", lambda *argv: h.run(*argv, HERMES_KANBAN_TASK="t_probe"))]
            if os.path.isdir("/proc"):
                runners.append(("ancestor marker", h.via_worker_ancestor))
            for name, run in runners:
                code, res = run("done", "acme-svc-ws", "--why", "scope complete")
                self.assertEqual((code, res["ok"]), (1, False), (name, res))
                self.assertIn("owner-only", res["error"], name)
            self.assertEqual(_tree(h.data), before)
            self.assertFalse((h.data / "trail.db").exists())

    def test_ci_never_skips_the_owner_context_flows(self) -> None:
        ci = (PLUGIN_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn('FACTONIO_REQUIRE_OWNER_CLI_TESTS: "1"', ci)


class TestOwnerContextCli(unittest.TestCase):
    """Outside a Kanban worker only: the real owner flows end to end in a disposable HERMES_HOME."""

    def setUp(self) -> None:
        if in_worker_context():
            if os.environ.get("FACTONIO_REQUIRE_OWNER_CLI_TESTS") == "1":
                self.fail("FACTONIO_REQUIRE_OWNER_CLI_TESTS=1 requires running outside Kanban worker context")
            self.skipTest(OWNER_ONLY_SKIP)

    def _checkout_state(self, repo: Path) -> tuple[str, str]:
        def git(*argv: str) -> str:
            return subprocess.run(["git", *argv], cwd=repo, capture_output=True, text=True, check=True).stdout
        return git("rev-parse", "HEAD"), git("status", "--porcelain=v1", "-z", "--untracked-files=all")

    def test_done_marks_a_between_units_workstream_done_once(self) -> None:
        from factonio import trail
        from factonio.trail.store import bootstrap_store
        from hermes_cli.kanban_db_connect import connect_closing

        with _hermes() as h:
            with connect_closing(db_path=h.home / "kanban.db") as conn:
                conn.execute("INSERT INTO tasks (id, title, body, assignee, status, tenant, skills, created_at) VALUES "
                             "('t_a', '[build] A', '', 'factonio', 'done', 'acme-svc-ws', '[\"factonio:build\"]', 100)")
                conn.execute("INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, metadata) "
                             "VALUES ('t_a', 'factonio', 'completed', 100, 101, 'completed', ?)",
                             (json.dumps({"pr_number": 5, "repo": "acme/svc"}),))
                conn.commit()
            db = h.data / "trail.db"
            bootstrap_store(db)  # the Trail this Workstream's start created; Workstream writers never create it
            trail.log_decision("land_change", workstream="acme-svc-ws", repo_slug="acme/svc", phase="merge",
                               evidence={"change_id": 5}, result="merged", db_path=db)
            code, res = h.run("done", "acme-svc-ws", "--why", "No more units planned")
            self.assertEqual((code, res["ok"], res["done"], res["already_done"]), (0, True, True, False), res)
            code, again = h.run("done", "acme-svc-ws")
            self.assertEqual((code, again["already_done"], again["decision_id"]), (0, True, res["decision_id"]), again)
            rows = trail.query_decisions(workstream="acme-svc-ws", db_path=db)
            done = [r for r in rows if r["decision"] == "close_workstream"]
            self.assertEqual([(r["id"], r["actor"], r["why"]) for r in done],
                             [(res["decision_id"], "cli", "No more units planned")])
            code, missing = h.run("done", "acme-svc-none")
            self.assertEqual((code, missing["ok"], missing["not_found"]), (1, False, True), missing)

    def test_specialist_policy_set_list_and_remove(self) -> None:
        with _hermes() as h:
            code, res = h.run("specialists", "set", h.slug, "sdk", "--name", "SDK", "--role", "required", "--brief",
                              "Flag removed public methods.", "--confirm")
            self.assertEqual((code, res["ok"], res["changed"]), (0, True, True), res)
            revision = res["required_policy_revision"]
            code, listed = h.run("specialists", "list", h.slug)
            self.assertEqual((code, listed["specialist_policy"]["required_policy_revision"]), (0, revision), listed)
            code, res = h.run("specialists", "remove", h.slug, "sdk", "--expected-policy-digest",
                              listed["specialist_policy"]["policy_digest"], "--confirm")
            self.assertEqual((code, res["old_required_policy_revision"], res["required_policy_revision"]),
                             (0, revision, None), res)
            code, listed = h.run("specialists", "list", h.slug)
            self.assertEqual((code, listed["specialist_policy"]["reviewers"]), (0, []))

    def test_approve_setup_check_and_lock_safe_prune(self) -> None:
        with _hermes() as h:
            code, res = h.run("harness", "check", h.slug, "--run-hooks")
            self.assertEqual(code, 1, res)  # unapproved: no hook runs
            self.assertFalse(res["ok"])

            code, res = h.run("harness", "approve", h.slug)
            self.assertEqual((code, res["ok"], res["approved"]), (0, True, True), res)
            self.assertEqual([g["digest"] for g in h.approvals()[res["approval_key"]]["grants"]], [res["approved_digest"]])

            code, setup = h.run("harness", "setup", str(h.repo))
            self.assertEqual((code, setup["ok"], setup["setup"]["status"]), (0, True, "pass"), setup)
            sealed = setup["setup"]["dep_cache"]
            # Sealed on a reflink filesystem (btrfs / XFS / APFS); run uncached elsewhere (e.g. the CI ext4 runner).
            self.assertIn((sealed["status"], sealed["reason"]), [("miss_sealed", None), ("bypassed", "cow_unsupported")])

            # The regenerable tree goes, so the check's setup is served from the sealed snapshot when there is one.
            shutil.rmtree(h.repo / "node_modules")
            state = self._checkout_state(h.repo)
            code, check = h.run("harness", "check", h.slug, "--run-doctor", "--run-hooks")
            self.assertEqual((code, check["ok"]), (0, True), check)
            self.assertIn("storage", check)
            self.assertEqual((check["hook_results"]["ran"], check["hook_results"]["passed"]), (1, 1))
            self.assertEqual(self._checkout_state(h.repo), state)
            served = check["setup"]["dep_cache"]
            if sealed["status"] == "miss_sealed":
                self.assertEqual((served["status"], served["hydrated"]), ("hit", 1), served)
            else:
                self.assertEqual(served, sealed)
            self.assertEqual((h.repo / "node_modules" / "pkg" / "index.js").read_text(encoding="utf-8"), "v1")

            data_before = _tree(h.data)
            code, status = h.run("cache", "status", h.slug)
            self.assertEqual((code, status["ok"]), (0, True), status)
            self.assertEqual(_tree(h.data), data_before)  # read-only
            (repo_status,) = status["repos"]
            root = h.data / "caches" / repo_status["cache_root"]["id"]
            blob = root / "fixture" / "blob"
            self.assertTrue(blob.is_file())
            self.assertIn("fixture", [e["name"] for e in repo_status["cache_env"]])

            with _lock_holder(root / ".inuse.lock"):
                code, busy = h.run("cache", "prune", h.slug, "--tool-caches")
            self.assertEqual((code, busy["ok"], busy["removed"]), (0, True, []), busy)
            self.assertIn(("tool_caches", "fixture"), [(b["kind"], b["name"]) for b in busy["busy"]])
            self.assertTrue(blob.is_file())

            code, pruned = h.run("cache", "prune", h.slug, "--tool-caches", "--orphans", "--work", "--deps")
            self.assertEqual((code, pruned["ok"], pruned["busy"], pruned["errors"]), (0, True, [], []), pruned)
            removed = {(r["kind"], r["name"]) for r in pruned["removed"]}
            self.assertIn(("tool_caches", "fixture"), removed)
            self.assertFalse(blob.exists())
            snapshots = [n for n in os.listdir(root / "deps") if len(n) == 64] if (root / "deps").is_dir() else []
            self.assertEqual(snapshots, [])
            self.assertEqual(sealed["status"] == "miss_sealed", any(kind == "deps" for kind, _ in removed))


    def test_multi_digest_owner_cli_main_and_pr_grants_coexist_across_processes(self) -> None:
        with _hermes() as h:
            main = _git(h.repo, "rev-parse", "HEAD")
            path = h.repo / ".factonio" / "harness.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["hooks"].append({"name": "pr", "kind": "static_check", "command": "true "})
            path.write_text(json.dumps(manifest), encoding="utf-8")
            pr = _commit_all(h.repo, "PR changes a hook")
            _git(h.repo, "checkout", "-q", "--detach", main)
            code, first = h.run("harness", "approve", h.slug)
            self.assertEqual((code, first["approval_change"], first["previous_digest"]), (0, "added", None), first)
            code, second = h.run("harness", "approve", h.slug, "--ref", pr)
            both = sorted([first["digest"], second["digest"]])
            self.assertEqual((code, second["approval_change"], second["commit"], second["approved_digests"]),
                             (0, "added", pr, both), second)
            self.assertEqual(_git(h.repo, "rev-parse", "HEAD"), main)
            code, check = h.run("harness", "check", h.slug, "--run-hooks")
            self.assertEqual((code, check["hook_results"]["ran"]), (0, 1), check)  # main still runs
            code, revoked = h.run("harness", "approve", h.slug, "--revoke")
            self.assertEqual((code, revoked["approval_change"], revoked["revoked_digests"]), (0, "revoked", both))
            code, check = h.run("harness", "check", h.slug, "--run-hooks")
            self.assertEqual((code, check["hook_results"]), (1, None), check)
            code, again = h.run("harness", "approve", h.slug, "--revoke")
            self.assertEqual((code, again["approval_change"], again["revoked_digests"]), (0, "unchanged", []))

    def test_pause_holds_and_resume_releases_once_across_processes(self) -> None:
        with _hermes() as h:
            seed = ("from hermes_cli import kanban_db as kb\n"
                    "from hermes_cli.kanban_db_connect import connect_closing\n"
                    "from factonio import trail\n"  # as `start` does: create the Trail, its entry precedes the Card
                    "from factonio.trail.store import bootstrap_store\n"
                    "bootstrap_store()\n"
                    "trail.log_decision('start_workstream', workstream='acme-ws', phase='build', result='spawned')\n"
                    "with connect_closing() as c:\n"
                    "    print(kb.create_task(c, title='[build] q', assignee='factonio', tenant='acme-ws',"
                    " skills=['factonio:build']))\n")
            card = subprocess.run([sys.executable, "-c", seed], env=h.env(), capture_output=True, text=True,
                                  timeout=CLI_TIMEOUT, check=True).stdout.strip()
            code, paused = h.run("pause", "acme-ws", "--why", "owner check")
            self.assertEqual((code, paused["paused"], paused["held"]), (0, True, [card]), paused)
            code, again = h.run("pause", "acme-ws")
            self.assertEqual((code, again["already_paused"], again["decision_id"]), (0, True, paused["decision_id"]))
            code, status = h.run("status", "--workstream", "acme-ws")
            self.assertEqual((code, status["paused"], status["pause"]["held"]), (0, True, [card]), status)
            code, resumed = h.run("resume", "acme-ws")
            self.assertEqual((code, resumed["paused"], resumed["already_resumed"]), (0, False, False), resumed)
            code, repeat = h.run("resume", "acme-ws")
            self.assertEqual((code, repeat["already_resumed"], repeat["decision_id"]),
                             (0, True, resumed["decision_id"]))
            code, status = h.run("status", "--workstream", "acme-ws")
            self.assertEqual((code, status["paused"]), (0, False), status)

    def test_batched_schedule_approve_run_stop_edit_refuse_reapprove(self) -> None:
        with _hermes() as h:
            marks = h.home / "marks"
            marks.mkdir()

            def hook(name: str, batch: int, fail_if: str = "") -> dict[str, Any]:
                code = (f"import os, sys; open({str(marks / name)!r}, 'w').close(); "
                        f"sys.exit(1 if {fail_if!r} and os.path.exists({fail_if!r}) else 0)")
                return {"name": name, "kind": "custom", "command": [sys.executable, "-c", code], "batch": batch}

            path = h.repo / ".factonio" / "harness.json"
            hooks = [hook("lint", 1, "fail-lint"), hook("db", 2), hook("pw", 2)]
            path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "schema_version": 5,
                                        "hooks": hooks}, indent=2) + "\n", encoding="utf-8")
            _commit_all(h.repo, "v5 schedule")
            code, res = h.run("harness", "approve", h.slug)
            self.assertEqual((code, res["approved"]), (0, True), res)
            self.assertEqual([e["batch"] for e in res["commands"]["hook_batches"]], [1, 2, 2])
            code, check = h.run("harness", "check", h.slug, "--run-hooks", "--parallel-hooks")
            self.assertEqual((code, check["hook_results"]["ran"]), (0, 3), check)

            (h.repo / "fail-lint").write_text("", encoding="utf-8")
            for name in ("lint", "db", "pw"):
                (marks / name).unlink()
            code, check = h.run("harness", "check", h.slug, "--run-hooks", "--parallel-hooks")
            hooks_res = check["hook_results"]
            self.assertEqual((code, hooks_res["failed_required"], hooks_res["not_run"]), (1, ["lint"], ["db", "pw"]))
            self.assertEqual(sorted(p.name for p in marks.iterdir()), ["lint"])
            (h.repo / "fail-lint").unlink()

            path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")),
                                        "hooks": [*hooks[:2], {**hooks[2], "batch": 3}]}, indent=2) + "\n",
                            encoding="utf-8")
            _commit_all(h.repo, "split suites")
            (marks / "lint").unlink()
            code, stale = h.run("harness", "check", h.slug, "--run-hooks")
            self.assertEqual((code, stale["hook_results"]), (1, None), stale)
            self.assertEqual(list(marks.iterdir()), [])
            code, refused = h.via_worker_ancestor("harness", "approve", h.slug)
            self.assertNotEqual(code, 0, refused)
            code, res = h.run("harness", "approve", h.slug)
            self.assertEqual((code, [e["batch"] for e in res["commands"]["hook_batches"]]), (0, [1, 2, 3]), res)
            code, check = h.run("harness", "check", h.slug, "--run-hooks")
            self.assertEqual((code, check["hook_results"]["ran"]), (0, 3), check)


def _until(probe: Any, what: str, timeout: float = 120.0) -> Any:
    """Poll ``probe`` until it returns a truthy value (returned) or fail naming ``what``: positive synchronization."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


class _Slots:
    """`_Hermes` as a v5 shared-slot fixture: committed ``browser`` (claims one ``browser`` slot) and unclaimed
    ``lint`` hooks (both `HOLD`) on ``main``, linked Worktrees on their own committed branch tips and a marks log."""

    def __init__(self, h: _Hermes) -> None:
        self.h = h
        self.marks = h.home / "marks"
        self.marks.mkdir()
        self.trees: dict[str, Path] = {}
        self.shas: dict[str, str] = {}
        self.procs: list[subprocess.Popen[str]] = []

    def init_stores(self) -> None:
        """A fresh board (`hermes kanban init`) and Decision Trail, as a new install and its first `start` create."""
        for argv in (["-m", "hermes_cli.main", "kanban", "init"],
                     ["-c", "from factonio.trail.store import bootstrap_store; bootstrap_store()"]):
            subprocess.run([sys.executable, *argv], env=self.h.env(), capture_output=True, timeout=CLI_TIMEOUT,
                           check=True)

    def commit_v5(self) -> None:
        path = self.h.repo / ".factonio" / "harness.json"
        hold = [sys.executable, "hold.py", str(self.marks)]
        hooks = [{"name": "browser", "kind": "custom", "command": [*hold, "start"], "resources": {"browser": 1}},
                 {"name": "lint", "kind": "static_check", "command": [*hold, "lint"]}]
        path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "schema_version": 5,
                                    "hooks": hooks}, indent=2) + "\n", encoding="utf-8")
        (self.h.repo / "hold.py").write_text(HOLD, encoding="utf-8")
        (self.h.repo / "ident").write_text("main\n", encoding="utf-8")
        _commit_all(self.h.repo, "v5 shared slots")

    def capacity(self, slots: int) -> None:
        (self.h.home / "config.yaml").write_text(SLOT_SETTINGS.format(slots=slots), encoding="utf-8")

    def branch(self, name: str) -> None:
        tree = self.h.repo.parent / name
        _git(self.h.repo, "worktree", "add", "-q", "-b", name, str(tree), "main")
        (tree / "ident").write_text(name + "\n", encoding="utf-8")
        self.shas[name] = _commit_all(tree, f"{name} tip")
        self.trees[name] = tree

    def spawn(self, *argv: str, **extra: str) -> subprocess.Popen[str]:
        proc = subprocess.Popen([*CLI, *argv, "--json"], env=self.h.env(**extra), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        self.procs.append(proc)
        return proc

    def run_hooks(self, name: str) -> subprocess.Popen[str]:
        """Build's managed run of the claimed hook in branch ``name``'s Worktree."""
        return self.spawn("harness", "run-hooks", str(self.trees[name]), "--base", "main", "--hook", "browser")

    @staticmethod
    def finish(proc: subprocess.Popen[str]) -> tuple[int, Any]:
        out, err = proc.communicate(timeout=CLI_TIMEOUT)
        try:
            return proc.returncode, json.loads(out)
        except json.JSONDecodeError:
            raise AssertionError(f"exit {proc.returncode}, stdout {out[-2000:]!r}, stderr {err[-2000:]!r}") from None

    def release(self, name: str) -> None:
        (self.marks / f"{name}.release").write_text("", encoding="utf-8")

    def events(self, who: str, event: str) -> list[dict[str, Any]]:
        path = self.marks / "log.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [e for e in map(json.loads, lines) if e["who"] == who and e["event"] == event]

    def board(self) -> dict[str, Any]:
        code, res = self.h.run("harness", "resources", str(self.h.repo))
        assert code == 0 and res["ok"], res
        return res["resources"]["browser"]

    def queued(self) -> int:
        return len(self.board()["queued"])

    def running(self, proc: subprocess.Popen[str]) -> bool:
        """True while ``proc`` runs; an early exit fails with its output instead of a later timeout."""
        if proc.poll() is not None:
            raise AssertionError(f"exited early: {self.finish(proc)}")
        return True

    def cleanup(self) -> None:
        for name in self.trees:
            self.release(name)
        for proc in self.procs:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.communicate(timeout=60)
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


class TestOwnerContextSharedSlots(unittest.TestCase):
    """Outside a Kanban worker only: real branch runs (`harness run-hooks` for Build, `verify --mechanical-only`)
    contend for one installation's shared slots through real CLI subprocesses; nothing is stubbed."""

    def setUp(self) -> None:
        if in_worker_context():
            if os.environ.get("FACTONIO_REQUIRE_OWNER_CLI_TESTS") == "1":
                self.fail("FACTONIO_REQUIRE_OWNER_CLI_TESTS=1 requires running outside Kanban worker context")
            self.skipTest(OWNER_ONLY_SKIP)

    def _approve(self, h: _Hermes) -> None:
        code, res = h.run("harness", "approve", h.slug)
        self.assertEqual((code, res["ok"], res["approved"]), (0, True, True), res)

    def _owner_put(self, h: _Hermes, *bodies: dict[str, Any]) -> list[tuple[int, Any]]:
        path = os.pathsep.join(filter(None, [str(PLUGIN_ROOT / "src"), str(PLUGIN_ROOT), os.environ.get("PYTHONPATH")]))
        proc = subprocess.run([sys.executable, "-c", OWNER_PUT, json.dumps(list(bodies))], env=h.env(PYTHONPATH=path),
                              cwd=PLUGIN_ROOT, capture_output=True, text=True, timeout=CLI_TIMEOUT, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        return [(code, body) for code, body in json.loads(proc.stdout.splitlines()[-1])]

    @contextlib.contextmanager
    def _slots(self, capacity: int, *branches: str, controls: Any = None) -> Iterator[_Slots]:
        with _hermes() as h:
            s = _Slots(h)
            try:
                if controls is not None:
                    controls(s)
                s.init_stores()
                s.commit_v5()
                s.capacity(capacity)
                for name in branches:
                    s.branch(name)
                self._approve(h)
                yield s
            finally:
                s.cleanup()

    def _unclaimed_controls(self, s: _Slots) -> None:
        h, store = s.h, s.h.data / "resources.db"
        code, refused = h.run("harness", "run-hooks", str(h.repo))
        self.assertEqual((code, refused["ok"], refused.get("results") or []), (1, False, []), refused)  # no grant
        self.assertIn("approv", json.dumps(refused))
        self._approve(h)
        code, flat = h.run("harness", "check", h.slug, "--run-hooks")
        self.assertEqual((code, flat["hook_results"]["ran"], store.exists()), (0, 1, False), flat)

    def test_a_build_and_a_fresh_mechanical_verification_on_two_branches_take_turns_on_one_slot(self) -> None:
        with self._slots(1, "build-v5", "verify-v5", controls=self._unclaimed_controls) as s:
            h = s.h
            code, lint = h.run("harness", "run-hooks", str(h.repo), "--base", "main", "--hook", "lint")
            self.assertEqual((code, lint["ran"], (h.data / "resources.db").exists()), (0, 1, False), lint)
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=PLUGIN_ROOT, capture_output=True, text=True,
                                  check=False).stdout.strip()
            self.assertNotIn(head, s.shas.values())  # fixture tips, never the installed revision

            build = s.run_hooks("build-v5")
            _until(lambda: s.events("build-v5", "start"), "the Build's browser hook to hold the slot")
            s.release("verify-v5")
            verify = s.spawn("verify", h.slug, "--workstream", "fresh-v5", "--branch", "verify-v5", "--head-sha",
                             s.shas["verify-v5"], "--base-branch", "main", "--mechanical-only",
                             FACTONIO_PARALLEL_HOOKS="1")
            board = _until(lambda: s.running(verify) and (b := s.board())["queued"] and b,
                           "the verification's browser hook to queue")
            self.assertEqual(([(x["label"], x["hook"]) for x in board["held"]], len(board["queued"])),
                             ([("0", "browser")], 1), board)
            _until(lambda: s.events("verify-v5", "lint"), "the verification's unclaimed lint to finish meanwhile")
            direct = subprocess.run([sys.executable, "hold.py", str(s.marks), "lint"], cwd=s.trees["build-v5"],
                                    env=h.env(), timeout=60, check=False)
            self.assertEqual((direct.returncode, [e["label"] for e in s.events("build-v5", "lint")]), (0, [None]))
            self.assertEqual((s.events("verify-v5", "start"), s.events("build-v5", "end"), s.queued()), ([], [], 1))

            s.release("build-v5")
            code, built = s.finish(build)
            self.assertEqual((code, built["ok"], built["results"][0]["resources"]), (0, True, {"browser": ["0"]}),
                             built)
            code, verified = s.finish(verify)
            self.assertEqual((code, verified["ok"], verified["status"], verified["spawned_cards"]),
                             (0, True, "pass", []), verified)
            (b_start,), (b_end,) = s.events("build-v5", "start"), s.events("build-v5", "end")
            (v_start,), (v_end,) = s.events("verify-v5", "start"), s.events("verify-v5", "end")
            self.assertLessEqual(b_end["t"], v_start["t"])  # handed off without overlap
            self.assertLess(v_start["t"], v_end["t"])
            self.assertEqual((b_start["label"], v_start["label"], len(s.events("verify-v5", "lint"))), ("0", "0", 1))
            from factonio import trail

            receipts = [d for d in trail.query_decisions(workstream="fresh-v5", db_path=h.data / "trail.db")
                        if d["decision"] == "mechanical_verify"]
            self.assertEqual([d["id"] for d in receipts], [verified["mechanical_verify_decision_id"]])
            self.assertIn(s.shas["verify-v5"], json.dumps(receipts[0]))
            self.assertEqual((s.board()["held"], s.board()["queued"]), ([], []))

    def test_a_killed_runners_surviving_command_keeps_its_slot_and_a_cancelled_waiter_never_starts(self) -> None:
        with self._slots(1, "crash-a", "crash-b", "crash-c") as s:
            runner = s.run_hooks("crash-a")
            (held,) = _until(lambda: s.events("crash-a", "start"), "the first branch's command to hold the slot")
            runner.send_signal(signal.SIGKILL)  # only the runner: its command keeps the inherited hold
            runner.communicate(timeout=60)
            os.kill(held["pid"], 0)  # the command survives its runner
            waiter = s.run_hooks("crash-b")
            _until(lambda: s.queued() == 1, "the second branch to queue behind the surviving command")
            cancelled = s.run_hooks("crash-c")
            _until(lambda: s.queued() == 2, "the third branch to queue")
            cancelled.send_signal(signal.SIGTERM)
            cancelled.communicate(timeout=60)
            _until(lambda: s.queued() == 1, "the cancelled waiter to leave the queue")
            self.assertEqual([x["label"] for x in s.board()["held"]], ["0"])  # the surviving command's hold
            self.assertEqual((s.events("crash-b", "start"), s.events("crash-c", "start")), ([], []))
            s.release("crash-b")
            s.release("crash-a")
            code, res = s.finish(waiter)
            self.assertEqual((code, res["ok"], res["results"][0]["resources"]), (0, True, {"browser": ["0"]}), res)
            (a_end,), (b_start,) = s.events("crash-a", "end"), s.events("crash-b", "start")
            self.assertLessEqual(a_end["t"], b_start["t"])
            self.assertEqual((s.events("crash-c", "start"), s.board()["held"], s.board()["queued"]), ([], [], []))

    def test_lowering_capacity_drains_the_busy_slot_through_the_owner_route(self) -> None:
        with self._slots(2, "drain-a", "drain-b", "drain-c") as s:
            config = s.h.home / "config.yaml"
            holders = {name: s.run_hooks(name) for name in ("drain-a", "drain-b")}
            labels = {name: _until(lambda n=name: s.events(n, "start"), f"{name} to hold a slot")[0]["label"]
                      for name in holders}
            third = s.run_hooks("drain-c")
            _until(lambda: s.queued() == 1, "the third claimant to queue")
            self.assertEqual(sorted(labels.values()), ["0", "1"])
            retained, retiring = sorted(holders, key=lambda name: labels[name])

            before = config.read_bytes()
            preview, bad = self._owner_put(s.h, {"resources": {"browser": 1}, "confirmed": False},
                                           {"resources": {"browser": 1}, "stop": True, "confirmed": True})
            self.assertEqual((preview[0], preview[1]["ok"]), (200, False), preview)
            self.assertIn('"1"', json.dumps(preview[1]["confirm"]["affected"]))
            self.assertEqual((bad[0], config.read_bytes()), (422, before), bad)  # nothing written
            ((code, saved),) = self._owner_put(s.h, {"resources": {"browser": 1}, "revision": preview[1]["confirm"]["revision"],
                                                       "confirmed": True})
            self.assertEqual((code, saved["ok"]), (200, True), saved)
            board = s.board()
            self.assertEqual((board["labels"], board["retiring"], len(board["queued"])),
                             (["0"], ["1"], 1), board)

            s.release("drain-c")
            s.release(retained)
            self.assertEqual(s.finish(holders[retained])[0], 0)
            _until(lambda: not any(x["label"] == "0" for x in s.board()["held"]), "label 0 to be released")
            self.assertEqual((s.queued(), s.events("drain-c", "start")), (1, []))  # the retiring slot still counts
            s.release(retiring)
            self.assertEqual(s.finish(holders[retiring])[0], 0)
            code, res = s.finish(third)
            self.assertEqual((code, res["ok"], res["results"][0]["resources"]), (0, True, {"browser": ["0"]}), res)
            self.assertLessEqual(s.events(retiring, "end")[0]["t"], s.events("drain-c", "start")[0]["t"])

            store, before = s.h.data / "resources.db", config.read_bytes()
            store.chmod(0)
            try:
                ((code, body),) = self._owner_put(s.h, {"resources": {"browser": 3}, "revision": "0" * 64, "confirmed": True})
            finally:
                store.chmod(0o600)
            self.assertEqual((code, config.read_bytes()), (503, before), body)


if __name__ == "__main__":
    unittest.main()
