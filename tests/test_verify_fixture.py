"""The disposable Verify fixture session (`tools/verify_fixture.py`, #597): its pure admission policy, isolated
environment and route allowlist, the real foreground session driven over HTTP against synthetic protected Hermes trees
(populated reads, 401 versus the Dashboard's own owner-only 403, concurrent runs, signal teardown, refusals and a
deny-all fence with no fallback, each comparing the protected inventory), and its discovery from the Behavior brief
and the Verify skills. Every protected tree is synthetic: no test aims at a real Hermes home."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
import re
import secrets
import select
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Iterator, Optional
from unittest import mock

from tests._env import PLUGIN_ROOT, profile_free_temp_root

if str(PLUGIN_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT / "src"))

from factonio.foundation.validators import validate_workstream_slug  # noqa: E402

TOOL = PLUGIN_ROOT / "tools" / "verify_fixture.py"
_spec = importlib.util.spec_from_file_location("verify_fixture_under_test", TOOL)
assert _spec is not None and _spec.loader is not None
vf: Any = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = vf
_spec.loader.exec_module(vf)

import verify_fixture_examples as vfx  # noqa: E402  (tools/, on sys.path once the fixture module loaded)
import verify_fixture_seed as vfs  # noqa: E402

WORKER_KEYS = ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKSPACE", "HERMES_PROFILE", "HERMES_DELEGATED_CHILD_CONTEXT")


def _facts(spelled: str, chain: tuple[tuple[int, int], ...] = ((1, 1),), **kw: Any) -> Any:
    here = vf.Place("parent", spelled, kw.pop("resolved", spelled), chain[0] if chain else None)
    return vf.ParentFacts(here, kw.get("traversal", False), kw.get("is_dir", True), kw.get("trusted", True), chain)


NO_FENCE = vf.Fence("", "/fence", ())


class TestAdmissionPolicy(unittest.TestCase):
    def test_workstreams_default_validate_and_refuse_duplicates_invalid_and_too_many(self):
        self.assertEqual(vf.admit_workstreams([], validate_workstream_slug), ["verify-demo"])
        self.assertEqual(vf.admit_workstreams(["a", "b.c"], validate_workstream_slug), ["a", "b.c"])
        for names, needle in ((["a", "a"], "duplicate"), (["bad..x"], "invalid"), (["x/y"], "invalid"),
                              ([""], "invalid"), ([f"w{i}" for i in range(vf.MAX_WORKSTREAMS + 1)], "at most")):
            with self.subTest(names=names[:2]), self.assertRaisesRegex(vf.Refused, needle):
                vf.admit_workstreams(names, validate_workstream_slug)

    def test_parent_at_or_inside_a_protected_place_by_spelling_resolution_or_identity_is_unsafe(self):
        live = vf.Place("root Hermes home", "/u/.hermes", "/data/u/.hermes", (7, 70))
        cases = {
            "spelled inside": _facts("/u/.hermes/profiles/w/cache"),
            "the root itself": _facts("/u/.hermes"),
            "resolved inside": _facts("/elsewhere/alias", resolved="/data/u/.hermes/sub"),
            "same identity": _facts("/mnt/bind", chain=((9, 9), (7, 70), (1, 1))),
        }
        for label, parent in cases.items():
            with self.subTest(label), self.assertRaisesRegex(vf.Refused, "^unsafe"):
                vf.admit_parent(parent, [live], NO_FENCE)
        vf.admit_parent(_facts("/u/.hermes-other"), [live], NO_FENCE)  # a sibling prefix is not inside
        vf.admit_parent(_facts("/u"), [live], NO_FENCE)  # an ancestor gets a fresh child, never the home

    def test_unresolvable_traversal_missing_and_untrusted_parents_are_refused(self):
        unknown = vf.Place("delegated root", "/x", None, None)
        for parent, protected, needle in (
            (_facts("/p", traversal=True), [], "unsafe"), (_facts("/p", resolved=None), [], "unsafe"),
            (_facts("/p", is_dir=False), [], "not an existing directory"), (_facts("/p", trusted=False), [], "unsafe"),
            (_facts("/p"), [unknown], "unsafe: the protected delegated root"),
        ):
            with self.subTest(needle=needle), self.assertRaisesRegex(vf.Refused, needle):
                vf.admit_parent(parent, protected, NO_FENCE)

    def test_a_pinned_board_outside_the_kept_fence_is_unsafe(self):
        pin = vf.Place("HERMES_KANBAN_DB", "/other/kanban.db", "/other/kanban.db", None)
        with self.assertRaisesRegex(vf.Refused, "unsafe: the pinned board"):
            vf.admit_parent(_facts("/p"), [], vf.Fence("/u/.hermes", "/u/.hermes", (pin,)))
        vf.admit_parent(_facts("/p"), [], vf.Fence("/other", "/other", (pin,)))
        vf.admit_parent(_facts("/p"), [], vf.Fence("1", None, (pin,)))  # a deny-all fence covers every board

    def test_root_above_a_named_profile_and_every_pinned_store_are_protected(self):
        env = {"HERMES_HOME": "/r/.hermes/profiles/w", "HERMES_KANBAN_DB": "/pins/b/kanban.db", "HOME": "/h",
               "HERMES_DELEGATED_CHILD_CONTEXT": "/fenced", "HERMES_KANBAN_WORKSPACES_ROOT": "/ws"}
        spelled = {p.spelled for p in vf.protected_places(env, "/pw")}
        self.assertTrue({"/r/.hermes/profiles/w", "/r/.hermes", "/pins/b/kanban.db", "/pins/b", "/h/.hermes",
                         "/pw/.hermes", "/fenced", "/ws"} <= spelled, spelled)
        self.assertEqual(vf.fence_facts(env, vf.protected_places(env, "/pw")).root, "/fenced")
        unfenced = {k: v for k, v in env.items() if k != "HERMES_DELEGATED_CHILD_CONTEXT"}
        self.assertEqual(vf.fence_facts(unfenced, vf.protected_places(unfenced, "/pw")).root, "/r/.hermes")

    def test_isolated_env_keeps_worker_identity_and_fence_and_moves_every_store(self):
        live = [vf.Place("root Hermes home", "/u/.hermes", "/u/.hermes", None)]
        env = {"HERMES_KANBAN_TASK": "t_1", "HERMES_KANBAN_WORKSPACE": "/u/.hermes/kanban/workspaces/t_1",
               "HERMES_DELEGATED_CHILD_CONTEXT": "/u/.hermes", "HERMES_KANBAN_DB": "/u/.hermes/kanban.db",
               "HERMES_HOME": "/u/.hermes/profiles/factonio", "HERMES_SESSION_ID": "s", "HERMES_KANBAN_HOME": "/k",
               "HERMES_OTHER_DIR": "/u/.hermes/x", "HERMES_QUIET": "1", "PATH": "/u/.hermes/bin:/usr/bin",
               "TMPDIR": "/u/.hermes/profiles/factonio/cache/scratch", "HERMES_PROFILE_NAME": "owner"}
        out = vf.isolated_env(env, Path("/run"), live, vf.Fence("/u/.hermes", "/u/.hermes", ()))
        for key in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKSPACE", "HERMES_DELEGATED_CHILD_CONTEXT", "PATH",
                    "HERMES_QUIET"):
            self.assertEqual(out[key], env[key], key)
        for key in ("HERMES_KANBAN_DB", "HERMES_SESSION_ID", "HERMES_KANBAN_HOME", "HERMES_OTHER_DIR",
                    "HERMES_PROFILE_NAME"):
            self.assertNotIn(key, out)
        self.assertEqual((out["HERMES_HOME"], out["HOME"], out["TMPDIR"], out["HERMES_PROFILE"]),
                         ("/run/hermes", "/run/home", "/run/tmp", "factonio"))
        self.assertTrue(all(out[k].startswith("/run/") for k in ("XDG_CACHE_HOME", "HERMES_KANBAN_WORKSPACES_ROOT")))
        bare = vf.isolated_env({}, Path("/run"), live, vf.Fence("", "/u/.hermes", ()))
        self.assertEqual(bare["HERMES_DELEGATED_CHILD_CONTEXT"], "/u/.hermes")  # fence added on the protected root
        self.assertEqual(vf.isolated_env({}, Path("/run"), [], vf.Fence("", None, ()))[
            "HERMES_DELEGATED_CHILD_CONTEXT"], "1")

    def test_only_the_documented_routes_are_served(self):
        p = vf.API_PREFIX
        for method, path in (("GET", "/status"), ("GET", "/cards"), ("GET", "/trail"), ("GET", "/v2/workstreams"),
                             ("GET", "/v2/workstreams/w"), ("GET", "/v2/inbox"), ("GET", "/v2/inbox/x-0"),
                             ("POST", "/workstreams/w/pause"),
                             ("POST", "/workstreams/w/resume"), ("GET", "/v2/resources"), ("PUT", "/v2/resources"),
                             ("POST", "/countersign"), ("POST", "/repos/w/harness/approve"),
                             ("POST", "/v2/trail/decisions")):
            self.assertTrue(vf.route_allowed(method, p + path), path)
        for method, path in (("POST", p + "/status"), ("GET", p + "/doctor"), ("POST", p + "/workstreams/w/done"),
                             ("POST", p + "/trail/decisions"), ("GET", p + "/v2/workstreams/w/x"), ("GET", "/docs"),
                             ("GET", p + "/workstreams/w/pause"), ("GET", p), ("POST", p + "/v2/inbox"),
                             ("POST", p + "/v2/inbox/x-0/recheck"), ("GET", p + "/v2/inbox/x-0/recheck"),
                             ("POST", p + "/v2/resources"),
                             ("PUT", p + "/v2/resources/x"), ("GET", p + "/countersign"),
                             ("POST", p + "/land-change"),
                             ("POST", p + "/repos/w/harness/audit"), ("POST", p + "/repos/a/b/harness/approve"),
                             ("GET", p + "/v2/trail/decisions"), ("POST", p + "/publish-change")):
            self.assertFalse(vf.route_allowed(method, path), path)

    def test_default_parent_is_the_user_cache_else_the_user_home(self):
        with tempfile.TemporaryDirectory(dir=profile_free_temp_root()) as tmp:
            self.assertEqual(vf.default_parent(tmp), tmp)
            os.mkdir(os.path.join(tmp, ".cache"))
            self.assertEqual(vf.default_parent(tmp), os.path.join(tmp, ".cache"))


class TestFilesystemFacts(unittest.TestCase):
    def test_aliases_equivalent_spellings_and_symlinks_into_a_protected_home_are_unsafe(self):
        with tempfile.TemporaryDirectory(dir=profile_free_temp_root()) as tmp:
            base = Path(tmp)
            live = base / "u" / ".hermes" / "profiles" / "factonio"
            (live / "cache").mkdir(parents=True)
            (base / "alias").symlink_to(base / "u" / ".hermes")
            (base / "ok").mkdir(mode=0o700)
            protected = vf.protected_places({"HERMES_HOME": str(live)}, str(base / "pw"))
            for raw in (f"{base}/alias/profiles", f"{base}//u/./.hermes", str(live / "cache"),
                        f"{base}/ok/../u/.hermes"):
                with self.subTest(raw=raw), self.assertRaisesRegex(vf.Refused, "^unsafe"):
                    vf.admit_parent(vf.parent_facts(raw), protected, NO_FENCE)
            vf.admit_parent(vf.parent_facts(str(base / "ok")), protected, NO_FENCE)
            os.chmod(base / "ok", 0o777)
            with self.assertRaisesRegex(vf.Refused, "writable by others"):
                vf.admit_parent(vf.parent_facts(str(base / "ok")), protected, NO_FENCE)

    def test_owned_dir_never_removes_a_substituted_entry(self):
        with tempfile.TemporaryDirectory(dir=profile_free_temp_root()) as tmp:
            parent = Path(tmp) / "parent"
            victim = Path(tmp) / "victim"
            parent.mkdir(mode=0o700)
            victim.mkdir()
            (victim / "keep").write_text("x")
            owned = vf.OwnedDir(vf.parent_facts(str(parent)), "factonio-verify-test")
            self.assertEqual(stat.S_IMODE(os.stat(owned.path).st_mode), 0o700)
            self.assertTrue(owned.intact())
            with self.assertRaises(FileExistsError):
                vf.OwnedDir(vf.parent_facts(str(parent)), "factonio-verify-test").remove()
            owned.path.rename(Path(tmp) / "moved")
            owned.path.symlink_to(victim)
            self.assertFalse(owned.intact())
            owned.remove()
            self.assertEqual((victim / "keep").read_text(), "x")
            self.assertTrue(owned.path.is_symlink())


# --- the real session -------------------------------------------------------------------------------------------

def _inventory(root: Path) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        out[rel] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and not path.is_symlink() else "d"
    return out


@contextlib.contextmanager
def _tree() -> Iterator[dict[str, Any]]:
    """A synthetic live tree (a root home with sentinel stores, a worker profile with scratch under it), a safe parent
    and a worker environment pinned to that tree, like a dispatched worker's."""
    with tempfile.TemporaryDirectory(prefix="vf-", dir=profile_free_temp_root()) as tmp:
        base = Path(tmp)
        live = base / "user" / ".hermes"
        profile = live / "profiles" / "factonio"
        scratch = profile / "cache" / "scratch"
        scratch.mkdir(parents=True)
        (live / "plugin-data" / "factonio").mkdir(parents=True)
        (live / "kanban.db").write_bytes(b"SENTINEL BOARD")
        (live / "plugin-data" / "factonio" / "trail.db").write_bytes(b"SENTINEL TRAIL")
        (profile / "config.yaml").write_text("model: owner\n")
        (base / "parent").mkdir(mode=0o700)
        (base / "alias").symlink_to(live)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HERMES_", "XDG_"))}
        env.update({"HOME": str(base / "user"), "HERMES_HOME": str(profile), "HERMES_PROFILE": "factonio",
                    "HERMES_KANBAN_DB": str(live / "kanban.db"), "HERMES_KANBAN_BOARD": "default",
                    "HERMES_KANBAN_WORKSPACES_ROOT": str(live / "kanban" / "workspaces"),
                    "HERMES_DELEGATED_CHILD_CONTEXT": str(live), "HERMES_KANBAN_TASK": "t_fixture",
                    "HERMES_KANBAN_WORKSPACE": str(base), "TMPDIR": str(scratch),
                    "XDG_CACHE_HOME": str(profile / "cache")})
        before = _inventory(live)
        yield {"base": base, "live": live, "profile": profile, "parent": base / "parent", "env": env}
        assert _inventory(live) == before, "the protected tree changed"


