"""The disposable Verify fixture session (`tools/verify_fixture.py`, #597): its pure admission policy, isolated
environment and route allowlist, the real foreground session driven over HTTP against synthetic protected Hermes trees
(populated reads, 401 versus the Dashboard's own owner-only 403, concurrent runs, signal teardown, refusals and a
deny-all fence with no fallback, each comparing the protected inventory), and its discovery from the Behavior brief
and the Verify skills. Every protected tree is synthetic: no test aims at a real Hermes home."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import select
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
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

SEEDED = [{"repo": "acme/sample", "id": "sdk", "name": "SDK compatibility", "role": "required",
           "brief": "Flag removed methods."},
          {"repo": "acme/sample", "id": "maint", "name": "Maintainability", "role": "advisory",
           "brief": "Flag duplication."}]
SEED_ARGS = [arg for item in SEEDED for arg in ("--specialist", json.dumps(item))]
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
                             ("POST", "/workstreams/w/resume")):
            self.assertTrue(vf.route_allowed(method, p + path), path)
        for method, path in (("POST", p + "/status"), ("GET", p + "/doctor"), ("POST", p + "/workstreams/w/done"),
                             ("POST", p + "/trail/decisions"), ("GET", p + "/v2/workstreams/w/x"), ("GET", "/docs"),
                             ("GET", p + "/workstreams/w/pause"), ("GET", p), ("POST", p + "/v2/inbox"),
                             ("POST", p + "/v2/inbox/x-0/recheck"), ("GET", p + "/v2/inbox/x-0/recheck"),
                             ("PATCH", p + "/repos/x"), ("GET", p + "/v2/repos/x"), ("POST", p + "/countersign")):
            self.assertFalse(vf.route_allowed(method, path), path)

    def test_specialists_group_by_repository_and_refuse_invalid_input_without_echoing_it(self):
        from factonio.config.config.specialists import validate_policy

        got = vf.admit_specialists([json.dumps(i) for i in SEEDED] + [json.dumps({**SEEDED[0], "repo": "o/r"})],
                                   vf.github_repo, validate_policy)
        self.assertEqual({repo: [(r["id"], r["role"], r["model"]) for r in rs] for repo, rs in got.items()},
                         {"acme/sample": [("sdk", "required", None), ("maint", "advisory", None)],
                          "o/r": [("sdk", "required", None)]})
        self.assertEqual(vf.admit_specialists([], vf.github_repo, validate_policy), {})
        secret = "s3cret-value"
        bad = {
            "not JSON": (f"{{{secret}", "not valid JSON"), "a list": ("[]", "exactly"),
            "missing brief": (json.dumps({k: v for k, v in SEEDED[0].items() if k != "brief"}), "exactly"),
            "extra model": (json.dumps({**SEEDED[0], "model": secret}), "exactly"),
            "bad repo": (json.dumps({**SEEDED[0], "repo": f"{secret}/a/b"}), "invalid repo"),
            "local repo": (json.dumps({**SEEDED[0], "repo": "local/x"}), "invalid repo"),
            "enterprise repo": (json.dumps({**SEEDED[0], "repo": "https://ghe.example/a/b"}), "invalid repo"),
            "repo type": (json.dumps({**SEEDED[0], "repo": 7}), "invalid repo"),
            "bad role": (json.dumps({**SEEDED[0], "role": "boss"}), "role must be one of"),
            "bad id": (json.dumps({**SEEDED[0], "id": "Bad Id"}), r"\.id must match"),
            "empty brief": (json.dumps({**SEEDED[0], "brief": " "}), "brief"),
            "blank name": (json.dumps({**SEEDED[0], "name": ""}), "name"),
        }
        for label, (raw, needle) in bad.items():
            with self.subTest(label), self.assertRaisesRegex(vf.Refused, needle) as caught:
                vf.admit_specialists([raw], vf.github_repo, validate_policy)
            self.assertNotIn(secret, str(caught.exception))
        for values, needle in (([json.dumps(SEEDED[0])] * 2, "duplicates"),
                               ([json.dumps({**SEEDED[0], "id": f"r{i}"}) for i in range(9)], "at most 8"),
                               ([json.dumps(SEEDED[0])] * (vf.MAX_SPECIALISTS + 1), "at most 16")):
            with self.subTest(needle), self.assertRaisesRegex(vf.Refused, needle):
                vf.admit_specialists(values, vf.github_repo, validate_policy)

    def test_only_the_fixture_seeds_specialist_policy_without_the_owner_gate(self):
        callers = sorted(str(path.relative_to(PLUGIN_ROOT)) for top in ("src", "dashboard", "tools", "skills")
                         for path in (PLUGIN_ROOT / top).rglob("*.py")
                         if "seed_specialist_policy" in path.read_text(encoding="utf-8"))
        self.assertEqual(callers, ["src/factonio/repos/registry.py", "tools/verify_fixture.py"])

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


def _call(ready: dict[str, Any], path: str, header: Optional[str] = "own", body: Any = None) -> tuple[int, Any]:
    chosen = _header(ready) if header == "own" else header
    return vf.fetch(ready["base_url"], path, chosen, None if body is None else json.dumps(body).encode())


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
        before = _snapshot(ready, ws)
        for action in ("pause", "resume"):
            status, body = _call(ready, f"/workstreams/{ws}/{action}", body={"confirmed": True})
            self.assertEqual(status, 403, body)
            self.assertIn("owner-only", body["detail"])
        self.assertEqual(_snapshot(ready, ws), before)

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
                (env, ["--parent", str(t["parent"]), *SEED_ARGS, "--specialist", json.dumps({**SEEDED[0], "role": "x"})],
                 2, "invalid --specialist"),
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
            "/status": (200, {"ok": True, "repos_count": 0}),
            "/v2/workstreams": (200, {"workstreams": [{"workstream": "w"}]}),
            "/cards?workstream=w": (200, {"cards": [{"id": "t_1", "status": "ready"}]}),
            "/trail?workstream=w": (200, {"decisions": [{"decision": "start_workstream"}]}),
            "/v2/workstreams/w": (200, {"paused": False}),
        }

        def fake(replies: dict[str, Any]) -> Any:
            return lambda base, path, header=None, body=None: (401, None) if header is None else replies[path]

        with mock.patch.object(vf, "fetch", fake(good)):
            vf.check_ready("b", "h", cards)
        for path, reply, needle in (
            ("/status", (200, {"ok": "yes"}), "GET /status returned 200"),
            ("/status", (200, {"ok": True, "repos_count": 1}), "count the 0 seeded Repositories"),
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


class TestSpecialistSeed(unittest.TestCase):
    """A seeded policy is served exactly as an owner-configured one, while every policy write stays owner-only."""

    def test_a_seeded_required_specialist_is_served_and_policy_writes_stay_owner_only(self):
        with _tree() as t:
            code, ready, err = _main_in_process(t["env"], [*SEED_ARGS, "--parent", str(t["parent"])],
                                                during=self._served_and_owner_only)
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(list(t["parent"].iterdir()), [])

    def _served_and_owner_only(self, ready: dict[str, Any]) -> None:
        """Runs inside the session's own environment: a Change of the seeded Repository whose required reviewer
        rejects is served as a blocked review with an Inbox ``specialist_rejection``."""
        from tests import test_land_gate_wiring as lg
        from tests import test_v2_specialists as v2
        from tests.test_merged_pr_unit_settlement import _insert_cards

        from factonio.config.config import get_repo
        from factonio.entrypoints.commands_specialists import handle_specialists_write
        from factonio.repos import registry

        self.assertEqual((ready["repos"], _call(ready, "/status")[1]["repos_count"]), ({"acme/sample": "acme-sample"}, 1))
        policy = [{**{k: v for k, v in item.items() if k != "repo"}, "model": None} for item in SEEDED]
        stored = get_repo("acme-sample")["specialist_reviewers"]
        self.assertEqual(stored, policy)
        _insert_cards(Path(ready["home"]) / "kanban.db", "verify-demo", [v2._build()])
        v2._snapshot()
        cards = lg._round(policy, workstream="verify-demo")
        lg._finish(cards["sdk"], "reject", "sdk", findings=["removed Client.close"])
        [review] = [u["specialist_review"] for u in _call(ready, "/v2/workstreams/verify-demo")[1]["units"]
                    if u["specialist_review"]]
        self.assertEqual((review["state"], review["failing_reviewer_ids"], review["policy_revision"]),
                         ("blocked", ["sdk"], lg._revision(policy)))
        self.assertEqual({r["id"]: r["role"] for r in review["reviewers"]}, {"sdk": "required", "maint": "advisory"})
        items = _call(ready, "/v2/inbox?scope=global")[1]["items"]
        self.assertEqual([i["workstream"] for i in items if i["kind"] == "specialist_rejection"], ["verify-demo"])

        with self.assertRaisesRegex(registry.SpecialistPolicyOwnerOnlyError, "owner-only"):
            registry.write_specialist_policy("acme-sample", lambda current: [], actor="cli")
        with self.assertRaisesRegex(ValueError, "first specialist policy"):
            registry.seed_specialist_policy("acme-sample", [])
        cli_err = io.StringIO()
        with contextlib.redirect_stderr(cli_err), self.assertRaises(SystemExit) as exited:
            handle_specialists_write(mock.Mock(), as_json=False)
        self.assertEqual(exited.exception.code, 1)
        self.assertIn("owner-only", cli_err.getvalue())
        for path in ("/repos/acme-sample", "/v2/repos/acme-sample", "/countersign"):
            self.assertEqual(_call(ready, path, body={})[0], 404, path)
        self.assertEqual(get_repo("acme-sample")["specialist_reviewers"], stored)


class TestSession(_SessionChecks, unittest.TestCase):
    def test_help_documents_startup_requests_refusals_and_cleanup(self):
        res = subprocess.run([sys.executable, "-B", str(TOOL), "--help"], capture_output=True, text=True, timeout=60,
                             check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        for needle in ("--workstream verify-demo --workstream verify-second", "base_url", "header_file", "cards",
                       "curl -q --noproxy '*' -si -H \"@$H\" \"$B/status\"", "401", "403, owner-only", "--parent",
                       "paused\": false", "start_workstream", "$B/v2/inbox?scope=global", "$B/v2/inbox/<item id>",
                       "Ctrl-C", "removed", "unsafe", "--specialist", '"role":"required"', "specialist_rejection",
                       "owner-only (`hermes factonio specialists set ...` exits 1"):
            self.assertIn(needle, res.stdout)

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
