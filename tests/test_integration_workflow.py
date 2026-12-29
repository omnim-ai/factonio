"""Binding a Workstream to an integration branch on the owner's fork, and the local-only Builds it then gets.
``-k IntegrationWorkflowFlow`` is normal use, ``-k IntegrationWorkflowGuard`` refusal and recovery.

Real Git histories, offline: network remotes are served from local bare repositories, and any push fails the test."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import resource
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from factonio.foundation.vocabulary import StateUnknown
from tests import test_cli_and_tools as cli_tests
from tests import test_merge_method_and_ask_defaults as ask_suite
from tests._env import WORKER_ORIGINS, isolated_hermes_home, worker_origin
from tests._gate_retry_fixtures import ADVICE
from tests._repo_fixtures import _commit, _complete, _git, _git_env, _no_plugin_scan, _trail_rows, seed_local_verification
from tests.test_fork_registration import _client
from tests.test_target_consent import GITLAB

API = "/api/plugins/factonio/workstreams/{}/integration"
GITHUB = {"upstream": "acme/app", "origin": "https://github.com/acme/app.git", "fork": "https://github.com/me/app.git",
          "fork_repo": "me/app"}
SECRET = "ghp_topsecret"
OFFLINE = subprocess.CompletedProcess([], 128, "", f"fatal: https://me:{SECRET}@github.com unreachable")


class _Flow:
    """A registered upstream with a fork, each a bare repository whose default is ``main`` / ``trunk``."""

    def __init__(self, home: Path, config: dict[str, str], policy: str) -> None:
        from factonio.repos import add_repo, update_repo

        self.home, self.config, self.git_calls = home, config, []
        self.expected: list[str] = []
        self.fork_default: Optional[str] = "trunk"
        self.fork_url: Optional[str] = None
        self.offline: set[str] = set()
        self.sent: list[str] = []  # the stand-in forge writes of `_consenting`
        self.live: dict[str, Any] = {}  # where Change 21 comes from, as the Merge Gate serves it
        self.cleanup = contextlib.ExitStack()  # runs before the home is removed, a failed test included
        self.bares = {name: home / f"{name}.git" for name in ("origin", "fork")}
        self.seed, self.checkout = home / "seed", home / "dev" / "app"
        for name, default in (("origin", "main"), ("fork", "trunk")):
            _git(home, "init", "-q", "--bare", "-b", default, str(self.bares[name]))
        _git(home, "init", "-q", "-b", "main", str(self.seed))
        for name, bare in self.bares.items():
            _git(self.seed, "remote", "add", name, str(bare))
        self.main = self.advance("origin", "main", "init")
        _git(self.seed, "push", "-q", "fork", "main:trunk")
        self.expected = self.remotes()
        self.checkout.parent.mkdir(parents=True)
        _git(home, "clone", "-q", str(self.bares["origin"]), str(self.checkout))
        _git(self.checkout, "remote", "set-url", "origin", config["origin"])
        _git(self.checkout, "remote", "add", "fork", config["fork"])
        _git(self.checkout, "config", "maintenance.auto", "false")  # its background run takes a lock of its own
        self.slug = add_repo(config["upstream"], local_path=str(self.checkout), clone=False, inspect_remote=False,
                             publish_policy=policy, merge_policy=policy)["repo"]["slug"]
        update_repo(self.slug, actor="cli", integration_remote="fork", integration_repo=config["fork_repo"])

    def advance(self, remote: str, branch: str, text: str, *, start: Optional[str] = None) -> str:
        """One more commit on ``remote``'s ``branch``."""
        if start is not None:
            _git(self.seed, "checkout", "-q", "-B", branch, start)
        sha = _commit(self.seed, {f"{text}.txt": text}, text)
        _git(self.seed, "push", "-q", "-f", remote, f"HEAD:refs/heads/{branch}")
        self.expected = self.remotes()
        return sha

    def ref(self, name: str, cwd: Optional[Path] = None) -> str:
        return _git(cwd or self.checkout, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False)

    def remotes(self) -> list[str]:
        return [_git(bare, "for-each-ref") for bare in self.bares.values()]

    def run_git(self, args: list[str], **kwargs: Any) -> Any:
        from factonio.repos.git_ops import run_git_default

        self.git_calls.append(args)
        if "push" in args:
            raise AssertionError(f"a push: {args}")
        if args[0] in ("ls-remote", "fetch"):
            name = args[args.index("--") + 1]
            if name in self.offline:
                return OFFLINE
            args = [str(self.bares[a]) if a == name else a for a in args]
        return run_git_default(args, **kwargs)

    def forge(self, args: list[str], **_: Any) -> Any:
        if args[:2] == ["repo", "view"]:
            assert args[2] == self.config["fork_repo"], args
            body: Any = {"defaultBranchRef": {"name": self.fork_default}, "url": self.fork_url, "visibility": "PUBLIC"}
        elif args[0] == "api" and args[-1].startswith("projects/"):
            body = {"default_branch": self.fork_default, "web_url": self.fork_url}
        else:
            body = [[]]
        return OFFLINE if self.fork_default is None else subprocess.CompletedProcess(args, 0, json.dumps(body), "")

    def start(self, title: str = "Collect", **kw: Any) -> dict[str, Any]:
        from factonio.orchestrator import start_workstream

        return start_workstream(self.slug, f"{title} the work", title=title, **{"integration_branch": "integ", **kw})

    def build(self, ws: str, unit: Optional[str] = "one", **kw: Any) -> dict[str, Any]:
        from factonio.orchestrator import spawn_build_card

        return spawn_build_card(self.slug, ws, f"Unit {unit}", "Do it.", unit=unit, **kw)

    def status(self, ws: str) -> dict[str, Any]:
        from factonio.orchestrator import workstream_status

        return workstream_status(workstream=ws)

    def finish(self, card: str, **handoff: Any) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with _no_plugin_scan(), connect_closing() as conn:
            kb.complete_task(conn, card, result="ok", summary="done", force=True, metadata=handoff)

    def cards(self) -> list[Any]:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing() as conn:
            return kb.list_tasks(conn)

    def card(self, card_id: str) -> Any:
        return next(c for c in self.cards() if c.id == card_id)


@contextlib.contextmanager
def _flow(config: dict[str, str] = GITHUB, policy: str = "auto") -> Iterator[_Flow]:
    with isolated_hermes_home(stores=True) as home, _git_env(), ask_suite._no_worker_env():
        fx = _Flow(home, config, policy)
        with mock.patch("factonio.repos._run_git", fx.run_git), \
                mock.patch("factonio.adapters.forges.github.run_gh", fx.forge), \
                mock.patch("factonio.adapters.forges.gitlab.run_glab", fx.forge), fx.cleanup:
            yield fx
            assert fx.remotes() == fx.expected, "a remote changed"


def _verified(fx: _Flow, ws: str, **target: Any) -> None:
    from factonio.trail import log_decision

    log_decision("spawn_verify", workstream=ws, repo_slug=fx.slug, phase="verify", evidence=target, result="spawned")


SAMPLE = {"upstream": ask_suite.REPO, "origin": f"https://github.com/{ask_suite.REPO}.git",
          "fork": "https://github.com/me/sample.git", "fork_repo": "me/sample"}


def _round(fx: _Flow, ws: str, branch: str, sha: str, verdict: Optional[str] = "pass") -> list[str]:
    """A local round of ``branch`` at ``sha`` with its Cards: done with ``verdict``, or still pending without one."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    repo = fx.config["upstream"]
    if verdict is not None:
        ids = seed_local_verification(repo, branch, sha, workstream=ws, verdict=verdict)
    else:
        body = f"- Repository: `{repo}`\n- Local branch target: `{branch}` (base=`main`, head=`{sha}`)\n"
        with connect_closing() as conn:
            ids = [kb.create_task(conn, title=f"[verify:{kind}] {repo}@{branch}", body=body, assignee="factonio", tenant=ws,
                                  skills=[f"factonio:verify-{kind}"]) for kind in ("code", "behavior")]
    _verified(fx, ws, branch=branch, base_branch="main", head_sha=sha, rigor="standard",
              verify_code_task_id=ids[0], verify_behavior_task_id=ids[1])
    return ids


def _attach_and_clear(ws: str) -> None:
    for flag in (("--set", "integ"), ("--clear",)):
        assert _run("integration-branch", ws, *flag)[0] == 0


def _switch_away(fx: _Flow) -> None:
    _git(fx.checkout, "checkout", "-q", "personal", check=False)  # Git refuses it while the update holds the worktree


@contextlib.contextmanager
def _racing(fx: _Flow, command: str, race: Any) -> Iterator[list[Any]]:
    """Run ``race`` once, right before the first Git call with ``command`` among its arguments."""
    if command == "update-ref":
        with _racing_move(fx, "before lock", race):
            yield []
        return
    raced: list[Any] = []

    def run(args: list[str], **kw: Any) -> Any:
        if not raced and command in args:
            raced.append(args)
            race(fx)
        return fx.run_git(args, **kw)

    with mock.patch("factonio.repos._run_git", run):
        yield raced
    assert raced, f"no {command}"


@contextlib.contextmanager
def _racing_move(fx: _Flow, moment: str, race: Any) -> Iterator[None]:
    """Run ``race`` once in the first move of the local branch: ``before lock`` (of the branch), ``before commit`` (after
    the last check) or ``after commit``."""
    from factonio.repos import integration_mirror

    held, raced = integration_mirror.held_ref_update, []

    def at(now: str) -> None:
        if now == moment and not raced:
            raced.append(now)
            race(fx)

    @contextlib.contextmanager
    def racing(*args: Any, **kw: Any) -> Iterator[Any]:
        at("before lock")
        with held(*args, **kw) as commit:
            def run() -> bool:
                at("before commit")
                done = commit()
                at("after commit")
                return done

            yield commit and run

    with mock.patch.object(integration_mirror, "held_ref_update", racing):
        yield
    assert raced, f"never {moment}"


def _locks(fx: _Flow) -> list[str]:
    git_dir = fx.checkout / ".git"
    return sorted(str(p.relative_to(git_dir)) for p in git_dir.rglob("*.lock"))


def _state(fx: _Flow, *worktrees: Path) -> list[Any]:
    """Every ref, and the raw index, files, links and directories of each worktree, read without Git touching them."""
    found: list[Any] = [_git(fx.checkout, "for-each-ref")]
    for worktree in worktrees:
        git_dir = Path(_git(worktree, "rev-parse", "--absolute-git-dir"))
        files = {str(p.relative_to(worktree)): os.readlink(p) if p.is_symlink() else
                 (p.stat().st_mtime_ns, p.stat().st_mode, p.is_dir() or p.read_bytes())
                 for p in worktree.rglob("*") if ".git" not in p.relative_to(worktree).parts}
        found += [(git_dir / "index").read_bytes(), files, sorted(p.name for p in git_dir.iterdir())]
    return found


PLACES = ("nowhere", "main", "linked")


def _behind(fx: _Flow, place: str) -> tuple[Path, str]:
    """The local ``integ``, made when missing, one commit behind the fork, checked out nowhere, in the main or in a linked worktree (whose path
    holds a newline). ``(where Git fast-forwards it, the fork's tip)``."""
    where = fx.home / "linked\none" if place == "linked" else fx.checkout
    if not fx.ref("integ"):
        _git(fx.checkout, "branch", "integ")
    if place != "nowhere":
        _git(fx.checkout, *(("worktree", "add", "-q", str(where)) if place == "linked" else ("checkout", "-q")), "integ")
    return where, fx.advance("fork", "integ", "unit")


def _ahead(fx: _Flow) -> None:
    _git(fx.checkout, "checkout", "-q", "integ")
    _commit(fx.checkout, {"mine.txt": "m"}, "mine")
    _git(fx.checkout, "checkout", "-q", "main")


def _dirty(fx: _Flow) -> None:
    _git(fx.checkout, "checkout", "-q", "integ")
    (fx.checkout / "init.txt").write_text("edited", encoding="utf-8")


def _broken_ref(fx: _Flow) -> None:
    (fx.checkout / ".git" / "refs" / "heads" / "integ").write_text("junk", encoding="utf-8")


def _rebasing(fx: _Flow) -> None:
    _git(fx.checkout, "checkout", "-q", "--detach", "integ")
    (fx.checkout / ".git" / "rebase-merge").mkdir()
    (fx.checkout / ".git" / "rebase-merge" / "head-name").write_text("refs/heads/integ\n", encoding="utf-8")


def _missing_worktree(fx: _Flow) -> None:
    _git(fx.checkout, "worktree", "add", "-q", str(fx.home / "gone"), "integ")
    (fx.home / "gone").rename(fx.home / "moved")


def _busy(name: str) -> Any:
    def prepare(fx: _Flow) -> None:
        _git(fx.checkout, "checkout", "-q", "integ")
        (fx.checkout / ".git" / name).write_text(f"{fx.main}\n", encoding="utf-8")

    return prepare


# What forbids using the local `integ` at the fork's tip or behind it, and what the refusal says.
UNFIT = {
    "ahead": (_ahead, "commits its source lacks"), "dirty": (_dirty, "uncommitted work"),
    "broken ref": (_broken_ref, "could not read"), "rebasing": (_rebasing, "could not read or update"),
    "missing worktree": (_missing_worktree, "cannot be read"), "merging": (_busy("MERGE_HEAD"), "unfinished operation"),
    "index locked": (_busy("index.lock"), "is at work"), "HEAD locked": (_busy("HEAD.lock"), "is at work"),
}


class _Stopped:
    """A real Git command that stops at one point, once it has written ``begun``, until `finish`."""

    process: subprocess.Popen[bytes]

    def __init__(self, fx: _Flow) -> None:
        self.begun, self.release, self.cleanup = fx.home / "begun", fx.home / "release", fx.cleanup

    def run(self, cwd: Path, *args: str) -> None:
        self.process = subprocess.Popen(["git", *args], cwd=cwd)
        self.cleanup.callback(self._reap)
        deadline = time.monotonic() + 30
        while not self.begun.exists():
            assert time.monotonic() < deadline and self.process.poll() is None, "Git never reached the point to stop at"
            time.sleep(0.01)

    def finish(self, _: Any = None) -> None:
        self.release.touch()
        assert self.process.wait(timeout=30) == 0

    def _reap(self) -> None:
        self.release.touch()
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()


# In front of Git on the PATH: ``git update-ref --stdin`` stops answering at one verb, ``before`` or ``after`` it took
# effect, ``quits`` there, or does not exit (``exit``); ``deaf`` ignores a request to terminate.
STALLING_GIT = """#!{python} -IS
import os, signal, subprocess, sys, time
if "--stdin" not in sys.argv:
    os.execv({git!r}, [{git!r}, *sys.argv[1:]])
git = subprocess.Popen([{git!r}, *sys.argv[1:]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
def stop(*_):
    git.stdin.close()
    git.wait()
    os._exit(1)
signal.signal(signal.SIGTERM, signal.SIG_IGN if {deaf} else stop)
for line in sys.stdin:
    verb = line.strip()
    if (verb, "before") == ({verb!r}, {when!r}):
        time.sleep(600)
    if (verb, "quits") == ({verb!r}, {when!r}):
        stop()
    git.stdin.write(line)
    git.stdin.flush()
    if verb in ("start", "prepare", "commit"):
        answer = git.stdout.readline()
        if verb == {verb!r}:
            time.sleep(600)
        print(answer, end="", flush=True)
git.stdin.close()
git.wait()
time.sleep(600 if {verb!r} == "exit" else 0)
"""


@contextlib.contextmanager
def _stalling_git(fx: _Flow, verb: str, when: str = "", deaf: bool = False) -> Iterator[None]:
    from factonio.foundation import git_cli

    real, folder = shutil.which("git"), fx.home / f"bin-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    (folder / "git").write_text(STALLING_GIT.format(python=sys.executable, git=real, verb=verb, when=when, deaf=deaf),
                                encoding="utf-8")
    (folder / "git").chmod(0o755)
    with mock.patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}), \
            mock.patch.object(git_cli, "UPDATE_REF_TIMEOUT_S", 2.0), mock.patch.object(git_cli, "_STOP_GRACE_S", 2.0):
        yield