def _launch(test: unittest.TestCase, env: dict[str, str], *args: str) -> subprocess.Popen[str]:
    """A fixture session whose teardown is registered before anything else can fail."""
    proc = subprocess.Popen([sys.executable, "-B", str(TOOL), *args], env=env, cwd=str(PLUGIN_ROOT), text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    test.addCleanup(_reap, proc)
    return proc


def _reap(proc: subprocess.Popen[str]) -> None:
    """Stop a session a test left running: SIGTERM, then kill once graceful shutdown times out; always reap it."""
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
    proc.communicate()


def _ready(proc: subprocess.Popen[str], timeout: float = 120.0) -> dict[str, Any]:
    assert proc.stdout is not None
    readable, _, _ = select.select([proc.stdout], [], [], timeout)
    line = proc.stdout.readline() if readable else ""
    if not line:
        proc.kill()
        _, err = proc.communicate()
        raise AssertionError(f"no ready record (exit {proc.returncode}): {err}")
    return json.loads(line)


def _stop(proc: subprocess.Popen[str], sig: int = signal.SIGTERM) -> tuple[int, str, str]:
    proc.send_signal(sig)
    try:
        out, err = proc.communicate(timeout=60)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    return proc.returncode, out, err


def _header(ready: dict[str, Any]) -> str:
    return Path(ready["header_file"]).read_text(encoding="ascii").strip()


def _call(ready: dict[str, Any], path: str, header: Optional[str] = "own", body: Any = None,
          method: Optional[str] = None) -> tuple[int, Any]:
    chosen = _header(ready) if header == "own" else header
    return vf.fetch(ready["base_url"], path, chosen, None if body is None else json.dumps(body).encode(), method)


def _guarded_bytes(ready: dict[str, Any]) -> list[Optional[bytes]]:
    home = Path(ready["home"])
    paths = (home / "config.yaml", home / "plugin-data" / "factonio" / "trail.db")
    return [path.read_bytes() if path.exists() else None for path in paths]


def _snapshot(ready: dict[str, Any], ws: str) -> tuple[Any, ...]:
    cards = _call(ready, f"/cards?workstream={ws}")[1]["cards"]
    decisions = _call(ready, f"/trail?workstream={ws}")[1]["decisions"]
    detail = _call(ready, f"/v2/workstreams/{ws}")[1]
    return ([(c["id"], c["status"]) for c in cards], [(d["id"], d["decision"]) for d in decisions], detail["paused"])


def _port_closed(ready: dict[str, Any]) -> bool:
    port = int(ready["base_url"].split(":")[2].split("/")[0])
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) != 0


class _Stdout(io.StringIO):
    """Captured stdout that signals once the first complete line (the ready record) is written."""

    def __init__(self) -> None:
        super().__init__()
        self.line = threading.Event()

    def write(self, text: str) -> int:
        n = super().write(text)
        if "\n" in self.getvalue():
            self.line.set()
        return n