@contextlib.contextmanager
def _unopenable(lock: Path) -> Iterator[None]:
    """``lock`` cannot be opened for writing, by root either."""
    aside = lock.rename(lock.with_suffix(".aside"))
    lock.mkdir()
    try:
        yield
    finally:
        lock.rmdir()
        aside.rename(lock)


@contextlib.contextmanager
def _unwritable_trail(fx: _Flow, fault: str) -> Iterator[None]:
    """`trail.db` stays readable, but another connection holds its write lock (``locked``) or its files are read-only."""
    store = fx.home / "plugin-data" / "factonio" / "trail.db"
    if fault == "locked":
        with contextlib.closing(sqlite3.connect(store, isolation_level=None)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            yield
        return
    store.chmod(0o444)
    try:
        yield
    finally:
        store.chmod(0o644)


@contextlib.contextmanager
def _full_trail(fx: _Flow) -> Iterator[None]:
    """`trail.db` takes no more data: a reader pins its write-ahead log, and no file can grow past that. The append itself
    succeeds, and only its commit fails, with a real I/O error."""
    from factonio.trail import log_decision

    store = fx.home / "plugin-data" / "factonio" / "trail.db"
    with contextlib.closing(sqlite3.connect(store, isolation_level=None)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM decisions").fetchone()
        while store.with_name("trail.db-wal").stat().st_size < 1 << 17:  # above what the board's own files need
            log_decision("note", why="written to the log that the reader pins")
        limits, handler = resource.getrlimit(resource.RLIMIT_FSIZE), signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (store.with_name("trail.db-wal").stat().st_size, limits[1]))
        try:
            yield
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, limits)
            signal.signal(signal.SIGXFSZ, handler)


@contextlib.contextmanager
def _losing_row(fx: _Flow, surface: str) -> Iterator[None]:
    """The Trail does not keep the row of the next request of ``surface``, whatever it did to the local branch before: an
    owner's change (its lookup on the fork, which comes first, is not recorded here) fails at its commit, and another connection takes the write lock just before a start's append."""
    from factonio import trail as trail_package
    from factonio.orchestrator import integration_change, start

    waits = mock.patch.multiple(trail_package, _BUSY_TIMEOUT_MS=5, _DURABLE_DEADLINE_S=0.2)
    if surface in ("dashboard", "owner"):
        with _full_trail(fx), waits, mock.patch.object(integration_change, "_observed", lambda *args: args[-1]()):
            yield
        return
    with contextlib.closing(sqlite3.connect(fx.home / "plugin-data" / "factonio" / "trail.db", isolation_level=None)) as writer:
        admit = start.admit_start

        def admitted(*args: Any, **kw: Any) -> Any:
            done = admit(*args, **kw)
            writer.execute("BEGIN IMMEDIATE")
            return done

        with waits, mock.patch.object(start, "admit_start", admitted):
            yield


class _SlowCheckout(_Stopped):
    """``topic`` one commit behind the fork's ``integ``, which has no local branch. Real checkouts of either stop inside
    their smudge filter until `finish`."""

    def __init__(self, fx: _Flow) -> None:
        super().__init__(fx)
        self.old = _commit(fx.seed, {".gitattributes": "slow.txt filter=slow\n", "slow.txt": "slow\n"}, "slow")
        _git(fx.seed, "push", "-q", "fork", "HEAD:refs/heads/integ")
        _git(fx.checkout, "fetch", "-q", str(fx.bares["fork"]), "integ:topic")
        self.tip = fx.advance("fork", "integ", "unit")
        wait = f"touch '{self.begun}'; while [ ! -e '{self.release}' ]; do sleep 0.01; done; cat"
        for key, value in (("smudge", wait), ("clean", "cat"), ("required", "true")):
            _git(fx.checkout, "config", f"filter.slow.{key}", value)


class _Checkout(_SlowCheckout):
    """A real ``git switch`` / ``git checkout`` of ``topic`` that has stopped: it then holds ``index.lock`` while its HEAD
    still names the branch it leaves."""

    def __init__(self, fx: _Flow, command: str, linked: bool) -> None:
        super().__init__(fx)
        self.worktree = fx.home / "linked" if linked else fx.checkout
        self.lock = self.worktree / ".git" / "index.lock"
        if linked:
            _git(fx.checkout, "worktree", "add", "-q", "-b", "personal", str(self.worktree))
            self.lock = Path(_git(self.worktree, "rev-parse", "--absolute-git-dir")) / "index.lock"
        self.run(self.worktree, command, "-q", "topic")


def _deliver(branch: str, sha: str, change: int, named: Optional[str]) -> tuple[Any, Any]:
    """How far publishing ``branch`` and landing ``change`` at ``sha`` get: what blocks each, ``None`` when nothing does
    (the publish then stops at its base lookup, the merge at a stand-in forge)."""
    from factonio.repos import land_change, publish_pr

    class Gh(ask_suite.FakeGh):
        def __call__(self, args: list[str], **kw: Any) -> Any:
            out = super().__call__(args, **kw)
            return subprocess.CompletedProcess(out.args, 0, out.stdout.replace(ask_suite.SHA, sha), "")

    gh = Gh()
    with mock.patch("factonio.repos._run_gh", gh), \
            mock.patch("factonio.repos.publish_change.check_base", return_value=("unknown", None)) as base:
        land = land_change(ask_suite.REPO, change, expected_head_sha=sha, workstream=named, check_trunk_drift=False)
        publish = publish_pr(ask_suite.REPO, branch, expected_head_sha=sha, title="t", workstream=named)
    assert land["merged"] == bool(gh.merge_flags()), land
    return (None if base.called else publish["check"]), (None if land["merged"] else land["check"])


def _bind_raw(fx: _Flow, ws: str, stored: str) -> None:
    """A newest binding row of ``ws`` whose stored evidence is exactly ``stored``, as a damaged store would hold it."""
    with contextlib.closing(sqlite3.connect(fx.home / "plugin-data" / "factonio" / "trail.db")) as conn, conn:
        columns = [r[1] for r in conn.execute("PRAGMA table_info(decisions)")]
        row = dict(zip(columns, conn.execute("SELECT * FROM decisions WHERE decision = 'integration_binding' ORDER BY rowid "
                                             "DESC").fetchone(), strict=True))
        row.update(id=f"d_{uuid.uuid4().hex[:12]}", evidence_json=stored)
        assert ws in row.values(), row
        conn.execute(f"INSERT INTO decisions ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def _attach(fx: _Flow, ws: str, surface: str) -> None:
    """The owner attaches ``integ`` through the CLI or the Dashboard."""
    if surface == "cli":
        assert _run("integration-branch", ws, "--set", "integ")[0] == 0
        return
    client, auth = _client()
    body = {"confirmed": True, "integration_branch": "integ", "binding_revision": fx.status(ws)["binding_revision"]}
    res = client.patch(API.format(ws), headers=auth, json=body)
    assert res.status_code == 200, res.text


def _worker_calls(card: str, ws: str, *commands: str) -> list[Optional[str]]:
    """What the worker's `pre_tool_call` hook answers to each shell command: its block message, or ``None``."""
    from factonio.entrypoints.agent_tools import make_pre_tool_call_hook

    hook = make_pre_tool_call_hook(None)
    with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": card, "HERMES_TENANT": ws}):
        found = [hook(tool_name="terminal", args={"command": command}) for command in commands]
    return [None if out is None else out["message"] for out in found]


def _run(*argv: str) -> tuple[int, Any]:
    code, out, err = cli_tests.TestUpdateCli._cli()("--json", *argv)
    return code, json.loads(out) if out.startswith("{") else out + err


class _RequestCase(unittest.TestCase):
    def _request(self, fx: _Flow, surface: str, ws: str, *, repeats: bool = False,
                 refusal: tuple[int, str] = (409, "conflict")) -> tuple[bool, str]:
        """``(whether it was admitted, its refusal)`` of binding ``integ``: a start (``define`` or ``quick``) or the owner's
        change of ``ws`` (``owner`` for ``--set``, or ``dashboard``). A refusal leaves no Card, start row or binding row,
        nor does an owner's change that ``repeats`` the binding. ``refusal`` is the Dashboard's status and code."""
        def recorded() -> list[int]:
            return [len(fx.cards()), len(_trail_rows("start_workstream")), len(_trail_rows("integration_binding"))]

        before, error = recorded(), ""
        if surface == "owner":
            code, res = _run("integration-branch", ws, "--set", "integ")
            ok, error = code == 0, "" if code == 0 else str(res)
        elif surface == "dashboard":
            client, auth = _client()
            answer = client.patch(API.format(ws), headers=auth, json={
                "confirmed": True, "integration_branch": "integ", "binding_revision": fx.status(ws)["binding_revision"]})
            ok = answer.status_code == 200
            if not ok:
                detail = answer.json()["detail"]
                self.assertEqual((answer.status_code, detail["ok"], detail["code"]), (refusal[0], False, refusal[1]), detail)
                self.assertEqual(detail["error"], detail["message"])
                error = detail["message"]
        else:
            try:
                ok = fx.start(**({"mode": "quick"} if surface == "quick" else {}))["ok"]
            except ValueError as exc:
                ok, error = False, str(exc)
        added = [0, 0, 0] if repeats or not ok else [0, 0, 1] if surface in ("owner", "dashboard") else [1, 1, 0]
        self.assertEqual([now - then for now, then in zip(recorded(), before, strict=True)], added, error)
        self.assertNotIn(str(fx.home), error)
        return ok, error

    def _refused_behind(self, fx: _Flow, surface: str, ws: str, place: str) -> tuple[Path, str, str]:
        """``(where, the Git command, the fork's tip)`` of the refusal that a branch behind at ``place`` gets, which changed
        nothing, on the remotes either: the recovery that follows could undo that before the fixture's own last check."""
        where, tip = _behind(fx, place)
        before, revision = _state(fx, fx.checkout, where), fx.status(ws)["binding_revision"]
        ok, error = self._request(fx, surface, ws)
        self.assertEqual((ok, _state(fx, fx.checkout, where), fx.status(ws)["binding_revision"]), (False, before, revision))
        self.assertEqual(fx.remotes(), fx.expected, "the refusal changed a remote")
        command = f"fetch . {tip}:refs/heads/integ" if place == "nowhere" else f"merge --ff-only {tip}"
        self.assertRegex(error, f"local branch 'integ' was not updated: it is behind.* idle .*run `git {command}` in .*, then "
                                "try again")
        return where, command, tip


class TestIntegrationWorkflowFlow(_RequestCase):
    def test_completion_skips_plugin_loading_only_in_an_unconfigured_home(self) -> None:
        from hermes_cli import kanban_db as kb

        modes: list[Optional[str]] = []
        with _flow() as fx, mock.patch.object(kb, "complete_task") as complete:
            complete.side_effect = lambda *a, **k: modes.append(os.getenv("HERMES_SAFE_MODE"))
            fx.finish("card")
            self.assertNotIn("HERMES_SAFE_MODE", os.environ)
            (fx.home / "config.yaml").write_text("plugins: {}\n", encoding="utf-8")
            fx.finish("card")
        self.assertEqual(modes, ["1", None])

    def test_start_seeds_an_absent_fork_branch_from_the_upstream_default_locally_only(self) -> None:
        for config in (GITHUB, GITLAB):
            with self.subTest(upstream=config["upstream"]), _flow(config) as fx:
                res = ask_suite._tool("factonio_start")({"repo": fx.slug, "request": "Collect", "integration_branch": "integ"})
                self.assertTrue(res["ok"], res)
                self.assertEqual(fx.ref("integ"), fx.main)
                [row] = _trail_rows("start_workstream")
                self.assertEqual(row["evidence"]["integration_branch"], "integ")
                self.assertEqual(row["evidence"]["integration_fork"]["repo"], config["fork_repo"])
                self.assertEqual((res["integration_branch"], res["binding_revision"]), ("integ", row["id"]))
                status = fx.status(res["workstream"])
                self.assertEqual({k: status[k] for k in status if k.startswith(("integration_", "binding_"))}, {
                    "integration_remote": "fork", "integration_repo": config["fork_repo"], "integration_branch": "integ",
                    "integration_publish_policy": "ask", "integration_merge_policy": "ask",
                    "binding_revision": row["id"], "integration_state": "bound"})

    def test_cli_start_creates_the_local_branch_at_the_fork_tip(self) -> None:
        with _flow() as fx:
            tip = fx.advance("fork", "integ", "unit")
            code, res = _run("start", fx.slug, "Collect", "--integration-branch", "integ")
            self.assertEqual((code, fx.ref("integ")), (0, tip), res)
            self.assertEqual(_git(fx.checkout, "for-each-ref", "refs/remotes/fork"), "", "no tracking ref is written")
            code, out, _ = cli_tests.TestUpdateCli._cli()("status", "--workstream", res["workstream"])
            self.assertIn("Integration: integ | Fork: me/app (remote fork) | Publish: ask | Merge: ask", out)

    def test_the_named_git_command_makes_the_retry_bind_without_another_move(self) -> None:
        for surface in ("define", "quick", "owner", "dashboard"):
            for place in PLACES:
                with self.subTest(surface=surface, place=place), _flow() as fx:
                    ws = fx.start("Mine", integration_branch=None)["workstream"]
                    where, command, tip = self._refused_behind(fx, surface, ws, place)
                    _git(where, *shlex.split(command))
                    refs, *files = _state(fx, fx.checkout, where)
                    moves = _git(fx.checkout, "reflog", "show", "integ")
                    self.assertEqual(self._request(fx, surface, ws), (True, ""))
                    self.assertEqual((fx.ref("integ"), _git(fx.checkout, "reflog", "show", "integ")), (tip, moves))
                    after, *left = _state(fx, fx.checkout, where)
                    self.assertEqual(left, files)
                    self.assertLessEqual(set(refs.splitlines()), set(after.splitlines()), "a quick start adds its own branch")

    def test_repeating_the_bound_branch_checks_the_local_branch_against_the_fork_first(self) -> None:
        for config, surface, place in itertools.product((GITHUB, GITLAB), ("owner", "dashboard"), PLACES):
            with self.subTest(upstream=config["upstream"], surface=surface, place=place), _flow(config) as fx:
                ws = fx.start("Mine")["workstream"]
                revision, cards = fx.status(ws)["binding_revision"], len(fx.cards())
                self.assertEqual(self._request(fx, surface, ws, repeats=True), (True, ""), "at the exact tip")
                where, command, tip = self._refused_behind(fx, surface, ws, place)
                self.assertEqual(self._request(fx, surface, ws)[0], False, "still behind")
                _git(where, *shlex.split(command))
                recovered = _state(fx, fx.checkout, where)
                self.assertEqual(self._request(fx, surface, ws, repeats=True), (True, ""))
                self.assertEqual((fx.ref("integ"), _state(fx, fx.checkout, where)), (tip, recovered))
                self.assertEqual((fx.status(ws)["binding_revision"], len(fx.cards())), (revision, cards))

    def test_a_branch_at_the_exact_tip_binds_wherever_it_is_checked_out(self) -> None:
        for surface in ("define", "owner"):
            for place in PLACES:
                with self.subTest(surface=surface, place=place), _flow() as fx:
                    ws = fx.start("Mine", integration_branch=None)["workstream"]
                    where, tip = _behind(fx, place)
                    _git(fx.checkout, "push", "-q", "-f", str(fx.bares["fork"]), "integ:integ")
                    fx.expected, before = fx.remotes(), _state(fx, fx.checkout, where)
                    self.assertEqual(self._request(fx, surface, ws), (True, ""))
                    self.assertEqual(_state(fx, fx.checkout, where), before)
                    self.assertNotEqual(fx.ref("integ"), tip)

    def test_a_repeated_start_keeps_the_binding_and_its_revision(self) -> None:
        with _flow() as fx:
            first = fx.start(issue_number=7)
            for kw in ({}, {"integration_branch": None}):
                again = fx.start(issue_number=7, **kw)
                self.assertEqual(again["workstream"], first["workstream"])
                status = fx.status(first["workstream"])
                self.assertEqual((status["integration_branch"], status["binding_revision"]),
                                 ("integ", first["binding_revision"]))

    def test_every_bound_build_is_local_only_on_the_local_tip_under_either_policy(self) -> None:
        from factonio.repos.worktree_ownership import is_factonio_worker_branch

        for policy in ("ask", "auto"):
            with self.subTest(policy=policy), _flow(policy=policy) as fx:
                fx.advance("origin", "integ", "decoy", start="main")  # a same-named upstream branch is never the base
                tip = fx.advance("fork", "integ", "unit", start="main")
                ws = fx.start()["workstream"]
                _git(fx.checkout, "update-ref", "refs/remotes/origin/integ", fx.main)
                direct = fx.start("Quick", mode="quick")
                for res in (fx.build(ws), fx.build(ws, "two", base_branch="integ"), direct):
                    card = fx.card(res["task_id"])
                    self.assertEqual((res["base_branch"], res["completion_contract"], card.completion_contract),
                                     ("integ", "local-only", "local-only"))
                    self.assertEqual((card.branch_name, fx.ref(card.branch_name)), (res["branch_name"], tip))
                    self.assertTrue(is_factonio_worker_branch(card.branch_name), "worktree cleanup owns the branch")
                    self.assertIn("- Integration base branch: `integ` (local; fork `me/app`)", card.body)
                    for never in ("git push", "gh pr create", "origin/integ", "Stacked", "Target base branch"):
                        self.assertNotIn(never, card.body)
                self.assertIs(fx.build(ws, "three")["is_stacked"], False)

    def test_a_retry_keeps_work_built_for_the_same_branch(self) -> None:
        for policy in ("ask", "auto"):
            with self.subTest(policy=policy), _flow(policy=policy) as fx:
                ws = fx.start()["workstream"]
                first = fx.build(ws)
                _git(fx.checkout, "checkout", "-q", first["branch_name"])
                done = _commit(fx.checkout, {"work.txt": "w"}, "work")
                _git(fx.checkout, "checkout", "-q", "main")
                fx.finish(first["task_id"], repo="acme/app", branch=first["branch_name"], base_branch="integ", head_sha=done)
                retry = fx.build(ws, seed_branch=first["branch_name"])
                self.assertEqual((fx.ref(retry["branch_name"]), retry["base_branch"]), (done, "integ"))
                self.assertIn("proves red against `refs/heads/integ`", fx.card(retry["task_id"]).body)

    def test_a_retry_of_selected_findings_continues_the_reviewed_local_branch_only(self) -> None:
        from factonio.verification.review_correction import ReviewTarget

        finding = {"id": "t_a#1", "card_id": "t_a", "run_id": 1, "by": "Code Check", "evidence": {"rule": "r"}}
        with _flow() as fx:
            ws = fx.start()["workstream"]
            first = fx.build(ws)
            fx.finish(first["task_id"], repo="acme/app", branch=first["branch_name"], base_branch="integ", head_sha=fx.main)

            def select(*target: Any) -> Any:
                build = {"id": first["task_id"], "body": fx.card(first["task_id"]).body}
                return mock.patch("factonio.orchestrator.finding_retry.select_findings",
                                  return_value=(ReviewTarget(*target, fx.main), build, [finding]))

            for target in ((9, None, "integ"), (None, first["branch_name"], "main")):
                with self.subTest(target=target), select(*target), self.assertRaises(ValueError):
                    fx.build(ws, retry_finding_ids=["t_a#1"])
            with select(None, first["branch_name"], "integ"):
                retry = fx.build(ws, retry_finding_ids=["t_a#1"])
            body = fx.card(retry["task_id"]).body
            self.assertEqual((retry["base_branch"], retry["seed_branch"]), ("integ", first["branch_name"]))
            self.assertIn("Local-Only Delivery (integration branch)", body)
            self.assertNotIn("Change Publication", body)

    def test_a_failed_gate_of_an_earlier_direct_change_never_starts_a_bound_build(self) -> None:
        from factonio.orchestrator.finding_retry import SelectedRetry
        from factonio.verification.review_correction import RetryRoute

        repair = SelectedRetry(RetryRoute("main", None, None), "", "", "")  # of a Change its Build once delivered to `main`
        with _flow() as fx, mock.patch("factonio.orchestrator.build.gate_repair", return_value=repair) as asked:
            ws = fx.start()["workstream"]
            first = fx.build(ws, unit=None)  # the round below names no Unit either
            fx.finish(first["task_id"], repo="acme/app", branch=first["branch_name"], base_branch="integ", head_sha=fx.main)
            code, behavior = _round(fx, ws, first["branch_name"], fx.main, None)
            fx.finish(behavior, verdict="pass", findings=[], head_sha=fx.main)
            fx.finish(code, verdict="pass", findings=[ADVICE], head_sha=fx.main)
            with self.assertRaisesRegex(ValueError, f"only open advisories {code}#1 remain and no repair is owed"):
                fx.build(ws, unit=None)
            self.assertFalse(asked.called)

    def test_the_owner_attaches_changes_and_clears_from_cli_and_dashboard(self) -> None:
        with _flow() as fx:
            ws = fx.start(integration_branch=None)["workstream"]
            client, auth = _client()
            status = fx.status(ws)
            self.assertEqual((status["integration_state"], status["integration_branch"]), ("unbound", None))
            seen = [status["binding_revision"]]
            for branch in ("integ", "next", "integ", None):
                res = client.patch(API.format(ws), headers=auth, json={
                    "confirmed": True, "integration_branch": branch, "binding_revision": seen[-1]})
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(res.json(), {"ok": True, "workstream": ws, "integration_branch": branch,
                                              "binding_revision": fx.status(ws)["binding_revision"]})
                seen.append(res.json()["binding_revision"])
            self.assertEqual(len(set(seen)), 5, "every change has a new revision, a return to an earlier branch too")
            code, res = _run("integration-branch", ws, "--set", "integ")
            self.assertEqual((code, res["integration_branch"], res["changed"]), (0, "integ", True), res)
            code, again = _run("integration-branch", ws, "--set", "integ")
            self.assertEqual((code, again["binding_revision"], again["changed"]), (0, res["binding_revision"], False))
            self.assertEqual((_run("integration-branch", ws, "--clear")[0], fx.status(ws)["integration_state"]), (0, "unbound"))
            rows = _trail_rows("integration_binding")
            self.assertEqual([(r["actor"], r["evidence"]["integration_branch"]) for r in reversed(rows)], [
                ("human", "integ"), ("human", "next"), ("human", "integ"), ("human", None), ("cli", "integ"), ("cli", None)])

    def test_the_owner_restores_a_deleted_local_branch_without_a_new_revision(self) -> None:
        with _flow() as fx:
            res = fx.start()
            _git(fx.checkout, "branch", "-D", "integ")
            with self.assertRaisesRegex(ValueError, "local integration branch 'integ' is missing"):
                fx.build(res["workstream"])
            code, out = _run("integration-branch", res["workstream"], "--set", "integ")
            self.assertEqual((code, out["binding_revision"], fx.ref("integ")), (0, res["binding_revision"], fx.main), out)
            self.assertTrue(fx.build(res["workstream"])["ok"])


class TestIntegrationWorkflowGuard(_RequestCase):
    def _refused_start(self, fx: _Flow, message: str, **kw: Any) -> None:
        before = (len(fx.cards()), len(_trail_rows("start_workstream")), _git(fx.checkout, "for-each-ref", "refs/heads"))
        with self.assertRaisesRegex(ValueError, message) as caught:
            fx.start(**kw)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual((len(fx.cards()), len(_trail_rows("start_workstream")),
                          _git(fx.checkout, "for-each-ref", "refs/heads")), before)

    def test_only_an_exact_branch_apart_from_both_defaults_binds(self) -> None:
        with _flow() as fx:
            for bad in ("", " integ", "integ ", "a..b", "-x", "@{-1}", "HEAD", "main~1", "refs/heads/integ", "a\x00b", "in teg",
                        "x.lock", "a:b", "holdout/x", 7, True):
                with self.subTest(bad=bad):
                    self._refused_start(fx, "", integration_branch=bad)
            self.assertEqual([c for c in fx.git_calls if c[0] in ("ls-remote", "fetch")], [])
            self._refused_start(fx, "upstream default branch", integration_branch="main")
            self._refused_start(fx, "fork's default branch", integration_branch="trunk")

    def test_an_unusable_or_unreadable_fork_admits_no_card(self) -> None:
        from factonio.repos import update_repo

        with _flow() as fx:
            fx.fork_default = None
            self._refused_start(fx, "default branch cannot be read")
            fx.fork_default, fx.fork_url = "trunk", "https://github.com/me/renamed"
            self._refused_start(fx, "under another name")
            fx.fork_url = None
            for remote in ("fork", "origin"):
                fx.offline = {remote}
                self._refused_start(fx, "cannot be read on remote")  # a failed lookup is never an absent branch
            fx.offline = set()
            _git(fx.checkout, "remote", "set-url", "fork", GITHUB["origin"])
            self._refused_start(fx, "integration fork cannot be used")
            update_repo(fx.slug, actor="cli", integration_remote=None)
            self._refused_start(fx, "must be configured together")

    def test_a_local_repository_has_no_integration_branch(self) -> None:
        from factonio.orchestrator import start_workstream
        from factonio.repos import add_repo

        with _flow() as fx:
            path = fx.home / "dev" / "solo"
            _git(fx.home, "init", "-q", str(path))
            slug = add_repo(None, local_path=str(path), local_only=True)["repo"]["slug"]
            with self.assertRaisesRegex(ValueError, "integration fork cannot be used"):
                start_workstream(slug, "x", integration_branch="integ")
            self.assertEqual(fx.cards(), [])

    def test_local_work_on_the_branch_is_never_moved(self) -> None:
        for name, (prepare, message) in UNFIT.items():
            for behind in (False, True):  # behind and ahead: divergent
                with self.subTest(name, behind=behind), _flow() as fx:
                    _git(fx.checkout, "branch", "integ")
                    fx.advance("fork", "integ", "unit")
                    if not behind:
                        _git(fx.checkout, "push", "-q", "-f", str(fx.bares["fork"]), "integ:integ")
                        fx.expected = fx.remotes()
                    prepare(fx)
                    refs = fx.checkout / ".git" / "refs" / "heads" / "integ"
                    before = refs.read_bytes(), _state(fx, fx.checkout)
                    for surface in ("define", "dashboard"):
                        ws = fx.start("Mine", integration_branch=None)["workstream"] if surface == "dashboard" else ""
                        ok, error = self._request(fx, surface, ws)
                        self.assertFalse(ok)
                        self.assertIn(message, error)
                        self.assertNotIn("run `git", error)
                    self.assertEqual((refs.read_bytes(), _state(fx, fx.checkout)), before)

    def test_the_fetch_command_is_quoted_for_the_shell(self) -> None:
        with _flow() as fx:
            _git(fx.checkout, "branch", "a$(b)&c")
            tip = fx.advance("fork", "a$(b)&c", "unit")
            with self.assertRaises(ValueError) as caught:
                fx.start(integration_branch="a$(b)&c")
            self.assertIn(f"`git fetch . '{tip}:refs/heads/a$(b)&c'`", str(caught.exception))

    def test_a_switch_during_the_creation_moves_no_other_branch(self) -> None:
        for name, command, race, created in (("no race", "symbolic-ref", lambda fx: None, True),
                                             ("before the locks", "symbolic-ref", _switch_away, False),
                                             ("under the locks", "update-ref", _switch_away, True)):
            with self.subTest(name), _flow() as fx:
                _git(fx.checkout, "branch", "personal")
                tip = fx.advance("fork", "integ", "unit")
                with _racing(fx, command, race):
                    if created:
                        self.assertTrue(fx.start()["ok"])
                    else:
                        self._refused_start(fx, "was not updated")
                self.assertEqual((fx.ref("integ"), fx.ref("personal")), (tip if created else "", fx.main))
                self.assertEqual((_git(fx.checkout, "status", "--porcelain"), _locks(fx)), ("", []))

    def test_a_checkout_still_running_in_any_worktree_refuses_at_once(self) -> None:
        for command, linked, surface, stalled in (
            ("switch", False, "start", True), ("checkout", True, "start", True), ("checkout", False, "owner", True),
            ("switch", True, "owner", True), ("switch", False, "start", False), ("checkout", True, "owner", False),
        ):
            with self.subTest(command=command, linked=linked, surface=surface, stalled=stalled), _flow() as fx:
                ws = fx.start("Mine", integration_branch=None)["workstream"]
                running = _Checkout(fx, command, linked)
                self.assertTrue(running.lock.exists())
                try:
                    # A short one ends while the update looks at the worktrees; a stalled one outlasts the whole request.
                    with contextlib.nullcontext() if stalled else _racing(fx, "list", running.finish):
                        if surface == "start":
                            self._refused_start(fx, "was not updated")
                        else:
                            code, res = _run("integration-branch", ws, "--set", "integ")
                            self.assertEqual((code, _trail_rows("integration_binding")), (1, []), res)
                            self.assertIn("was not updated", str(res))
                    if stalled:
                        self.assertIsNone(running.process.poll(), "the refusal did not wait for the checkout")
                        self.assertTrue(running.lock.exists(), "its lock is not ours to remove")
                finally:
                    running.finish()
                self.assertEqual((fx.ref("integ"), fx.ref("topic"), fx.ref("main")), ("", running.old, fx.main))
                self.assertEqual(_git(running.worktree, "symbolic-ref", "--short", "HEAD"), "topic")
                self.assertEqual((_git(running.worktree, "status", "--porcelain"), _locks(fx)), ("", []))
                if surface == "start":
                    self.assertTrue(fx.start()["ok"])
                else:
                    self.assertEqual(_run("integration-branch", ws, "--set", "integ")[0], 0)
                self.assertEqual((fx.ref("integ"), _git(running.worktree, "status", "--porcelain")), (running.tip, ""))

    def test_a_worktree_added_during_the_update_is_never_left_stale(self) -> None:
        cases: dict[str, tuple[Optional[str], str, bool, bool, str]] = {
            # when `git worktree add` runs, of which branch, whether it still runs at the answer, whether integ exists then,
            # what the answer says
            "no race": (None, "", False, True, ""),
            "before the request": ("", "topic", True, False, "was not updated"),
            "before the branch is locked": ("before lock", "topic", False, False, "was not updated"),
            "after the last check": ("before commit", "topic", True, False, "was not updated"),
            "after the creation, elsewhere": ("after commit", "topic", True, False, "was not updated"),
            "after the creation, unfinished": ("after commit", "integ", True, True, "was created, but a worktree was added"),
            "after the creation, finished": ("after commit", "integ", False, True, "was created, but a worktree was added"),
        }
        for surface in ("define", "owner"):
            for name, (moment, branch, stalled, created, message) in cases.items():
                with self.subTest(name, surface=surface), _flow() as fx:
                    ws = fx.start("Mine", integration_branch=None)["workstream"]
                    slow, late = _SlowCheckout(fx), fx.home / "late"

                    def add(fx: _Flow, slow: _SlowCheckout = slow, args: tuple[str, ...] = (str(late), branch),
                            stalled: bool = stalled) -> None:
                        slow.run(fx.checkout, "worktree", "add", "-q", *args)
                        if not stalled:
                            slow.finish()

                    if not stalled:
                        slow.release.touch()
                    if moment == "":
                        add(fx)
                    with _racing_move(fx, moment, add) if moment else contextlib.nullcontext():
                        ok, error = self._request(fx, surface, ws)
                    self.assertEqual((ok, fx.ref("integ")), (moment is None, slow.tip if created else ""), error)
                    self.assertIn(message, error)
                    if moment is None:
                        continue
                    if stalled:
                        slow.finish()
                    self.assertEqual((_git(late, "status", "--porcelain"), _locks(fx)), ("", []))
                    self.assertEqual((late / "unit.txt").exists(), branch == "integ")
                    self.assertTrue(self._request(fx, surface, ws)[0], "a repeated request succeeds")
                    self.assertEqual((fx.ref("integ"), _git(late, "status", "--porcelain")), (slow.tip, ""))

    def test_a_detached_worktree_added_during_the_update_takes_the_creation_back(self) -> None:
        with _flow() as fx:
            tip, late = fx.advance("fork", "integ", "unit"), fx.home / "late"
            with _racing_move(fx, "after commit", lambda fx: _git(fx.checkout, "worktree", "add", "-q", "--detach", str(late))):
                self.assertFalse(self._request(fx, "define", "")[0])
            self.assertEqual((fx.ref("integ"), _git(late, "status", "--porcelain")), ("", ""))
            self.assertTrue(self._request(fx, "define", "")[0])
            self.assertEqual((fx.ref("integ"), _git(late, "status", "--porcelain")), (tip, ""))

    def test_a_branch_moved_again_right_after_the_update_is_not_reported_as_synchronized(self) -> None:
        with _flow() as fx:
            fx.advance("fork", "integ", "unit")
            mine = _git(fx.checkout, "commit-tree", "-p", fx.main, "-m", "mine", f"{fx.main}^{{tree}}")
            for change, left, message in ((("-d", "refs/heads/integ"), "", "was not updated"),
                                          (("refs/heads/integ", mine), mine, "moved by another Git command")):
                with self.subTest(message), _racing_move(
                        fx, "after commit", lambda fx, change=change: _git(fx.checkout, "update-ref", *change)):
                    ok, error = self._request(fx, "define", "")
                self.assertEqual((ok, fx.ref("integ")), (False, left))
                self.assertIn(message, error)

    def test_a_registration_changed_after_the_remote_reads_admits_nothing(self) -> None:
        from factonio.orchestrator import integration_change
        from factonio.repos import update_repo

        def remote(fx: _Flow) -> None:
            _git(fx.checkout, "remote", "set-url", "fork", "https://github.com/me/second.git")

        def fork(fx: _Flow) -> None:
            remote(fx)
            update_repo(fx.slug, actor="cli", integration_remote="fork", integration_repo="me/second")

        resolve = integration_change.resolve_integration_head
        changes: dict[str, Any] = {
            "unchanged": None, "fork replaced": fork, "remote replaced": remote,
            "fork cleared": lambda fx: update_repo(fx.slug, actor="cli", integration_remote=None),
            "branch became the default": lambda fx: update_repo(fx.slug, actor="cli", default_branch="integ"),
            "unrelated setting": lambda fx: update_repo(fx.slug, actor="cli", max_retries=7),
        }
        for surface in ("define", "quick", "owner"):
            for name, change in changes.items():
                with self.subTest(name, surface=surface), _flow() as fx:
                    ws = fx.start("Mine", integration_branch=None)["workstream"]
                    tip = fx.advance("fork", "integ", "unit", start="main")

                    def changed(*args: Any, fx: _Flow = fx, change: Any = change) -> Any:
                        head = resolve(*args)
                        if change is not None:
                            change(fx)
                        return head

                    with mock.patch.object(integration_change, "resolve_integration_head", changed):
                        ok, error = self._request(fx, surface, ws)
                    admitted = name in ("unchanged", "unrelated setting")
                    self.assertEqual((ok, fx.ref("integ")), (admitted, tip if admitted else ""), error)
                    if not admitted:
                        self.assertRegex(error, "changed (meanwhile|since it was read)|integration fork cannot be used")

    def test_a_fork_default_changed_after_the_remote_reads_admits_nothing(self) -> None:
        from factonio.orchestrator import integration_change

        resolve = integration_change.resolve_integration_head

        def refused(fx: _Flow, surface: str, ws: str) -> None:
            before, revision = _state(fx, fx.checkout), fx.status(ws)["binding_revision"]
            for default, message in (("integ", "default branch changed meanwhile"), ("other", "default branch changed meanwhile"),
                                     (None, "default branch cannot be read")):

                def changed(*args: Any, default: Optional[str] = default) -> Any:
                    head = resolve(*args)
                    fx.fork_default = default
                    return head

                with self.subTest(default=default), mock.patch.object(integration_change, "resolve_integration_head", changed):
                    ok, error = self._request(fx, surface, ws,
                                              refusal=(409, "conflict") if default else (502, "forge_unavailable"))
                    self.assertEqual((ok, _state(fx, fx.checkout), fx.status(ws)["binding_revision"]), (False, before, revision))
                    self.assertIn(message, error)
                fx.fork_default = "trunk"

        for config, surface, source in itertools.product((GITHUB, GITLAB), ("define", "quick", "owner", "dashboard"),
                                                         ("fork", "upstream")):
            with self.subTest(forge=config["origin"], surface=surface, source=source), _flow(config) as fx:
                ws = fx.start("Mine", integration_branch=None)["workstream"]
                tip = fx.advance("fork", "integ", "unit", start="main") if source == "fork" else fx.main
                refused(fx, surface, ws)
                self.assertEqual((self._request(fx, surface, ws), fx.ref("integ")), ((True, ""), tip))
                if surface in ("owner", "dashboard"):  # repeating the binding is checked too, and clearing it needs no fork
                    refused(fx, surface, ws)
                    self.assertEqual(self._request(fx, surface, ws, repeats=True), (True, ""))
                    fx.fork_default = None
                    self.assertEqual(_run("integration-branch", ws, "--clear")[0], 0)

    def test_the_registration_cannot_change_while_a_binding_is_recorded(self) -> None:
        from factonio.repos import update_repo

        for surface in ("define", "owner"):
            with self.subTest(surface=surface), _flow() as fx:
                ws, rows = fx.start("Mine", integration_branch=None)["workstream"], []
                decision = "integration_binding" if surface == "owner" else "start_workstream"
                before = len(_trail_rows(decision))

                def update(fx: _Flow = fx, rows: list[int] = rows, decision: str = decision) -> None:
                    update_repo(fx.slug, actor="cli", default_branch="integ")
                    rows.append(len(_trail_rows(decision)))

                writer = threading.Thread(target=update)

                def begin(_: _Flow, writer: threading.Thread = writer) -> None:
                    writer.start()
                    writer.join(timeout=0.5)

                with _racing_move(fx, "before commit", begin):
                    self.assertTrue(self._request(fx, surface, ws)[0])
                writer.join(timeout=30)
                self.assertEqual(rows, [before + 1], "the update waited for the row")

    def test_a_lock_in_any_worktree_refuses_and_releases_only_our_own(self) -> None:
        for foreign in ("index.lock", "HEAD.lock", "worktrees/one/HEAD.lock", "worktrees/two/index.lock"):
            with self.subTest(foreign=foreign), _flow() as fx:
                for name in ("one", "two"):
                    _git(fx.checkout, "worktree", "add", "-q", "-b", name, str(fx.home / name))
                fx.advance("fork", "integ", "unit")
                lock = fx.checkout / ".git" / foreign
                lock.write_text("theirs", encoding="utf-8")
                self._refused_start(fx, "another Git command is at work")
                self.assertEqual((_locks(fx), lock.read_text(encoding="utf-8")), ([foreign], "theirs"))
                lock.unlink()
                self.assertTrue(fx.start()["ok"])
                self.assertEqual(_locks(fx), [])

    def test_what_changes_before_the_locks_are_held_refuses(self) -> None:
        def added(fx: _Flow) -> None:
            _git(fx.checkout, "worktree", "add", "-q", "-b", "late", str(fx.home / "late"))

        def unreadable(fx: _Flow) -> None:
            (fx.checkout / ".git" / "worktrees" / "broken").mkdir(parents=True)

        def rebasing(fx: _Flow) -> None:  # as `git rebase --update-refs` of another branch leaves it
            state = fx.checkout / ".git" / "rebase-merge"
            state.mkdir()
            (state / "update-refs").write_text(f"refs/heads/integ\n{fx.main}\n{'0' * 40}\n", encoding="utf-8")

        for name, race in (("worktree added", added), ("worktree unreadable", unreadable), ("branch in a rebase", rebasing)):
            with self.subTest(name), _flow() as fx:
                fx.advance("fork", "integ", "unit")
                with _racing(fx, "symbolic-ref", race):
                    self.assertIn("was not updated", self._request(fx, "define", "")[1])
                self.assertEqual((fx.ref("integ"), _locks(fx)), ("", []))

    def test_an_absent_branch_somebody_creates_meanwhile_is_left_alone(self) -> None:
        from factonio.repos.integration_mirror import refresh_local_mirror

        with _flow() as fx:
            mine = _git(fx.checkout, "commit-tree", "-p", fx.main, "-m", "mine", f"{fx.main}^{{tree}}")
            with _racing(fx, "update-ref", lambda fx: _git(fx.checkout, "branch", "integ", mine)):
                self.assertFalse(refresh_local_mirror(fx.checkout, "integ", fx.main).synced)
            self.assertEqual((fx.ref("integ"), _locks(fx)), (mine, []))

    def test_a_git_that_stops_answering_is_given_up_and_leaves_no_lock(self) -> None:
        from factonio.foundation.git_cli import held_ref_update

        # where Git stalls, whether the lock was held, whether the branch moved
        cases: dict[str, tuple[tuple[Any, ...], bool, bool]] = {
            "never, slow caller": (("",), True, True), "prepare": (("prepare", "before"), False, False),
            "commit, not done": (("commit", "before"), True, False), "commit, done": (("commit", "after"), True, True),
            "commit, deaf": (("commit", "before", True), True, False), "exit": (("exit",), True, True)}
        for name, (stall, locked, moved) in cases.items():
            with self.subTest(name), _flow() as fx:
                new = _git(fx.checkout, "commit-tree", "-p", fx.main, "-m", "new", f"{fx.main}^{{tree}}")
                _git(fx.checkout, "branch", "integ")
                began = time.monotonic()
                with _stalling_git(fx, *stall), held_ref_update(
                        fx.checkout, "refs/heads/integ", new, fx.main, message="m") as commit:
                    self.assertEqual(commit is not None, locked)
                    if name == "never, slow caller":
                        time.sleep(2.5)  # longer than Git may take for an answer
                    if commit is not None:
                        self.assertIs(commit(), moved)
                self.assertLess(time.monotonic() - began, 30)
                self.assertEqual(fx.ref("integ"), new if moved else fx.main)
                while _locks(fx) and time.monotonic() - began < 30:  # after a kill, Git itself still has to notice
                    time.sleep(0.05)
                self.assertEqual(_locks(fx), [])

    def test_a_lost_commit_answer_is_settled_by_the_ref_and_never_guessed(self) -> None:
        from factonio.foundation import git_cli

        read, lost = git_cli.run_git_ro, list[bool]()

        def reading(args: list[str], **kw: Any) -> Any:
            return OFFLINE if lost and args[0] == "rev-parse" else read(args, **kw)

        with _flow() as fx, mock.patch.object(git_cli, "run_git_ro", reading):
            new, third = (_git(fx.checkout, "commit-tree", "-p", fx.main, "-m", text, f"{fx.main}^{{tree}}") for text in "ab")
            zero, ref = "0" * 40, "refs/heads/integ"
            for name, old, now, broken, answer in (
                ("moved", fx.main, new, False, True), ("unmoved", fx.main, fx.main, False, False),
                ("never created", zero, "", False, False), ("somewhere else", fx.main, third, False, None),
                ("gone", fx.main, "", False, None), ("unreadable", fx.main, fx.main, True, None),
            ):
                def stopped(proc: Any, _: float, fx: _Flow = fx, now: str = now, broken: bool = broken) -> None:
                    proc.wait()
                    self._place(fx, now)
                    lost.extend([True] * broken)

                with self.subTest(name):
                    _git(fx.checkout, "update-ref", *((ref, old) if old != zero else ("-d", ref)))
                    with _stalling_git(fx, "commit", "quits"), \
                            git_cli.held_ref_update(fx.checkout, ref, new, old, message="m") as commit, \
                            mock.patch.object(git_cli, "_finish", stopped):
                        assert commit is not None
                        self.assertIs(commit(), answer)
        for broken in (False, True):
            lost.clear()
            with self.subTest(broken=broken), _flow() as fx, mock.patch.object(git_cli, "run_git_ro", reading):
                tip = fx.advance("fork", "integ", "unit")
                with _stalling_git(fx, "commit", "after"), \
                        _racing_move(fx, "before commit", lambda _, broken=broken: lost.extend([True] * broken)):
                    ok, error = self._request(fx, "define", "")
                lost.clear()
                self.assertEqual((ok, fx.ref("integ"), _locks(fx)), (not broken, tip, []), error)
                self.assertEqual("may have been created" in error, broken)
                self.assertTrue(self._request(fx, "define", "")[0], "a retry binds it where it is")

    def test_a_creation_that_cannot_be_checked_afterwards_is_reported_as_possibly_made(self) -> None:
        from factonio.repos import integration_mirror

        with _flow() as fx:
            tip = fx.advance("fork", "integ", "unit")
            failing = mock.patch.object(integration_mirror, "_git_dirs", side_effect=OSError("unreadable"))
            self.addCleanup(mock.patch.stopall)
            with _racing_move(fx, "after commit", lambda _: failing.start()):
                ok, error = self._request(fx, "define", "")
            failing.stop()
            self.assertEqual((ok, "may have been created" in error, fx.ref("integ"), _locks(fx)), (False, True, tip, []), error)
            self.assertTrue(self._request(fx, "define", "")[0])

    @staticmethod
    def _place(fx: _Flow, now: str) -> None:
        """Put ``integ`` at ``now`` past any lock, as whatever happened to an unanswered commit would leave it."""
        path = fx.checkout / ".git" / "refs" / "heads" / "integ"
        path.unlink(missing_ok=True)
        if now:
            path.write_text(f"{now}\n", encoding="utf-8")

    def test_a_checkout_git_cannot_read_is_a_conflict_not_a_server_error(self) -> None:
        from factonio.repos import integration_mirror

        def stuck(command: str, fx: _Flow, target: str) -> Any:
            def run(args: list[str], **kw: Any) -> Any:
                if args[0] == command:
                    raise subprocess.TimeoutExpired(["git", *args], 30)
                return fx.run_git(args, **kw)
            return mock.patch(target, run) if target else mock.patch.object(integration_mirror, "run_git", run)

        @contextlib.contextmanager
        def missing(fx: _Flow) -> Iterator[None]:
            aside = fx.checkout.rename(fx.home / "aside")
            try:
                yield
            finally:
                aside.rename(fx.checkout)

        cases: dict[str, tuple[Any, str, tuple[int, str]]] = {
            "checkout missing": (missing, "the registered checkout is missing", (409, "conflict")),
            "branch read timed out": (lambda fx: stuck("rev-parse", fx, "factonio.repos._run_git"), "could not be fetched",
                                      (502, "forge_unavailable")),
            "name check timed out": (lambda fx: stuck("check-ref-format", fx, ""), "could not check the name",
                                    (409, "conflict")),
        }
        for name, (broken, message, answer) in cases.items():
            with self.subTest(name), _flow() as fx:
                ws, (client, auth) = fx.start()["workstream"], _client()
                body = {"confirmed": True, "integration_branch": "integ", "binding_revision": fx.status(ws)["binding_revision"]}
                with broken(fx):
                    res = client.patch(API.format(ws), headers=auth, json=body)
                    code, out = _run("integration-branch", ws, "--set", "integ")
                self.assertEqual(code, 1, out)
                self.assertIn(message, str(out))
                self.assertIn(message, res.text)
                self.assertEqual((res.status_code, res.json()["detail"]["code"]), answer)
                self.assertNotIn(str(fx.home), res.text)
                res = client.patch(API.format(ws), headers=auth, json=body)
                self.assertEqual((res.status_code, res.json()["binding_revision"]), (200, body["binding_revision"]))
                self.assertEqual(_trail_rows("integration_binding"), [])

    def test_an_unfinished_rebase_is_seen_when_the_checkout_path_holds_a_newline(self) -> None:
        from factonio.repos.integration_mirror import refresh_local_mirror

        with _flow() as fx:
            checkout = fx.home / "main\ntwo"
            _git(fx.home, "clone", "-q", str(fx.bares["origin"]), str(checkout))
            _git(checkout, "branch", "integ")
            _git(checkout, "checkout", "-q", "--detach")
            tip = fx.advance("origin", "topic", "next")
            _git(checkout, "fetch", "-q", "origin", "topic")
            (checkout / ".git" / "rebase-merge").mkdir()
            (checkout / ".git" / "rebase-merge" / "head-name").write_text("refs/heads/integ\n", encoding="utf-8")
            done = refresh_local_mirror(checkout, "integ", tip)
            self.assertEqual((done.synced, fx.ref("integ", checkout)), (False, fx.main), done)

    def test_a_binding_cleared_while_a_build_waits_refuses_its_seed(self) -> None:
        from factonio.orchestrator import build

        for policy in ("auto", "ask"):
            with self.subTest(policy=policy), _flow(policy=policy) as fx:
                ws = fx.start()["workstream"]
                first = fx.build(ws)["branch_name"]
                count, check = len(fx.cards()), build.validate_seed_branch

                def cleared_after(*args: Any, check: Any = check, ws: str = ws, **kw: Any) -> str:
                    name = check(*args, **kw)
                    if kw["integration"] is not None:  # the owner wins the lock right after the first check
                        self.assertEqual(_run("integration-branch", ws, "--clear")[0], 0)
                    return name

                with mock.patch.object(build, "validate_seed_branch", cleared_after):
                    if policy == "ask":
                        self.assertEqual(fx.build(ws, seed_branch=first)["base_branch"], "main")
                    else:
                        with self.assertRaisesRegex(ValueError, "only supported for publish_policy 'ask'"):
                            fx.build(ws, seed_branch=first)
                        self.assertEqual(len(fx.cards()), count)

    def test_a_start_never_attaches_or_replaces_a_binding(self) -> None:
        with _flow() as fx:
            fx.start(issue_number=7)
            self._refused_start(fx, "Only the owner changes that", issue_number=7, integration_branch="other")
            fx.start(issue_number=8, integration_branch=None)
            self._refused_start(fx, "exists without an integration branch", issue_number=8)

    def test_conflicting_build_terms_are_refused_before_any_card(self) -> None:
        with _flow(policy="ask") as fx:
            ws = fx.start()["workstream"]
            count = len(fx.cards())
            _git(fx.checkout, "branch", "feat/other")
            for kw in ({"base_branch": "main"}, {"stack_parent_pr": 4}, {"base_branch": "integ", "stack_parent_pr": 4},
                       {"seed_branch": "feat/other"}, {"seed_branch": "integ"}):
                with self.subTest(kw=kw), self.assertRaises(ValueError):
                    fx.build(ws, **kw)
            self.assertEqual(len(fx.cards()), count)

    def test_work_of_an_earlier_destination_is_neither_replayed_nor_continued(self) -> None:
        with _flow(policy="ask") as fx:
            ws = fx.start()["workstream"]
            old = fx.build(ws, idempotency_key="k")
            self.assertEqual(fx.build(ws, idempotency_key="k")["task_id"], old["task_id"])
            fx.finish(old["task_id"], repo="acme/app", branch=old["branch_name"], base_branch="integ", head_sha=fx.main)
            self.assertEqual(_run("integration-branch", ws, "--set", "next")[0], 0)
            for kw, message in (({"idempotency_key": "k"}, "use a new key"),
                                ({"seed_branch": old["branch_name"]}, "was not built for the current integration branch")):
                with self.subTest(kw=kw), self.assertRaisesRegex(ValueError, message):
                    fx.build(ws, **kw)
            self.assertEqual(_run("integration-branch", ws, "--clear")[0], 0)
            with self.assertRaisesRegex(ValueError, "use a new key"):
                fx.build(ws, idempotency_key="k")

    def test_a_changed_fork_is_unknown_until_the_owner_binds_again(self) -> None:
        from factonio.foundation.vocabulary import StateUnknown
        from factonio.repos import update_repo

        with _flow() as fx:
            ws = fx.start()["workstream"]
            _git(fx.checkout, "remote", "add", "second", "https://github.com/me/second.git")
            stale = fx.status(ws)["binding_revision"]
            update_repo(fx.slug, actor="cli", integration_remote="second", integration_repo="me/second")
            status = fx.status(ws)
            self.assertEqual((status["integration_state"], status["integration_repo"]), ("unknown", "me/second"))
            self.assertIn("fork changed", status["integration_error"])
            for call in (lambda: fx.build(ws), lambda: fx.start(mode="quick", integration_branch=None)):
                with self.assertRaises(StateUnknown):
                    call()
            client, auth = _client()
            body = {"confirmed": True, "integration_branch": None, "binding_revision": stale}
            self.assertEqual(client.patch(API.format(ws), headers=auth, json=body).status_code, 409)
            body["binding_revision"] = status["binding_revision"]
            self.assertEqual(client.patch(API.format(ws), headers=auth, json=body).status_code, 200)
            self.assertEqual(fx.status(ws)["integration_state"], "unbound")

    def test_bound_work_never_reaches_a_direct_push_or_merge(self) -> None:
        from factonio.repos import land_change, publish_pr

        with _flow() as fx:
            ws = fx.start()["workstream"]
            unit = fx.build(ws)["branch_name"]
            other = fx.start("Other", integration_branch=None)["workstream"]
            for branch in (unit, "integ"):
                for named in (ws, None, other):
                    with self.subTest(branch=branch, named=named):
                        res = publish_pr("acme/app", branch, expected_head_sha=fx.main, title="t", workstream=named)
                        self.assertEqual((res["blocked_by"], res["pushed"]), ("integration_unavailable", False), res)
            self.assertEqual(land_change("acme/app", 5, expected_head_sha=fx.main, workstream=ws)["check"],
                             "integration_unavailable")

    def test_an_unreadable_binding_still_guards_the_branch_it_named(self) -> None:
        from factonio.repos import pause_gate, publish_pr, update_repo

        def blocked(branch: str = "integ") -> Any:
            return (pause_gate.forge_pause_refusal(None, "acme/app", branch, "publishing") or {}).get("blocked_by")

        with _flow() as fx:
            ws = fx.start()["workstream"]
            self.assertEqual(_run("integration-branch", ws, "--set", "next")[0], 0)
            self.assertEqual((blocked(), blocked("next")), ("integration_unavailable",) * 2, "the former branch is its work too")
            self.assertIsNone(blocked("feat/unrelated"))
            _git(fx.checkout, "remote", "add", "second", "https://github.com/me/second.git")
            update_repo(fx.slug, actor="cli", integration_remote="second", integration_repo="me/second")
            self.assertEqual((blocked(), blocked("next")), ("state_unknown",) * 2)
            for stored in ('{"integration_branch": 7}', "not json"):
                with self.subTest(stored=stored):
                    _bind_raw(fx, ws, stored)
                    self.assertEqual((blocked(), blocked("next")), ("state_unknown", "state_unknown"))
                    res = publish_pr("acme/app", "integ", expected_head_sha=fx.main, title="t")
                    self.assertEqual((res["blocked_by"], res["pushed"]), ("state_unknown", False), res)
            _bind_raw(fx, ws, '{"integration_branch": null}')
            self.assertEqual((blocked(), blocked("next")), (None, None), "a readable clear leaves an unverified branch to the delivery gate")

    def test_one_reading_of_the_bindings_decides_the_whole_refusal(self) -> None:
        from factonio.repos import pause_gate
        from factonio.verification.delivery_target import DeliveryBinding

        cleared, lost = DeliveryBinding("unbound", "w", decision="d_1"), DeliveryBinding("unknown", "w", reason="lost")
        bound = DeliveryBinding("bound", "v", "integ", "d_2", decision="d_2")
        with _flow() as fx:
            _verified(fx, "w", branch="feat/a")
            for reads, expected in (([[cleared], [lost]], "verification_outdated"), ([[cleared, lost]], "state_unknown"),
                                    ([[bound, lost]], "state_unknown")):
                with self.subTest(reads=reads), mock.patch.object(pause_gate, "_change_bindings", side_effect=reads) as read:
                    res = pause_gate.forge_pause_refusal("w", "acme/app", "feat/a", "publishing")
                    self.assertEqual(((res or {}).get("blocked_by"), read.call_count), (expected, 1))

    def test_the_round_the_gate_reads_is_checked_whichever_workstream_recorded_it(self) -> None:
        from factonio.repos.pause_gate import forge_pause_refusal

        def blocked(named: Optional[str], change: Any) -> Any:
            action = "publishing" if isinstance(change, str) else "landing"
            return (forge_pause_refusal(named, "acme/app", change, action) or {}).get("blocked_by")

        with _flow() as fx:
            other, ws = (fx.start(title, integration_branch=None)["workstream"] for title in ("Other", "Mine"))
            fx.finish(fx.build(ws)["task_id"], repo="acme/app", branch="feat/a", pr_number=9, head_sha=fx.main)
            _git(fx.checkout, "branch", "feat/a")
            _verified(fx, other, pr_number=9)
            _verified(fx, other, branch="feat/a", head_sha=fx.main)
            for flag in (("--set", "integ"), ("--clear",)):
                self.assertEqual(_run("integration-branch", ws, *flag)[0], 0)
            for named in (ws, other, None):
                for change in (9, "feat/a"):
                    with self.subTest(named=named, change=change):
                        self.assertEqual(blocked(named, change), "verification_outdated")
            _verified(fx, ws, branch="feat/a", head_sha="b" * 40)
            self.assertEqual(blocked(None, "feat/a"), "verification_outdated", "a round of another commit proves nothing")
            self.assertEqual(blocked(None, 9), "verification_outdated", "a branch round is not the Change's round")
            _verified(fx, other, pr_number=9)
            _verified(fx, other, branch="feat/a", head_sha=fx.main)
            self.assertEqual(blocked(None, "feat/a"), "verification_outdated", "a round without passing Cards proves nothing")
            _round(fx, other, "feat/a", fx.main)
            self.assertEqual((blocked(None, 9), blocked(None, "feat/a")), (None, None))

    def test_a_named_workstream_is_judged_by_its_own_local_round(self) -> None:
        from factonio.repos.pause_gate import forge_pause_refusal

        with _flow() as fx:
            other, ws = (fx.start(title, integration_branch=None)["workstream"] for title in ("Other", "Mine"))
            _verified(fx, ws, branch="feat/a")
            for flag in (("--set", "integ"), ("--clear",)):
                self.assertEqual(_run("integration-branch", ws, *flag)[0], 0)
            _verified(fx, other, branch="feat/a")
            self.assertEqual((forge_pause_refusal(ws, "acme/app", "feat/a", "publishing") or {}).get("blocked_by"),
                             "verification_outdated")

    def test_a_round_from_before_the_change_never_counts_again(self) -> None:
        from factonio.repos.pause_gate import forge_pause_refusal, governing_binding

        with _flow() as fx:
            ws = fx.start(integration_branch=None)["workstream"]
            _git(fx.checkout, "branch", "feat/a")
            _round(fx, ws, "feat/a", fx.main)
            _verified(fx, ws, pr_number=9)
            before = governing_binding(ws, "acme/app", "feat/a").revision
            self.assertIsNone(forge_pause_refusal(ws, "acme/app", "feat/a", "publishing"))
            for flag in (("--set", "integ"), ("--clear",)):
                self.assertEqual(_run("integration-branch", ws, *flag)[0], 0)
            self.assertNotEqual(governing_binding(ws, "acme/app", "feat/a").revision, before)
            for change, action in (("feat/a", "publishing"), (9, "landing")):
                self.assertEqual((forge_pause_refusal(ws, "acme/app", change, action) or {}).get("blocked_by"),
                                 "verification_outdated")
            self.assertIsNone(forge_pause_refusal(ws, "acme/app", "feat/new", "publishing"))
            _round(fx, ws, "feat/a", fx.main)
            self.assertIsNone(forge_pause_refusal(ws, "acme/app", "feat/a", "publishing"))

    def test_only_a_newer_pass_at_the_delivered_commit_replaces_outdated_proof(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.trail import log_decision

        old, unverified = "verification_outdated", "local_verification"
        cases: dict[str, tuple[bool, Optional[tuple[int, Optional[str], int]], tuple[Any, Any]]] = {
            # binding changed, new round (commit, verdict, archived Cards), what blocks (publish, land) at the first commit
            "never changed": (False, None, (None, None)),
            "no new round": (True, None, (old, old)),
            "pending": (True, (0, None, 0), (old, old)),
            "rejected": (True, (0, "reject", 0), (old, old)),
            "passed, other commit": (True, (1, "pass", 0), ("head_drift", old)),
            "pending, archived": (True, (0, None, 2), (old, old)),
            "passed, archived": (True, (0, "pass", 2), (old, old)),
            "passed, Code Check archived": (True, (0, "pass", 1), (old, old)),
            "never changed, rejected": (False, (0, "reject", 0), (unverified, None)),
            "passed": (True, (0, "pass", 0), (None, None)),
        }
        for name, (changed, new, expected) in cases.items():
            with self.subTest(name), _flow(SAMPLE) as fx:
                ws = fx.start("Mine", integration_branch=None)["workstream"]
                fx.finish(fx.build(ws)["task_id"], repo=ask_suite.REPO, branch="feat/a", head_sha=fx.main)
                sha = _commit(fx.checkout, {"a.txt": "1"}, "one")
                _git(fx.checkout, "branch", "feat/a")
                _round(fx, ws, "feat/a", sha)
                log_decision("publish_change", workstream=ws, repo_slug=fx.slug, phase="publish", result="published", evidence={
                    "change_id": 21, "branch": "feat/a", "head_sha": sha, "repo": ask_suite.REPO, "published": True})
                if changed:
                    _attach_and_clear(ws)
                if new is not None:
                    other, verdict, archived = new
                    at = _commit(fx.checkout, {"a.txt": "2"}, "two") if other else sha
                    _git(fx.checkout, "branch", "-f", "feat/a")
                    ids = _round(fx, ws, "feat/a", at, verdict)
                    with connect_closing() as conn:
                        for card in ids[:archived]:
                            self.assertTrue(kb.archive_task(conn, card))
                for named in (ws, None):
                    self.assertEqual(_deliver("feat/a", sha, 21, named), expected, named)

    def test_a_panel_counts_only_when_it_is_newer(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.repos.pause_gate import forge_pause_refusal

        def panel(fx: _Flow, ws: str) -> None:
            lanes = []
            for vendor in ("openai", "google"):
                body = (f"- Repository: `acme/app`\n- Local branch target: `feat/a` (base=`main`, head=`{fx.main}`)\n"
                        f"- Verification panel: `vp_new001` (rigor=`high`, vendor=`{vendor}`, model=`m`)\n")
                lane = {"vendor": vendor}
                for kind in ("code", "behavior"):
                    with connect_closing() as conn:
                        lane[f"verify_{kind}_task_id"] = kb.create_task(
                            conn, title=f"[verify:{kind}] acme/app@feat/a", body=body, assignee="factonio", tenant=ws,
                            skills=[f"factonio:verify-{kind}"])
                    _complete(lane[f"verify_{kind}_task_id"], "pass")
                lanes.append(lane)
            _verified(fx, ws, branch="feat/a", base_branch="main", head_sha=fx.main, panel_id="vp_new001", panel_lanes=lanes)

        for newer in (True, False):
            with self.subTest(newer=newer), _flow() as fx:
                ws = fx.start(integration_branch=None)["workstream"]
                _git(fx.checkout, "branch", "feat/a")
                (_round(fx, ws, "feat/a", fx.main) if newer else panel(fx, ws))
                self.assertIsNone(forge_pause_refusal(ws, "acme/app", "feat/a", "publishing"))
                _attach_and_clear(ws)
                if newer:
                    panel(fx, ws)
                res = forge_pause_refusal(ws, "acme/app", "feat/a", "publishing") or {}
                self.assertEqual(res.get("blocked_by"), None if newer else "verification_outdated")

    def test_mechanical_checks_count_only_for_exactly_this_target(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.repos.pause_gate import forge_pause_refusal

        passing = {"ran": True, "ok": True, "hooks_ok": True}
        for name, target, expected in (("passing", {}, None), ("failing", {"mechanical_checks_receipt": {**passing, "ok": False}}, 1),
                                       ("other commit", {"head_sha": "b" * 40}, 1), ("other base", {"base_branch": "next"}, 1),
                                       ("Behavior Check named", {"verify_behavior_task_id": "t_gone"}, 1)):
            with self.subTest(name), _flow() as fx:
                ws = fx.start(integration_branch=None)["workstream"]
                _git(fx.checkout, "branch", "feat/a")
                _round(fx, ws, "feat/a", fx.main)
                _attach_and_clear(ws)
                code, behavior = seed_local_verification("acme/app", "feat/a", fx.main, workstream=ws)
                with connect_closing() as conn:
                    self.assertTrue(kb.archive_task(conn, behavior))
                _verified(fx, ws, **{"branch": "feat/a", "base_branch": "main", "head_sha": fx.main, "verify_code_task_id": code,
                                     "blackbox_mode": "mechanical_only", "mechanical_checks_receipt": passing, **target})
                res = forge_pause_refusal(ws, "acme/app", "feat/a", "publishing") or {}
                self.assertEqual(res.get("blocked_by"), expected and "verification_outdated")

    def test_a_change_republished_at_a_newer_commit_lands_on_that_commits_proof(self) -> None:
        from factonio.repos.pause_gate import forge_pause_refusal
        from factonio.trail import log_decision

        with _flow() as fx:
            ws = fx.start(integration_branch=None)["workstream"]
            shas = [fx.main, _commit(fx.checkout, {"a.txt": "1"}, "one")]
            _git(fx.checkout, "branch", "feat/a")
            _round(fx, ws, "feat/a", shas[0])
            _attach_and_clear(ws)
            for sha in shas:
                log_decision("publish_change", workstream=ws, repo_slug=fx.slug, phase="publish", result="published",
                             evidence={"change_id": 9, "branch": "feat/a", "head_sha": sha})
            _round(fx, ws, "feat/a", shas[1])
            for head, blocked in ((shas[0], "verification_outdated"), (shas[1], None), (None, None)):
                with self.subTest(head=head):
                    res = forge_pause_refusal(ws, "acme/app", 9, "landing", head=head)
                    self.assertEqual((res or {}).get("blocked_by"), blocked)

    def test_a_branch_known_only_from_its_verification_is_still_judged(self) -> None:
        from factonio.repos import publish_pr

        for recorded in (True, False):
            with self.subTest(recorded=recorded), _flow(SAMPLE) as fx:
                ws = fx.start(integration_branch=None)["workstream"]
                _git(fx.checkout, "branch", "feat/a")
                if recorded:
                    _round(fx, ws, "feat/a", fx.main)
                else:
                    seed_local_verification(ask_suite.REPO, "feat/a", fx.main, workstream=ws)
                self.assertIsNone(_deliver("feat/a", fx.main, 21, None)[0])
                self.assertEqual(_run("integration-branch", ws, "--set", "integ")[0], 0)
                res = publish_pr(ask_suite.REPO, "feat/a", expected_head_sha=fx.main, title="t")
                self.assertEqual((res["blocked_by"], res["workstream"]), ("integration_unavailable", ws))
                self.assertEqual(_run("integration-branch", ws, "--clear")[0], 0)
                self.assertEqual(_deliver("feat/a", fx.main, 21, None)[0], "verification_outdated")
                _round(fx, ws, "feat/a", fx.main)
                self.assertIsNone(_deliver("feat/a", fx.main, 21, None)[0])

    def test_a_build_queued_before_the_attach_can_no_longer_push(self) -> None:
        from factonio.config.config import list_repos, write_repos_store

        writes = ("git push -u origin HEAD", "gh pr create --base main --fill", "glab mr create --fill")
        for surface, policy in (("cli", "auto"), ("dashboard", "auto"), ("cli", "ask"), ("dashboard", "ask")):
            with self.subTest(surface=surface, policy=policy), _flow(policy=policy) as fx:
                store = list_repos()
                store[fx.slug]["has_required_checks"] = True
                write_repos_store(store)
                ws, other = (fx.start(title, integration_branch=None)["workstream"] for title in ("Mine", "Other"))
                old, free = fx.build(ws)["task_id"], fx.build(other)["task_id"]
                self.assertEqual("gh pr create" in fx.card(old).body, policy == "auto")
                self.assertEqual(_worker_calls(old, ws, *writes), [None] * 3)
                _attach(fx, ws, surface)
                for message in _worker_calls(old, ws, *writes):
                    self.assertIn("bound to integration branch 'integ'", message or "")
                    self.assertIn("stay local-only", message or "")
                    self.assertIn('reason "integration_branch: <branch>@<sha>"', message or "")
                self.assertEqual(_worker_calls(old, ws, "git commit -qm x && git log -1", "gh pr view 7"), [None, None])
                self.assertEqual(_worker_calls(free, other, *writes), [None] * 3, "a never-bound Workstream delivers directly")
                new = fx.card(fx.build(ws, "two")["task_id"])
                self.assertEqual((new.completion_contract, "gh pr create" in new.body), ("local-only", False))
                _bind_raw(fx, ws, '{"integration_branch": 7}')
                for message in _worker_calls(old, ws, *writes):
                    self.assertIn("state_unknown", message or "")
                _bind_raw(fx, ws, '{"integration_branch": null}')
                self.assertEqual(_worker_calls(old, ws, *writes), [None] * 3, "a cleared Workstream delivers directly again")

    def test_verification_cards_without_a_recorded_round_do_not_outlive_a_change(self) -> None:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        from factonio.repos import publish_pr
        from factonio.repos.pause_gate import forge_pause_refusal
        from factonio.repos.publish_verify import local_verification_refusal, verify_state_outcome

        def blocked(named: Optional[str], change: Any) -> Any:
            action = "publishing" if isinstance(change, str) else "landing"
            return (forge_pause_refusal(named, "acme/app", change, action) or {}).get("blocked_by")

        with _flow() as fx:
            other, ws = (fx.start(title, integration_branch=None)["workstream"] for title in ("Other", "Mine"))
            fx.finish(fx.build(ws)["task_id"], repo="acme/app", branch="feat/a", pr_number=9, head_sha=fx.main)
            for branch in ("feat/a", "feat/new"):
                _git(fx.checkout, "branch", branch)
            seed_local_verification("acme/app", "feat/a", fx.main, workstream=ws)
            with connect_closing() as conn:
                numbered = [kb.create_task(conn, title=f"[verify:{kind}] acme/app#9", body="- Pull Request: `acme/app#9`\n",
                                           assignee="factonio", tenant=ws, skills=[f"factonio:verify-{kind}"])
                            for kind in ("code", "behavior")]
            for card in numbered:
                _complete(card, "pass")
            for named in (ws, None):
                self.assertEqual((blocked(named, "feat/a"), blocked(named, 9)), (None, None))
            for flag in (("--set", "integ"), ("--clear",)):
                self.assertEqual(_run("integration-branch", ws, *flag)[0], 0)
            self.assertIsNone(local_verification_refusal("acme/app", "feat/a", fx.main, "main", ws)[0], "the gate still accepts them")
            outcome = verify_state_outcome("acme/app", 9, head_sha=fx.main)
            self.assertEqual((outcome.refusal, outcome.untracked), (None, False))
            _verified(fx, other, branch="feat/a", head_sha=fx.main)  # another Workstream's round names none of these Cards
            for named in (ws, None):
                self.assertEqual((blocked(named, "feat/a"), blocked(named, 9)), ("verification_outdated",) * 2)
                res = publish_pr("acme/app", "feat/a", expected_head_sha=fx.main, title="t", workstream=named)
                self.assertEqual((res["blocked_by"], res["pushed"]), ("verification_outdated", False), res)
            self.assertIsNone(blocked(ws, "feat/new"), "never verified: the delivery gate itself decides")
            code, behavior = seed_local_verification("acme/app", "feat/a", fx.main, workstream=ws)
            _verified(fx, ws, branch="feat/a", head_sha=fx.main, verify_code_task_id=code, verify_behavior_task_id=behavior)
            self.assertIsNone(blocked(ws, "feat/a"), "a fresh round counts")

    def test_the_dashboard_route_fails_closed_with_safe_details(self) -> None:
        with _flow() as fx:
            ws = fx.start()["workstream"]
            client, auth = _client()
            good = {"confirmed": True, "integration_branch": "next", "binding_revision": fx.status(ws)["binding_revision"]}
            url, rows = API.format(ws), len(_trail_rows("integration_binding"))
            missing = {k: v for k, v in good.items() if k != "integration_branch"}
            for body, code in (({**good, "confirmed": "true"}, 422), (missing, 422), ({**good, "extra": 1}, 422), ([], 422),
                               ({**good, "integration_branch": 7}, 422), ({**good, "integration_branch": "a..b"}, 422),
                               ({**good, "integration_branch": "main"}, 422), ({**good, "binding_revision": None}, 422),
                               ({**good, "binding_revision": "r_old"}, 409),
                               ({**good, "integration_branch": "integ", "binding_revision": "r_old"}, 409)):
                with self.subTest(body=body):
                    self.assertEqual(client.patch(url, headers=auth, json=body).status_code, code)
            self.assertEqual(client.patch(API.format("app-none"), headers=auth, json=good).status_code, 404)
            self.assertIn(client.patch(url, json=good).status_code, (401, 403))
            fx.offline = {"fork"}
            res = client.patch(url, headers=auth, json=good)
            self.assertEqual(res.status_code, 502, res.text)
            fx.offline = set()
            for leak in (SECRET, str(fx.home), "Traceback"):
                self.assertNotIn(leak, res.text)
            for origin in WORKER_ORIGINS:
                with worker_origin(origin):
                    self.assertEqual(client.patch(url, headers=auth, json=good).status_code, 403)
            self.assertEqual((len(_trail_rows("integration_binding")), fx.ref("next")), (rows, ""))
            trail = fx.home / "plugin-data" / "factonio" / "trail.db"
            trail.rename(trail.with_suffix(".gone"))
            res = client.patch(url, headers=auth, json=good)
            self.assertEqual((res.status_code, str(fx.home) in res.text, trail.exists()), (503, False, False), res.text)

    def test_a_registry_that_cannot_be_locked_answers_503_and_changes_nothing(self) -> None:
        from factonio.config.config import repos_store_lock_path

        with _flow() as fx:
            ws = fx.start("Mine", integration_branch=None)["workstream"]
            client, auth = _client()
            revision = fx.status(ws)["binding_revision"]
            body = {"confirmed": True, "integration_branch": "integ", "binding_revision": revision}
            with _unopenable(repos_store_lock_path()):
                res = client.patch(API.format(ws), headers=auth, json=body)
            message = "the repository registry cannot be locked"
            self.assertEqual((res.status_code, res.json()), (503, {"detail": {
                "ok": False, "code": "store_unavailable", "error": message, "message": message}}))
            self.assertEqual((fx.status(ws)["binding_revision"], _trail_rows("integration_binding"), fx.ref("integ")),
                             (revision, [], ""))
            res = client.patch(API.format(ws), headers=auth, json=body)
            self.assertEqual((res.status_code, fx.ref("integ")), (200, fx.main), res.text)
            [row] = _trail_rows("integration_binding")
            self.assertEqual((row["id"], row["actor"]), (res.json()["binding_revision"], "human"))

    def test_a_trail_that_cannot_be_written_leaves_no_local_branch(self) -> None:
        """Another connection holds the write lock, or the store is read-only: every surface refuses with nothing made, and the
        same change then binds the fork's newer tip."""
        from factonio import trail as trail_package

        for surface in ("dashboard", "owner", "define", "quick"):
            for fault in ("locked", "read-only") if os.geteuid() else ("locked",):  # root writes a read-only file
                with self.subTest(surface=surface, fault=fault), _flow() as fx:
                    fx.advance("fork", "integ", "first", start=fx.main)
                    ws = fx.start("Mine", integration_branch=None)["workstream"]
                    revision, (client, auth) = fx.status(ws)["binding_revision"], _client()
                    body = {"confirmed": True, "integration_branch": "integ", "binding_revision": revision}
                    before = [len(fx.cards()), len(_trail_rows("start_workstream")), 0]
                    with _unwritable_trail(fx, fault), mock.patch.object(trail_package, "_BUSY_TIMEOUT_MS", 5), \
                            mock.patch.object(trail_package, "_DURABLE_DEADLINE_S", 0.2):
                        if surface == "dashboard":
                            res = client.patch(API.format(ws), headers=auth, json=body)
                            self.assertEqual((res.status_code, res.json()["detail"]["code"]), (503, "store_unavailable"), res.text)
                            self.assertNotIn(str(fx.home), res.text)
                        elif surface == "owner":
                            code, out = _run("integration-branch", ws, "--set", "integ")
                            self.assertEqual((code, out["ok"], out["blocked_by"]), (1, False, "state_unknown"), out)
                        else:
                            with self.assertRaises(StateUnknown):
                                fx.start(**({"mode": "quick"} if surface == "quick" else {}))
                    self.assertEqual(([len(fx.cards()), len(_trail_rows("start_workstream")), len(_trail_rows("integration_binding"))],
                                      fx.status(ws)["binding_revision"], fx.ref("integ")), (before, revision, ""))
                    tip = fx.advance("fork", "integ", "second")
                    self.assertEqual((self._request(fx, surface, ws), fx.ref("integ")), ((True, ""), tip))

    def _refused_store(self, fx: _Flow, surface: str, ws: str) -> str:
        """The error of binding ``integ`` on ``surface`` when the Trail cannot keep the row."""
        if surface == "dashboard":
            client, auth = _client()
            res = client.patch(API.format(ws), headers=auth, json={
                "confirmed": True, "integration_branch": "integ", "binding_revision": fx.status(ws)["binding_revision"]})
            detail = res.json()["detail"]
            self.assertEqual((res.status_code, detail["ok"], detail["code"]), (503, False, "store_unavailable"), res.text)
            return str(detail["error"])
        if surface == "owner":
            code, out = _run("integration-branch", ws, "--set", "integ")
            self.assertEqual((code, out["ok"]), (1, False), out)
            return str(out["error"])
        with self.assertRaises((StateUnknown, ValueError)) as caught:
            fx.start(**({"mode": "quick"} if surface == "quick" else {}))
        return str(caught.exception)

    def _recorded(self, fx: _Flow, ws: str) -> list[Any]:
        return [len(fx.cards()), len(_trail_rows("start_workstream")), len(_trail_rows("integration_binding")),
                fx.status(ws)["binding_revision"], _git(fx.checkout, "for-each-ref"), _locks(fx)]

    def test_a_row_the_trail_does_not_keep_takes_its_new_local_branch_back(self) -> None:
        for surface, reflogs in itertools.product(("dashboard", "owner", "define", "quick"), ("true", "false")):
            with self.subTest(surface, reflogs=reflogs), _flow() as fx:
                _git(fx.checkout, "config", "core.logAllRefUpdates", reflogs)
                ws, made = fx.start("Mine", integration_branch=None)["workstream"], list[str]()
                first = fx.advance("fork", "integ", "first", start=fx.main)
                before = self._recorded(fx, ws)
                with _losing_row(fx, surface), _racing_move(fx, "after commit", lambda fx, made=made: made.append(fx.ref("integ"))):
                    error = self._refused_store(fx, surface, ws)
                self.assertEqual((made, self._recorded(fx, ws), "could not be safely" in error), ([first], before, False), error)
                tip = fx.advance("fork", "integ", "second")
                self.assertEqual((self._request(fx, surface, ws), fx.ref("integ")), ((True, ""), tip))
                if surface == "quick":
                    [card] = [c for c in fx.cards() if c.title.startswith("[build]")]
                    self.assertEqual((card.completion_contract, fx.ref(card.branch_name)), ("local-only", tip))

    def test_a_new_local_branch_somebody_else_took_over_is_left_and_reported(self) -> None:
        from factonio.orchestrator import integration_change

        def adopt(fx: _Flow) -> None:
            _git(fx.checkout, "worktree", "add", "-q", str(fx.home / "late"), "integ")

        def remake(fx: _Flow) -> None:
            tip = fx.ref("integ")
            _git(fx.checkout, "branch", "-q", "-D", "integ")
            _git(fx.checkout, "branch", "integ", tip)

        # what happens to the new branch, and when: before it is taken back, or before its deletion locks it
        races: dict[str, tuple[Any, str]] = {
            "adopted": (adopt, ""), "adopted during the deletion": (adopt, "before lock"), "made again": (remake, ""),
            "made again without reflogs": (remake, ""),
            "reflog lost": (lambda fx: _git(fx.checkout, "reflog", "expire", "--expire=all", "--all"), ""),
            "moved": (lambda fx: _git(fx.checkout, "update-ref", "refs/heads/integ", fx.main), ""),
            "Git at work": (lambda fx: (fx.checkout / ".git" / "index.lock").touch(), "")}
        take_back = integration_change.withdraw_local_mirror
        for name, (race, moment) in races.items():
            for surface in ("dashboard", "define"):
                with self.subTest(name, surface=surface), _flow() as fx:
                    _git(fx.checkout, "config", "core.logAllRefUpdates", str(name != "made again without reflogs").lower())
                    ws = fx.start("Mine", integration_branch=None)["workstream"]
                    tip, before = fx.advance("fork", "integ", "first"), self._recorded(fx, ws)[:4]

                    def raced(*args: Any, fx: _Flow = fx, race: Any = race, moment: str = moment) -> bool:
                        if not moment:
                            race(fx)
                        with _racing_move(fx, moment, race) if moment else contextlib.nullcontext():
                            return take_back(*args)

                    with _losing_row(fx, surface), mock.patch.object(integration_change, "withdraw_local_mirror", raced):
                        error = self._refused_store(fx, surface, ws)
                    self.assertIn("local branch 'integ', created for it, could not be safely removed", error)
                    self.assertNotIn(str(fx.home), error)
                    self.assertEqual((fx.ref("integ"), self._recorded(fx, ws)[:4]), (fx.main if name == "moved" else tip, before))
                    if race is adopt:
                        self.assertEqual(_git(fx.home / "late", "status", "--porcelain"), "")

    def test_a_refused_quick_start_keeps_a_seed_branch_somebody_took_over(self) -> None:
        from factonio.foundation.store_kanban import CardStateUnknown
        from factonio.orchestrator import integration_change, start

        def commit(fx: _Flow, seed: str) -> None:
            _git(fx.checkout, "switch", "-q", seed)
            _commit(fx.checkout, {"mine.txt": "m"}, "mine")
            _git(fx.checkout, "switch", "-q", "main")

        def adopt(fx: _Flow, seed: str) -> None:
            _git(fx.checkout, "worktree", "add", "-q", str(fx.home / "late"), seed)

        def remake(fx: _Flow, seed: str) -> None:
            _git(fx.checkout, "branch", "-q", "-D", seed)
            _git(fx.checkout, "branch", seed, "integ")

        def nothing(fx: _Flow, seed: str) -> None:
            pass

        unreadable = mock.patch.object(integration_change, "get_decision", side_effect=sqlite3.OperationalError("disk I/O error"))
        for name, race, fault, left in (
            ("committed", commit, None, "seed"), ("adopted", adopt, None, "seed"), ("made again", remake, None, "seed"),
            ("untouched", nothing, None, ""), ("Trail unreadable afterwards", nothing, unreadable, "both"),
        ):
            with self.subTest(name), _flow() as fx:
                _git(fx.checkout, "config", "core.logAllRefUpdates", "false")
                ws, make = fx.start("Mine", integration_branch=None)["workstream"], start.seed_bound_branch
                before, made = self._recorded(fx, ws)[:4], list[str]()

                def seeded(*args: Any, fx: _Flow = fx, make: Any = make, race: Any = race, made: list[str] = made) -> str:
                    seed = str(make(*args))
                    race(fx, seed)
                    made.extend((seed, fx.ref(seed)))
                    return seed

                with _losing_row(fx, "quick"), mock.patch.object(start, "seed_bound_branch", seeded), \
                        fault or contextlib.nullcontext(), self.assertRaises(CardStateUnknown) as caught:
                    fx.start(mode="quick")
                (seed, tip), error = made, str(caught.exception)
                self.assertEqual((self._recorded(fx, ws)[:4], fx.ref(seed), fx.ref("integ")),
                                 (before, tip if left else "", fx.main if left == "both" else ""))
                self.assertIn({"": "", "seed": f"local branch '{seed}', created",
                               "both": f"local branches 'integ', '{seed}', created"}[left], error)
                self.assertEqual("could not be safely removed" in error, bool(left), error)
                self.assertNotIn(str(fx.home), error)
                again = fx.card(fx.start(mode="quick")["task_id"])
                self.assertEqual((again.completion_contract, fx.ref(again.branch_name)), ("local-only", fx.main))

    def test_a_seed_branch_git_does_not_confirm_is_taken_back_too(self) -> None:
        from factonio.repos import git_ops

        held, seeds = git_ops.held_ref_update, list[str]()

        @contextlib.contextmanager
        def unconfirmed(cwd: Path, ref: str, new: str, *args: Any, **kw: Any) -> Iterator[Any]:
            seeding = "/stack-" in ref and bool(new.strip("0"))
            with held(cwd, ref, new, *args, **kw) as commit:
                yield (lambda: seeds.append(ref) if commit() else None) if seeding else commit

        with _flow() as fx:
            before = _git(fx.checkout, "for-each-ref")
            with mock.patch.object(git_ops, "held_ref_update", unconfirmed), \
                    self.assertRaisesRegex(ValueError, "No Build was created: .* may have been created"):
                fx.start(mode="quick")
            self.assertEqual((len(seeds), _git(fx.checkout, "for-each-ref"), fx.cards()), (1, before, []))

    def test_only_a_branch_made_for_a_row_that_is_missing_is_taken_back(self) -> None:
        for surface in ("owner", "define"):
            with self.subTest("there before", surface=surface), _flow() as fx:
                ws = fx.start("Mine", integration_branch=None)["workstream"]
                _git(fx.checkout, "branch", "integ")
                before = self._recorded(fx, ws)
                with _losing_row(fx, surface):
                    self._refused_store(fx, surface, ws)
                self.assertEqual((self._recorded(fx, ws), fx.ref("integ")), (before, fx.main))
            with self.subTest("stored, then failed", surface=surface), _flow() as fx:
                ws = fx.start("Mine", integration_branch=None)["workstream"]

                def failing(row: Any) -> None:
                    if row["decision"] != "integration_lookup":  # the row asked for, not the lookup before it
                        raise StateUnknown("later")

                with mock.patch("factonio.trail.decisions._notify_written", failing):
                    self._refused_store(fx, surface, ws)
                self.assertEqual((fx.ref("integ"), len(_trail_rows("integration_binding")), len(_trail_rows("start_workstream"))),
                                 (fx.main, int(surface == "owner"), 1 + (surface == "define")))
            with self.subTest("unreadable afterwards", surface=surface), _flow() as fx:
                ws = fx.start("Mine", integration_branch=None)["workstream"]
                with _losing_row(fx, surface), mock.patch("factonio.orchestrator.integration_change.get_decision",
                                                          side_effect=sqlite3.OperationalError("disk I/O error")):
                    self.assertIn("Nothing was confirmed as recorded", self._refused_store(fx, surface, ws))
                self.assertEqual(fx.ref("integ"), fx.main)

    def test_a_refused_local_branch_records_no_change(self) -> None:
        with _flow() as fx:
            ws = fx.start("Mine", integration_branch=None)["workstream"]
            revision = fx.status(ws)["binding_revision"]
            with _racing_move(fx, "before lock", lambda fx: _git(fx.checkout, "branch", "integ/inner")):
                self.assertFalse(self._request(fx, "dashboard", ws)[0])
            self.assertEqual((fx.status(ws)["binding_revision"], fx.ref("integ")), (revision, ""))

    def test_a_worker_or_an_agent_tool_never_changes_a_binding(self) -> None:
        from factonio.trail import log_decision

        with _flow() as fx:
            ws = fx.start()["workstream"]
            for change in (("--set", "next"), ("--clear",)):
                with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_probe"}):
                    code, res = _run("integration-branch", ws, *change)
                self.assertEqual((code, res["ok"]), (1, False))
                self.assertIn("owner-only", res["error"])
            with self.assertRaisesRegex(ValueError, "reserved"):
                log_decision(" Integration_Binding ", workstream=ws, evidence={"integration_branch": None}, reject_reserved=True)
            self.assertEqual(ask_suite._tool("factonio_log_decision")(
                {"decision": "integration_binding", "workstream": ws, "why": "x"})["ok"], False)
            self.assertEqual(fx.status(ws)["integration_state"], "bound")

    def test_concurrent_changes_from_one_revision_record_one(self) -> None:
        from factonio.orchestrator.integration_change import IntegrationRefused, change_integration_branch

        with _flow() as fx:
            ws = fx.start()["workstream"]
            revision, barrier, out = fx.status(ws)["binding_revision"], threading.Barrier(2), []

            def change(branch: str) -> None:
                barrier.wait()
                try:
                    out.append(change_integration_branch(ws, branch, actor="cli", binding_revision=revision)["changed"])
                except IntegrationRefused as exc:
                    out.append(exc.kind)

            threads = [threading.Thread(target=change, args=(name,)) for name in ("left", "right")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(sorted(map(str, out)), ["True", "conflict"])
            self.assertEqual(len(_trail_rows("integration_binding")), 1)

    def test_an_unknown_workstream_status_is_not_reported_as_unbound(self) -> None:
        with _flow() as fx:
            status = fx.status("app-nobody")
            self.assertEqual((status["integration_state"], status["integration_branch"]), ("unknown", None))
            self.assertNotIn("integration_state", fx.status(""))


if __name__ == "__main__":
    unittest.main()