@contextlib.contextmanager
def _process_state(env: dict[str, str]) -> Iterator[None]:
    """Run `main` in this process under ``env``, then restore everything it changes (environment, sys.path, cwd,
    signal handlers and the cached temp dir)."""
    saved = (dict(os.environ), list(sys.path), os.getcwd(), tempfile.tempdir)
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    os.environ.clear()
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved[0])
        sys.path[:] = saved[1]
        os.chdir(saved[2])
        tempfile.tempdir = saved[3]
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def _main_in_process(env: dict[str, str], args: list[str], during: Any = None) -> tuple[int, Optional[dict], str]:
    """``vf.main(args)`` in this process: once the ready record is printed, ``during(ready)`` runs on a helper thread,
    which then sends this process SIGTERM. Returns the exit code, the ready record (None if never ready) and stderr."""
    out, err, seen, failures = _Stdout(), io.StringIO(), {}, []
    returned = threading.Event()

    def drive() -> None:
        while not out.line.wait(0.05):
            if returned.is_set():
                return
        try:
            seen["ready"] = json.loads(out.getvalue())
            if during is not None:
                during(seen["ready"])
        except BaseException as exc:  # re-raised on the main thread after teardown
            failures.append(exc)
        finally:
            os.kill(os.getpid(), signal.SIGTERM)

    helper = threading.Thread(target=drive, name="verify-fixture-test-driver", daemon=True)
    with _process_state(env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        helper.start()
        try:
            code = vf.main(args)
        finally:
            returned.set()
            helper.join(60)
    if failures:
        raise failures[0]
    return code, seen.get("ready"), err.getvalue()


class _SessionChecks:
    assertEqual: Any
    assertIn: Any
    assertIsNotNone: Any

    def _assert_populated(self, ready: dict[str, Any], names: list[str]) -> None:
        self.assertEqual(sorted(ready["cards"]), sorted(names))
        status, body = _call(ready, "/status")
        self.assertEqual((status, body["ok"]), (200, True))
        listed = _call(ready, "/v2/workstreams")[1]["workstreams"]
        self.assertEqual(sorted(w["workstream"] for w in listed), sorted(names))
        for ws in names:
            cards, decisions, paused = _snapshot(ready, ws)
            self.assertEqual((cards, [d for _, d in decisions], paused),
                             ([(ready["cards"][ws], "ready")], ["start_workstream"], False))

    def _assert_owner_only(self, ready: dict[str, Any], ws: str) -> None:
        """Every served owner-only write is the Dashboard's own 403 under the session's worker authority; the board,
        the Decision Trail, `config.yaml` and `trail.db` stay unchanged and the read-only resources board stays 200."""
        before, stored = _snapshot(ready, ws), _guarded_bytes(ready)
        self.assertIsNotNone(stored[1])
        status, board = _call(ready, "/v2/resources")
        self.assertEqual((status, sorted(board)), (200, ["error", "items", "tab"]), board)
        for action in ("pause", "resume"):
            status, body = _call(ready, f"/workstreams/{ws}/{action}", body={"confirmed": True})
            self.assertEqual(status, 403, body)
            self.assertIn("owner-only", body["detail"])
        for method, path, body in (
            ("PUT", "/v2/resources", {"resources": {"browser": 1}, "confirmed": True}),
            ("PUT", "/v2/resources", {"tab": True, "confirmed": False}),
            ("POST", "/countersign", {"repo": ws, "confirmed": True}),
            ("POST", f"/repos/{ws}/harness/approve", {"revoke": True, "confirmed": True}),
            ("POST", "/v2/trail/decisions", {"kind": "override", "workstream": ws, "why": "fixture"}),
        ):
            with self.subTest(method=method, path=path):
                status, reply = _call(ready, path, body=body, method=method)
                self.assertEqual(status, 403, reply)
                detail = reply["detail"]
                self.assertIn("owner-only", detail if isinstance(detail, str) else detail["message"])
        self.assertEqual(_snapshot(ready, ws), before)
        self.assertEqual(_guarded_bytes(ready), stored)
        self.assertEqual(_call(ready, "/v2/resources"), (200, board))

    def _assert_inbox_reads(self, ready: dict[str, Any], ws: str) -> None:
        """Block the seeded Card inside this session's own home (the in-process environment is the session's), then
        read the Inbox and the item through the fixture: 200 with the header, 401 without it, actions 404."""
        from hermes_cli import kanban_db
        from hermes_cli.kanban_db_connect import connect_closing

        self.assertEqual(_call(ready, "/v2/inbox?scope=global")[1]["items"], [])
        with connect_closing() as conn:
            self.assertTrue(kanban_db.block_task(conn, ready["cards"][ws], reason="Which cases?", kind="needs_input"))
        status, body = _call(ready, "/v2/inbox?scope=global")
        item_id = next(i["id"] for i in body["items"] if i["card_id"] == ready["cards"][ws])
        self.assertEqual((status, body["summary"]["need_you_count"]), (200, 1), body)
        status, detail = _call(ready, f"/v2/inbox/{item_id}")
        self.assertEqual((status, detail["item"]["id"]), (200, item_id), detail)
        for path in ("/v2/inbox", f"/v2/inbox/{item_id}"):
            self.assertEqual(_call(ready, path, header=None), (401, {"detail": "Unauthorized"}), path)
        for path in (f"/v2/inbox/{item_id}/recheck", f"/v2/inbox/{item_id}/reply"):
            self.assertEqual(_call(ready, path, body={})[0], 404, path)


class TestInProcess(_SessionChecks, unittest.TestCase):
    """The same session and refusals driven through `main` in this process, so coverage measures them."""

    def test_main_serves_a_ready_session_and_removes_it_on_sigterm(self):
        with _tree() as t:
            before = dict(os.environ)
            code, ready, err = _main_in_process(
                t["env"], ["--workstream", "verify-demo", "--workstream", "verify-second", "--parent", str(t["parent"])],
                during=lambda ready: (self._assert_populated(ready, ["verify-demo", "verify-second"]),
                                      self._assert_owner_only(ready, "verify-second"),
                                      self._assert_inbox_reads(ready, "verify-demo"),
                                      self.assertEqual(_call(ready, "/status", header=None)[0], 401),
                                      self.assertEqual(_call(ready, "/doctor")[0], 404)))
            self.assertEqual((code, err), (0, ""))
            assert ready is not None
            self.assertEqual(Path(ready["home"]).parent.parent.resolve(), t["parent"].resolve())
            self.assertFalse(os.path.lexists(Path(ready["home"]).parent))
            self.assertTrue(_port_closed(ready))
            self.assertEqual(list(t["parent"].iterdir()), [])
            self.assertEqual(dict(os.environ), before)

    def test_main_refusals_and_failed_setup_exit_without_side_effects(self):
        with _tree() as t:
            env, live = t["env"], t["live"]
            for case_env, args, want, needle in (
                (env, ["--parent", str(t["base"] / "alias" / "profiles")], 2, "unsafe"),
                (env, ["--parent", str(t["parent"]), "--workstream", "a", "--workstream", "a"], 2, "duplicate"),
                ({**env, "HERMES_DELEGATED_CHILD_CONTEXT": "1"}, ["--parent", str(t["parent"])], 1, "setup failed"),
            ):
                with self.subTest(args=args):
                    code, ready, err = _main_in_process(case_env, args)
                    self.assertEqual((code, ready), (want, None), err)
                    self.assertIn(needle, err)
                    self.assertEqual(list(t["parent"].iterdir()), [])
                    self.assertEqual(sorted(p.name for p in live.iterdir()), ["kanban.db", "plugin-data", "profiles"])

    def test_a_signal_or_failure_right_after_allocation_leaves_no_run_directory(self):
        real_mkdir, real_stat = os.mkdir, os.stat

        def allocate_then(after: Any) -> Any:
            def mkdir(path: Any, mode: int = 0o777, *, dir_fd: Optional[int] = None) -> None:
                real_mkdir(path, mode, dir_fd=dir_fd)
                if dir_fd is not None and str(path).startswith(vf.RUN_PREFIX):
                    after()
            return mkdir

        def failing_stat(path: Any, *a: Any, dir_fd: Optional[int] = None, **k: Any) -> Any:
            if dir_fd is not None and str(path).startswith(vf.RUN_PREFIX):
                raise PermissionError("stat refused")
            return real_stat(path, *a, dir_fd=dir_fd, **k)

        with _tree() as t:
            args = ["--parent", str(t["parent"])]
            cases = [(sig.name, allocate_then(lambda s=sig: signal.raise_signal(s)), "interrupted before the session")
                     for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)]
            cases.append(("stat", allocate_then(lambda: setattr(vf.os, "stat", failing_stat)), "setup failed"))
            for label, mkdir, needle in cases:
                with self.subTest(label), mock.patch.object(vf.os, "mkdir", mkdir), \
                        mock.patch.object(vf.os, "stat", real_stat):
                    code, ready, err = _main_in_process(t["env"], args)
                    self.assertEqual((code, ready), (1, None), err)
                    self.assertIn(needle, err)
                    self.assertEqual(list(t["parent"].iterdir()), [])

    def test_a_run_directory_moved_after_readiness_is_never_published_and_is_removed(self):
        real_check = vf.check_ready
        with _tree() as t:
            moved = t["base"] / "moved"

            def check_then_rename_parent(*a: Any) -> None:
                real_check(*a)
                t["parent"].rename(moved)

            with mock.patch.object(vf, "check_ready", check_then_rename_parent):
                code, ready, err = _main_in_process(t["env"], ["--parent", str(t["parent"])])
            self.assertEqual((code, ready), (1, None), err)
            self.assertIn("replaced during setup", err)
            self.assertEqual(list(moved.iterdir()), [])

    def test_readiness_refuses_every_unobservable_read(self):
        cards = {"w": "t_1"}
        good = {
            "/status": (200, {"ok": True}), "/v2/workstreams": (200, {"workstreams": [{"workstream": "w"}]}),
            "/cards?workstream=w": (200, {"cards": [{"id": "t_1", "status": "ready"}]}),
            "/trail?workstream=w": (200, {"decisions": [{"decision": "start_workstream"}]}),
            "/v2/workstreams/w": (200, {"paused": False}),
            **{path: (403, {"detail": "x is owner-only"}) for _, path, _ in vf.owner_only_writes("w")},
            "/v2/resources": (200, {"tab": False, "error": None, "items": []}),
            "PUT /v2/resources": (403, {"detail": {"code": "forbidden", "message": "x is owner-only"}}),
            "/v2/trail/decisions": (403, {"detail": {"code": "forbidden", "message": "Overrides are owner-only"}}),
        }
        self.assertEqual({(m, p) for m, p, _ in vf.owner_only_writes("w")}, {
            ("POST", "/workstreams/w/pause"), ("POST", "/workstreams/w/resume"), ("PUT", "/v2/resources"),
            ("POST", "/countersign"), ("POST", "/repos/w/harness/approve"), ("POST", "/v2/trail/decisions")})
        self.assertTrue(all(vf.route_allowed(m, vf.API_PREFIX + p) for m, p, _ in vf.owner_only_writes("w")))

        def fake(replies: dict[str, Any], write: Any = None) -> Any:
            def reply(base: str, path: str, header: Any = None, body: Any = None, method: Any = None) -> Any:
                if header is None:
                    return 401, None
                if method == "PUT" and path == "/v2/resources":
                    return replies["PUT /v2/resources"]
                if body is not None and write is not None:
                    write()
                return replies[path]
            return reply

        with mock.patch.object(vf, "fetch", fake(good)):
            vf.check_ready("b", "h", cards)
        with tempfile.TemporaryDirectory(dir=profile_free_temp_root()) as tmp:
            guarded = Path(tmp) / "trail.db"
            for write, needle in ((lambda: guarded.write_bytes(b"row"), "trail.db changed"),
                                  (lambda: guarded.unlink(missing_ok=True), "trail.db changed")):
                guarded.write_bytes(b"seed")
                with self.subTest(needle=needle), mock.patch.object(vf, "fetch", fake(good, write)):
                    with self.assertRaisesRegex(vf.SetupError, needle):
                        vf.check_ready("b", "h", cards, (guarded,))
        for path, reply, needle in (
            ("PUT /v2/resources", (200, {"ok": True}), "PUT /v2/resources returned 200, not"),
            ("/countersign", (404, {"detail": "Not Found"}), "POST /countersign returned 404"),
            ("/repos/w/harness/approve", (403, {"detail": "nope"}), "harness/approve returned 403, not"),
            ("/v2/trail/decisions", (201, {"ok": True}), "POST /v2/trail/decisions returned 201"),
            ("/workstreams/w/pause", (200, {"ok": True}), "pause returned 200"),
            ("/v2/resources", (404, {"detail": "Not Found"}), "GET /v2/resources returned 404"),
        ):
            with self.subTest(path=path), mock.patch.object(vf, "fetch", fake({**good, path: reply})):
                with self.assertRaisesRegex(vf.SetupError, needle):
                    vf.check_ready("b", "h", cards)
        for path, reply, needle in (
            ("/status", (200, {"ok": "yes"}), "GET /status returned 200"),
            ("/v2/workstreams", (500, None), "exactly the seeded"),
            ("/cards?workstream=w", (200, {"cards": []}), "GET /cards returned 200"),
            ("/trail?workstream=w", (403, {}), "GET /trail returned 403"),
            ("/v2/workstreams/w", (200, {"paused": True}), "without paused: false"),
        ):
            with self.subTest(path=path), mock.patch.object(vf, "fetch", fake({**good, path: reply})):
                with self.assertRaisesRegex(vf.SetupError, needle):
                    vf.check_ready("b", "h", cards)
        with mock.patch.object(vf, "fetch", lambda *a, **k: (200, {"ok": True})):
            with self.assertRaisesRegex(vf.SetupError, "without its header"):
                vf.check_ready("b", "h", cards)


class TestSession(_SessionChecks, unittest.TestCase):
    def test_help_documents_startup_requests_refusals_and_cleanup(self):
        res = subprocess.run([sys.executable, "-B", str(TOOL), "--help"], capture_output=True, text=True, timeout=60,
                             check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        for needle in ("--workstream verify-demo --workstream verify-second", "base_url", "header_file", "cards",
                       "curl -q --noproxy '*' -si -H \"@$H\" \"$B/status\"", "401", "403, owner-only", "--parent",
                       "-X PUT", "$B/v2/resources", "$B/countersign", "harness/approve", "$B/v2/trail/decisions",
                       "config.yaml", "trail.db",
                       "paused\": false", "start_workstream", "$B/v2/inbox?scope=global", "$B/v2/inbox/<item id>",
                       "Ctrl-C", "removed", "unsafe", "--seed -", "65536 bytes", "128 Cards in all",
                       "never with --workstream", "exits 2", "seeding is not owner authority", "exits 1, owner-only",
                       "--serve-only --react real", "sidebar.html?pane=480", "each action and write included) answers 404",
                       "any other HTTP method answers 501 Unsupported method", "detail answers 404",
                       "agree on its\n           head_sha and base_branch"):
            self.assertIn(needle, res.stdout)
        bodies = [json.loads(body.replace("'$W'", "verify-demo"))
                  for body in re.findall(r"--json '(\{.*?\})' \"\$B", res.stdout)]  # each a body the shell sends intact
        self.assertIn({"kind": "override", "workstream": "verify-demo", "why": "verify fixture"}, bodies)
        for name, (heading, _, reads) in vfx.EXAMPLES.items():
            self.assertIn(f"  {heading}:\n    S='{vfx.example_seed(name)}'\n", res.stdout)
            for read in reads:
                self.assertIn(read, res.stdout)
        for heading in ("(#634)", "(#642)", "(#644)", "fresh-policy refusal"):
            self.assertIn(heading, res.stdout)

    def test_concurrent_sessions_serve_populated_isolated_worker_reads_then_tear_down(self):
        t = self.enterContext(_tree())
        first = _launch(self, t["env"], "--workstream", "verify-demo", "--workstream", "verify-second",
                        "--parent", str(t["parent"]))
        second = _launch(self, t["env"], "--parent", str(t["parent"]))
        a, b = _ready(first), _ready(second)
        self._assert_populated(a, ["verify-demo", "verify-second"])
        self._assert_populated(b, ["verify-demo"])
        self.assertNotEqual(a["cards"]["verify-demo"], b["cards"]["verify-demo"])
        for ready in (a, b):
            home = Path(ready["home"])
            self.assertEqual(home.parent.parent.resolve(), t["parent"].resolve())
            self.assertFalse(home.resolve().is_relative_to(t["live"].resolve()))
            self.assertEqual(stat.S_IMODE(os.stat(ready["header_file"]).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(home.parent).st_mode), 0o700)
            self.assertTrue((home / "kanban.db").is_file())
            self.assertTrue((home / "plugin-data" / "factonio" / "trail.db").is_file())
        self.assertNotEqual((a["home"], a["base_url"], _header(a)), (b["home"], b["base_url"], _header(b)))
        for header in (None, "Authorization: Bearer invalid", _header(b)):
            status, body = _call(a, "/status", header=header)
            self.assertEqual((status, body), (401, {"detail": "Unauthorized"}), header)
        self.assertEqual(_call(a, "/doctor")[0], 404)
        self._assert_owner_only(a, "verify-second")
        self._assert_owner_only(b, "verify-demo")
        tokens = [_header(a).split()[-1], _header(b).split()[-1]]
        results = [_stop(first, signal.SIGTERM), _stop(second, signal.SIGINT)]
        for (code, out, err), ready in zip(results, (a, b), strict=True):
            self.assertEqual(code, 0, err)
            self.assertEqual(out, "")
            self.assertFalse(os.path.lexists(Path(ready["home"]).parent))
            self.assertTrue(_port_closed(ready))
            self.assertFalse([tok for tok in tokens if tok in out + err])
        self.assertEqual(list(t["parent"].iterdir()), [])

    def test_a_non_worker_invoker_still_reaches_only_worker_authority(self):
        t = self.enterContext(_tree())
        env = {k: v for k, v in t["env"].items() if k not in WORKER_KEYS and k != "HERMES_KANBAN_DB"}
        proc = _launch(self, env, "--parent", str(t["parent"]))
        self._assert_owner_only(_ready(proc), "verify-demo")
        code, _, err = _stop(proc)
        self.assertEqual(code, 0, err)
        self.assertEqual(list(t["parent"].iterdir()), [])

    def test_protected_invalid_and_deny_all_launches_fail_closed_without_side_effects(self):
        with _tree() as t:
            env, live = t["env"], t["live"]
            cases = [
                (env, ["--parent", str(t["base"] / "alias" / "profiles")], 2, "unsafe"),
                (env, ["--parent", str(t["profile"] / "cache" / "scratch")], 2, "unsafe"),
                (env, ["--parent", str(live / "plugin-data")], 2, "unsafe"),
                ({**env, "HERMES_HOME": str(live)}, ["--parent", str(live / "profiles")], 2, "unsafe"),
                (env, ["--parent", str(t["parent"]), "--workstream", "a", "--workstream", "a"], 2, "duplicate"),
                (env, ["--parent", str(t["parent"]), "--workstream", "../x"], 2, "invalid"),
                (env, ["--parent", str(t["base"] / "missing")], 2, "not an existing directory"),
                ({**env, "HERMES_DELEGATED_CHILD_CONTEXT": "1"}, ["--parent", str(t["parent"])], 1, "setup failed"),
            ]
            for case_env, args, want, needle in cases:
                with self.subTest(args=args, want=want):
                    started = time.monotonic()
                    res = subprocess.run([sys.executable, "-B", str(TOOL), *args], env=case_env, cwd=str(PLUGIN_ROOT),
                                         capture_output=True, text=True, timeout=120, check=False)
                    self.assertEqual((res.returncode, res.stdout), (want, ""), res.stderr)
                    self.assertIn(needle, res.stderr)
                    self.assertLess(time.monotonic() - started, 120)
                    self.assertEqual(list(t["parent"].iterdir()), [])
                    self.assertEqual(sorted(p.name for p in live.iterdir()), ["kanban.db", "plugin-data", "profiles"])


# --- seeded sessions (`--seed`) --------------------------------------------------------------------------------

SECRET = "s3cret-Value"
HEAD = vfx.HEAD
POLICY = vfx.REVIEWERS


def _identity(spec: str) -> tuple[str, str]:
    return vf.github_identity(spec)


def _plan(seed: Any) -> Any:
    return vfs.parse_seed(json.dumps(seed).encode(), _identity)


def _ws(name: str = "w", cards: Optional[list[Any]] = None, **extra: Any) -> dict[str, Any]:
    return {"name": name, "cards": cards if cards is not None else [], **extra}


def _card(card_id: str = "t_00000001", phase: str = "build", status: str = "ready", **extra: Any) -> dict[str, Any]:
    return {"id": card_id, "phase": phase, "status": status, **extra}


def _round(verify: dict[str, Any], **target: Any) -> dict[str, Any]:
    return _card(status="done", target={"pr_number": 9, "base_branch": "main", "head_sha": HEAD, **target},
                 verify=verify)


def _pair(code: str = "t_00000002", behavior: str = "t_00000003") -> dict[str, Any]:
    return {"code": {"id": code, "status": "done", "verdict": "pass"}, "behavior": {"id": behavior, "status": "ready"}}


def _repo_ws(cards: list[Any], reviewers: Optional[list[Any]] = None, **extra: Any) -> dict[str, Any]:
    repo = {"repo": "acme/sample", **({"specialist_reviewers": reviewers} if reviewers is not None else {})}
    return {"repos": [repo], "workstreams": [_ws(cards=cards, repo="acme/sample", **extra)]}


def _shared_change(*builds: dict[str, Any]) -> dict[str, Any]:
    """One Repository whose Workstreams ``a``, ``b``, ... each seed a done Build of PR 9 with these target fields."""
    cards = [[_card(f"t_{n:x}0000001", status="done", target={"pr_number": 9, "base_branch": "main", "head_sha": HEAD,
                                                                 **fields})] for n, fields in enumerate(builds, 1)]
    return {"repos": [{"repo": "acme/sample"}],
            "workstreams": [_ws(chr(97 + n), c, repo="acme/sample") for n, c in enumerate(cards)]}


def _bad_seeds() -> dict[str, tuple[Any, str]]:
    """label -> (seed: bytes or a JSON value, the diagnostic it must give); `SECRET` must never be echoed."""
    sha = {"pr_number": 9, "base_branch": "main", "head_sha": HEAD}
    return {
        "not JSON": (f"{{{SECRET}".encode(), "not valid JSON"),
        "not UTF-8": (b'{"workstreams": "\\xff' + bytes([0xFF]) + b'"}', "not UTF-8"),
        "too large": (b" " * (vfs.MAX_SEED_BYTES + 1), "larger than"),
        "duplicate key": (b'{"workstreams": [], "workstreams": []}', "duplicate JSON key"),
        "NaN": (b'{"workstreams": [{"name": "w", "cards": [], "x": NaN}]}', "non-finite"),
        "huge float": (b'{"workstreams": [{"name": "w", "cards": [], "x": 1e999}]}', "non-finite"),
        "root list": ([], "the seed must be a JSON object"),
        "unknown root key": ({"workstreams": [_ws()], SECRET: 1}, "an unknown field"),
        "no Workstream": ({"workstreams": []}, "1 to 8 items"),
        "nine Workstreams": ({"workstreams": [_ws(f"w{i}") for i in range(9)]}, "1 to 8 items"),
        "bad name": ({"workstreams": [_ws(f"../{SECRET}")]}, r"workstreams\[0\]\.name must be a Workstream name"),
        "name collision": ({"workstreams": [_ws("Ws"), _ws("ws")]}, "duplicates an earlier Workstream"),
        "undeclared repo": ({"workstreams": [_ws(repo="acme/sample")]}, "declared in repos"),
        "bad repo": ({"repos": [{"repo": f"{SECRET}/a/b"}], "workstreams": [_ws()]}, "a GitHub owner/name"),
        "URL repo": ({"repos": [{"repo": "https://ghe.example/a/b"}], "workstreams": [_ws()]}, "a GitHub owner/name"),
        "local repo": ({"repos": [{"repo": "local/x"}], "workstreams": [_ws()]}, "a GitHub owner/name"),
        "repo type": ({"repos": [{"repo": 7}], "workstreams": [_ws()]}, "a GitHub owner/name"),
        "repo collision": ({"repos": [{"repo": "Acme/Sample"}, {"repo": "acme/sample"}], "workstreams": [_ws()]},
                           "duplicates an earlier Repository"),
        "reviewer model": (_repo_ws([], [{**POLICY[0], "model": SECRET}]), "an unknown field"),
        "reviewer role": (_repo_ws([], [{**POLICY[0], "role": SECRET}]), "role must be one of"),
        "reviewer id": (_repo_ws([], [{**POLICY[0], "id": "Bad Id"}]), r"\.id must match"),
        "blank brief": (_repo_ws([], [{**POLICY[0], "brief": " "}]), "brief"),
        "duplicate reviewer": (_repo_ws([], [POLICY[0], POLICY[0]]), "duplicates an earlier reviewer"),
        "nine reviewers": (_repo_ws([], [{**POLICY[0], "id": f"r{i}"} for i in range(9)]), "0 to 8 items"),
        "unknown card key": ({"workstreams": [_ws(cards=[_card(body=SECRET)])]}, "an unknown field"),
        "bad card id": ({"workstreams": [_ws(cards=[_card(card_id=SECRET)])]}, "must be a Card id"),
        "bad phase": ({"workstreams": [_ws(cards=[_card(phase="ship")])]}, "phase must be one of"),
        "bad status": ({"workstreams": [_ws(cards=[_card(status=SECRET)])]}, "status must be one of"),
        "boolean status": ({"workstreams": [_ws(cards=[_card(status=True)])]}, "status must be one of"),
        "duplicate id": ({"workstreams": [_ws("a", [_card()]), _ws("b", [_card()])]}, "duplicates an earlier Card"),
        "blank title": ({"workstreams": [_ws(cards=[_card(title="  ")])]}, "non-blank string"),
        "control title": ({"workstreams": [_ws(cards=[_card(title=f"a\n{SECRET}")])]}, "control characters"),
        "barrier title": ({"workstreams": [_ws(cards=[_card(title="see holdout/s1.md")])]}, "Information Barrier"),
        "bad unit": ({"workstreams": [_ws(cards=[_card(unit=f"Bad {SECRET}")])]}, "must be a Unit slug"),
        "verdict on a Build": ({"workstreams": [_ws(cards=[_card(status="done", verdict="pass")])]},
                               "only on a done check"),
        "verdict while running": ({"workstreams": [_ws(cards=[_card(phase="verify-code", status="running",
                                                                    verdict="pass")])]}, "only on a done check"),
        "dangling parent": ({"workstreams": [_ws(cards=[_card(parents=["t_0000000f"])])]}, "earlier Cards"),
        "later parent": ({"workstreams": [_ws(cards=[_card(parents=["t_00000002"]), _card("t_00000002")])]},
                         "earlier Cards"),
        "cross-Workstream parent": ({"workstreams": [_ws("a", [_card()]), _ws("b", [_card("t_00000002",
                                                                                          parents=["t_00000001"])])]},
                                    "earlier Cards"),
        "target without repo": ({"workstreams": [_ws(cards=[_card(status="done", target=sha)])]}, "needs the"),
        "target on a Design": (_repo_ws([_card(phase="design", status="done", target=sha)]), "only on a build Card"),
        "target while ready": (_repo_ws([_card(target=sha)]), "only on a build Card"),
        "boolean PR": (_repo_ws([_card(status="done", target={**sha, "pr_number": True})]), "positive integer"),
        "zero PR": (_repo_ws([_card(status="done", target={**sha, "pr_number": 0})]), "positive integer"),
        "short head": (_repo_ws([_card(status="done", target={**sha, "head_sha": "abc"})]), "full 40- or 64-hex"),
        "PR and branch": (_repo_ws([_card(status="done", target={**sha, "branch": "f"})]), "exactly one of"),
        "branch is base": (_repo_ws([_card(status="done", target={"branch": "main", "base_branch": "main",
                                                                   "head_sha": HEAD})]), "must differ"),
        "backtick branch": (_repo_ws([_card(status="done", target={"branch": "a`b", "base_branch": "main",
                                                                    "head_sha": HEAD})]), "plain branch name"),
        "verify while running": (_repo_ws([{**_round(_pair()), "status": "running"}]), "only on a done build"),
        "verify without target": (_repo_ws([_card(status="done", verify=_pair())]), "only on a done build"),
        "code only": (_repo_ws([_round({"code": _pair()["code"]})]), "either code and behavior, or panel"),
        "panel and pair": (_repo_ws([_round({**_pair(), "panel": []})]), "either code and behavior, or panel"),
        "one panel member": (_repo_ws([_round({"panel": [{"vendor": "openai", **_pair()}]})]), "2 to 4 items"),
        "same vendor": (_repo_ws([_round({"panel": [{"vendor": "openai", **_pair()},
                                                    {"vendor": "openai", **_pair("t_00000004", "t_00000005")}]})]),
                        "duplicates an earlier panel member"),
        "unknown vendor": (_repo_ws([_round({"panel": [{"vendor": SECRET, **_pair()},
                                                       {"vendor": "openai", **_pair("t_00000004", "t_00000005")}]})]),
                           "vendor must be one of"),
        "done lane without verdict": (_repo_ws([_round({**_pair(), "code": {"id": "t_00000002", "status": "done"}})]),
                                      "required on a done lane"),
        "lane id reused": (_repo_ws([_round(_pair("t_00000001"))]), "duplicates an earlier Card"),
        "specialists without policy": (_repo_ws([_round({**_pair(), "specialists": [
            {"reviewer": "sdk", "id": "t_00000004", "status": "ready"}]})]), "each specialist reviewer"),
        "missing specialist": (_repo_ws([_round({**_pair(), "specialists": [
            {"reviewer": "sdk", "id": "t_00000004", "status": "ready"}]})], POLICY), "each specialist reviewer"),
        "reserved decision": ({"workstreams": [_ws(trail=[{"decision": "spawn_verify", "phase": "verify",
                                                           "why": "x"}])]}, "decision must be one of"),
        "dangling Trail card": ({"workstreams": [_ws(trail=[{"decision": "note", "phase": "build", "why": "x",
                                                             "card_id": "t_0000000f"}])]}, "name a Card of this"),
        "Design decision on a Build": ({"workstreams": [_ws(cards=[_card()], trail=[
            {"decision": "approve_design", "phase": "design", "why": "x", "card_id": "t_00000001"}])]},
            "records a Design decision"),
        "NUL why": ({"workstreams": [_ws(trail=[{"decision": "note", "phase": "build", "why": "a\u0000b"}])]},
                    "control characters"),
        "evidence list": ({"workstreams": [_ws(trail=[{"decision": "note", "phase": "build", "why": "x",
                                                       "evidence": [SECRET]}])]}, "must be a JSON object"),
        "deep evidence": ({"workstreams": [_ws(trail=[{"decision": "note", "phase": "build", "why": "x",
                                                       "evidence": {"a": {"b": {"c": {"d": {"e": {}}}}}}}])]},
                          "nests deeper"),
        "large evidence": ({"workstreams": [_ws(trail=[{"decision": "note", "phase": "build", "why": "x",
                                                        "evidence": {f"k{i}": "v" * 900 for i in range(5)}}])]},
                           "at most 4096 bytes"),
        "too many Cards": ({"workstreams": [_ws(f"w{n}", [_card(f"t_{n}{i:07x}") for i in range(20)])
                                            for n in range(7)]}, "more than 128 Cards"),
        "too much Trail": ({"workstreams": [_ws(trail=[{"decision": "note", "phase": "build", "why": "x"}] * 33)]},
                           "0 to 32 items"),
        "one Change, two heads": (_shared_change({}, {"head_sha": "b" * 40}),
                                  r"workstreams\[1\]\.cards names a pr_number .* another head_sha or base_branch"),
        "one Change, two bases": (_shared_change({}, {"base_branch": "dev"}), "another head_sha or base_branch"),
        "valid, then dangling": ({"workstreams": [_ws("a", [_card()]), _ws("b", [_card("t_00000002",
                                                                                       parents=["t_0000000f"])])]},
                                 r"workstreams\[1\]\.cards\[0\]\.parents"),
    }


class TestSeedContract(unittest.TestCase):
    """The pure `--seed` validator (`tools/verify_fixture_seed.py`): normalized plans and fail-closed diagnostics."""

    def test_the_worked_examples_plan_their_cards_rounds_and_receipts(self):
        rosters = vfs.parse_seed(vfx.example_seed("rosters").encode(), _identity)
        a, b = rosters.workstreams
        self.assertEqual([c.id for c in a.cards], ["t_a1000001", "t_a1000002", "t_a1000003"])
        self.assertEqual([(c.phase, c.parents, c.unit, c.target) for c in a.cards[1:]],
                         [("verify-code", ("t_a1000001",), "parser", a.cards[0].target),
                          ("verify-behavior", ("t_a1000001",), "parser", a.cards[0].target)])
        [standard] = a.rounds
        self.assertEqual((standard.code, standard.behavior, standard.panel_id), (("t_a1000002",), ("t_a1000003",), None))
        [panel] = b.rounds
        self.assertEqual((panel.vendors, panel.code, panel.behavior), (("openai", "anthropic"), (
            "t_b1000002", "t_b1000004"), ("t_b1000003", "t_b1000005")))
        self.assertRegex(panel.panel_id, r"^vp_[0-9a-f]{10}$")
        self.assertEqual(b.cards[2].title, "[verify:behavior] acme/sample#7 [panel:openai]")
        specialist = vfs.parse_seed(vfx.example_seed("specialist").encode(), _identity)
        repo = specialist.repos[0]
        self.assertEqual((repo.full, repo.slug, [r["id"] for r in repo.reviewers]), ("acme/sample", "acme-sample",
                                                                                     ["sdk", "maint"]))
        self.assertEqual(specialist.workstreams[0].rounds[0].specialists, (("sdk", "t_c1000004"), ("maint", "t_c1000005")))
        design = vfs.parse_seed(vfx.example_seed("design").encode(), _identity)
        self.assertEqual([(e.decision, e.card_id) for e in design.workstreams[1].trail], [("approve_design", "t_d2000001")])

    def test_specialist_lanes_spawn_required_first_and_local_targets_keep_their_branch(self):
        seed = _repo_ws([_round({**_pair(), "specialists": [
            {"reviewer": "maint", "id": "t_00000005", "status": "ready"},
            {"reviewer": "sdk", "id": "t_00000004", "status": "done", "verdict": "reject"}]},
            pr_number=None)], [POLICY[1], POLICY[0]])  # declared advisory first
        seed["workstreams"][0]["cards"][0]["target"] = {"branch": "feat/x", "base_branch": "main", "head_sha": HEAD.upper()}
        plan = _plan(seed)
        [ws] = plan.workstreams
        self.assertEqual([r["id"] for r in plan.repos[0].reviewers], ["maint", "sdk"])  # stored as declared
        self.assertEqual(ws.rounds[0].specialists, (("sdk", "t_00000004"), ("maint", "t_00000005")))
        self.assertEqual(ws.cards[0].target, vfs.Target(None, "feat/x", "main", HEAD))
        self.assertEqual([c.title for c in ws.cards[3:]], ["[specialist:sdk] acme/sample@feat/x",
                                                          "[specialist:maint] acme/sample@feat/x"])

    def test_every_status_and_phase_is_accepted(self):
        cards = [_card(f"t_1{i:07x}", phase=vfs.PHASES[i % len(vfs.PHASES)], status=status)
                 for i, status in enumerate(vfs.STATUSES)]
        [ws] = _plan({"workstreams": [_ws(cards=cards)]}).workstreams
        self.assertEqual([c.status for c in ws.cards], list(vfs.STATUSES))

    def test_a_change_shared_across_workstreams_keeps_one_head_while_a_retry_build_moves_its_own(self):
        a, b = _plan(_shared_change({}, {})).workstreams
        self.assertEqual((vfs.pr_builds(a)[9].target, vfs.pr_builds(b)[9].id), (vfs.pr_builds(b)[9].target, "t_20000001"))
        retry = _shared_change({}, {})
        retry["workstreams"][0]["cards"].append(_card("t_10000002", status="done", target={
            "pr_number": 9, "base_branch": "main", "head_sha": "c" * 40}))
        with self.assertRaisesRegex(vfs.SeedError, "another head_sha"):  # b disagrees with a's newest Build
            _plan(retry)
        retry["workstreams"] = retry["workstreams"][:1]  # within one Workstream the newest Build is the head
        self.assertEqual(vfs.pr_builds(_plan(retry).workstreams[0])[9].target.head_sha, "c" * 40)
        other = _shared_change({}, {})
        other["repos"].append({"repo": "acme/other"})
        other["workstreams"][1]["repo"] = "acme/other"
        _plan({**other, "workstreams": [other["workstreams"][0], {**other["workstreams"][1], "cards": [
            _card("t_20000001", status="done", target={"pr_number": 9, "base_branch": "dev", "head_sha": "d" * 40})]}]})

    def test_invalid_seeds_are_refused_naming_the_field_never_the_value(self):
        for label, (seed, needle) in _bad_seeds().items():
            raw = seed if isinstance(seed, bytes) else json.dumps(seed).encode()
            with self.subTest(label), self.assertRaisesRegex(vfs.SeedError, needle) as caught:
                vfs.parse_seed(raw, _identity)
            self.assertNotIn(SECRET, str(caught.exception))
            self.assertNotIn(SECRET.lower(), str(caught.exception))


def _seeded_main(test: unittest.TestCase, t: dict[str, Any], seed: str, during: Any, env: Optional[dict] = None
                 ) -> dict[str, Any]:
    code, ready, err = _main_in_process(env or t["env"], ["--seed", seed, "--parent", str(t["parent"])],
                                        during=during)
    test.assertEqual((code, err), (0, ""))
    assert ready is not None
    test.assertFalse(os.path.lexists(Path(ready["home"]).parent))
    test.assertEqual(list(t["parent"].iterdir()), [])
    return ready


def _trail(ready: dict[str, Any], ws: str) -> list[dict[str, Any]]:
    return list(reversed(_call(ready, f"/trail?workstream={ws}")[1]["decisions"]))


def _unit(ready: dict[str, Any], ws: str) -> dict[str, Any]:
    status, body = _call(ready, f"/v2/workstreams/{ws}")
    assert status == 200, body
    return body["units"][0]


class TestSeededSessions(unittest.TestCase):
    """Each worked example of `--help`, seeded in this process and read back through the session's listener."""

    def test_standard_and_panel_rounds_on_one_head_stay_in_their_own_workstreams(self):
        def during(ready: dict[str, Any]) -> None:
            self.assertEqual(ready["cards"], {"verify-a": ["t_a1000001", "t_a1000002", "t_a1000003"],
                                              "verify-b": [f"t_b100000{i}" for i in range(1, 6)]})
            for ws, ids in ready["cards"].items():
                self.assertEqual(sorted(c["id"] for c in _call(ready, f"/cards?workstream={ws}")[1]["cards"]), ids)
            start, spawn = _trail(ready, "verify-a")
            self.assertEqual((start["decision"], spawn["decision"], spawn["card_id"]),
                             ("start_workstream", "spawn_verify", "t_a1000001"))
            ev = spawn["evidence"]
            self.assertEqual((ev["verify_code_task_id"], ev["verify_behavior_task_id"], ev["rigor"], ev["pr_number"],
                              ev["head_sha"], ev["unit"]), ("t_a1000002", "t_a1000003", "standard", 7, HEAD, "parser"))
            [_, panel_spawn] = _trail(ready, "verify-b")
            ev = panel_spawn["evidence"]
            self.assertEqual((ev["rigor"], ev["vendors"]), ("high", ["openai", "anthropic"]))
            self.assertEqual(sorted(i for lane in ev["panel_lanes"] for i in (lane["verify_code_task_id"],
                                                                              lane["verify_behavior_task_id"])),
                             [f"t_b100000{i}" for i in range(2, 6)])
            for _ in range(2):  # a reload decides nothing new and opens no second round
                panel = _unit(ready, "verify-b")["panel"]
                self.assertEqual((panel["id"], panel["expected_lanes"], panel["decided_lanes"], panel["consensus"]),
                                 (ev["panel_id"], 4, 3, "pending"))
            self.assertEqual(len(_trail(ready, "verify-b")), 2)
            self.assertIsNone(_unit(ready, "verify-a")["panel"])

        with _tree() as t:
            _seeded_main(self, t, vfx.example_seed("rosters"), during)

    def test_a_required_rejection_gates_the_unit_and_the_inbox_with_one_pinned_countersign(self):
        def during(ready: dict[str, Any]) -> None:
            review = _unit(ready, "sdk-review")["specialist_review"]
            self.assertEqual((review["state"], review["failing_reviewer_ids"], review["countersignable"]),
                             ("blocked", ["sdk"], True))
            [act] = review["actions"]
            self.assertEqual((act["kind"], act["enabled"]), ("countersign_specialists", True))
            self.assertEqual({k: v for k, v in act["pins"].items() if k != "policy_revision"},
                             {"repo": "acme-sample", "change_id": 21, "expected_head_sha": HEAD,
                              "specialist_reviewer_ids": ["sdk"], "base_branch": "main"})
            self.assertEqual(act["pins"]["policy_revision"], review["policy_revision"])
            items = _call(ready, "/v2/inbox?scope=global")[1]["items"]
            [item] = [i for i in items if i["kind"] == "specialist_rejection"]
            self.assertEqual((item["workstream"], item["needs_you"], item["actions"]), ("sdk-review", True, [act]))
            advisory = _unit(ready, "advisory-only")["specialist_review"]
            self.assertEqual((advisory["state"], advisory["actions"]), ("pass", []))
            self.assertEqual([i["workstream"] for i in items], ["sdk-review"])

        with _tree() as t:
            _seeded_main(self, t, vfx.example_seed("specialist"), during)

    def test_only_the_undecided_design_offers_both_pinned_decisions(self):
        def during(ready: dict[str, Any]) -> None:
            badge = _call(ready, "/v2/workstreams/badge")[1]
            self.assertEqual(badge["framing"]["design"], "awaiting")
            pins = {"phase": "design", "workstream": "badge", "card_id": "t_d1000001"}
            self.assertEqual([(a["kind"], a["pins"]) for a in badge["actions"]],
                             [("approve_design", {"decision": "approve_design", **pins}),
                              ("request_design_revision", {"decision": "request_design_revision", **pins})])
            [item] = _call(ready, "/v2/inbox?scope=global")[1]["items"]
            self.assertEqual((item["kind"], item["title"], item["actions"]), ("approve_design", "Badge colours",
                                                                              badge["actions"]))
            palette = _call(ready, "/v2/workstreams/palette")[1]
            self.assertEqual((palette["framing"]["design"], palette["actions"]), ("done", []))
            [_, approval] = _trail(ready, "palette")
            self.assertEqual((approval["decision"], approval["card_id"], approval["result"]),
                             ("approve_design", "t_d2000001", "pass"))
            self.assertEqual((_call(ready, "/v2/workstreams/badge")[1], _call(ready, "/v2/workstreams/palette")[1]),
                             (badge, palette))  # a repeated read decides nothing

        with _tree() as t:
            _seeded_main(self, t, vfx.example_seed("design"), during)

    def test_a_completed_two_vendor_panel_decides_all_four_lanes_in_one_receipt(self):
        seed = json.loads(vfx.example_seed("rosters"))
        seed["workstreams"] = seed["workstreams"][1:]
        seed["workstreams"][0]["cards"][0]["verify"]["panel"][1]["behavior"] = {"id": "t_b1000005", "status": "done",
                                                                               "verdict": "pass"}

        def during(ready: dict[str, Any]) -> None:
            panel = _unit(ready, "verify-b")["panel"]
            self.assertEqual((panel["expected_lanes"], panel["decided_lanes"]), (4, 4))
            self.assertEqual(sorted(lane["card_id"] for lane in panel["lanes"]), [f"t_b100000{i}" for i in range(2, 6)])
            spawns = [d for d in _trail(ready, "verify-b") if d["decision"] == "spawn_verify"]
            self.assertEqual([d["evidence"]["panel_id"] for d in spawns], [panel["id"]])

        with _tree() as t:
            _seeded_main(self, t, json.dumps(seed), during)

    def test_every_status_seeds_and_archived_cards_stay_out_of_live_lists(self):
        cards = [_card(f"t_2{i:07x}", phase="define", status=status) for i, status in enumerate(vfs.STATUSES)]

        def during(ready: dict[str, Any]) -> None:
            served = {c["id"]: c["status"] for c in _call(ready, "/cards?workstream=all")[1]["cards"]}
            self.assertEqual(served, {c["id"]: c["status"] for c in cards if c["status"] != "archived"})
            self.assertEqual(len(ready["cards"]["all"]), len(vfs.STATUSES))
            self.assertEqual([w["workstream"] for w in _call(ready, "/v2/workstreams")[1]["workstreams"]], ["all"])

        with _tree() as t:
            _seeded_main(self, t, json.dumps({"workstreams": [_ws("all", cards)]}), during)

    def test_workstreams_without_a_live_card_reach_readiness_as_the_product_projects_them(self):
        archived_build = _card("t_30000001", status="archived", target={"pr_number": 9, "base_branch": "main",
                                                                        "head_sha": HEAD})
        empty, old = _ws("empty"), _ws("old", [_card("t_10000001", phase="define", status="archived")])
        live, gone = _ws("live", [_card("t_20000001", phase="define")]), _ws("gone", [archived_build], repo="acme/sample")
        seeds = {"empty": [empty], "archived": [old], "live and empty": [live, empty],
                 "live and archived": [live, old, gone]}
        for label, workstreams in seeds.items():
            seed = {"repos": [{"repo": "acme/sample"}], "workstreams": workstreams}
            with self.subTest(label), _tree() as t:
                ready = _seeded_main(self, t, json.dumps(seed), lambda r, w=workstreams: self._live_only(r, w))
                self.assertEqual(ready["cards"], {w["name"]: [c["id"] for c in w["cards"]] for w in workstreams})

    def _live_only(self, ready: dict[str, Any], workstreams: list[dict[str, Any]]) -> None:
        """Only Workstreams with a live Card are listed and have a detail; every declared Workstream keeps its Trail
        and its stored Cards (archived ones on the board, out of live lists); no placeholder Card exists."""
        from hermes_cli.kanban_db_connect import connect_closing

        live = sorted(w["name"] for w in workstreams if any(c["status"] != "archived" for c in w["cards"]))
        self.assertEqual(sorted(w["workstream"] for w in _call(ready, "/v2/workstreams")[1]["workstreams"]), live)
        with connect_closing() as conn:
            stored = sorted(tuple(r) for r in conn.execute("SELECT id, status, tenant FROM tasks"))
        self.assertEqual(stored, sorted((c["id"], c["status"], w["name"]) for w in workstreams for c in w["cards"]))
        for w in workstreams:
            served = [c["id"] for c in _call(ready, f"/cards?workstream={w['name']}")[1]["cards"]]
            self.assertEqual(served, [c["id"] for c in w["cards"] if c["status"] != "archived"])
            self.assertEqual([d["decision"] for d in _trail(ready, w["name"])], ["start_workstream"])
            self.assertEqual(_call(ready, f"/v2/workstreams/{w['name']}")[0], 200 if w["name"] in live else 404)

    def test_seeding_keeps_worker_authority_over_every_policy_card_and_trail_writer(self):
        with _tree() as t:
            ready = _seeded_main(self, t, vfx.example_seed("fresh-policy"), lambda r: self._writers_refuse(r, t))
            self.assertEqual(ready["cards"], {"policy": ["t_f1000001"]})
            invoker = {k: v for k, v in t["env"].items() if k not in WORKER_KEYS and k != "HERMES_KANBAN_DB"}
            _seeded_main(self, t, vfx.example_seed("fresh-policy"), lambda r: self._writers_refuse(r, t), invoker)

    def _writers_refuse(self, ready: dict[str, Any], t: dict[str, Any]) -> None:
        """In the session's own environment: the first policy of a registered Repository, a fenced Card and protected
        Trail rows are refused by the product's writers; the session serves none of those actions; nothing changes."""
        from agent.delegation_context import kanban_path_is_fenced
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from hermes_cli.kanban_db_connect import connect

        from dashboard import plugin_api
        from factonio import trail
        from factonio.config.config import get_repo, repos_store_file
        from factonio.entrypoints.commands_specialists import handle_specialists_write
        from factonio.repos import registry

        registry_bytes = repos_store_file().read_bytes()
        before = (_snapshot(ready, "policy"), _call(ready, "/status")[1]["repos_count"])
        self.assertNotIn("specialist_reviewers", get_repo("acme-sample"))
        with self.assertRaisesRegex(registry.SpecialistPolicyOwnerOnlyError, "owner-only"):
            registry.write_specialist_policy("acme-sample", lambda current: [dict(POLICY[0])], actor="cli")
        cli_err = io.StringIO()
        with contextlib.redirect_stderr(cli_err), self.assertRaises(SystemExit) as exited:
            handle_specialists_write(mock.Mock(), as_json=False)
        self.assertEqual((exited.exception.code, "owner-only" in cli_err.getvalue()), (1, True))
        app = FastAPI()
        app.include_router(plugin_api.router)
        with TestClient(app) as client:
            res = client.patch("/repos/acme-sample", json={"specialist_reviewers": [POLICY[0]], "confirmed": True})
        self.assertEqual(res.status_code, 403, res.text)
        self.assertTrue(kanban_path_is_fenced(t["live"] / "kanban.db"))
        with self.assertRaises((PermissionError, sqlite3.DatabaseError)):  # a fenced board is never created or written
            connect(db_path=t["live"] / "kanban.db").execute("INSERT INTO tasks (id) VALUES ('t_x')")
        for decision, extra in (("countersign_specialist", {}), ("note", {"supersedes_id": _trail(ready, "policy")[0]["id"]})):
            with self.subTest(decision), self.assertRaisesRegex(ValueError, "reserved"):
                trail.log_decision(decision, workstream="policy", phase="build", why="x", reject_reserved=True, **extra)
        for path in ("/repos/acme-sample", "/v2/repos/acme-sample", "/trail/decisions",
                     "/specialists/acme-sample", "/workstreams/policy/approve-design"):
            self.assertEqual(_call(ready, path, body={"confirmed": True})[0], 404, path)
        self.assertEqual(_call(ready, "/countersign", body={"repo": "acme/sample", "confirmed": True})[0], 403)
        self.assertEqual(_call(ready, "/status", header="Authorization: Bearer wrong")[0], 401)
        for action in ("pause", "resume"):
            self.assertEqual(_call(ready, f"/workstreams/policy/{action}", body={"confirmed": True})[0], 403)
        self.assertEqual((repos_store_file().read_bytes(), _snapshot(ready, "policy"),
                          _call(ready, "/status")[1]["repos_count"]), (registry_bytes, *before))
        self.assertNotIn("update_specialist_policy", [d["decision"] for d in _trail(ready, "policy")])


class TestSeededSetupFailsClosed(unittest.TestCase):
    """Refused seeds, substituted stores and late failures: nothing is published, only this run's objects are removed
    and the protected tree is unchanged (`_tree` compares it)."""

    def test_refused_seeds_exit_2_before_anything_is_created(self):
        with _tree() as t:
            for label, args, needle in (
                ("invalid", ["--seed", json.dumps({"workstreams": [_ws(SECRET.lower())], "x": SECRET})], "an unknown field"),
                ("one Change, two heads", ["--seed", json.dumps(_bad_seeds()["one Change, two heads"][0])],
                 "another head_sha"),
                ("dangling", ["--seed", json.dumps(_bad_seeds()["valid, then dangling"][0])], "earlier Cards"),
                ("with --workstream", ["--seed", vfx.example_seed("design"), "--workstream", "a"], "never with"),
                ("repeated", ["--seed", vfx.example_seed("design")] * 2, "given once"),
            ):
                with self.subTest(label):
                    code, ready, err = _main_in_process(t["env"], [*args, "--parent", str(t["parent"])])
                    self.assertEqual((code, ready), (2, None), err)
                    self.assertIn(needle, err)
                    self.assertNotIn(SECRET, err)
                    self.assertEqual(list(t["parent"].iterdir()), [])

    def test_a_deny_all_fence_still_refuses_a_seeded_session(self):
        with _tree() as t:
            env = {**t["env"], "HERMES_DELEGATED_CHILD_CONTEXT": "1"}
            code, ready, err = _main_in_process(env, ["--seed", vfx.example_seed("specialist"), "--parent",
                                                      str(t["parent"])])
            self.assertEqual((code, ready), (1, None), err)
            self.assertIn("setup failed", err)
            self.assertEqual(list(t["parent"].iterdir()), [])

    def test_a_seed_on_stdin_starts_the_same_session(self):
        stdin = io.TextIOWrapper(io.BytesIO(vfx.example_seed("design").encode()))
        with _tree() as t, mock.patch.object(sys, "stdin", stdin):
            ready = _seeded_main(self, t, "-", lambda r: self.assertEqual(
                _call(r, "/v2/workstreams/badge")[1]["framing"]["design"], "awaiting"))
        self.assertEqual(ready["cards"], {"badge": ["t_d1000001"], "palette": ["t_d2000001"]})

    def test_a_substituted_store_or_a_late_failure_publishes_nothing_and_leaves_no_residue(self):
        import verify_fixture_store as store

        real_prove, real_gates = store.prove_fresh, store.capture_gates
        with _tree() as t:
            outside = t["base"] / "outside.db"
            outside.write_bytes(b"FOREIGN")

            def substituted(owned: Any) -> None:
                Path(store.destinations()["board"]).symlink_to(outside)
                real_prove(owned)

            def failing_gates(plan: Any) -> None:
                real_gates(plan)
                raise OSError("disk full")

            for label, patch, needle in (("substituted", mock.patch.object(store, "prove_fresh", substituted),
                                          "cannot prove the board"),
                                         ("late", mock.patch.object(store, "capture_gates", failing_gates), "disk full"),
                                         ("interrupted", mock.patch.object(store, "record_rounds", lambda plan: (
                                             signal.raise_signal(signal.SIGTERM))), "interrupted before")):
                with self.subTest(label), patch:
                    code, ready, err = _main_in_process(t["env"], ["--seed", vfx.example_seed("specialist"),
                                                                   "--parent", str(t["parent"])])
                    self.assertEqual((code, ready), (1, None), err)
                    self.assertIn(needle, err)
                    self.assertEqual(list(t["parent"].iterdir()), [])
            self.assertEqual(outside.read_bytes(), b"FOREIGN")

    def test_a_seeded_store_that_already_exists_or_escapes_the_run_is_never_adopted(self):
        import verify_fixture_store as store

        with tempfile.TemporaryDirectory(dir=profile_free_temp_root()) as tmp:
            parent = Path(tmp) / "parent"
            parent.mkdir(mode=0o700)
            owned = vf.OwnedDir(vf.parent_facts(str(parent)), "factonio-verify-store")
            self.addCleanup(owned.remove)
            run = owned.path
            (run / "hermes").mkdir(mode=0o700)
            (run / "hermes" / "kanban.db").write_bytes(b"x")
            dest = {"board": run / "hermes" / "kanban.db"}
            with mock.patch.object(store, "destinations", lambda: dest):
                with self.assertRaisesRegex(store.SeedSetupError, "already exists"):
                    store.prove_fresh(owned)
                store._contained(owned, "board", dest["board"], fresh=False)
                os.link(dest["board"], run / "alias")
                with self.assertRaisesRegex(store.SeedSetupError, "store of this run"):
                    store._contained(owned, "board", dest["board"], fresh=False)
            (run / "hermes" / "link").symlink_to(Path(tmp))
            for path in (Path(tmp) / "elsewhere.db", run / "hermes" / "link" / "x.db"):
                with self.subTest(str(path)), self.assertRaisesRegex(store.SeedSetupError, "inside the disposable"):
                    store._contained(owned, "board", path, fresh=True)
            run.chmod(0o750)
            with self.assertRaisesRegex(store.SeedSetupError, "no longer this run's private directory"):
                store._contained(owned, "board", run / "hermes" / "new.db", fresh=True)
            run.chmod(0o700)
            run.rename(Path(tmp) / "moved")
            (Path(tmp) / "moved").rename(run)  # same path again, same directory: still intact
            store._contained(owned, "board", run / "hermes" / "new.db", fresh=True)

    def test_concurrent_seeded_sessions_are_independent_and_tear_down(self):
        t = self.enterContext(_tree())
        procs = [_launch(self, t["env"], "--seed", vfx.example_seed("specialist"), "--parent", str(t["parent"]))
                 for _ in range(2)]
        a, b = (_ready(p) for p in procs)
        self.assertNotEqual((a["home"], a["base_url"], _header(a)), (b["home"], b["base_url"], _header(b)))
        self.assertEqual(_call(a, "/status", header=_header(b))[0], 401)
        for ready in (a, b):
            self.assertEqual(_unit(ready, "sdk-review")["specialist_review"]["state"], "blocked")
        for (code, out, err), ready in zip((_stop(procs[0]), _stop(procs[1], signal.SIGINT)), (a, b), strict=True):
            self.assertEqual((code, out), (0, ""), err)
            self.assertFalse(os.path.lexists(Path(ready["home"]).parent))
        self.assertEqual(list(t["parent"].iterdir()), [])


class TestSeededCapture(unittest.TestCase):
    """`capture_readme_media.py --serve-only --seed`: one read-only snapshot of a short-lived seeded session, served as
    the real sidebar, never a credential, path, demo scene or forwarded action."""

    def setUp(self) -> None:
        import capture_readme_media as media
        import capture_readme_media_seeded as seeded

        self.media, self.seeded = media, seeded

    def test_snapshot_reads_route_and_refuse_paths_or_credentials(self):
        replies = {"/v2/workstreams?scope=global": {"workstreams": [{"workstream": "a b"}]},
                   "/v2/inbox?scope=global": {"items": [{"id": "approve_design-1"}]}, "/status": {"ok": True},
                   "/v2/workstreams/a%20b": {"units": []}, "/v2/inbox/approve_design-1": {"item": {}}}
        snap = self.seeded.read_snapshot(lambda base, path, header: (200, replies[path]), "b", "h")
        self.assertEqual((sorted(snap["details"]), sorted(snap["items"])), (["/v2/workstreams/a%20b"],
                                                                            ["/v2/inbox/approve_design-1"]))
        with self.assertRaisesRegex(self.seeded.SnapshotUnavailable, "answered 404"):
            self.seeded.read_snapshot(lambda base, path, header: (404, {}), "b", "h")
        self.assertIs(self.seeded.require_public(snap, ("/run/x", "", "tok")), snap)
        with self.assertRaisesRegex(self.seeded.SnapshotUnavailable, "local path"):
            self.seeded.require_public({**snap, "status": {"home": "/run/x/hermes"}}, ("/run/x",))
        routes = self.seeded.seeded_routes(snap)
        self.assertEqual(sorted(routes), ["/__harness/seeded-snapshot.js", "/__harness/sidebar.html"])
        handler = self.media.seeded_handler(self.media.HarnessHandler, routes)
        self.assertEqual(sorted(r for r in handler.routes if r.endswith(".html")), ["/__harness/sidebar.html"])
        self.assertIn("/__harness/mock-data.js", handler.routes)

    def _main(self, *argv: str) -> tuple[int, str]:
        err = io.StringIO()
        with mock.patch.object(sys, "argv", ["capture_readme_media.py", *argv]), contextlib.redirect_stderr(err), \
                mock.patch.object(self.media, "serve", side_effect=AssertionError("served")):
            return self.media.main(), err.getvalue()

    def test_a_refused_seed_or_a_seed_without_serve_only_exits_2_before_serving(self):
        self.assertEqual(self._main("--capture", "--seed", vfx.example_seed("design")),
                         (2, "Error: --seed works only with --serve-only\n"))
        code, err = self._main("--serve-only", "--seed", json.dumps({"workstreams": [_ws(f"../{SECRET}")]}))
        self.assertEqual(code, 2, err)
        self.assertIn("invalid --seed", err)
        self.assertNotIn(SECRET, err)
        self.assertEqual(self._main("--serve-only", "--seed", "{}", "--seed", "{}"), (2, "Error: --seed is given once\n"))
        with mock.patch.object(self.seeded, "take_snapshot", side_effect=self.seeded.SnapshotUnavailable("gone")):
            self.assertEqual(self._main("--serve-only", "--seed", "{}"), (1, "Error: gone\n"))

    def test_the_real_react_sidebar_shows_the_seeded_design_and_only_its_decisions(self):
        from tests.test_desktop_rail_chromium import _focus_module

        title = f"Badge colours {secrets.token_hex(4)}"
        seed = json.loads(vfx.example_seed("design"))
        seed["workstreams"][0]["cards"][0]["title"] = title
        snap = self.seeded.take_snapshot(json.dumps(seed))
        focus = _focus_module()
        try:
            chrome = focus.media.find_chrome()
            handler = self.media.seeded_handler(self.media.harness_handler("real"), self.seeded.seeded_routes(snap))
        except FileNotFoundError as exc:
            self.skipTest(str(exc))
        httpd, base = self.media._start_capture_server(handler)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        page = focus.CdpPipe(chrome, 1300, 1600)
        self.addCleanup(page.close)
        page.open_page()
        page.goto(f"{base}/__harness/sidebar.html?pane=480")
        text = page.evaluate("document.querySelector('#pane-mount').innerText")
        buttons = page.evaluate("[...document.querySelectorAll('#pane-mount button')].map(b => [b.innerText.trim(), "
                                "b.disabled])")
        self.assertIn(title, text)
        self.assertNotIn("Palette tokens", [b[0] for b in buttons])
        self.assertEqual([b for b in buttons if b[0] in ("Approve design", "Request revision")],
                         [["Approve design", False], ["Request revision", False]])
        refusals = page.evaluate("Promise.all(['/trail/decisions', '/v2/workstreams?scope=session', '/v2/repos']"
                                 ".map(p => window.__fcRestFault(p).then(() => 'served', e => e.status)))")
        self.assertEqual(refusals, [404, 404, 404])
        requests = page.evaluate("window.__harnessRequests.map(r => r.method + ' ' + r.path)")
        self.assertTrue(requests and all(r.startswith("GET ") for r in requests), requests)
        with self.assertRaises(urllib.error.HTTPError) as missing:  # no demo page beside the seeded sidebar
            urllib.request.urlopen(f"{base}/__harness/dashboard.html")  # noqa: S310 (a loopback http URL)
        missing.exception.close()
        self.assertEqual(missing.exception.code, 404)

    def test_a_settled_design_offers_no_decision_in_the_snapshot(self):
        seed = {"workstreams": [json.loads(vfx.example_seed("design"))["workstreams"][1]]}
        snap = self.seeded.take_snapshot(json.dumps(seed))
        self.assertEqual(snap["inbox"]["items"], [])
        self.assertEqual(snap["details"]["/v2/workstreams/palette"]["actions"], [])


    def test_a_workstream_without_a_live_card_is_not_snapshotted_and_the_listener_refuses_writes(self):
        seed = {"workstreams": [_ws("live", [_card("t_20000001", phase="define")]),
                                _ws("old", [_card("t_10000001", phase="define", status="archived")]), _ws("empty")]}
        snap = self.seeded.take_snapshot(json.dumps(seed))
        self.assertEqual(([w["workstream"] for w in snap["workstreams"]["workstreams"]], sorted(snap["details"])),
                         (["live"], ["/v2/workstreams/live"]))
        handler = self.media.seeded_handler(self.media.HarnessHandler, self.seeded.seeded_routes(snap))
        httpd, base = self.media._start_capture_server(handler)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        for method, path in (("POST", "/trail/decisions"), ("PUT", "/__harness/sidebar.html"), ("DELETE", "/status")):
            conn = http.client.HTTPConnection(base.removeprefix("http://"), timeout=30)
            self.addCleanup(conn.close)
            conn.request(method, path, body=b"{}")
            res = conn.getresponse()
            self.assertEqual((res.status, res.reason), (501, f"Unsupported method ('{method}')"), method)


class TestSeedArchitecture(unittest.TestCase):
    def test_the_seed_stays_in_the_tool_and_no_product_seed_writer_exists(self):
        product = [p for top in ("src", "dashboard") for p in (PLUGIN_ROOT / top).rglob("*.py")]
        imports = re.compile(r"^\s*(?:from|import)\s+(?:tools\.)?(?:verify_fixture|capture_readme_media)", re.M)
        self.assertEqual([str(p.relative_to(PLUGIN_ROOT)) for p in product
                          if imports.search(p.read_text(encoding="utf-8"))], [])  # one way: tool -> product
        tools = [p for p in (PLUGIN_ROOT / "tools").rglob("*.py")]
        self.assertFalse([p for p in (*product, *tools) if "seed_specialist_policy" in p.read_text(encoding="utf-8")])
        store_text = (PLUGIN_ROOT / "tools" / "verify_fixture_store.py").read_text(encoding="utf-8")
        for writer in ("write_specialist_policy", "save_repos_store", "update_repo", "in_worker_context"):
            self.assertNotIn(writer, store_text)


class TestDiscovery(unittest.TestCase):
    def _bodies(self, repo_path: Path, sha: str = "a" * 40) -> list[str]:
        from factonio.orchestrator.verify_cards import blackbox_card_body

        common: dict[str, Any] = {
            "full_repo": "omnim-ai/factonio", "repo_path": str(repo_path), "pr_ref": "omnim-ai/factonio#1",
            "pr_number": 1, "sha_line": f"- Expected HEAD SHA: `{sha}`\n", "workstream": "w",
            "spec_path": Path("/runs/w/spec.md"), "design_dir": None, "holdout_dir": Path("/runs/w/holdout"),
            "hint_section": ""}
        local = {"branch": "feat", "base_branch": "main", "head_sha": sha}
        return [blackbox_card_body(**common, head_sha=sha),
                blackbox_card_body(**common, head_sha=sha, panel_line="- Verification panel: `vp_1`\n"),
                blackbox_card_body(**common, local=local)]

    def test_the_behavior_brief_points_to_the_fixture_only_on_factonio_itself(self):
        for body in self._bodies(PLUGIN_ROOT):  # the target commit is not in the checkout: conditional pointer
            self.assertIn("(only if your checkout contains `tools/verify_fixture.py`)", body)
            self.assertIn("`python3 -B tools/verify_fixture.py`", body)
            self.assertIn("local and Panel", body)
        with tempfile.TemporaryDirectory(dir=profile_free_temp_root()) as other:
            (Path(other) / "tools").mkdir()
            (Path(other) / "tools" / "verify_fixture.py").write_text("")
            for body in self._bodies(Path(other)):
                self.assertNotIn("verify_fixture", body)

    def test_the_pointer_follows_the_target_commit_not_the_registered_worktree(self):
        with tempfile.TemporaryDirectory(dir=profile_free_temp_root()) as tmp:
            repo = Path(tmp)
            git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]

            def commit(*paths: str) -> str:
                for rel in paths:
                    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
                    (repo / rel).write_text("")
                subprocess.run([*git, "add", "-A"], cwd=repo, check=True, capture_output=True)
                subprocess.run([*git, "commit", "-qm", "c"], cwd=repo, check=True, capture_output=True)
                return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True,
                                      text=True).stdout.strip()

            subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
            base = commit("src/factonio/__init__.py")
            target = commit("tools/verify_fixture.py")
            for checked_out, sha, present in ((base, target, True), (target, base, False)):
                subprocess.run(["git", "checkout", "-q", "--detach", checked_out], cwd=repo, check=True,
                               capture_output=True)
                with self.subTest(sha=sha[:7], present=present):
                    for body in self._bodies(repo, sha):
                        self.assertEqual("`python3 -B tools/verify_fixture.py`" in body, present)
                        self.assertNotIn("only if your checkout contains", body)

    def test_the_verify_skills_link_the_public_help(self):
        for skill in ("verify-behavior", "verify-specialist"):
            text = (PLUGIN_ROOT / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("tools/verify_fixture.py", text, skill)
            self.assertIn("`--help`", text, skill)

    def test_fixture_users_skip_the_manual_hermes_pin_and_help_is_not_proof(self):
        text = (PLUGIN_ROOT / "skills" / "verify-behavior" / "SKILL.md").read_text(encoding="utf-8")
        fixture = next(line for line in text.splitlines() if "run `python3 -B tools/verify_fixture.py`" in line)
        self.assertIn("skip this pin", fixture)
        self.assertIn("inherited env", fixture)
        self.assertNotIn("HERMES_KANBAN_DB", fixture)
        self.assertLess(text.index(fixture), text.index('export HERMES_KANBAN_DB="$HERMES_HOME/kanban.db"'))
        specialist = (PLUGIN_ROOT / "skills" / "verify-specialist" / "SKILL.md").read_text(encoding="utf-8")
        step = next(line for line in specialist.splitlines() if "tools/verify_fixture.py" in line)
        for needle in ("`--help` is reference only", "request a `tools/verify_fixture.py` session", "source trace",
                       "`inconclusive`"):
            self.assertIn(needle, step)


if __name__ == "__main__":
    unittest.main()
